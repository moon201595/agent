"""⑨ 배달 — 에이전트 기초 논문 리뷰 묶음(2026-11-29 사용자 결정). 연구동향 감시가 아니라 사용자의 에이전트 공부용이다.

최신 에이전트 논문들(에이전트 프로필로 실제 발송된 arXiv 논문)이 공통으로 인용한 베이스 논문을 주제별 5편씩 묶어, 한 편당 1쪽 정리(초록 기반)로 보낸다.
- 고르기: 공통 인용 수(S2 참고문헌) · 2023년 이후(예외 목록 허용) · 게재처가 정보과학회 2024 최우수(S)·우수(A)
  (`venue_grades`), 학회 게재 기록이 없다고 **확인된** 논문은 공통 인용이 아주 많을 때만 "학회 미게재" 로 표시하고 넣는다. 확인이 실패하면 뺀다.
  JCR 학술지는 확인된 목록이 생길 때까지 뺀다. 논문 신원은 arXiv·DOI 로 확인한다 — 제목만 같은 다른 논문의 초록·등급을 붙이지 않는다.
- 정리: Claude(구독 CLI)가 JSON 으로 쓰고 Python 이 검증한다 — 결과마다 초록 원문 구절을 붙여 그 구절이 초록에 그대로 있고 수치가 그 구절에
  있어야 하며, 다른 논문 칸의 수치도 초록에 있어야 한다. 과제별 활용은 설정한 과제마다 하나.
  연구실 과제 설명은 저장소가 공개라 커밋하지 않고 `<data>/base_review/config.json` 에만 둔다. 외부 API 모델(Gemini·Groq)에 넣지 않고, 로그에도 남기지 않는다.
- 발송 장부(`sent.jsonl`)는 회차를 **보내기 전에** 예약하고 수신자마다 시도·수락을 적는다 — 수락 뒤 장부 쓰기가 실패해도 다시 보내지 않는다.
- 이 프로필은 일일 스캔·반응 가중치·주간 키워드 조정·외부 정찰에서 빠진다(공부용 목록이 매주 저절로 바뀌면 안 된다).
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import tempfile
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

import ko_terms
import storage
import venue_grades

PROMPTS = Path(__file__).resolve().parent / "prompts"
PROMPT_FILE = "base_review_page_v1.md"
CACHE_VERSION = "page-v2"          # 결과 칸에 초록 근거 구절이 붙은 모양(2026-11-29 Codex 검토 반영)
CLI_TIMEOUT_S = 300
RETRY_WAIT_S = 30
BATCH_DEADLINE_S = 2400            # 셸 상한(3000초) 안에서 정리 생성을 멈춘다
S2_FIELDS = "title,abstract,year,publicationDate,venue,publicationVenue,authors,citationCount,externalIds"
REF_FIELDS = "title,year,venue,externalIds"

PAGE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["one_line", "background", "problem", "need", "idea", "results", "paper_uses", "lab_uses", "difference",
                 "questions", "glossary"],
    "properties": {
        "one_line": {"type": "string"}, "background": {"type": "string"}, "problem": {"type": "string"}, "need": {"type": "string"},
        "idea": {"type": "array", "items": {"type": "string"}},
        "results": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["text", "quote"],
                                               "properties": {"text": {"type": "string"}, "quote": {"type": "string"}}}},
        "paper_uses": {"type": "string"},
        "lab_uses": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["project", "how"],
                                                "properties": {"project": {"type": "string"}, "how": {"type": "string"}}}},
        "difference": {"type": "string"}, "questions": {"type": "array", "items": {"type": "string"}},
        "glossary": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["term", "plain"],
                                                "properties": {"term": {"type": "string"}, "plain": {"type": "string"}}}},
    },
}
STR_FIELDS = ("one_line", "background", "problem", "need", "paper_uses", "difference")
# 초록과 수치를 대조하는 칸 — 논문이 한 일을 말하는 자리. 배경·용어 풀이는 일반 설명, 과제 활용·질문은 해석이라 대조하지 않는다.
FACT_FIELDS = ("one_line", "problem", "need", "idea", "paper_uses", "difference")


class ReviewError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code, self.detail = code, detail


def default_base() -> Path:
    """테스트의 데이터 격리(`PAPER_HARNESS_DATA`)를 그대로 따른다."""
    return storage.DATA_DIR / "base_review"


def _write_json(path: Path, obj: Any) -> None:
    """원자적으로 쓴다 — 쓰다 끊기면 다음 실행이 깨진 JSON 을 읽었다(Codex 검토 2026-11-29)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


# ── 설정 ─────────────────────────────────────────────────────────────────────

def load_config(base: Path) -> dict:
    """설정이 없거나 모양이 틀리면 멈춘다 — 공부용 메일은 늦어도 되지만 엉뚱한 기준으로 고른 논문이 나가면 안 된다."""
    try:
        cfg = json.loads((base / "config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ReviewError("config_missing", type(error).__name__)
    problems = []
    if not isinstance(cfg.get("profile_id"), str):
        problems.append("profile_id")
    if not isinstance(cfg.get("source_profiles"), list) or not cfg["source_profiles"]:
        problems.append("source_profiles")
    if not isinstance(cfg.get("projects"), list) or not all(isinstance(p, dict) and p.get("name") and p.get("text") for p in cfg["projects"]):
        problems.append("projects")
    if not isinstance(cfg.get("themes"), list) or not all(isinstance(t, dict) and t.get("id") and t.get("name") for t in cfg["themes"]):
        problems.append("themes")
    if set(cfg.get("grades") or ["S", "A"]) - {"S", "A"}:
        problems.append("grades")
    if problems:
        raise ReviewError("config_invalid", ",".join(problems))
    cfg.setdefault("grades", ["S", "A"])
    cfg.setdefault("min_year", 2023)
    cfg.setdefault("allow_older", [])
    cfg.setdefault("min_cocited", 5)
    cfg.setdefault("arxiv_min_cocited", 10)
    cfg.setdefault("papers_per_batch", 5)
    cfg.setdefault("source_days", 180)
    journals = cfg.setdefault("jcr_q1", [])
    if not isinstance(journals, list) or not all(isinstance(j, dict) and j.get("name") and j.get("evidence") and j.get("checked")
                                                 for j in journals):
        # 근거·확인일 없는 학술지는 받지 않는다 — JCR 분위는 유료 자료라 무엇을 보고 Q1 이라 했는지 남아야 한다(규칙 7)
        raise ReviewError("config_invalid", "jcr_q1")
    return cfg


# ── 외부 호출(시험은 conftest 가 막는다) ───────────────────────────────────────

def _http_get(url: str, params: dict | None = None, headers: dict | None = None) -> tuple[int, Any]:
    import httpx
    r = httpx.get(url, params=params, headers=headers, timeout=30)
    return r.status_code, (r.json() if r.status_code == 200 else None)


def _http_post(url: str, payload: dict, params: dict | None = None, headers: dict | None = None) -> tuple[int, Any]:
    import httpx
    r = httpx.post(url, json=payload, params=params, headers=headers, timeout=60)
    return r.status_code, (r.json() if r.status_code == 200 else None)


def _cli(argv: list[str], stdin_text: str, timeout: int, cwd: str) -> tuple[int, str, str]:
    import agent_maintenance as am
    return am._run(argv, stdin_text, timeout, cwd)


def _s2_headers() -> dict:
    import http_client
    return http_client.s2_headers()


# ── 논문 신원 ─────────────────────────────────────────────────────────────────

def _arxiv_bare(value: str | None) -> str | None:
    m = re.search(r"(\d{4}\.\d{4,5})", value or "")
    return m.group(1) if m else None


def ids_of(external: dict | None) -> dict:
    """{'arxiv': 판 번호 없는 arXiv id, 'doi': 소문자 DOI}. arXiv DOI(10.48550/arXiv.X)는 arXiv id 로 본다."""
    external = external or {}
    doi = str(external.get("DOI") or "").lower().removeprefix("https://doi.org/") or None
    arxiv = _arxiv_bare(external.get("ArXiv"))
    if doi and doi.startswith("10.48550/arxiv."):
        arxiv, doi = arxiv or _arxiv_bare(doi), None
    return {"arxiv": arxiv, "doi": doi}


def identity_keys(meta: dict) -> list[str]:
    """중복 판정 열쇠 전부 — arXiv·DOI·S2 id. 하나라도 겹치면 같은 논문이다. 열쇠 하나만 고르면 같은 DOI 인데 한쪽만 arXiv 가 있는 두 기록이
    다른 논문으로 갈려 3편 기준을 채웠다(Codex 2차 검토 2026-11-29)."""
    ids = ids_of(meta.get("externalIds"))
    keys = [f"arxiv:{ids['arxiv']}" if ids["arxiv"] else "", f"doi:{ids['doi']}" if ids["doi"] else "", f"s2:{meta.get('paperId')}"]
    return [k for k in keys if k and k != "s2:None"]


def _arxiv_from_url(url: str | None) -> str | None:
    """호스트가 arxiv.org 인 주소에서만 — 문자열 어딘가에 arxiv.org 가 들어 있다고 받으면 다른 저장소 주소의 번호를 arXiv id 로 믿었다(Codex 2차 검토)."""
    from urllib.parse import urlparse
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        return None
    if host != "arxiv.org" and not host.endswith(".arxiv.org"):
        return None
    m = re.search(r"/(?:abs|pdf)/(\d{4}\.\d{4,5})", str(url))
    return m.group(1) if m else None


def _work_ids(work: dict) -> dict:
    arxiv = None
    for loc in work.get("locations") or []:
        for key in ("landing_page_url", "pdf_url"):
            arxiv = arxiv or _arxiv_from_url(loc.get(key))
    doi = str(work.get("doi") or "").lower().removeprefix("https://doi.org/") or None
    if doi and doi.startswith("10.48550/arxiv."):
        arxiv, doi = arxiv or _arxiv_bare(doi), None
    return {"arxiv": arxiv, "doi": doi}


def _same_paper(ids: dict, work: dict) -> bool:
    got = _work_ids(work)
    return bool((ids.get("arxiv") and ids["arxiv"] == got["arxiv"]) or (ids.get("doi") and ids["doi"] == got["doi"]))


# ── 공통 인용 ─────────────────────────────────────────────────────────────────

def source_papers(db_path: Path, profiles: list[str], days: int = 180, now: datetime | None = None) -> list[str]:
    """최신 에이전트 논문 = 그 프로필로 **실제로 한 명 이상에게 발송된** 회차의 arXiv 논문, 최근 `days` 일.
    실패·수락 0명 회차와 오래된 장부를 넣으면 '최신 논문 N편 중 M편' 의 분모가 틀어진다(Codex 검토 2026-11-29)."""
    import sqlite3
    from contextlib import closing
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat()
    marks = ",".join("?" * len(profiles))
    with closing(sqlite3.connect(db_path)) as con, con:
        rows = con.execute(f"SELECT DISTINCT i.paper_key FROM mail_issue_items i JOIN mail_issues m USING(issue_id) "
                           f"WHERE m.profile_id IN ({marks}) AND COALESCE(m.recipients_sent, 0) > 0 AND m.sent_at >= ?",
                           [*profiles, cutoff]).fetchall()
    return sorted(k for (k,) in rows if re.fullmatch(r"\d{4}\.\d{4,5}", k or ""))


def fetch_references(ids: list[str], cache_path: Path, *, budget_s: float = 1200, pause: float = 1.1) -> dict[str, list]:
    """S2 참고문헌을 논문마다 저장하며 받는다 — 한 번에 다 받고 저장했더니 시간 상한에 걸려 하나도 안 남았다(2026-11-26 시범).
    전송 오류는 그 논문만 건너뛴다(Codex 검토: 예외 하나가 나머지 수집을 멈췄다)."""
    try:
        cache: dict[str, list] = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    except (OSError, json.JSONDecodeError):
        cache = {}
    start = time.monotonic()
    for aid in ids:
        if aid in cache or time.monotonic() - start > budget_s:
            continue
        status, body = 0, None
        try:
            for wait in (0, 5, 20):
                time.sleep(wait)
                status, body = _http_get(f"https://api.semanticscholar.org/graph/v1/paper/ARXIV:{aid}/references",
                                         {"fields": REF_FIELDS, "limit": 1000}, _s2_headers())
                if status != 429:
                    break
        except Exception:  # noqa: BLE001 — 한 논문의 전송 오류가 아침 체인을 멈추지 않게
            continue
        time.sleep(pause)
        if status == 200 and isinstance(body, dict):
            cache[aid] = body.get("data") or []
            _write_json(cache_path, cache)
    return cache


def ref_index(cache: dict[str, list]) -> dict[str, dict]:
    """S2 id → {'title', 'ids'}. 참고문헌 기록이 가진 arXiv·DOI 로 나중에 신원을 확인한다."""
    out: dict[str, dict] = {}
    for refs in cache.values():
        for item in refs:
            paper = item.get("citedPaper") or {}
            if pid := paper.get("paperId"):
                new = ids_of(paper.get("externalIds"))
                old = out.get(pid, {"title": "", "ids": {"arxiv": None, "doi": None}})
                out[pid] = {"title": old["title"] or paper.get("title") or "",
                            "ids": {k: old["ids"][k] or new[k] for k in ("arxiv", "doi")}}     # 뒤 기록이 비어도 앞 식별자를 지우지 않는다
    return out


def cocitation(cache: dict[str, list], ids: list[str]) -> tuple[Counter, int]:
    """(논문 id → 그 논문을 인용한 최신 논문 수, 참고문헌을 받은 최신 논문 수). 한 논문이 같은 문헌을 두 번 적어도 한 번으로 센다.
    S2 가 같은 논문을 id 두 개로 갈라 둔 경우(SWE-agent 17+1, 2026-11-29 실측)는 같은 arXiv·DOI 이거나 제목이 대소문자·공백만 다를 때 합친다.
    문장부호까지 지우고 합쳤더니 "A-B" 와 "AB" 같은 다른 논문이 합쳐졌다(Codex 검토)."""
    citing: dict[str, set[str]] = {}
    keys: dict[str, list[str]] = {}
    got = 0
    for aid in ids:
        refs = cache.get(aid)
        if refs is None:
            continue
        got += 1
        for item in refs:
            paper = item.get("citedPaper") or {}
            pid = paper.get("paperId")
            if not pid:
                continue
            citing.setdefault(pid, set()).add(aid)
            pid_ids = ids_of(paper.get("externalIds"))
            title = " ".join((paper.get("title") or "").lower().split())
            # 같은 id 의 뒤 기록이 식별자를 빠뜨려도 앞 기록의 것을 지우지 않는다 — 모아 둔다(Codex 2차 검토)
            keys.setdefault(pid, [])
            keys[pid] += [k for k in (f"a:{pid_ids['arxiv']}" if pid_ids["arxiv"] else "", f"d:{pid_ids['doi']}" if pid_ids["doi"] else "",
                                      f"t:{title}" if title else "") if k and k not in keys[pid]]
    parent = {pid: pid for pid in citing}

    def root(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    owner: dict[str, str] = {}
    for pid, ks in keys.items():
        for k in ks:
            if k in owner:
                parent[root(pid)] = root(owner[k])
            else:
                owner[k] = pid
    groups: dict[str, set[str]] = {}
    for pid, who in citing.items():
        groups.setdefault(root(pid), set()).update(who)
    return Counter({pid: len(groups[root(pid)]) for pid in citing}), got


# ── 서지·게재처 ───────────────────────────────────────────────────────────────

def _title_key(title: str) -> str:
    return re.sub(r"\W", "", title.lower())


def _openalex_work(title: str, ids: dict) -> tuple[str, dict | None]:
    """('found'|'not_found'|'failed'|'unverifiable', 작품). 제목이 같고 **arXiv·DOI 가 맞는** 작품만 받는다 — 제목만 같은 다른 논문의
    초록·등급이 붙었다(Codex 검토 2026-11-29). 식별자가 없으면 확인할 수 없다고 돌려준다."""
    if not (ids.get("arxiv") or ids.get("doi")):
        return "unverifiable", None
    # 식별자로 바로 조회한다 — 제목 검색은 같은 질의에도 결과가 비었다 찼다 해서 MetaGPT 가 한 번은 ICLR, 한 번은 '확인 실패' 였다(2026-11-29 실측).
    # arXiv 논문은 OpenAlex 에서 DOI 10.48550/arXiv.<id> 기록에 학회판이 합쳐져 있다(τ-bench: ICLR·arXiv 두 위치).
    failed = False
    for doi in [d for d in (ids.get("doi"), f"10.48550/arXiv.{ids['arxiv']}" if ids.get("arxiv") else None) if d]:
        status, work = _openalex_get(f"https://api.openalex.org/works/doi:{doi}", None)
        if status == 200 and isinstance(work, dict) and _same_paper(ids, work):
            return "found", work
        failed = failed or status not in (200, 404)
    status, body = _openalex_get("https://api.openalex.org/works", {"search": title, "per-page": 5})
    if status != 200 or not isinstance(body, dict):
        return "failed", None
    key = _title_key(title)
    for work in body.get("results") or []:
        if _title_key(work.get("title") or "") == key and _same_paper(ids, work):
            return "found", work
    return ("failed" if failed else "not_found"), None


def _openalex_get(url: str, params: dict | None) -> tuple[int, Any]:
    """OpenAlex 는 연달아 부르면 429 를 준다 — 잠깐 쉬고 두 번까지 다시. 전송 오류는 0."""
    for wait in (0, 2, 6):
        time.sleep(wait)
        try:
            status, body = _http_get(url, params, {"User-Agent": "paper-harness"})
        except Exception:  # noqa: BLE001
            status, body = 0, None
        if status != 429:
            return status, body
    return status, body


def _openalex_meta(paper_id: str, title: str, ids: dict) -> dict | None:
    """S2 가 막힐 때 같은 서지를 OpenAlex 에서 S2 모양으로 받는다(2026-11-29 실측: S2 단건·일괄 모두 429, OpenAlex 는 다섯 편 모두 초록을 줬다).
    인용 수 출처를 함께 남긴다(두 곳의 수가 다르다)."""
    state, work = _openalex_work(title, ids)
    if work is None:
        return None
    inv = work.get("abstract_inverted_index") or {}
    words = sorted((pos, word) for word, places in inv.items() for pos in places)
    venues = [(loc.get("source") or {}).get("display_name") for loc in work.get("locations") or []]
    venues = [v for v in venues if v]
    got = _work_ids(work)
    external = {k: v for k, v in (("ArXiv", got["arxiv"]), ("DOI", got["doi"])) if v}
    return {"paperId": paper_id, "title": work.get("title") or title, "abstract": " ".join(w for _, w in words),
            "year": work.get("publication_year"), "venue": next((v for v in venues if v.lower() != "arxiv"), "arXiv.org"),
            "publicationVenue": None, "openalex_venues": venues,
            "authors": [{"name": (a.get("author") or {}).get("display_name")} for a in work.get("authorships") or []],
            "citationCount": work.get("cited_by_count"), "externalIds": external, "count_source": "OpenAlex"}


def _s2_meta(paper_ids: list[str]) -> dict[str, dict]:
    if not paper_ids:
        return {}
    status, body = 0, None
    for wait in (0, 5, 20, 60):          # 429 는 잠깐 쉬면 풀린다(2026-11-29 견본 첫 실행이 429 로 멈췄다)
        time.sleep(wait)
        status, body = _http_post("https://api.semanticscholar.org/graph/v1/paper/batch", {"ids": paper_ids},
                                  {"fields": S2_FIELDS}, _s2_headers())
        if status != 429:
            break
    if status != 200 or not isinstance(body, list):
        raise ReviewError("s2_meta", f"HTTP {status}")
    return {row["paperId"]: {**row, "count_source": "S2"} for row in body if isinstance(row, dict) and row.get("paperId")}


def fetch_meta(paper_ids: list[str], refs: dict[str, dict] | None = None) -> dict[str, dict]:
    """S2 일괄 조회. 막히거나 일부가 비면(`200 [null]`) 그 논문만 OpenAlex 로 — 참고문헌 기록의 arXiv·DOI 로 신원을 확인한 것만 받는다."""
    try:
        out = _s2_meta(paper_ids)
    except Exception:  # noqa: BLE001 — 전송 오류(OSError 등)도 OpenAlex 로 넘어간다(Codex 2차 검토: ReviewError 만 잡아 대체를 건너뛰었다)
        out = {}
    refs = refs or {}
    for pid in paper_ids:
        if pid not in out and (ref := refs.get(pid)) and ref.get("title"):
            if meta := _openalex_meta(pid, ref["title"], ref["ids"]):
                out[pid] = meta
    if paper_ids and not out:
        raise ReviewError("meta_unavailable", "S2·OpenAlex 모두 실패")
    return out


def match_journal(names: list[str], journals: list[dict]) -> dict | None:
    """설정의 JCR Q1 학술지 목록(이름·별칭)과 정규화한 이름이 **같을 때만** — 학술지 이름은 꼬리만 같은 다른 학술지가 많다."""
    wanted = {venue_grades.norm(n): j for j in journals for n in [j["name"], *(j.get("aliases") or [])]}
    for name in names:
        if (j := wanted.get(venue_grades.norm(name))):
            return {"abbr": j.get("short") or j["name"], "grade": "JCR", "name": j["name"], "evidence": j["evidence"], "checked": j["checked"]}
    return None


def resolve_venue(meta: dict, journals: list[dict] | None = None) -> dict:
    """{'row', 'shown', 'status', 'via'}. status: graded(목록 행) · arxiv_only(학회·학술지 기록이 없다고 확인됨) · unlisted(목록 밖 게재처) ·
    side_event(워크숍 등) · unverified(확인 실패 — 빼야 한다). S2 가 arXiv 로만 적은 논문도 실제 게재처가 있다 — 신원이 맞는 OpenAlex 기록으로
    한 번 더 본다(MetaGPT·GAIA 가 ICLR, 2026-11-26 실측). S2 가 워크숍이라고 한 논문은 OpenAlex 가 본 학회라고 해도 등급을 주지 않는다."""
    pv = meta.get("publicationVenue") or {}
    s2_names = [n for n in (meta.get("venue"), pv.get("name"), *(pv.get("alternate_names") or [])) if isinstance(n, str) and n.strip()]
    real = [n for n in s2_names if n.lower() not in ("arxiv.org", "arxiv")]
    if any(venue_grades.is_side_event(n) for n in real):
        return {"row": None, "shown": real[0], "status": "side_event", "via": "S2"}
    row = venue_grades.match(real) or match_journal(real, journals or [])
    if row:
        return {"row": row, "shown": row["abbr"], "status": "graded", "via": "S2"}
    others = meta.get("openalex_venues")
    if others is None:
        state, work = _openalex_work(meta.get("title") or "", ids_of(meta.get("externalIds")))
        if state != "found":           # 신원이 맞는 기록을 못 찾았으면 '학회 미게재' 가 아니라 확인 실패다(Codex 2차 검토)
            return {"row": None, "shown": real[0] if real else "게재처 확인 실패", "status": "unverified", "via": "OpenAlex"}
        others = [(loc.get("source") or {}).get("display_name") for loc in (work or {}).get("locations") or []]
    others = [n for n in others if isinstance(n, str) and n.strip() and n.lower() != "arxiv"]
    if any(venue_grades.is_side_event(n) for n in others):
        return {"row": None, "shown": others[0], "status": "side_event", "via": "OpenAlex"}
    row = venue_grades.match(others) or match_journal(others, journals or [])
    if row:
        return {"row": row, "shown": row["abbr"], "status": "graded", "via": "OpenAlex"}
    raw = real + others
    if raw:
        return {"row": None, "shown": raw[0], "status": "unlisted", "via": "S2"}
    return {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only", "via": "OpenAlex"}


def eligible(meta: dict, venue: dict, cocited: int, cfg: dict) -> str | None:
    """통과면 None, 아니면 빠진 이유. 기준은 사용자 결정(2026-11-29) 그대로다."""
    if meta.get("paperId") not in cfg["allow_older"] and (meta.get("year") or 0) < cfg["min_year"]:
        return "기간"
    if cocited < cfg["min_cocited"]:
        return "공통 인용 부족"
    status = venue["status"]
    if status == "graded":
        if venue["row"]["grade"] == "JCR":
            return None                    # 설정의 JCR Q1 학술지(근거·확인일이 붙은 것만 들어온다, 2026-11-29 사용자 결정)
        return None if venue["row"]["grade"] in cfg["grades"] else "등급"
    if status == "arxiv_only":
        return None if cocited >= cfg["arxiv_min_cocited"] else "학회 미게재·공통 인용 부족"
    return {"unverified": "게재처 확인 실패", "side_event": "워크숍 등"}.get(status, "게재처")


# ── 1쪽 정리 ──────────────────────────────────────────────────────────────────

class Runner(Protocol):
    def write(self, payload_json: str, correction: str = "") -> dict: ...


class HeadlessRunner:
    """Claude 구독 CLI. 연구실 과제 설명이 들어가므로 외부 API 모델 대신 이것만 쓴다(CLAUDE.md 규칙 5, AGENTS 내부 도구)."""

    def __init__(self, timeout: int = CLI_TIMEOUT_S) -> None:
        self.timeout = timeout

    def write(self, payload_json: str, correction: str = "") -> dict:
        import agent_maintenance as am
        exe = shutil.which("claude", path=am._cli_env()["PATH"])
        if not exe:
            raise ReviewError("claude_missing")
        prompt = ko_terms.PROMPT_RULE + "\n" + (PROMPTS / PROMPT_FILE).read_text(encoding="utf-8") + correction
        with tempfile.TemporaryDirectory(prefix="base-review-") as cwd:
            try:
                rc, out, err = _cli([exe, "-p", prompt, "--output-format", "json", "--json-schema", json.dumps(PAGE_SCHEMA),
                                     "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence"],
                                    payload_json, self.timeout, cwd)
            except am.StepError as error:
                raise ReviewError(f"claude_{error.args[0] if error.args else 'step'}")
        if rc != 0:
            # CLI 의 오류 줄(stderr)만 짧게 — 모델 출력(stdout)은 과제 설명을 되풀이할 수 있어 로그에 싣지 않는다(Codex 검토 2026-11-29).
            first = next((line.strip() for line in (err or "").splitlines() if line.strip()), "")
            raise ReviewError("claude_exit", f"rc={rc} {first[:80]}")
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            raise ReviewError("claude_bad_json")
        if data.get("is_error") or not isinstance(data.get("structured_output"), dict):
            raise ReviewError("claude_error", str(data.get("subtype") or "")[:40])
        return data["structured_output"]


_FIG_RE = re.compile(r"(?<![\w.])([-−]?)(\d+(?:[.,]\d+)*)(\s*(?:%p?|퍼센트))?")
_COUNTER_RE = re.compile(r"(?<![\w.])(\d)\s*(?:개|가지|종|편|배)")


def _figures(text: str, *, small: bool = False) -> set[tuple[str, str, str]]:
    """(부호, 수, 단위) — 부호·단위를 버리면 초록의 "34%" 가 요약의 "-34%p 하락" 을 통과시켰다(Codex 검토 2026-11-29).
    한 자리 정수는 small=True(결과 칸)이거나 '7개' 처럼 세는 말이 붙을 때만 본다."""
    found = set()
    for m in _FIG_RE.finditer(text):
        num = m.group(2).replace(",", "")
        unit = "%" if m.group(3) else ""
        if small or "." in num or unit or len(num) >= 2:
            found.add(("-" if m.group(1) else "", num, unit))
    for m in _COUNTER_RE.finditer(text):
        found.add(("", m.group(1), ""))
    return found


def _missing_figures(text: str, source: str, *, small: bool = False) -> set[str]:
    """부호·수·단위가 모두 맞아야 한다. 단위 없는 수는 단위 없는 수에만, 양수는 양수에만 맞는다 — 느슨하게 했더니 "-34%" 구절이 "34% 상승" 을,
    "34%" 구절이 "34만큼 상승" 을 통과시켰다(Codex 2차 검토). %p 는 % 로 본다(초록의 "absolute 34%" 를 우리말로 %p 라 쓴다)."""
    have = _figures(source, small=True)
    return {f"{sign}{num}{unit}" for sign, num, unit in _figures(text, small=small) if (sign, num, unit) not in have}


def _norm_space(text: str) -> str:
    return " ".join(text.lower().split())


def _shape_problems(page: Any) -> list[str]:
    """모양 검사 — 새 답과 저장된 정리에 똑같이. 질문이 문자열 하나거나 용어 항목에 풀이가 없으면 그리다가 KeyError 가 났다(Codex 검토)."""
    if not isinstance(page, dict):
        return ["모양: 객체가 아님"]
    problems = [f"모양: {k}" for k in STR_FIELDS if not isinstance(page.get(k), str)]
    for key in ("idea", "questions"):
        if not isinstance(page.get(key), list) or not all(isinstance(x, str) for x in page[key]):
            problems.append(f"모양: {key}")
    for key, fields in (("results", ("text", "quote")), ("lab_uses", ("project", "how")), ("glossary", ("term", "plain"))):
        value = page.get(key)
        if not isinstance(value, list) or not all(isinstance(x, dict) and all(isinstance(x.get(f), str) for f in fields) for x in value):
            problems.append(f"모양: {key}")
    return problems


def _page_size(page: dict) -> int:
    """분량은 독자가 읽는 글만 센다 — 결과의 영어 근거 구절은 메일에 싣지 않는다."""
    body = {k: v for k, v in page.items() if k != "results"}
    return len(_flat(body)) + sum(len(r.get("text") or "") for r in page.get("results") or [])


def _flat(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(_flat(v) for v in value)
    if isinstance(value, dict):
        return " ".join(_flat(v) for v in value.values())
    return ""


def check_page(page: Any, abstract: str, projects: list[str]) -> list[str]:
    """문제 목록(비면 통과). 모델이 지켰다고 믿지 않고 Python 이 다시 본다. 메시지에는 과제 이름을 넣지 않는다 — 로그에 남는다."""
    problems = _shape_problems(page)
    if problems:
        return problems
    for key in STR_FIELDS:
        if not page[key].strip():
            problems.append(f"{key} 비어 있음")
    counts = {"idea": (2, 5), "results": (1, 4), "questions": (3, 3), "glossary": (2, 5)}   # 프롬프트보다 한 칸씩 너그럽게 — 분량은 아래 상한이 잡는다
    for key, (low, high) in counts.items():
        n = len([x for x in page[key] if _flat(x).strip()])
        if not low <= n <= high:
            problems.append(f"{key} {n}개(허용 {low}~{high})")
    got = [u["project"] for u in page["lab_uses"]]
    if sorted(got) != sorted(projects) or any(not u["how"].strip() for u in page["lab_uses"]):
        problems.append("과제별 활용이 설정한 과제와 하나씩 맞지 않음")
    if re.search(r"https?://|www\.|\b[\w-]+\.(?:com|org|net|io|kr|ai)\b", _flat({k: v for k, v in page.items() if k != "results"}), re.I):
        problems.append("정리에 링크·도메인이 들어 있음")        # 링크 감사가 막으면서 호스트를 로그에 남긴다 — 정리에는 링크를 두지 않는다(Codex 2차 검토)
    flat_abstract = _norm_space(abstract)
    for n, result in enumerate(page["results"], 1):
        quote = result["quote"].strip()
        if len(quote) < 15 or _norm_space(quote) not in flat_abstract:
            problems.append(f"결과 {n}: 근거 구절이 초록에 그대로 없음")
        elif missing := _missing_figures(result["text"], quote, small=True):
            problems.append(f"결과 {n}: 근거 구절에 없는 수치 " + ", ".join(sorted(missing)[:4]))
    invented = set()
    for key in FACT_FIELDS:
        invented |= _missing_figures(_flat(page[key]), abstract)
    if invented:
        problems.append("초록에 없는 수치: " + ", ".join(sorted(invented)[:6]))
    size = _page_size(page)
    # 상한은 견본 실측으로 정했다 — 2,200~2,400자 정리가 메일 화면 그대로 A4 로 찍으니 5편이 11쪽이었다(2026-11-29).
    if not 900 <= size <= 1900:
        problems.append(f"분량 {size}자(한 쪽 기준 900~1900자 — 줄여 써라)")
    return problems


def write_page(paper: dict, cfg: dict, runner: Runner, theme: str, deadline: float | None = None) -> dict:
    """한 번 고쳐 쓰게 하고, 그래도 안 맞으면 그 논문을 빼고 이유를 남긴다 — 틀린 정리를 보내지 않는다.
    CLI 실행 오류는 묶음 전체에서가 아니라 이 논문에서 한 번만 다시 — 모델 호출은 많아야 세 번이다(Codex 검토: 네 번까지 갔다)."""
    payload = json.dumps({"paper": paper, "projects": cfg["projects"], "theme": theme}, ensure_ascii=False)
    projects = [p["name"] for p in cfg["projects"]]
    correction, retried, problems = "", False, []
    for _ in range(2):
        try:
            answer = runner.write(payload, correction)
        except ReviewError as error:
            if not error.code.startswith("claude_") or retried:
                raise
            retried = True
            time.sleep(RETRY_WAIT_S)               # 계정 전환 때 4편이 연달아 rc=1 이었다(2026-11-29)
            answer = runner.write(payload, correction)
        page = ko_terms.fix_obj(answer)
        problems = check_page(page, paper.get("abstract") or "", projects)
        if not problems:
            return page
        if deadline is not None and time.monotonic() > deadline:
            raise ReviewError("deadline")          # 고쳐 쓰기 호출이 묶음 마감을 넘기지 않게(Codex 2차 검토: 마감 뒤에 시작했다)
        hint = [f"- {p}" for p in problems]
        if any(p.startswith("과제별 활용") for p in problems):
            hint.append("- lab_uses 의 project 는 정확히 다음 이름 하나씩: " + ", ".join(projects))
        correction = "\n\n## 앞선 답의 문제 — 고쳐서 다시 써라\n" + "\n".join(hint)
    raise ReviewError("page_check", "; ".join(problems))


def cache_key(abstract: str, cfg: dict, theme: str = "") -> str:
    """초록·과제 설명·프롬프트가 바뀌면 저장된 정리를 다시 만든다 — 과제 이름이 같고 설명만 바뀐 경우 옛 활용안을 그대로 썼다(Codex 검토)."""
    prompt = (PROMPTS / PROMPT_FILE).read_text(encoding="utf-8")
    raw = json.dumps([CACHE_VERSION, abstract, cfg["projects"], prompt, theme], ensure_ascii=False, sort_keys=True)   # 주제도 모델 입력이다
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── 그리기 ────────────────────────────────────────────────────────────────────

GUIDE = ["이 메일 읽는 법",
         "에이전트 공부를 위한 기초 논문입니다. 최근 에이전트 논문들이 공통으로 인용하는 논문을 주제별로 골랐습니다.",
         "정리는 초록을 바탕으로 했습니다. 배경과 용어 풀이는 이해를 돕는 일반 설명이고, ‘우리 연구실 활용’은 에이전트의 해석입니다.",
         "리뷰 전에 미리 읽고, 맨 아래 질문에 답을 찾아 오시면 됩니다."]


def _link(meta: dict) -> str:
    arxiv = ids_of(meta.get("externalIds"))["arxiv"]
    return f"https://arxiv.org/abs/{arxiv}" if arxiv else f"https://www.semanticscholar.org/paper/{meta['paperId']}"


def _authors(meta: dict) -> str:
    names = [a.get("name") for a in meta.get("authors") or [] if a.get("name")]
    return ", ".join(names[:3]) + (f" 외 {len(names) - 3}명" if len(names) > 3 else "")


def header_line(meta: dict, venue: dict, cocited: int, sources: int, checked: date) -> str:
    row = venue["row"]
    grade = ("학회 미게재" if venue["status"] == "arxiv_only"
             else f"JCR Q1({row['checked'][:7]} 확인)" if row and row.get("grade") == "JCR" else venue_grades.label(row))
    cites = (f"인용 {meta['citationCount']:,}회({meta.get('count_source') or 'S2'}, {checked.isoformat()} 기준)"
             if isinstance(meta.get("citationCount"), int) else "")
    parts = [f"{venue['shown']} · {meta.get('year') or '연도 미상'}년", grade, cites, f"최근 에이전트 논문 {sources}편 중 {cocited}편이 인용"]
    return " · ".join(p for p in parts if p)


SECTIONS = (("배경", "background"), ("문제", "problem"), ("필요성", "need"), ("핵심 방법", "idea"), ("결과(초록)", "results"),
            ("활용 — 논문", "paper_uses"), ("활용 — 우리 연구실(해석)", "lab_uses"), ("차별점·확보할 기술", "difference"),
            ("리뷰 질문", "questions"), ("용어 풀이", "glossary"))


def _shown(key: str, value: Any) -> Any:
    """결과 칸은 한국어 문장만 싣는다 — 근거 구절은 검증용이다."""
    return [r["text"] for r in value] if key == "results" else value


def _cell_html(key: str, value: Any) -> str:
    esc = html.escape
    if key == "lab_uses":
        return "".join(f'<div style="margin:0 0 3px;"><strong>{esc(u["project"])}</strong> — {esc(u["how"])}</div>' for u in value)
    if key == "glossary":
        return " · ".join(f'<strong>{esc(g["term"])}</strong>: {esc(g["plain"])}' for g in value)
    if isinstance(value, list):
        tag = "ol" if key in ("idea", "questions") else "ul"
        return f'<{tag} style="margin:2px 0 0;padding-left:20px;">' + "".join(f'<li style="margin-bottom:1px;">{esc(v)}</li>' for v in value) + f"</{tag}>"
    return esc(str(value))


def _section_html(label: str, key: str, value: Any) -> str:
    """항목명을 문단 머리에 붙인다. 메일 상세 분석처럼 왼쪽 항목명 칸을 두면 A4 로 찍었을 때 한 편이 두 쪽이었다(2026-11-29 견본 실측:
    1,600~1,900자 정리 5편이 10쪽) — 리뷰 전에 한 편씩 뽑아 읽는 용도라 한 쪽에 들어가야 한다."""
    head = f'<span style="color:#0B5F68;font-weight:700;">{html.escape(label)}</span>'
    body = _cell_html(key, value)
    if key in ("idea", "results", "questions", "lab_uses"):
        return f'<div style="margin:0 0 7px;">{head}<div style="margin-top:1px;">{body}</div></div>'
    return f'<div style="margin:0 0 7px;">{head} &nbsp;{body}</div>'


def render(theme: str, items: list[dict], when: date) -> tuple[str, str]:
    """items: [{'meta', 'venue', 'cocited', 'sources', 'page'}]. (평문, HTML)."""
    esc = html.escape
    text = [f"에이전트 기초 논문 리뷰 · {theme} · {when.isoformat()}", "", *GUIDE, ""]
    cards = []
    for i, it in enumerate(items, 1):
        meta, page = it["meta"], it["page"]
        head = header_line(meta, it["venue"], it["cocited"], it["sources"], when)
        link = _link(meta)
        text += [f"{i}. {meta['title']}", f"   {_authors(meta)}", f"   {head}", f"   {link}", f"   한 줄 요약 : {page['one_line']}"]
        rows = ""
        for label, key in SECTIONS:
            value = _shown(key, page[key])
            if key == "lab_uses":
                text += [f"   {label} :"] + [f"     - {u['project']} — {u['how']}" for u in value]
            elif key == "glossary":
                text += [f"   {label} :"] + [f"     - {g['term']}: {g['plain']}" for g in value]
            elif isinstance(value, list):
                text += [f"   {label} :"] + [f"     {n}. {v}" for n, v in enumerate(value, 1)]
            else:
                text.append(f"   {label} : {value}")
            rows += _section_html(label, key, value)
        text.append("")
        # 인쇄하면 논문마다 새 쪽에서 시작한다 — 리뷰 전에 한 편씩 뽑아 읽는다(메일 화면에는 영향 없음).
        page_break = "break-before:page;page-break-before:always;" if i > 1 else ""
        cards.append(
            f'<div class="br-card" style="{page_break}background-color:#FFFFFF;border:1px solid #DDE5E9;border-radius:10px;padding:18px 20px 14px;margin:0 0 22px;">'
            f'<div style="font-size:12.5px;color:#526675;margin-bottom:4px;">{esc(theme)} · {i}/{len(items)}</div>'
            f'<div style="font-size:18px;font-weight:700;line-height:1.5;"><a href="{esc(link, quote=True)}" style="color:#0B5F68;text-decoration:none;">'
            f'{i}. {esc(meta["title"])}</a></div>'
            f'<div style="font-size:13px;color:#394B5A;margin:4px 0 2px;">{esc(_authors(meta))}</div>'
            f'<div style="font-size:13px;color:#394B5A;margin:0 0 10px;">{esc(head)}</div>'
            f'<div style="background-color:#F3F6F8;border-left:3px solid #0B5F68;padding:10px 12px;font-size:15px;line-height:1.7;margin:0 0 10px;">'
            f'{esc(page["one_line"])}</div>'
            f'<div class="br-body" style="font-size:14px;line-height:1.6;color:#1E2B37;">{rows}</div></div>')
    guide = ('<div class="br-guide" style="background-color:#F3F6F8;color:#394B5A;border:1px solid #DFE5E9;border-radius:8px;padding:12px 16px;margin:14px 0;'
             'font-size:13px;line-height:1.7;">' + "<br>".join(esc(line) for line in GUIDE) + "</div>")
    # 인쇄할 때만 줄인다 — 화면 글자는 그대로(사용자는 큰 글씨를 선호한다). A4 폭에서 14px 로 찍으면 한 편이 1.2쪽이었다(2026-11-29 실측).
    print_css = ("<style>@media print{.br-card{border:none!important;padding:0!important;margin:0!important}"
                 ".br-body{font-size:11.5px!important;line-height:1.45!important}.br-guide{display:none!important}}</style>")
    body = (print_css + '<div style="font-family:\'Malgun Gothic\',\'Apple SD Gothic Neo\',sans-serif;max-width:860px;margin:0 auto;color:#1E2B37;">'
            f'<div style="font-size:22px;font-weight:700;margin:8px 0;">에이전트 기초 논문 리뷰 · {esc(theme)}</div>'
            f'<div style="font-size:13px;color:#526675;">{when.isoformat()} · {len(items)}편</div>' + guide + "".join(cards) + "</div>")
    return "\n".join(text), body


# ── 묶음 만들기 ────────────────────────────────────────────────────────────────
MIN_ITEMS = 3              # 이보다 적게 모이면 보내지 않는다 — 반쪽 묶음을 리뷰 자료로 보내지 않는다


def _cached_page(path: Path, key: str, abstract: str, projects: list[str]) -> dict | None:
    """저장된 정리를 지금 기준(모양·초록 근거·분량·열쇠)으로 다시 본다. 깨졌거나 낡으면 None — 그 논문만 다시 만든다."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(saved, dict) or saved.get("key") != key or check_page(saved.get("page"), abstract, projects):
        return None
    return saved["page"]


def build_batch(theme_id: str, cfg: dict, base: Path, *, db_path: Path, runner: Runner, today: date,
                fetch_refs: bool = True, skip: set[str] | None = None, paper_ids: list[str] | None = None,
                deadline_s: float = BATCH_DEADLINE_S, log: Callable[[str], None] = print) -> dict:
    """주제 하나의 묶음. 고정해 둔 논문(pins, 또는 예약된 회차의 `paper_ids`)에서 기준을 통과한 것만 쓴다.
    ① 자격을 먼저 다 보고 3편이 안 되면 모델을 부르지 않는다 ② 같은 논문(arXiv·DOI 가 같은 다른 S2 id 포함)은 한 번만 ③ 이미 보낸 논문(`skip` 의
    신원 열쇠)은 다시 싣지 않는다 ④ 마감이 지나면 정리 생성을 멈춘다."""
    theme = next((t for t in cfg["themes"] if t["id"] == theme_id), None)
    if theme is None:
        raise ReviewError("theme_unknown", theme_id)
    started = time.monotonic()
    ids = source_papers(db_path, cfg["source_profiles"], days=cfg["source_days"])
    cache_path = base / "refs_cache.json"
    if fetch_refs:
        cache = fetch_references(ids, cache_path)
    else:
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
        except (OSError, json.JSONDecodeError):
            cache = {}
    counts, sources = cocitation(cache, ids)
    pins = list(paper_ids if paper_ids is not None else theme.get("pins") or [])
    metas = fetch_meta(pins, ref_index(cache))
    pages_dir = base / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    projects = [p["name"] for p in cfg["projects"]]
    chosen, dropped, seen = [], [], set(skip or ())
    for pid in pins:
        meta = metas.get(pid)
        if meta is None:
            dropped.append((pid, "서지 없음"))
            continue
        keys = identity_keys(meta)
        if pid in seen or any(k in seen for k in keys):
            dropped.append((meta.get("title") or pid, "이미 실었거나 보낸 논문"))
            continue
        venue = resolve_venue(meta, cfg["jcr_q1"])
        reason = eligible(meta, venue, counts.get(pid, 0), cfg)
        if reason is None and not (meta.get("abstract") or "").strip():
            reason = "초록 없음"
        if reason:
            dropped.append((meta.get("title") or pid, reason))
            continue
        seen.update(keys)
        chosen.append((pid, meta, venue))
    if paper_ids is None and len(chosen) < MIN_ITEMS:
        return {"theme": theme["name"], "items": [], "dropped": dropped, "sources": sources, "short": len(chosen)}
    items = []
    limit = int(theme.get("papers") or cfg["papers_per_batch"])      # 회차마다 편수를 따로 둘 수 있다(메모리 7편, 2026-11-30 사용자 결정)
    for pid, meta, venue in chosen:
        if len(items) >= limit:
            break
        path = pages_dir / f"{pid}.json"
        key = cache_key(meta["abstract"], cfg, theme["name"])
        page = _cached_page(path, key, meta["abstract"], projects)
        if page is None:
            if time.monotonic() - started > deadline_s:
                dropped.append((meta["title"], "마감 — 다음 실행에서"))
                continue
            paper = {"title": meta["title"], "authors": _authors(meta), "venue": venue["shown"], "year": meta.get("year"),
                     "abstract": meta["abstract"]}
            try:
                page = write_page(paper, cfg, runner, theme["name"], deadline=started + deadline_s)
            except ReviewError as error:
                # 로그에는 오류 종류만 — 자세한 문제 목록은 모델에게만 갔다(과제 설명이 로그에 남지 않게, Codex 검토 2026-11-29)
                dropped.append((meta["title"], f"정리 실패({error.code})"))
                continue
            _write_json(path, {"key": key, "page": page})
        items.append({"meta": meta, "venue": venue, "cocited": counts.get(pid, 0), "sources": sources, "page": page, "keys": identity_keys(meta)})
    return {"theme": theme["name"], "items": items, "dropped": dropped, "sources": sources, "short": None}


# ── 정기 발송 ─────────────────────────────────────────────────────────────────
CATCH_UP_WORKDAYS = 3      # 발송일에 PC 가 꺼져 있었거나 휴일이면 그 뒤 근무일 사흘 안에 따라잡는다(달력 사흘이면 추석 연휴에 회차가 사라졌다)
DAILY_REF_BUDGET_S = 240   # 발송일이 아닌 날 참고문헌을 조금씩 더 받는다(아침 체인을 길게 끌지 않게)


def due_slot(cfg: dict, today: date, is_work_day: Callable[[date], bool] | None = None) -> date | None:
    """오늘 보내야 할 회차의 날짜. 설정의 첫 발송일부터 every_weeks 주마다. 회차일부터 오늘까지 근무일이 CATCH_UP_WORKDAYS 이하면 그 회차."""
    if is_work_day is None:
        import work_calendar
        is_work_day = work_calendar.is_work_day
    sched = cfg.get("schedule") or {}
    if not sched.get("first_date"):
        return None                     # 리뷰 요일을 정하기 전에는 보내지 않는다
    first = date.fromisoformat(sched["first_date"])
    every = int(sched.get("every_weeks") or 2) * 7
    if today < first or not is_work_day(today):
        return None
    slot = first + timedelta(days=((today - first).days // every) * every)
    workdays = sum(1 for n in range((today - slot).days + 1) if is_work_day(slot + timedelta(days=n)))
    return slot if workdays <= CATCH_UP_WORKDAYS else None


def _rid(address: str) -> str:
    """장부에는 주소 대신 해시 — 데이터 폴더도 사본이 돌 수 있다."""
    return hashlib.sha256(address.strip().lower().encode("utf-8")).hexdigest()[:16]


def ledger(base: Path) -> list[dict]:
    path = base / "sent.jsonl"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _append(base: Path, row: dict) -> None:
    with (base / "sent.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _definitely_not_sent(error: Exception) -> bool:
    """메시지가 서버에 넘어가기 전에 난 오류만 '보내지 않음' 으로 본다 — 받은 뒤 QUIT 에서 끊긴 오류까지 실패로 쳐서 다시 보냈다(Codex 2차 검토).
    그 밖의 오류는 '불명확' 으로 남겨 사람이 본다(자동 재발송 안 함)."""
    import smtplib
    import socket
    return isinstance(error, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPAuthenticationError,
                              smtplib.SMTPConnectError, ConnectionRefusedError, socket.gaierror, RuntimeError))


def recipient_states(rows: list[dict], slot: str) -> dict[str, str]:
    """주소 해시 → 마지막 상태(attempt·accepted·failed·unclear). 시간 순으로 마지막 것을 쓴다 — 실패 기록을 집합으로 빼다 보니 실패 뒤 재시도로
    수락된 주소를 또 보냈다(Codex 2차 검토)."""
    state: dict[str, str] = {}
    for row in rows:
        if row.get("slot") == slot and row.get("event") in ("attempt", "accepted", "failed", "unclear"):
            state[row["to"]] = row["event"]
    return state


def send_due(base: Path, *, db_path: Path, today: date, runner: Runner | None = None, send=None,
             is_work_day: Callable[[date], bool] | None = None) -> dict:
    """정기 발송 한 번. 묶음을 만들면 보낼 글을 outbox 에 저장하고 회차를 예약한 뒤(batch), 수신자마다 시도·결과를 적는다.
    같은 회차를 다시 돌면 저장한 **같은 글**을 아직 안 보냈거나 확실히 실패한 주소에만 보낸다 — 다시 그리면 서지가 바뀌어 수신자마다 글이 달라졌다.
    시도만 있고 결과가 없거나 결과가 불명확한 주소는 건너뛴다(사람이 본다)."""
    try:
        cfg = load_config(base)
    except ReviewError as error:
        return {"status": "config", "detail": error.code}
    import research_profile
    if research_profile.get_schedule(db_path, cfg["profile_id"])[0] != research_profile.STUDY_SCHEDULE:
        # 화면에서 daily 로 바꿨으면 일일 경로가 맡는다 — 두 경로가 같은 프로필에 보내지 않게(Codex 검토 2026-11-29)
        return {"status": "profile_not_study"}
    slot = due_slot(cfg, today, is_work_day)
    ids = source_papers(db_path, cfg["source_profiles"], days=cfg["source_days"])
    if slot is None:
        fetch_references(ids, base / "refs_cache.json", budget_s=DAILY_REF_BUDGET_S)
        return {"status": "not_due"}
    rows = ledger(base)
    recipients = research_profile.get_recipients(db_path, cfg["profile_id"])
    if not recipients:
        return {"status": "no_recipients"}
    outbox = base / "outbox" / f"{slot.isoformat()}.json"
    reserved = any(r.get("event") == "batch" and r.get("slot") == slot.isoformat() for r in rows)
    if reserved:
        try:
            mail = json.loads(outbox.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"status": "reserved_mail_missing"}     # 예약한 글이 없으면 다른 글을 만들어 보내지 않는다
    else:
        sent_keys = {k for r in rows if r.get("event") == "batch" for k in r.get("keys") or []}
        done = {r.get("theme_id") for r in rows if r.get("event") == "batch"}
        batch, theme_id, short = None, None, []
        for theme in cfg["themes"]:
            if theme["id"] in done:
                continue
            try:
                made = build_batch(theme["id"], cfg, base, db_path=db_path, runner=runner or HeadlessRunner(), today=today,
                                   fetch_refs=True, skip=sent_keys)
            except ReviewError as error:
                short.append(f"{theme['id']}:{error.code}")   # 한 주제의 서지 조회 실패가 다음 주제를 막지 않게(Codex 2차 검토)
                continue
            for title, reason in made["dropped"]:
                print(f"    - 뺌: {title[:60]} — {reason}")
            if len(made["items"]) >= MIN_ITEMS:
                batch, theme_id = made, theme["id"]
                break
            short.append(theme["id"])          # 후보가 모자란 주제는 이번 회차에 건너뛰고 다음 주제로 — 한 주제가 뒤를 막지 않게
        if batch is None:
            return {"status": "too_few", "short": short}
        text, body = render(batch["theme"], batch["items"], today)
        mail = {"subject": f"[에이전트 기초 논문] {batch['theme']} · {today.isoformat()}", "text": text, "html": body,
                "theme": batch["theme"], "count": len(batch["items"])}
        outbox.parent.mkdir(parents=True, exist_ok=True)
        _write_json(outbox, mail)
        _append(base, {"event": "batch", "slot": slot.isoformat(), "theme_id": theme_id,
                       "papers": [it["meta"]["paperId"] for it in batch["items"]],
                       "keys": sorted({k for it in batch["items"] for k in it["keys"]}), "made_on": today.isoformat()})
        rows = ledger(base)
    states = recipient_states(rows, slot.isoformat())
    todo = [a for a in recipients if states.get(_rid(a)) in (None, "failed")]
    if not todo:
        return {"status": "already_sent", "unclear": sum(1 for v in states.values() if v in ("attempt", "unclear"))}
    if send is None:
        import email_delivery
        send = email_delivery.send_digest_email
    ok = 0
    for address in todo:
        _append(base, {"event": "attempt", "slot": slot.isoformat(), "to": _rid(address), "at": today.isoformat()})
        try:
            send(mail["text"], mail["subject"], [address], mail["html"])
        except Exception as error:  # noqa: BLE001 — 한 주소의 실패가 다른 주소를 막지 않게
            event = "failed" if _definitely_not_sent(error) else "unclear"
            _append(base, {"event": event, "slot": slot.isoformat(), "to": _rid(address), "why": type(error).__name__})
            continue
        _append(base, {"event": "accepted", "slot": slot.isoformat(), "to": _rid(address)})
        ok += 1
    return {"status": "sent" if ok else "send_failed", "theme": mail.get("theme"), "count": mail.get("count"), "accepted": ok,
            "recipients": len(todo)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="에이전트 기초 논문 리뷰 묶음")
    parser.add_argument("--sample", metavar="THEME", help="주제 하나로 견본을 만든다(발송 없음)")
    parser.add_argument("--out", type=Path, help="견본 HTML 저장 위치")
    parser.add_argument("--no-fetch-refs", action="store_true", help="참고문헌을 새로 받지 않고 저장분만 쓴다")
    parser.add_argument("--due", action="store_true", help="오늘이 발송 회차면 보낸다(아침 체인용, 실패해도 0)")
    args = parser.parse_args(argv)
    base = default_base()
    if args.due:
        import work_calendar
        try:
            result = send_due(base, db_path=storage.DB_PATH, today=work_calendar.today())
        except ReviewError as error:
            result = {"status": "failed", "detail": error.code}
        except Exception as error:      # noqa: BLE001 — 아침 체인을 멈추지 않는다(규칙 6)
            result = {"status": "failed", "detail": type(error).__name__}
        print(f"  [기초 논문] {json.dumps(result, ensure_ascii=False)}")
        return 0
    cfg = load_config(base)
    if args.sample:
        import work_calendar
        today = work_calendar.today()
        batch = build_batch(args.sample, cfg, base, db_path=storage.DB_PATH, runner=HeadlessRunner(), today=today,
                            fetch_refs=not args.no_fetch_refs)
        text, body = render(batch["theme"], batch["items"], today)
        out = args.out or base / f"sample_{args.sample}_{today.isoformat()}.html"
        out.write_text("<!doctype html><meta charset='utf-8'><body style='background:#F7F9FA;padding:16px;'>" + body + "</body>",
                       encoding="utf-8")
        out.with_suffix(".txt").write_text(text, encoding="utf-8")
        print(f"  [기초 논문] 견본 {len(batch['items'])}편 → {out}")
        for title, reason in batch["dropped"]:
            print(f"    - 뺌: {title[:60]} — {reason}")
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
