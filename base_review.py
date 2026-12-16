"""⑨ 배달 — 에이전트 기초 논문 리뷰 묶음(2026-11-29 사용자 결정, 2026-12-13 부터 VLA·에이전트 스케줄링 핵심 논문·사용자가 고른 한 편). 연구동향 감시가 아니라 사용자의 에이전트 공부용이다.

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
from html.parser import HTMLParser
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

import subprocess

import ko_terms
import storage
import venue_grades

PROMPTS = Path(__file__).resolve().parent / "prompts"
PROMPT_FILE = "base_review_page_v2.md"
CACHE_VERSION = "page-v6"          # v2: 결과 칸 초록 근거 구절(11/29) · v3: 용어 풀이는 본문 낱말만·조사 붙여쓰기·초록 메타 말투 금지(11/30)
                                   # v4: 본문에서 확인할 것·과제 활용 세 칸·배경 3~4문장(12/01)
                                   # v5: 사용자가 다듬은 회의 문서 양식(12/08) — ① 연구 배경 및 문제의식 ② 작동 원리·주요 결과·적용 분야
                                   #     ③ 과제별 적용 단계·필요 요소·걸림돌·차별성, 명사형 개조식
CLI_TIMEOUT_S = 300
RETRY_WAIT_S = 30
BATCH_DEADLINE_S = 2400            # 셸 상한(3000초) 안에서 정리 생성을 멈춘다
S2_FIELDS = "title,abstract,year,publicationDate,venue,publicationVenue,authors,citationCount,influentialCitationCount,externalIds"
REF_FIELDS = "title,year,venue,externalIds"

_STR = {"type": "string"}
PAGE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["one_line", "context", "mechanism", "results", "applications", "improves", "lab_uses",
                 "read_focus", "questions", "glossary"],
    "properties": {
        "one_line": _STR,
        "context": {"type": "array", "items": _STR},
        "mechanism": _STR,
        "results": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["text", "quote"],
                                               "properties": {"text": _STR, "quote": _STR}}},
        "applications": _STR, "improves": _STR,
        "lab_uses": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                "required": ["project", "stage", "difference"],
                                                "properties": {f: _STR for f in ("project", "stage", "difference")}}},
        "read_focus": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                  "required": ["claim", "quote", "ask", "where"],
                                                  "properties": {"claim": _STR, "quote": _STR, "ask": _STR,
                                                                 "where": {"type": "array", "items": _STR}}}},
        "questions": {"type": "array", "items": _STR},
        "glossary": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["term", "plain"],
                                                "properties": {"term": _STR, "plain": _STR}}},
    },
}
STR_FIELDS = ("one_line", "mechanism", "applications", "improves")
# 초록과 수치를 대조하는 칸 — 논문이 한 일을 말하는 자리. ① 배경·용어 풀이는 일반 설명, 과제 활용·질문은 해석이라 대조하지 않는다.
# 적용 분야의 '이후 확장 의의'는 일반 지식이지만 수치는 초록에 있는 것만 — 인용 수·채택 사례 같은 확인 안 된 수를 막는다.
FACT_FIELDS = ("one_line", "mechanism", "applications", "improves")
# 2026-12-09 사용자 최종 양식(바탕화면 '논문리뷰/논문 리뷰 리스트.hwpx'): ③ 은 과제마다 '적용 지점'·'기존 기법 대비 차별성' 두 항목이고
# 논문 제목에 부제가 없다('1. ReAct'). 그전 page-v5 의 네 항목(적용 단계·필요 요소·걸림돌·차별성)과 부제(headline)는 뺐다.
LAB_FIELDS = ("project", "stage", "difference")
# 명사형 개조식으로 끝나야 하는 칸(2026-12-08 사용자 양식 — '~함.' '~됨.' '~임.'). 부제는 명사구라 마침표·종결이 없다.
NOUN_END_FIELDS = ("mechanism", "applications", "improves")      # 한 줄 요약은 '~방식' 같은 명사구(마침표 없음)
# 2026-12-01 사용자: 12/9 리뷰 회의는 "어느 논문을 정독할지, 무엇을 확인해 올지" 정하는 자리 — 1쪽 정리가 "무엇을 했나" 까지만 답했다.
# read_focus 는 초록 주장 → 본문에서 확인할 것 → 찾을 곳(arXiv 본문 목차에서 고른 절 제목). 논문 주장은 여전히 초록에서만 온다.
# 2026-12-08 사용자: 회의 문서 양식은 ①②③ 세 절뿐이다. 본문 확인점·질문·용어 풀이는 메일에만 싣는다(한글 문서에는 없다).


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

_GITHUB_REPO = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+/?$")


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
    # 위에서 틀린 모양으로 기록된 상위 구조는 건너뛴다 — 그 안을 다시 돌면 TypeError 가 설정 오류 보고를 가린다(Codex 검토 2026-12-09)
    for t in [t for t in cfg["themes"] if isinstance(t, dict)] if isinstance(cfg.get("themes"), list) else []:
        roles = t.get("roles", {})
        # 빈 이름·자리는 흐름에 빈칸으로 실린다 — 글자가 있어야 받는다(Codex 검토 2026-11-30)
        if not isinstance(roles, dict) or not all(isinstance(r, dict) and all(isinstance(r.get(f), str) and r[f].strip() for f in ("name", "role"))
                                                  for r in roles.values()):
            problems.append("themes.roles")
            break
        # 사람이 확인해 넣는 칸(2026-12-09): 학회 연도(venue)·공식 저장소(code)·영역 이름(group·label)·흐름 문장(lineage). 있으면 글자여야 한다.
        # 저자 소속(affil)도 사람이 확인한 글자 목록 — OpenAlex 학회판 기록에 기관이 비어 있는 논문이 있다(2026-12-09 실측: Toolformer·Gorilla).
        if any(k in r and not (isinstance(r[k], str) and r[k].strip()) for r in roles.values() for k in ("venue", "code")) \
                or any(isinstance(r.get("code"), str) and not _GITHUB_REPO.match(r["code"]) for r in roles.values()) \
                or any("affil" in r and not (isinstance(r["affil"], list) and r["affil"]
                                             and all(isinstance(a, str) and a.strip() for a in r["affil"])) for r in roles.values()) \
                or any(k in t and not (isinstance(t[k], str) and t[k].strip()) for k in ("group", "label", "lineage")):
            problems.append("themes.extra")
            break
    if any(isinstance(p, dict) and "label" in p and not (isinstance(p["label"], str) and p["label"].strip())
           for p in (cfg["projects"] if isinstance(cfg.get("projects"), list) else [])):
        problems.append("projects.label")
    if problems:
        raise ReviewError("config_invalid", ",".join(problems))
    if "hwp_copy_dir" in cfg and not isinstance(cfg["hwp_copy_dir"], str):
        raise ReviewError("config_invalid", "hwp_copy_dir")
    if "hub_dir" in cfg and not (isinstance(cfg["hub_dir"], str) and cfg["hub_dir"].strip() and "\x00" not in cfg["hub_dir"]):
        raise ReviewError("config_invalid", "hub_dir")
    if any("hub_project" in p and not (isinstance(p["hub_project"], str) and _HUB_PROJECT.fullmatch(p["hub_project"]))
           for p in cfg["projects"]):
        raise ReviewError("config_invalid", "projects.hub_project")   # 경로로 쓰는 이름 — ../ 같은 글자로 폴더 밖을 읽지 않게
    if "hold" in cfg and not isinstance(cfg["hold"], bool):
        raise ReviewError("config_invalid", "hold")        # "false" 같은 글자가 참으로 읽혀 회차가 멈추지 않게 — 참·거짓만 받는다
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


TOC_HOSTS = {"arxiv.org", "ar5iv.labs.arxiv.org", "ar5iv.org"}


def _http_text(url: str, limit: int = 8_000_000) -> tuple[int, str]:
    """외부 호출 입구(시험은 conftest 가 이 이름을 막는다). 정책은 `_fetch_limited` 에 — 시험이 가짜 전송 계층으로 그 정책을 직접 본다."""
    return _fetch_limited(url, limit)


def _fetch_limited(url: str, limit: int = 8_000_000, budget_s: float = 40.0, client: Any = None) -> tuple[int, str]:
    """본문 HTML(외부·비신뢰 입력, 규칙 4). 절 제목만 뽑고 본문은 모델에 넣지 않는다.
    상한은 요청 전체에 건다 — httpx 의 timeout 은 읽기 한 번마다라 조금씩 오는 응답이 40초를 넘길 수 있고, 자동 리다이렉트는 다음 홉의 주소를
    안 보고 그 응답 본문을 크기 합계 밖에서 읽는다(Codex 검토 2026-12-01). 그래서 리다이렉트를 손으로 따라가며 홉마다 https·arXiv 호스트를 본다."""
    import httpx
    from urllib.parse import urljoin, urlsplit
    deadline = time.monotonic() + budget_s
    own = client is None
    client = client or httpx.Client(timeout=min(20.0, budget_s), follow_redirects=False,
                                    headers={"User-Agent": "paper-harness base-review"})
    try:
        for _ in range(4):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.hostname not in TOC_HOSTS:
                return 403, ""
            with client.stream("GET", url) as r:
                if r.status_code in (301, 302, 303, 307, 308):
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                if r.status_code != 200:
                    return r.status_code, ""
                chunks, size = [], 0
                for chunk in r.iter_bytes():
                    size += len(chunk)
                    if size > limit or time.monotonic() > deadline:
                        return 413, ""
                    chunks.append(chunk)
                return 200, b"".join(chunks).decode("utf-8", errors="replace")
        return 310, ""                     # 리다이렉트가 너무 길다
    finally:
        if own:
            client.close()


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


# ── 본문 목차(찾을 곳) ───────────────────────────────────────────────────────────
MAX_SECTIONS = 60
_TOC_CLASSES = {"ltx_title_section", "ltx_title_subsection", "ltx_title_appendix"}


class _TocParser(HTMLParser):
    """arXiv HTML(LaTeXML)의 절·소절·부록 제목. 정규식은 작은따옴표 class·추가 클래스를 놓치고 HTML 주석 속 가짜 제목을 받았다(Codex 검토) —
    실제 h2~h4 요소와 class 낱말을 보고, 안쪽 글자는 태그를 띄우지 않고 이어 붙인다('Re<span>asoning</span>' → Reasoning)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._tag: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if self._tag is None and tag in ("h2", "h3", "h4"):
            classes = set((dict(attrs).get("class") or "").split())
            if "ltx_title" in classes and classes & _TOC_CLASSES:
                self._tag, self._buf = tag, []

    def handle_data(self, data: str) -> None:
        if self._tag is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == self._tag:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            text = "".join(ch for ch in text if ch.isprintable())
            if text and len(text) <= 160 and text not in self.out and len(self.out) < MAX_SECTIONS:
                self.out.append(text)
            self._tag = None


def parse_sections(page_html: str) -> list[str]:
    parser = _TocParser()
    try:
        parser.feed(page_html)
        parser.close()
    except Exception:                    # 깨진 HTML 은 받은 데까지만
        pass
    return parser.out


def _valid_toc(value: Any) -> bool:
    return isinstance(value, list) and 0 < len(value) <= MAX_SECTIONS and all(isinstance(x, str) and 0 < len(x) <= 160 for x in value)


def fetch_sections(meta: dict, base: Path, network: bool = True) -> list[str]:
    """그 논문 arXiv 본문의 절 제목(없거나 못 받으면 빈 목록 — 찾을 곳을 비워 둔다). 논문마다 한 번 받아 저장한다.
    2026-12-01 실측: 1회차 5편 모두 arxiv.org/html 에서 절 제목 16~50개가 나왔다(2022년 ReAct 포함)."""
    arxiv = (meta.get("externalIds") or {}).get("ArXiv")
    if not arxiv:
        return []
    path = base / "sections" / f"{re.sub(r'[^0-9A-Za-z.]', '_', str(arxiv))}.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict) and saved.get("arxiv") == arxiv and _valid_toc(saved.get("sections")):
            return saved["sections"]       # 깨진 저장분(숫자 섞임·다른 논문)은 다시 받는다 — 그 논문 하나로 묶음이 멈췄다(Codex 검토)
    except (OSError, json.JSONDecodeError):
        pass
    if not network:
        return []
    sections, source = [], ""
    for url in (f"https://arxiv.org/html/{arxiv}", f"https://ar5iv.labs.arxiv.org/html/{arxiv}"):
        try:
            status, text = _http_text(url)
        except Exception:               # 네트워크 오류는 그 주소만 — 목차가 없어도 정리는 나간다(찾을 곳만 빈다)
            continue
        if status == 200 and (sections := parse_sections(text)):
            source = url
            break
    if sections:                        # 못 받은 날은 저장하지 않는다 — 다음 실행이 다시 시도한다
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _write_json(path, {"arxiv": arxiv, "source": source, "sections": sections})
        except OSError:
            pass                        # 저장 실패해도 이번 회차에는 쓴다
    return sections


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
            except OSError as error:     # 실행 파일을 못 띄움(권한·경로) — 호출자는 ReviewError 만 받는다(Codex 검토 2026-12-13)
                raise ReviewError("claude_oserror", type(error).__name__)
        if rc != 0:
            # CLI 의 오류 줄(stderr)만 짧게 — 모델 출력(stdout)은 과제 설명을 되풀이할 수 있어 로그에 싣지 않는다(Codex 검토 2026-11-29).
            first = next((line.strip() for line in (err or "").splitlines() if line.strip()), "")
            raise ReviewError("claude_exit", f"rc={rc} {first[:80]}")
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            raise ReviewError("claude_bad_json")
        # 종료 코드 0 에 JSON 배열·문자열이 오면 .get 이 AttributeError 로 터졌다(Codex 검토 2026-12-13 재현)
        if not isinstance(data, dict):
            raise ReviewError("claude_error", type(data).__name__)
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


_NAME_NUM_RE = re.compile(r"\b[A-Z][\w]*(?:[- ](?:of|[A-Z][\w]*))*[- ]\d+(?:\.\d+)?\b")


def _strip_names(text: str, abstract: str) -> str:
    """초록에 그대로 있는 숫자 든 이름(Game of 24·GPT-4·Llama 2)을 지운 글 — 이름 속 숫자를 수치로 보아 'Game of 24' 를 말한 결과 문장이
    근거 구절에 24 가 없다고 두 번 거절돼 ToT 가 빠졌다(2026-12-01). 초록에 없는 이름은 안 지운다 — 수치를 이름처럼 꾸며 통과시키지 못하게."""
    names = set()
    for found in _NAME_NUM_RE.findall(abstract):
        words = found.split(" ")       # 문장 첫 낱말이 붙어 'In Game of 24' 로 잡힌다 — 대문자로 시작하는 뒷부분('Game of 24')도 이름으로
        names.update(" ".join(words[i:]) for i in range(len(words)) if words[i][:1].isupper() and (i < len(words) - 1 or "-" in words[i]))
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, " ")
    return text


def _norm_space(text: str) -> str:
    return " ".join(text.lower().split())


def _shape_problems(page: Any) -> list[str]:
    """모양 검사 — 새 답과 저장된 정리에 똑같이. 질문이 문자열 하나거나 용어 항목에 풀이가 없으면 그리다가 KeyError 가 났다(Codex 검토)."""
    if not isinstance(page, dict):
        return ["모양: 객체가 아님"]
    problems = [f"모양: {k}" for k in STR_FIELDS if not isinstance(page.get(k), str)]
    # 스키마의 추가 칸 금지를 저장본에도 — 옛 page-v5 의 headline·needs·obstacle 을 단 정리가 검사를 통과했다(Codex 검토 2026-12-09)
    if extra := sorted(set(page) - set(PAGE_SCHEMA["properties"])):
        problems.append("모양: 모르는 칸 " + ", ".join(map(str, extra))[:60])
    for key, spec in PAGE_SCHEMA["properties"].items():       # 항목 객체도 — lab_uses 에 옛 needs·obstacle 을 단 정리가 통과했다(Codex 2차 검토)
        allowed = set((spec.get("items") or {}).get("properties") or {})
        if allowed and isinstance(page.get(key), list):
            if inner := sorted({k for x in page[key] if isinstance(x, dict) for k in x} - allowed):
                problems.append(f"모양: {key} 의 모르는 칸 " + ", ".join(map(str, inner))[:60])
    for key in ("context", "questions"):
        if not isinstance(page.get(key), list) or not all(isinstance(x, str) for x in page[key]):
            problems.append(f"모양: {key}")
    for key, fields in (("results", ("text", "quote")), ("lab_uses", LAB_FIELDS), ("glossary", ("term", "plain")),
                        ("read_focus", ("claim", "quote", "ask"))):
        value = page.get(key)
        if not isinstance(value, list) or not all(isinstance(x, dict) and all(isinstance(x.get(f), str) for f in fields) for x in value):
            problems.append(f"모양: {key}")
    focus = page.get("read_focus")
    if isinstance(focus, list) and not all(isinstance(x, dict) and isinstance(x.get("where"), list)
                                           and all(isinstance(w, str) for w in x["where"]) for x in focus):
        problems.append("모양: read_focus.where")
    return problems


SIZE_MAX = 3000   # 2026-12-08 page-v5: 사용자가 다듬은 회의 문서의 ①②③ 이 편당 1,646~2,040자(실측)이고, 메일에만 싣는 본문 확인점·질문·용어 풀이가
                  # 600자 안팎 더 붙는다. 인쇄 한 쪽 기준(2,100)은 한글 문서가 인쇄본을 맡으면서 내려놓았다.
SIZE_MIN = 1200
# 한글 문서에 싣는 ①②③ 은 논문당 한 쪽이다 — 최종 양식이 논문마다 정확히 한 쪽이고(한글 2024 로 열어 확인, 2026-12-09) ①②③ 이 1,878~2,120자였다.
DOC_MAX = 2300


def _page_size(page: dict) -> int:
    """분량은 독자가 읽는 글만 센다 — 결과의 영어 근거 구절, 찾을 곳의 영어 절 제목(목차에서 온 것)은 세지 않는다."""
    body = {k: v for k, v in page.items() if k not in ("results", "read_focus")}
    return (len(_flat(body)) + sum(len(r.get("text") or "") for r in page.get("results") or [])
            + sum(len(f.get("claim") or "") + len(f.get("ask") or "") for f in page.get("read_focus") or []))


def _doc_size(page: dict) -> int:
    """한글 문서에 싣는 ①②③ 의 글자 수 — 메일 전용 칸(본문 확인점·질문·용어 풀이)과 근거 구절은 빼고 센다."""
    return (sum(len(c) for c in page["context"]) + len(page["mechanism"]) + len(page["applications"])
            + sum(len(r["text"]) for r in page["results"]) + sum(len(u["stage"]) + len(u["difference"]) for u in page["lab_uses"]))


# 쪽은 글자 수가 아니라 줄 수로 찬다(2026-12-09 한글 2024 렌더 실측) — ①②③ 1,964자인 ToolLLM 이 3줄 넘쳐 두 쪽이 됐고, 1,787~1,797자인 세 편은
# 한 쪽에 들었다. 한 줄은 한글 55자(영문·숫자는 0.55자)로 세면 네 편의 렌더 줄 수와 ±1 안이고 들어간 쪽은 많게 센다. 논문 쪽에 들어간 렌더 줄은
# 최대 45줄(쪽 번호 포함, 이 저장소 생성기) — 최종 양식 원본은 43~46줄.
DOC_LINE_WIDTH = 55
DOC_LINES = 45


def _line_count(text: str, width: float) -> int:
    import math
    import unicodedata
    units = sum(1.0 if unicodedata.east_asian_width(c) in "WF" else 0.55 for c in text)
    return max(1, math.ceil(units / width))


def _doc_lines(page: dict) -> int:
    """한글 문서 한 쪽(논문 한 편)의 추정 줄 수 — base_review_hwp.build_hwpx 가 쌓는 문단을 그대로 센다. 빈 줄 문단은 줄 간격이라 세지 않는다
    (렌더 실측에 이미 들어 있다). 한 줄 요약은 굵고 커서 폭을 6자 줄이고, ③ 의 '–' 항목은 들여쓰기만큼 2자 줄인다. 원제·저자는 작은 글자라 한 줄."""
    w = DOC_LINE_WIDTH
    n = 1 + 1 + _line_count("- " + page["one_line"], w - 6) + 1 + 1 + 3          # 쪽 번호·제목·한 줄 요약·원제·저자·①②③ 머리
    n += sum(_line_count("• " + c, w) for c in page["context"])
    results = " ".join(r["text"].strip() for r in page["results"] if r["text"].strip())
    n += sum(_line_count(f"• {label} {text}", w) for label, text in
             (("작동 원리:", page["mechanism"]), ("주요 결과:", results), ("적용 분야:", page["applications"])))
    for use in page["lab_uses"]:
        n += 1 + _line_count("– 적용 지점: " + use["stage"], w - 2) + _line_count("– 기존 기법 대비 차별성: " + use["difference"], w - 2)
    return n


def _flat(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return " ".join(_flat(v) for v in value)
    if isinstance(value, dict):
        return " ".join(_flat(v) for v in value.values())
    return ""


_DASHES = re.compile(r"[\u2010-\u2015\u2212]")


def _gloss_norm(text: str) -> str:
    """용어와 본문을 같은 표기로 맞춘다 — 본문만 용어집 교정(미세 조정→파인튜닝)을 받거나 하이픈 모양만 달라 거절되지 않게(Codex 검토)."""
    text = re.sub(r"\s+", " ", _DASHES.sub("-", ko_terms.fix(text.strip())))
    # 용어 칸에 낱말 하나만 있으면 문맥 조건 때문에 교정이 안 걸린다('미세 조정' 그대로) — 틀린 표기와 통째로 같으면 정한 표기로
    canon = next((t.ko for t in ko_terms.TERMS if text in t.wrong), text)
    return canon.lower()


def _gloss_found(part: str, body: str) -> bool:
    """영문 용어는 영문·숫자 경계로 찾는다 — 'coverage' 안의 'rag' 로 RAG 풀이가 통과했다. 뒤에 붙은 한글 조사는 허용한다."""
    if re.search(r"[a-z0-9]", part):
        return re.search(rf"(?<![a-z0-9]){re.escape(part)}(?![a-z0-9])", body) is not None
    return part in body


def _heading_key(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


_JONG_M = 16      # 한글 음절의 받침 ㅁ — '함·됨·임·음·짐' 처럼 명사형 종결은 모두 ㅁ 받침으로 끝난다
_PLAIN_END = re.compile(r"[가-힣]다[.!?](?=\s|$)")      # 평서체 '-다.' 종결('-다!' 포함, Codex 검토)
_DRAFT_MARK = re.compile(r"\((?:초록|메모|요약)\)")
_CLOSE_NEED = re.compile(r"(?:요구됨|필요함)\.?$")


def _ends_noun(text: str) -> bool:
    """명사형 종결인가 — 끝의 마침표·따옴표·괄호 덧말을 걷어 내고 마지막 글자의 받침이 ㅁ 인지 본다."""
    s = text.strip()
    while s:
        if s[-1] in ".。'\"’”":
            s = s[:-1].rstrip()
        elif s[-1] == ")":
            stripped = re.sub(r"\s*\([^()]*\)$", "", s)
            if stripped == s:
                break
            s = stripped
        else:
            break
    if not s or not "가" <= s[-1] <= "힣":
        return False
    return (ord(s[-1]) - 0xAC00) % 28 == _JONG_M


def _form_problems(page: dict) -> list[str]:
    """양식 검사(2026-12-08 사용자 회의 문서 양식). 모델이 지켰다고 믿지 않는다.
    ① 은 [현황 → 한계 → 결핍 → 필요성] 으로 흐르고 해결책 완료형('~제안함')이 아니라 필요성 제기로 끝나야 한다 — 사용자 판은 넷 중 셋이 '제안함' 으로 끝났고
    에디터 지침이 그것을 고치라고 했다. 흐름의 순서는 글로만 검사할 수 없어 프롬프트가 맡고, 여기서는 끝맺음·종결·초안 흔적만 본다."""
    problems = []
    context = [c for c in page["context"] if c.strip()]
    if context and not _CLOSE_NEED.search(context[-1].strip()):
        problems.append("① 마지막 글머리는 '~구조가 요구됨.' 또는 '~접근이 필요함.' 꼴로 끝낼 것(해결책 완료형 금지)")
    prose = list(context) + [page[k] for k in NOUN_END_FIELDS] + [r["text"] for r in page["results"]] \
        + [u[f] for u in page["lab_uses"] for f in ("stage", "difference")]
    if any(not _ends_noun(t) for t in prose if t.strip()):
        problems.append("문장 끝은 명사형 개조식('~함.' '~됨.' '~임.')으로")
    if any(_PLAIN_END.search(t) for t in prose):
        problems.append("평서체 '-다.' 문장이 있음 — 명사형 개조식으로")
    texts = [_flat({k: v for k, v in page.items() if k not in ("results", "read_focus")})] + [r["text"] for r in page["results"]] \
        + [f["claim"] + " " + f["ask"] for f in page["read_focus"]]
    if any(_DRAFT_MARK.search(t) for t in texts):
        problems.append("'(초록)'·'(메모)' 같은 초안 흔적이 있음")
    # 한 줄 요약은 최종 양식에서 '- … 방식' 같은 명사구다(마침표 없음). '함·됨·임' 으로 끝나는 명사('결함'·'쓰임')가 있어 종결 글자로는 막지 않는다
    one = page["one_line"].strip()
    # 명사구라 문장부호로 끝나지 않는다 — 전각 마침표·느낌표로 끝난 한 줄이 통과했다(Codex 검토 2026-12-09)
    if one.endswith((".", "다", "。", "!", "?", "！", "？")) or _PLAIN_END.search(one + " ") or len(one) > 100:
        problems.append("한 줄 요약(one_line)은 마침표 없는 100자 이하 명사구로('~하는 방식')")
    return problems


def check_page(page: Any, abstract: str, projects: list[str], sections: list[str] | None = None) -> list[str]:
    """문제 목록(비면 통과). 모델이 지켰다고 믿지 않고 Python 이 다시 본다. 메시지에는 과제 이름을 넣지 않는다 — 로그에 남는다.
    sections: 그 논문 arXiv 본문의 절 제목(받았을 때). 찾을 곳은 이 목록에서만 — 없는 절·쪽 번호를 지어내지 않게(규칙 7)."""
    problems = _shape_problems(page)
    if problems:
        return problems
    for key in STR_FIELDS:
        if not page[key].strip():
            problems.append(f"{key} 비어 있음")
    counts = {"context": (3, 4), "results": (1, 4), "questions": (3, 3), "glossary": (2, 4), "read_focus": (2, 2)}   # 분량은 아래 상한이 잡는다
    problems += _form_problems(page)
    for key, (low, high) in counts.items():
        n = len([x for x in page[key] if _flat(x).strip()])
        if not low <= n <= high:
            problems.append(f"{key} {n}개(허용 {low}~{high})")
    got = [u["project"] for u in page["lab_uses"]]
    if sorted(got) != sorted(projects) or any(not u[f].strip() for u in page["lab_uses"] for f in LAB_FIELDS):
        problems.append("과제별 활용이 설정한 과제와 하나씩 맞지 않음")
    known = {_heading_key(h) for h in sections or []}
    flat_abstract = _norm_space(abstract)
    for n, f in enumerate(page["read_focus"], 1):
        if not f["claim"].strip() or not f["ask"].strip():
            problems.append(f"본문에서 확인할 것 {n}: 초록 주장·확인할 것이 비어 있음")
        # '초록' 이라고 싣는 주장은 결과 칸처럼 초록 원문 구절에 묶는다 — 숫자만 보면 초록에 없는 설명이나 다른 실험의 수치가 통과했다(Codex 검토)
        quote = f["quote"].strip()
        if len(quote) < 15 or _norm_space(quote) not in flat_abstract:
            problems.append(f"본문에서 확인할 것 {n}: 근거 구절이 초록에 그대로 없음")
        elif missing := _missing_figures(_strip_names(f["claim"], abstract), quote, small=True):
            problems.append(f"본문에서 확인할 것 {n}: 근거 구절에 없는 수치 " + ", ".join(sorted(missing)[:4]))
        if known and (not 1 <= len(f["where"]) <= 2 or any(_heading_key(w) not in known for w in f["where"])):
            problems.append(f"본문에서 확인할 것 {n}: 찾을 곳은 주어진 본문 목차의 절 제목 1~2개를 글자 그대로")
        elif not known and f["where"]:
            problems.append(f"본문에서 확인할 것 {n}: 본문 목차가 없으면 찾을 곳을 비워 둔다")
    if re.search(r"https?://|www\.|\b[\w-]+\.(?:com|org|net|io|kr|ai)\b", _flat({k: v for k, v in page.items() if k != "results"}), re.I):
        problems.append("정리에 링크·도메인이 들어 있음")        # 링크 감사가 막으면서 호스트를 로그에 남긴다 — 정리에는 링크를 두지 않는다(Codex 2차 검토)
    for n, result in enumerate(page["results"], 1):
        if not result["text"].strip():
            problems.append(f"결과 {n}: 내용이 비어 있음")     # 근거 구절만 있으면 개수는 차고 메일·문서의 주요 결과가 빈칸이었다(Codex 검토)
        quote = result["quote"].strip()
        if len(quote) < 15 or _norm_space(quote) not in flat_abstract:
            problems.append(f"결과 {n}: 근거 구절이 초록에 그대로 없음")
        elif missing := _missing_figures(_strip_names(result["text"], abstract), quote, small=True):
            problems.append(f"결과 {n}: 근거 구절에 없는 수치 " + ", ".join(sorted(missing)[:4]))
    invented = set()
    for key in FACT_FIELDS:
        invented |= _missing_figures(_flat(page[key]), abstract)
    for f in page["read_focus"]:          # 찾을 곳(절 번호 3.1 등)은 목차에서 온 것이라 수치 대조에서 뺀다
        invented |= _missing_figures(f["claim"] + " " + f["ask"], abstract)
    if invented:
        problems.append("초록에 없는 수치: " + ", ".join(sorted(invented)[:6]))
    # 용어 풀이는 이 정리 본문에 쓴 낱말만 — 본문에 없는 'in-context example' 을 풀이하거나, 다른 뜻의 낱말을 풀이하면 읽는 흐름이 끊겼다(2026-11-30 첫 회차)
    body = _gloss_norm(_flat({k: v for k, v in page.items() if k not in ("glossary", "results", "read_focus")}) + " "
                       + " ".join(f["claim"] + " " + f["ask"] for f in page["read_focus"]) + " "
                       + " ".join(r["text"] for r in page["results"]))
    for g in page["glossary"]:
        parts = [_gloss_norm(x) for x in re.split(r"[()（）·/,]", g["term"]) if len(x.strip()) >= 2]
        if parts and not any(_gloss_found(x, body) for x in parts):
            problems.append(f"용어 풀이 '{g['term'][:30]}' 이 본문에 없음 — 본문에 쓴 낱말만 풀이")
        # 기초 용어(에이전트·메모리·런타임·하네스·추론 시간·컨텍스트·캐시)는 풀지 않는다 — 2026-12-03·12-09 사용자 결정, 목록은 ko_terms.NO_GLOSS 하나
        # 병기를 뗀 낱말로 본다 — '캐시(cache)' 는 통째 비교에 안 걸렸다(Codex 검토 2026-12-09)
        # 괄호 병기만 떼서 본다 — 가운뎃점까지 쪼개면 '시각·언어·행동 모델' 이 통과했다(Codex 2차 검토)
        if any(x.strip() in ko_terms.NO_GLOSS for x in [re.sub(r"[(（][^)）]*[)）]", "", g["term"])] + re.findall(r"[(（]([^)）]*)[)）]", g["term"])):
            problems.append(f"용어 풀이 '{g['term']}' 은 기초 용어라 풀이하지 않음 — 다른 낱말을 고를 것")
    if (lines := _doc_lines(page)) > DOC_LINES:
        problems.append(f"①②③ 한 쪽 초과(추정 {lines}줄, {DOC_LINES}줄 이하 — 항목마다 마지막 짧은 줄을 없애거나 문장을 줄여 써라)")
    doc_size = _doc_size(page)
    if doc_size > DOC_MAX:
        problems.append(f"①②③ 분량 {doc_size}자(한글 문서 한 쪽 — {DOC_MAX}자 이하로 줄여 써라)")
    size = _page_size(page)
    # 상한은 견본 실측으로 정했다 — 2,200~2,400자 정리가 메일 화면 그대로 A4 로 찍으니 5편이 11쪽이었다(2026-11-29).
    if not SIZE_MIN <= size <= SIZE_MAX:
        problems.append(f"분량 {size}자({SIZE_MIN}~{SIZE_MAX}자 — {'줄여' if size > SIZE_MAX else '늘려'} 써라)")
    return problems


# 영어 낱말 뒤 조사는 붙여 쓴다 — 한 회차 안에서 'LLM은'·'LLM 은' 이 섞였다(2026-11-30 첫 회차, ExpeL 정리만 띄어 썼다).
# 조사 뒤가 공백·문장부호·끝일 때만 — 다음 낱말까지 붙이지 않게 뒤 경계를 본다. 홀로 '이' 는 빼고 둔다 — 'LLM 이 정도면' 의 '이' 는
# 관형사라 붙이면 뜻이 바뀐다(Codex 검토 2026-11-30). 'LLM 이 답을' 은 그대로 남지만 뜻은 안 바뀐다.
_PARTICLE_GAP = re.compile(r"(?<=[A-Za-z0-9%)\]]) (?=(?:으로|로|은|는|가|을|를|과|와|의|에서|에게|에|도|만|까지|부터|처럼|보다|이나|나|이다|이라는|라는)"
                           r"(?=[\s.,·)!?'\"]|$))")


def _tidy_particles(obj: Any) -> Any:
    if isinstance(obj, str):
        return _PARTICLE_GAP.sub("", obj)
    if isinstance(obj, list):
        return [_tidy_particles(v) for v in obj]
    if isinstance(obj, dict):
        # 결과의 영어 근거 구절은 초록과, 과제 이름은 설정과 글자 그대로 대조한다 — 손대지 않는다
        return {k: (v if k in ("quote", "project", "where") else _tidy_particles(v)) for k, v in obj.items()}
    return obj


# ── 과제 현황(2026-12-15) ────────────────────────────────────────────────────
# ③ 과제 활용은 설정의 고정 과제 설명(projects[].text)만 보고 썼다 — 과제가 진행돼도 리뷰는 11월 설명 기준이었다. 사용자 결정(12/15)으로
# 공유 연구 지식 폴더(설정 hub_dir, 커밋 밖 — 저장소가 공개)의 과제 state.md 와 그 뒤 과제 저장소(로컬, GitHub 에 push 되는 것과 같은 커밋)의
# 커밋 제목 · 새 PROGRESS 절 제목을 `projects[].now` 로 붙인다. 구독 CLI(Claude)에만 들어가고 로그에는 개수만 남긴다(규칙 5).
_HUB_PROJECT = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_PROGRESS_HEAD = re.compile(r"^## (§(\d+).*)$", re.M)
_HEX_ID = re.compile(r"\b[0-9a-f]{7,40}\b")
STATUS_STATE_CHARS = 6000
STATUS_MAX_COMMITS = 20
STATUS_MAX_SECTIONS = 15
STATUS_LINE_CHARS = 240


def _front_matter(text: str) -> str:
    m = re.match(r"---\n(.*?)\n---", text, re.S)
    return m.group(1) if m else ""


def _repo_since(repo: str, front: str, updated: str) -> tuple[list[str], list[str], str]:
    """state.md front matter source 의 커밋 이후 커밋 제목(로컬 브랜치 전부)과 각 브랜치 끝 PROGRESS 의 새 절(§ 번호 기준).
    해시가 적혀 있는데 이 저장소에 없으면 다른 저장소로 보고 읽지 않는다 — 날짜로 물러나면 경로를 잘못 적었을 때 남의 과제 커밋이 들어간다
    (research-hub 주간 노트 Codex 검토 2026-12-15 재현). 무엇이 실패해도 예외를 내지 않는다 — 그때는 state.md 만 쓴다."""
    path = Path(repo or "")
    if not repo or not (path / ".git").exists():
        return [], [], "저장소 없음"
    commits: list[str] = []
    try:
        def git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=30)
        src = re.search(r"^source:(.*)$", front, re.M)
        tokens = _HEX_ID.findall(src.group(1) if src else "")
        base = next((tok for tok in tokens if git("cat-file", "-e", f"{tok}^{{commit}}").returncode == 0), "")
        if tokens and not base:
            return [], [], "기준 커밋이 저장소에 없음"
        if base:
            since = [f"^{base}"]
        else:
            try:
                since = [f"--since={date.fromisoformat(updated).isoformat()}T00:00:00+09:00"]
            except (TypeError, ValueError):
                return [], [], "기준 없음"
        out = git("log", "--branches", "--no-merges", f"-{STATUS_MAX_COMMITS}", "--date=short", "--format=%h %cd %s", *since)
        if out.returncode != 0:
            return [], [], "git log 실패"
        commits = [line[:STATUS_LINE_CHARS] for line in out.stdout.splitlines() if line.strip()]
        if not base or not commits:
            return commits, [], ""

        def heads(rev: str) -> list[tuple[str, str]]:
            shown = git("show", f"{rev}:docs/PROGRESS.md")
            return [(n, h) for h, n in _PROGRESS_HEAD.findall(shown.stdout)] if shown.returncode == 0 else []
        old = {n for n, _ in heads(base)}
        found: dict[str, str] = {}
        tips = git("for-each-ref", "--sort=-committerdate", "--format=%(objectname)", "refs/heads").stdout.split()
        for tip in tips:
            if git("merge-base", "--is-ancestor", tip, base).returncode == 0:
                continue                                   # 기준보다 앞선 게 없는 브랜치
            for n, h in heads(tip):
                if n not in old and n not in found:
                    found[n] = h[:STATUS_LINE_CHARS]
        # 넘치면 최근 번호를 남긴다 — 앞에서 자르면 가장 새 진행이 빠졌다(Codex 검토 2026-12-15)
        return commits, [found[n] for n in sorted(found, key=int)][-STATUS_MAX_SECTIONS:], ""
    except (subprocess.TimeoutExpired, OSError, UnicodeDecodeError, ValueError) as error:
        return commits, [], f"저장소 읽기 실패({type(error).__name__})"


def project_status(hub_dir: str, hub_project: str) -> dict:
    """한 과제의 지금 상태 — state.md(세션이 쓴 연구 상태)와 그 뒤 코드 현황. 못 읽으면 note 에 사유만(리뷰는 고정 설명으로 계속)."""
    hub = Path(hub_dir)
    try:
        state = (hub / "projects" / hub_project / "state.md").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):      # ValueError: 경로에 NUL(설정 오류) — 고정 설명으로 계속한다
        return {"note": "state.md 없음"}
    front = _front_matter(state)
    m = re.search(r"^updated:[ \t]*(\d{4}-\d{2}-\d{2})[ \t]*$", front, re.M)
    try:
        updated = date.fromisoformat(m.group(1)).isoformat() if m else ""
    except ValueError:
        updated = ""
    status = {"state_updated": updated, "state_md": state[:STATUS_STATE_CHARS], "commits_since_state": [],
              "progress_sections_since_state": [], "note": ""}
    try:
        repo = json.loads((hub / "projects.json").read_text(encoding="utf-8"))["projects"][hub_project]["repo"]
    except (OSError, ValueError, KeyError, TypeError):
        status["note"] = "저장소 경로 없음"
        return status
    commits, sections, note = _repo_since(str(repo), front, status["state_updated"])
    status.update({"commits_since_state": commits, "progress_sections_since_state": sections, "note": note})
    return status


def _internal_marks(project: dict, abstract: str) -> set[str]:
    """`now` 에서 뽑은, 팀 문서에 옮기면 안 되는 표기 — 커밋 해시 · § 절 번호 · 파일 이름 · 초록과 과제 설명에 없는 두 자리 이상 수.
    프롬프트로 막는 것만으로는 모델이 옮겨도 검사를 통과해 메일 · 한글 문서까지 갔다(Codex 검토 2026-12-15 재현)."""
    now = project.get("now") or {}
    raw = " ".join([now.get("state_md") or "", *(now.get("commits_since_state") or []), *(now.get("progress_sections_since_state") or [])])
    marks = {line.split()[0] for line in now.get("commits_since_state") or [] if line.split()}
    marks |= set(re.findall(r"§\s?\d+", raw))
    marks |= set(re.findall(r"\b[\w-]+\.(?:py|md|json|jsonl|yaml|yml|sh|toml|csv)\b", raw))
    known = abstract + " " + (project.get("text") or "")
    marks |= {num for num in re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?![\w.])", raw) if (len(num) >= 2 or "." in num) and num not in known}
    return marks


def leaked_marks(page: dict, cfg: dict, abstract: str) -> list[str]:
    """③(lab_uses) 에 그 과제 `now` 의 내부 표기가 들어갔는지."""
    out = []
    by_name = {p["name"]: p for p in cfg.get("projects") or []}
    for use in page.get("lab_uses") or []:
        project = by_name.get(use.get("project") if isinstance(use, dict) else None)
        if not project or not project.get("now"):
            continue
        text = " ".join(str(use.get(k) or "") for k in ("stage", "difference"))
        found = sorted(m for m in _internal_marks(project, abstract) if re.search(rf"(?<![\w.]){re.escape(m)}(?![\w])", text))
        if found:
            out.append(f"과제별 활용에 과제 내부 표기(수치·절 번호·파일·해시) 옮김: {', '.join(found[:5])}")
    return out


def with_project_status(cfg: dict, log: Callable[[str], None] = lambda *_: None) -> dict:
    """설정에 hub_dir 와 과제별 hub_project 가 있을 때만 projects[].now 를 붙인 새 설정. 캐시 키가 projects 를 보므로
    과제 상태가 바뀌면 저장해 둔 정리를 다시 만든다(옛 상태로 쓴 ③ 을 다시 쓰지 않게)."""
    hub = cfg.get("hub_dir")
    if not hub:
        return cfg
    projects = []
    for n, p in enumerate(cfg["projects"], 1):
        if p.get("hub_project"):
            now = project_status(hub, p["hub_project"])
            # 과제 이름은 로그에 안 쓴다(운영 로그 · 규칙 5, test_base_review 의 이름 노출 금지와 같은 뜻) — 순번 · 개수만
            log(f"  [과제 현황] 과제 {n}: state {now.get('state_updated') or '없음'} · 그 뒤 커밋 {len(now.get('commits_since_state') or [])}개"
                f" · 새 절 {len(now.get('progress_sections_since_state') or [])}개{(' · ' + now['note']) if now.get('note') else ''}")
            p = {**p, "now": now}
        projects.append(p)
    return {**cfg, "projects": projects}


def write_page(paper: dict, cfg: dict, runner: Runner, theme: str, deadline: float | None = None,
               round_info: dict | None = None) -> dict:
    """한 번 고쳐 쓰게 하고, 그래도 안 맞으면 그 논문을 빼고 이유를 남긴다 — 틀린 정리를 보내지 않는다.
    CLI 실행 오류는 묶음 전체에서가 아니라 이 논문에서 한 번만 다시 — 모델 호출은 많아야 세 번이다(Codex 검토: 네 번까지 갔다)."""
    # round: 회차 안의 읽는 순서 — 흐름 표의 '선행 연구 보완사항'을 앞 논문에 기대어 쓰게 한다(2026-12-08 사용자 회의 문서 양식).
    payload = json.dumps({"paper": paper, "projects": cfg["projects"], "theme": theme, "round": round_info or {"order": 1, "papers": []}},
                         ensure_ascii=False)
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
        page = _tidy_particles(ko_terms.fix_obj(answer))
        if isinstance(answer, dict) and isinstance(answer.get("read_focus"), list) and isinstance(page.get("read_focus"), list):
            # 찾을 곳·근거 구절은 목차·초록과 글자 그대로 대조한다 — 용어 교정이 절 제목('2 에이전트의 기억')을 바꾸지 않게 모델 답 그대로 둔다
            for mine, raw in zip(page["read_focus"], answer["read_focus"]):
                if isinstance(mine, dict) and isinstance(raw, dict):
                    mine.update({k: raw[k] for k in ("where", "quote") if k in raw})
        problems = check_page(page, paper.get("abstract") or "", projects, paper.get("sections")) \
            + leaked_marks(page, cfg, paper.get("abstract") or "")
        if not problems:
            return page
        if deadline is not None and time.monotonic() > deadline:
            raise ReviewError("deadline")          # 고쳐 쓰기 호출이 묶음 마감을 넘기지 않게(Codex 2차 검토: 마감 뒤에 시작했다)
        hint = [f"- {p}" for p in problems]
        if any(p.startswith("과제별 활용에 과제 내부") for p in problems):
            hint.append("- lab_uses 에 projects[].now 의 수치·절 번호·파일 이름·커밋 해시를 쓰지 않는다 — 단계 이름으로만 쓴다")
        if any(p.startswith("과제별 활용") for p in problems):
            hint.append("- lab_uses 의 project 는 정확히 다음 이름 하나씩: " + ", ".join(projects))
        if any("찾을 곳" in p for p in problems):
            hint.append("- read_focus 의 where 는 paper.sections 의 절 제목을 글자 그대로 1~2개(목차가 비면 빈 배열)")
        correction = "\n\n## 앞선 답의 문제 — 고쳐서 다시 써라\n" + "\n".join(hint)
    raise ReviewError("page_check", "; ".join(problems))


def cache_key(abstract: str, cfg: dict, theme: str = "", sections: list[str] | None = None, round_info: dict | None = None) -> str:
    """초록·과제 설명·프롬프트·본문 목차가 바뀌면 저장된 정리를 다시 만든다 — 과제 이름이 같고 설명만 바뀐 경우 옛 활용안을 그대로 썼다(Codex 검토).
    목차는 처음엔 못 받았다가 나중에 받을 수 있다 — 그때 찾을 곳이 빈 정리를 다시 만든다."""
    prompt = (PROMPTS / PROMPT_FILE).read_text(encoding="utf-8")
    raw = json.dumps([CACHE_VERSION, abstract, cfg["projects"], prompt, theme, list(sections or []), round_info or {}], ensure_ascii=False,
                     sort_keys=True)   # 주제·회차 순서도 모델 입력이다
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ── 그리기 ────────────────────────────────────────────────────────────────────

GUIDE = ["이 메일 읽는 법",
         "팀 과제(VLA·에이전트 스케줄링)에 닿는 핵심 논문임(2026-12-13 방향 변경).",
         "정리는 초록을 바탕으로 함. ① 연구 배경, 적용 분야의 확장 의의, 용어 풀이는 이해를 돕는 일반 설명이고, ③ 우리 연구실 활용은 에이전트의 해석임.",
         "‘본문에서 확인할 것’·‘리뷰 질문’·‘용어 풀이’는 메일에만 실음(한글 문서에는 없음). 찾을 곳은 arXiv 본문 목차의 절 제목임(본문 내용은 읽지 않음)."]


def _link(meta: dict) -> str:
    arxiv = ids_of(meta.get("externalIds"))["arxiv"]
    return f"https://arxiv.org/abs/{arxiv}" if arxiv else f"https://www.semanticscholar.org/paper/{meta['paperId']}"


def _authors(meta: dict, affil: list[str] | None = None) -> str:
    """'첫 저자 외 N명 (소속, …)' — 2026-12-09 최종 양식. 소속은 OpenAlex 기관 기록(`affiliations`)에서만, 없으면 괄호를 붙이지 않는다."""
    names = [a.get("name") for a in meta.get("authors") or [] if a.get("name")]
    if not names:
        return "—"
    head = names[0] + (f" 외 {len(names) - 1}명" if len(names) > 1 else "")
    return head + (f" ({', '.join(affil[:4])}{' 등' if len(affil) > 4 else ''})" if affil else "")


def header_line(meta: dict, venue: dict, cocited: int, sources: int, checked: date) -> str:
    row = venue["row"]
    grade = ("학회 미게재" if venue["status"] == "arxiv_only"
             else f"JCR Q1({row['checked'][:7]} 확인)" if row and row.get("grade") == "JCR" else venue_grades.label(row))
    cites = (f"인용 {meta['citationCount']:,}회({meta.get('count_source') or 'S2'}, {checked.isoformat()} 기준)"
             if isinstance(meta.get("citationCount"), int) else "")
    # S2 연도는 처음 공개된 해다 — 'ICLR · 2022년' 은 2023 학회와 어긋나 보였다(2026-11-30 ReAct·ExpeL). 공개 해라고 밝힌다.
    year = f"{meta['year']}년 공개" if meta.get("year") else "연도 미상"
    parts = [f"{venue['shown']} · {year}", grade, cites, f"최근 에이전트 논문 {sources}편 중 {cocited}편이 인용"]
    return " · ".join(p for p in parts if p)


CONTEXT_LABEL = "① 연구 배경 및 문제의식"
IDEA_LABEL = "② 핵심 아이디어 및 주요 결과"
LAB_LABEL = "③ 우리 연구실 과제 활용 방안 및 차별성"
IDEA_PARTS = (("mechanism", "작동 원리"), ("results", "주요 결과"), ("applications", "적용 분야"))
LAB_LABELS = (("stage", "적용 지점"), ("difference", "기존 기법 대비 차별성"))
MAIL_ONLY = (("본문에서 확인할 것", "read_focus"), ("리뷰 질문", "questions"), ("용어 풀이", "glossary"))
_GRADE_WORD = {"S": "S (최우수)", "A": "A (우수)"}


def _where_text(where: list[str]) -> str:
    """찾을 곳 — 목차에서 고른 절 제목. 비었으면 목차를 못 받은 논문이다(지어내지 않는다)."""
    return " · ".join(where) if where else "본문 목차 미확인"


def idea_text(page: dict, key: str) -> str:
    """② 세 칸의 글. 주요 결과는 항목들을 한 문단으로 잇는다 — 근거 구절은 검증용이라 싣지 않는다."""
    if key == "results":
        return " ".join(r["text"].strip() for r in page["results"] if r["text"].strip())
    return page[key]


def _label_venue(label: str) -> str:
    """'NeurIPS 2023 poster' → 'neurips', 'ACL 2024 Findings' → 'acl findings' — 연도와 발표 형식만 떼고 트랙은 남긴다. 첫 낱말만 보면
    설정의 'ACL 2024 Findings' 가 본 학회 ACL 등급 행과 맞았다(Codex 2차 검토)."""
    words = [w for w in label.lower().split() if not re.fullmatch(r"\d{4}|oral|poster|spotlight|main|notable[- ]top[- ]\d+%", w)]
    return " ".join(words)


def metrics(it: dict) -> dict:
    """지표 표 한 줄(메일 머리·한글 문서 공용). 모르는 값은 '—' — 빈칸은 확인 안 한 것과 구별이 안 된다."""
    meta, venue = it["meta"], it["venue"]
    row = venue.get("row")
    grade = ("학회 미게재" if venue["status"] == "arxiv_only" else "JCR Q1" if row and row.get("grade") == "JCR"
             else _GRADE_WORD.get((row or {}).get("grade"), "목록 밖"))
    cites = meta.get("citationCount")
    infl = meta.get("influentialCitationCount")
    citations = (f"{cites:,}" + (f" ({infl:,})" if isinstance(infl, int) else "")) if isinstance(cites, int) else "—"
    sources = it.get("sources") or 0
    mail = f"{it['cocited']} / {sources}편 ({round(100 * it['cocited'] / sources)}%)" if sources else "—"
    stars = it.get("stars")
    year = f" ({meta['year']}년 공개)" if meta.get("year") else ""
    # 학회 연도는 OpenReview·설정에서 확인한 것만(`conference_venue`) — 없으면 학회 이름만. 공개 연도를 학회 연도로 쓰지 않는다.
    # 표시 게재처와 등급은 같은 기록이어야 한다 — 학회 연도 꼬리표의 학회 이름이 등급 행의 약칭과 같을 때만 쓴다. 학회 미게재(arxiv_only)인데
    # 'ICLR 2024' 가 붙으면 한 줄에 'ICLR 2024'·'학회 미게재' 가 함께 나왔다(Codex 검토 2026-12-09, 합성 재현). 설정 값도 같은 규칙이다.
    label = it.get("venue_label")
    if not (isinstance(label, str) and venue["status"] == "graded" and _label_venue(label) == str((row or {}).get("abbr") or "").lower()):
        label = None
    short = label or venue["shown"]
    # 공식 저장소는 설정(roles.code)으로 사람이 확인한 것만. HF 논문 페이지 연결 저장소는 '*' 로 구별한다(공식 여부 미확인, 규칙 7).
    star_text = (f"{stars:,}" + ("" if it.get("stars_official") else "*")) if isinstance(stars, int) else "—"
    return {"venue": f"{short}{year}" if not label else short, "venue_short": short, "grade": grade, "citations": citations,
            "mail_cites": mail, "stars": star_text}


def metric_notes(when: date, items: list[dict], flow: list) -> list[str]:
    """한눈에 보기 표 주석 — 2026-12-09 최종 양식의 문구를 따르되, 실제 출처와 어긋나면 밝힌다.
    S2 가 막혀 OpenAlex 서지로 받은 논문은 이름을 적는다(전부면 첫 줄부터 OpenAlex) — 2026-12-08 견본이 S2 429 로 4편 모두 OpenAlex 수였는데 주석은 S2 라고 적었다."""
    fallback = _openalex_names(items, flow)
    day = when.isoformat()
    # HF 논문 페이지가 별 수를 알려 주면 GitHub 에 직접 묻지 않는다 — 'GitHub를 조회' 라고만 쓰면 실제 경로와 다르다(Codex 검토 2026-12-09)
    stars_src = ("코드 별(★) 수는 GitHub(공식 저장소 외에는 HF 논문 페이지 경유)" if any(isinstance(it.get("stars"), int) and not it.get("stars_official")
                                                                     for it in items) else "코드 별(★) 수는 GitHub")
    # 표에 숫자가 하나도 없는 지표에는 출처를 적지 않는다 — 전부 '—' 인데 'GitHub 를 조회한 값' 이라고 적었다(Codex 2차 검토)
    any_cites = any(isinstance(it["meta"].get("citationCount"), int) for it in items)
    any_stars = any(isinstance(it.get("stars"), int) for it in items)
    cite_src = ("인용 수는 Semantic Scholar 에서 받지 못해 OpenAlex 값으로(영향력 인용 없음)" if fallback == ["*"]
                else "인용 수는 Semantic Scholar" if any_cites else "")
    parts = [x for x in (cite_src, stars_src if any_stars else "") if x]
    notes = [f"- {', '.join(parts)}를 {day}에 조회한 값임."] if parts else []
    if any_cites and fallback != ["*"]:
        notes.append("- '영향력'은 Semantic Scholar가 본문에서 그 논문을 비중 있게 다룬 인용만 센 값임.")
        if fallback:
            notes.append(f"- {'·'.join(fallback)}의 인용 수는 Semantic Scholar 에서 받지 못해 OpenAlex 값으로 표기함(영향력 인용 없음).")
    if any(isinstance(it.get("stars"), int) and not it.get("stars_official") for it in items):
        notes.append("- 별 수 뒤 '*'는 HF 논문 페이지에 연결된 저장소의 값으로, 공식 저장소인지 확인하지 않은 값임.")
    rows = [it["venue"].get("row") or {} for it in items]
    if items and all(r.get("grade") in ("S", "A") for r in rows):
        who = "학회 논문이라" if len(items) == 1 else f"{len(items)}편 모두 학회 논문이라"      # 한 편 리뷰에 '1편 모두' 가 실렸다(2026-12-13)
        notes.append(f"- {who} JCR 대상이 아니므로, 한국정보과학회 2024 우수학술대회 등급(S 최우수·A 우수)으로 표기함.")
    else:
        notes.append("- 게재처 등급은 한국정보과학회 2024 우수학술대회 등급(S 최우수·A 우수)이고, 학술지는 JCR Q1 여부로 표기함.")
    return notes


def _openalex_names(items: list[dict], flow: list) -> list[str]:
    """OpenAlex 로 받은 논문 이름. 전부면 ['*'] — 주석 첫 줄부터 OpenAlex 로 쓴다(S2 값이라고 적고 바로 예외를 다는 모순, Codex 검토)."""
    # 표에 숫자로 실린 논문만 — OpenAlex 서지를 받았어도 인용 수가 없으면 표는 '—' 라 출처를 붙일 값이 없다(Codex 검토 2026-12-09)
    shown = [(i, it) for i, it in enumerate(items, 1) if isinstance(it["meta"].get("citationCount"), int)]
    names = [paper_name(it, flow, i) for i, it in shown if it["meta"].get("count_source") == "OpenAlex"]
    return ["*"] if shown and len(names) == len(shown) else names


_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"
# '논리적 계보로 연결됨' 은 직접 이어 개발된 관계로 읽힌다 — 다섯 편이 모두 앞 논문을 가져다 쓴 것은 아니었다(2026-12-09 사실 확인). 배열한 순서라고만 쓴다.
DEFAULT_LINEAGE = "각 논문은 앞 논문의 한계를 보완하는 방향으로 배열함."


def doc_context(cfg: dict, theme_id: str) -> dict:
    """메일·한글 문서 머리의 영역 소개와 과제 표시 이름(2026-12-09 최종 양식). 설정에서만 온다 — 모델이 쓰지 않는다.
    주제(themes)에 group('기반 기술'·'응용 분야')·label('추론과 행동')이 다 있어야 영역 줄을 그린다. 하나라도 없으면 영역 소개를 빼고 회차 문단만."""
    themes = cfg.get("themes") or []
    labels = {p["name"]: p.get("label") or p["name"] for p in cfg.get("projects") or []}
    ctx: dict = {"intro_lead": "", "areas": [], "theme_label": "", "lineage": DEFAULT_LINEAGE, "project_labels": labels}
    theme = next((t for t in themes if t.get("id") == theme_id), None)
    if theme is None:
        return ctx
    ctx["lineage"] = theme.get("lineage") or DEFAULT_LINEAGE
    if not themes or not all(t.get("group") and t.get("label") for t in themes) or len(themes) > len(_CIRCLED):
        ctx["theme_label"] = theme.get("label") or theme.get("name") or ""
        return ctx
    groups: list[str] = []
    for t in themes:
        if t["group"] not in groups:
            groups.append(t["group"])
    numbered = {t["id"]: f"{_CIRCLED[k]} {t['label']}" for k, t in enumerate(themes)}
    for g in groups:
        members = [t for t in themes if t["group"] == g]
        ctx["areas"].append({"label": g, "items": [numbered[t["id"]] for t in members], "sep": " → " if g == groups[0] else " · ",
                             "current": next((k for k, t in enumerate(members) if t["id"] == theme_id), -1)})
    ctx["intro_lead"] = f"에이전트 기술의 전체 흐름을 살피기 위해 연구 주제를 아래 {len(themes)}개 영역으로 나누어 논문 후보를 정리함."
    ctx["theme_label"] = numbered[theme_id]
    return ctx


def area_line(area: dict) -> str:
    return f"- {area['label']}: " + area["sep"].join(area["items"])


def intro_text(theme: str, count: int, round_no: int | None, ctx: dict | None = None) -> str:
    """회차 문단 — 최종 양식 '이번 1회차는 '① 추론과 행동'에서 후속 연구들의 토대가 된 기초 논문 5편을 선별함. …'."""
    label = (ctx or {}).get("theme_label") or theme
    lineage = (ctx or {}).get("lineage") or DEFAULT_LINEAGE
    head = f"이번 {round_no}회차는" if round_no else "이번 회차는"
    # 2026-12-13 사용자 결정: 방향이 VLA·에이전트 스케줄링의 최근 핵심 논문으로 바뀌어 '토대가 된 기초 논문' 이 맞지 않는다 — '핵심 논문'
    return f"{head} '{label}'에서 팀 과제에 닿는 핵심 논문 {count}편을 선별함. {lineage}"


def _flow(items: list[dict], roles: dict) -> list[tuple[str, str, str]]:
    """(이름, 핵심 역할, 선행 연구 보완사항). 역할은 설정(사람이 정한 읽는 순서)에서, 보완사항은 정리에서 온다.
    한 편이라도 역할이 없으면 싣지 않는다 — 번호가 어긋난 흐름은 없는 것보다 나쁘다."""
    flow = [(roles[it["pid"]]["name"], roles[it["pid"]]["role"], it["page"]["improves"]) for it in items if it.get("pid") in roles]
    return flow if len(flow) == len(items) else []


def paper_name(it: dict, flow: list, i: int) -> str:
    return flow[i - 1][0] if flow else it["meta"]["title"]


def plain_lines(key: str, value: Any) -> list[str]:
    """평문 메일의 메일 전용 칸 내용(항목명 줄 아래)."""
    if key == "read_focus":
        return [line for n, f in enumerate(value, 1)
                for line in (f"     {n}. 초록 : {f['claim']}", f"        확인할 것 : {f['ask']}", f"        찾을 곳 : {_where_text(f['where'])}")]
    if key == "glossary":
        return [f"     - {g['term']}: {g['plain']}" for g in value]
    return [f"     {n}. {v}" for n, v in enumerate(value, 1)]


# 칸 색 — 매일 브리핑과 같은 말(2026-11-30 사용자: "싹 다 하얀색이라 가독성이 떨어진다, 메일 브리핑을 따라 하라").
# 절 머리는 브리핑 상세 분석의 항목명 칸과 같은 옅은 파랑, ③ 과 메일 전용 칸은 상자로 칠해 눈이 먼저 가게 한다.
_LABEL_BG, _LABEL_INK = "#EDF5FA", "#0B5F68"
_BOXES = {"lab_uses": ("#F3F8F1", "#D5E6CF"), "read_focus": ("#EEF4FB", "#CFDDEE"), "questions": ("#FDF6EC", "#F0DDBF")}


def _label_html(label: str) -> str:
    return (f'<span style="display:inline-block;background-color:{_LABEL_BG};color:{_LABEL_INK};font-weight:700;font-size:13px;'
            f'padding:1px 8px;border-radius:4px;">{html.escape(label)}</span>')


def _block_html(label: str, body: str, box: str | None = None) -> str:
    if box:
        bg, line = _BOXES[box]
        return (f'<div class="br-sec br-box" style="background-color:{bg};border:1px solid {line};border-radius:8px;padding:10px 14px;margin:0 0 16px;">'
                f'{_label_html(label)}<div style="margin-top:6px;">{body}</div></div>')
    return f'<div class="br-sec" style="margin:0 0 16px;">{_label_html(label)}<div style="margin-top:6px;">{body}</div></div>'


def _ul(items: list[str]) -> str:
    return '<ul style="margin:2px 0 0;padding-left:20px;">' + "".join(f'<li style="margin-bottom:3px;">{item}</li>' for item in items) + "</ul>"


def _mail_only_html(key: str, value: Any) -> str:
    esc = html.escape
    if key == "read_focus":
        return ('<ol style="margin:2px 0 0;padding-left:20px;">' + "".join(
            f'<li style="margin-bottom:4px;"><span style="color:#526675;">초록</span> : {esc(f["claim"])}<br>'
            f'<strong>확인할 것</strong> : {esc(f["ask"])}<br>'
            f'<span style="color:#526675;">찾을 곳</span> : <span style="font-family:Consolas,monospace;font-size:13px;">{esc(_where_text(f["where"]))}</span></li>'
            for f in value) + "</ol>")
    if key == "glossary":
        return " · ".join(f'<strong>{esc(g["term"])}</strong>: {esc(g["plain"])}' for g in value)
    return '<ol style="margin:2px 0 0;padding-left:20px;">' + "".join(f'<li style="margin-bottom:1px;">{esc(v)}</li>' for v in value) + "</ol>"


def _table_html(head: list[str], rows: list[list[str]]) -> str:
    esc = html.escape
    th = "".join(f'<th style="background-color:#EDF5FA;color:#0B5F68;border:1px solid #CFDDEE;padding:5px 8px;font-size:13px;">{esc(h)}</th>' for h in head)
    body = "".join("<tr>" + "".join(f'<td style="border:1px solid #DFE5E9;padding:5px 8px;font-size:13px;vertical-align:top;">{esc(c)}</td>' for c in r)
                   + "</tr>" for r in rows)
    return f'<table style="border-collapse:collapse;width:100%;margin:6px 0 4px;"><tr>{th}</tr>{body}</table>'


METRIC_HEAD = ["게재처", "정보과학회 등급", "인용 수 (영향력 인용)", "최근 메일 논문 인용", "코드 ★"]
METRIC_KEYS = ("venue", "grade", "citations", "mail_cites", "stars")


def render(theme: str, items: list[dict], when: date, roles: dict | None = None, round_no: int | None = None,
           ctx: dict | None = None) -> tuple[str, str]:
    """items: [{'pid', 'meta', 'venue', 'cocited', 'sources', 'page', 'stars'?}]. (평문, HTML).
    2026-12-08 사용자가 다듬은 회의 문서 양식 — 회차 소개·흐름 표·한눈에 보기 표, 논문마다 ①②③. 본문 확인점·질문·용어 풀이는 ③ 아래 메일에만."""
    esc = html.escape
    flow = _flow(items, roles or {})
    ctx = ctx or {}
    labels = ctx.get("project_labels") or {}
    intro = intro_text(theme, len(items), round_no, ctx)
    areas = [area_line(a) for a in ctx.get("areas") or []]
    lead = [ctx["intro_lead"], *areas] if ctx.get("intro_lead") else []
    text = [f"VLA·에이전트 핵심 논문 리뷰 · {theme} · {when.isoformat()}", "", *lead, intro, "", *GUIDE, ""]
    if flow:
        text += ["논리적 전개 흐름", *[f"  {n}. {name} — {role} / 선행 연구 보완: {imp}" for n, (name, role, imp) in enumerate(flow, 1)], ""]
    cards = []
    for i, it in enumerate(items, 1):
        meta, page = it["meta"], it["page"]
        m = metrics(it)
        name = paper_name(it, flow, i)
        link = _link(meta)
        text += [f"{i}. {name}", f"   - {page['one_line']}", f"   원제: {meta['title']}", f"   저자: {_authors(meta, it.get('affil'))}",
                 "   " + " · ".join(f"{h} {m[k]}" for h, k in zip(METRIC_HEAD, METRIC_KEYS)), f"   {link}",
                 f"   {CONTEXT_LABEL}", *[f"     • {c}" for c in page["context"]], f"   {IDEA_LABEL}",
                 *[f"     • {label}: {idea_text(page, key)}" for key, label in IDEA_PARTS], f"   {LAB_LABEL}"]
        for u in page["lab_uses"]:
            text += [f"     • {labels.get(u['project'], u['project'])}", *[f"       – {label}: {u[f]}" for f, label in LAB_LABELS]]
        for label, key in MAIL_ONLY:
            text += [f"   {label} (메일 전용) :"] + plain_lines(key, page[key])
        text.append("")
        idea = _ul([f"<strong>{esc(label)}:</strong> {esc(idea_text(page, key))}" for key, label in IDEA_PARTS])
        lab = "".join(f'<div style="margin:0 0 8px;"><strong>• {esc(labels.get(u["project"], u["project"]))}</strong>'
                      + "".join(f'<div style="padding-left:14px;margin-top:3px;">– <strong>{label}:</strong> {esc(u[f])}</div>'
                                for f, label in LAB_LABELS) + "</div>" for u in page["lab_uses"])
        rows = (_block_html(CONTEXT_LABEL, _ul([esc(c) for c in page["context"]])) + _block_html(IDEA_LABEL, idea)
                + _block_html(LAB_LABEL, lab, "lab_uses")
                + "".join(_block_html(f"{label} (메일 전용)", _mail_only_html(key, page[key]), key if key in _BOXES else None)
                          for label, key in MAIL_ONLY))
        # 인쇄하면 논문마다 새 쪽에서 시작한다 — 리뷰 전에 한 편씩 뽑아 읽는다(메일 화면에는 영향 없음).
        page_break = "break-before:page;page-break-before:always;" if i > 1 else ""
        cards.append(
            f'<div class="br-card" style="{page_break}background-color:#FFFFFF;border:1px solid #DDE5E9;border-radius:10px;padding:18px 20px 14px;margin:0 0 18px;">'
            f'<div style="font-size:12.5px;color:#526675;margin-bottom:4px;">{esc(theme)} · {i}/{len(items)}</div>'
            f'<div style="font-size:18px;font-weight:700;line-height:1.5;"><a href="{esc(link, quote=True)}" style="color:#0B5F68;text-decoration:none;">'
            f'{i}. {esc(name)}</a></div>'
            f'<div style="background-color:#F3F6F8;border-left:3px solid #0B5F68;padding:10px 12px;font-size:15px;line-height:1.7;margin:8px 0 8px;">'
            f'{esc(page["one_line"])}</div>'
            f'<div style="font-size:13px;color:#394B5A;margin:2px 0;">원제: {esc(meta["title"])}</div>'
            f'<div style="font-size:13px;color:#394B5A;margin:0 0 6px;">저자: {esc(_authors(meta, it.get("affil")))}</div>'
            f'{_table_html(METRIC_HEAD, [[m[k] for k in METRIC_KEYS]])}'
            f'<div class="br-body" style="font-size:14px;line-height:1.65;color:#1E2B37;margin-top:12px;">{rows}</div></div>')
    flow_html = ""
    if flow:
        flow_html = ('<div class="br-flow" style="margin:10px 0 0;">' + _label_html("논리적 전개 흐름")
                     + _table_html(["순서", "논문", "핵심 역할", "선행 연구 보완사항"], [[str(n), a, b, c] for n, (a, b, c) in enumerate(flow, 1)]) + "</div>")
    notes = metric_notes(when, items, flow)
    overview = ('<div class="br-flow" style="margin:10px 0 0;">' + _label_html(f"핵심 논문 {len(items)}편 한눈에 보기")
                + _table_html(["논문", "게재처", "정보과학회 등급", "인용 수 (영향력)", "메일 브리핑 논문 인용", "공식 코드 ★"],
                              [[paper_name(it, flow, i), metrics(it)["venue_short"], metrics(it)["grade"], metrics(it)["citations"],
                                metrics(it)["mail_cites"], metrics(it)["stars"]] for i, it in enumerate(items, 1)])
                + '<div style="font-size:12.5px;color:#526675;line-height:1.6;">' + "<br>".join(esc(n) for n in notes) + "</div></div>")
    text += ["핵심 논문 한눈에 보기 — 메일 브리핑 논문 인용 기준", *notes]
    guide = ('<div class="br-guide" style="background-color:#F3F6F8;color:#394B5A;border:1px solid #DFE5E9;border-radius:8px;padding:10px 14px;margin:10px 0 0;'
             'font-size:13px;line-height:1.7;">' + "<br>".join(esc(line) for line in GUIDE) + "</div>")
    print_css = ("<style>@page{size:A4;margin:10mm}@media print{.br-card{border:none!important;padding:0!important;margin:0!important}"
                 ".br-body{font-size:10.5px!important;line-height:1.3!important}.br-guide{display:none!important}"
                 ".br-sec{margin:0 0 3px!important}.br-box{padding:3px 6px!important}"
                 ".ph-main,.ph-canvas{padding:0!important}.br-head{border:none!important;padding:0!important;margin:0 0 4px!important}"
                 ".br-head .br-sub,.br-flow{display:none!important}}</style>")
    import mail_layout
    head = ('<div class="br-head" style="background-color:#FFFFFF;border:1px solid #E3E8EC;border-radius:10px;padding:14px 18px;margin:0 0 14px;">'
            f'<div class="br-sub" style="font-size:12.5px;color:#086C75;font-weight:700;">VLA·에이전트 핵심 논문 리뷰</div>'
            f'<div class="br-sub" style="font-size:22px;font-weight:700;margin:2px 0;">{esc(theme)}</div>'
            f'<div class="br-sub" style="font-size:13px;color:#526675;">{when.isoformat()} · {len(items)}편</div>'
            f'<div class="br-sub" style="font-size:14.5px;line-height:1.7;margin:8px 0 0;">{"<br>".join(esc(x) for x in [*lead, intro])}</div>'
            f'{flow_html}{overview}{guide}</div>')
    body = print_css + mail_layout.frame(head + "".join(cards))
    return "\n".join(text), body


def hwp_doc(theme: str, items: list[dict], when: date, roles: dict | None = None, round_no: int | None = None,
            ctx: dict | None = None) -> dict:
    """한글 문서 생성기(`base_review_hwp.build_hwpx`)에 넘기는 내용 — 2026-12-09 사용자 최종 양식('논문리뷰/논문 리뷰 리스트.hwpx').
    메일과 같은 정리에서 만들고 메일 전용 칸(본문 확인점·질문·용어 풀이)은 싣지 않는다. 논문별 지표 표·'Ⅱ. 논문별 리뷰' 절 제목·부제는 최종 양식에 없다."""
    ctx = ctx or {}
    labels = ctx.get("project_labels") or {}
    flow = _flow(items, roles or {})
    n = len(items)
    papers = []
    for i, it in enumerate(items, 1):
        page, meta = it["page"], it["meta"]
        papers.append({"heading": f"{i}. {paper_name(it, flow, i)}", "one_line": page["one_line"],
                       "title": meta["title"], "authors": _authors(meta, it.get("affil")), "context": list(page["context"]),
                       "mechanism": page["mechanism"], "results": idea_text(page, "results"), "applications": page["applications"],
                       "lab_uses": [{"project": labels.get(u["project"], u["project"]), "stage": u["stage"], "difference": u["difference"]}
                                    for u in page["lab_uses"]]})
    return {"format": HWP_FORMAT, "title": f"핵심 논문 {n}편 리뷰 — " + (f"{round_no}회차 " if round_no else "") + f"'{theme}'",
            "selection_heading": f"Ⅰ. 핵심 논문 {n}편 선정 배경과 논리적 전개 흐름",
            "intro_lead": ctx.get("intro_lead") or "", "areas": list(ctx.get("areas") or []) if ctx.get("intro_lead") else [],
            "intro": intro_text(theme, n, round_no, ctx),
            "flow": [{"order": str(k), "paper": a, "role": b, "improves": c} for k, (a, b, c) in enumerate(flow, 1)],
            "overview_heading": f"핵심 논문 {n}편 한눈에 보기",
            "overview": [{"paper": paper_name(it, flow, i), "venue": metrics(it)["venue_short"], **{k: metrics(it)[k] for k in METRIC_KEYS if k != "venue"}}
                         for i, it in enumerate(items, 1)],
            "notes": metric_notes(when, items, flow), "papers": papers}


_COUNTRY_TAIL = re.compile(r"\s*\((?:United States|United Kingdom|China|Canada|Germany|France|Japan|Korea|South Korea|Switzerland|India|Israel|Singapore)\)$")
_MAIN_VENUES = ("ICLR", "NeurIPS", "ICML", "AAAI", "IJCAI", "ACL", "EMNLP", "NAACL", "CoRL", "ICRA", "IROS", "RSS", "AAMAS", "ICAPS", "TMLR", "COLM")
# Findings 는 본 학회와 다른 등급 행이다(venue_grades._findings) — 'ACL 2024 Findings' 를 'ACL 2024' 로 줄이면 표의 게재처와 등급이 다른 기록을
# 가리킨다(Codex 검토 2026-12-09). 그래서 꼬리 낱말에서 뺐다 — Findings 기록은 학회 연도를 못 받고 S2·OpenAlex 게재처를 그대로 쓴다.
_VENUE_YEAR = re.compile(r"^(" + "|".join(_MAIN_VENUES) + r") (\d{4})(?: (?:oral|poster|spotlight|notable[- ]top[- ]\d+%|main))*$", re.I)


def affiliations(meta: dict) -> list[str]:
    """저자 소속(기관 이름, 나온 순서·중복 없이). 최종 양식의 '저자: 첫 저자 외 N명 (소속)'(2026-12-09 사용자) — 모델이 아니라 OpenAlex 기관 기록에서만 온다.
    arXiv·DOI 로 신원을 확인한 작품만 쓰고, 못 받으면 빈 목록(괄호를 안 붙인다). 'Google (United States)' 같은 나라 꼬리는 뗀다."""
    try:
        state, work = _openalex_work(meta.get("title") or "", ids_of(meta.get("externalIds")))
    except Exception:  # noqa: BLE001 — 지표 하나 때문에 회차를 멈추지 않는다
        return []
    if state != "found" or not isinstance(work, dict):
        return []
    names: list[str] = []
    for authorship in work.get("authorships") or []:
        for inst in (authorship or {}).get("institutions") or []:
            name = _COUNTRY_TAIL.sub("", str((inst or {}).get("display_name") or "")).strip()
            if name and name not in names:
                names.append(name)
    return names


def conference_venue(meta: dict) -> str | None:
    """'ICLR 2024' 처럼 학회 이름과 **학회 연도**. S2·arXiv 연도는 처음 공개한 해라 학회 연도와 다르다(ReAct: 2022 공개, ICLR 2023).
    OpenReview 기록 가운데 제목이 정확히 같고 본 학회 이름·연도 꼴인 것만 쓴다 — 워크숍·투고 중·CoRR 는 버린다(2026-12-09 실측: Toolformer·Gorilla·ToolLLM 은
    나오고 τ-bench·ReAct 는 안 나옴). 못 찾으면 None — 표에는 연도 없이 학회 이름만 쓴다. 설정 roles 의 venue 가 있으면 그쪽이 우선이다(사람이 확인한 값)."""
    title = meta.get("title") or ""
    try:
        status, body = _http_get("https://api2.openreview.net/notes/search", {"term": title, "limit": 10})
    except Exception:  # noqa: BLE001
        return None
    if status != 200 or not isinstance(body, dict):
        return None
    key = _title_key(title)
    for note in body.get("notes") or []:
        content = (note or {}).get("content") or {}
        got = content.get("title"), content.get("venue")
        got_title, venue = [(v.get("value") if isinstance(v, dict) else v) for v in got]
        if isinstance(got_title, str) and _title_key(got_title) == key and isinstance(venue, str) and (m := _VENUE_YEAR.match(venue.strip())):
            name = next(v for v in _MAIN_VENUES if v.lower() == m.group(1).lower())
            return f"{name} {m.group(2)}"
    return None


def code_stars(meta: dict) -> int | None:
    """코드 ★ — HF 논문 페이지에 연결된 GitHub 저장소의 별 수(2026-12-08, 사용자 회의 문서의 '코드 ★' 칸). 페이지가 알려 준 별 수가 없으면
    GitHub 에 한 번 묻는다. 실패는 None('—') — 지표 하나 때문에 회차를 멈추지 않는다. 공식 저장소인지는 확인하지 않는다(표 주석이 밝힌다)."""
    arxiv = ids_of(meta.get("externalIds"))["arxiv"]
    if not arxiv:
        return None
    import adoption_signals
    try:
        page = adoption_signals.hub(arxiv, models=False)
        stars = page.get("github_stars")
        if not isinstance(stars, int) and page.get("github_repo"):
            stars = adoption_signals.github(page["github_repo"]).get("stars")
    except Exception:  # noqa: BLE001
        return None
    return stars if isinstance(stars, int) else None


def _safe(lookup: Callable[[], Any], fallback: Any) -> Any:
    """지표 조회 하나를 통째로 감싼다. 조회 함수의 try 는 전송만 덮고 응답 해석은 덮지 않아, 모양이 틀린 JSON(문자열이 든 notes, 숫자가 든
    institutions)이 AttributeError 로 묶음 만들기를 멈췄다(Codex 검토 2026-12-09, 메모리 재현). 해석 실패는 그 칸만 모르는 값으로 둔다."""
    try:
        return lookup()
    except Exception:  # noqa: BLE001 — 지표 하나 때문에 회차를 멈추지 않는다
        return fallback


def _paper_facts(meta: dict, role: dict, deadline: float | None = None) -> dict:
    """표·저자 줄에 쓰는 사실(2026-12-09 최종 양식): 학회 연도·공식 코드 별 수·저자 소속. 설정 roles 의 venue·code·affil 은 사람이 확인한 값이라 먼저 쓴다.
    전부 실패해도 회차는 간다 — 모르는 칸은 '—'·연도 없음·괄호 없음. 묶음 마감(deadline)을 넘겼으면 바깥에 묻지 않고 설정 값만 쓴다 —
    캐시 적중 논문도 조회는 새로 하므로, 마감 뒤에 다섯 편을 차례로 물으면 셸 상한 3000초를 넘길 수 있었다(Codex 검토 2026-12-09, 가상 시계 재현).
    deadline 은 time.monotonic() 절대 시각 — 조회 하나를 시작하기 전마다 본다(마감 직전에 시작한 논문이 뒤 조회까지 잇던 것, Codex 2차 검토).
    조회 하나 안의 재시도(OpenAlex 429 대기)는 고정 상한이라 마감과 셸 상한 사이 600초 안에 든다."""
    def live() -> bool:
        return deadline is None or time.monotonic() <= deadline
    venue_label = role.get("venue") or (_safe(lambda: conference_venue(meta), None) if live() else None)
    stars, official = None, False
    if role.get("code") and live():
        import adoption_signals
        stars, official = _safe(lambda: adoption_signals.github(role["code"]).get("stars"), None), True
    if not isinstance(stars, int):
        stars, official = (_safe(lambda: code_stars(meta), None) if live() else None), False
    affil = list(role.get("affil") or []) or (_safe(lambda: affiliations(meta), []) if live() else [])
    return {"venue_label": venue_label if isinstance(venue_label, str) else None, "stars": stars if isinstance(stars, int) else None,
            "stars_official": official and isinstance(stars, int), "affil": [a for a in affil if isinstance(a, str) and a.strip()]}


# ── 묶음 만들기 ────────────────────────────────────────────────────────────────
MIN_ITEMS = 3              # 이보다 적게 모이면 보내지 않는다 — 반쪽 묶음을 리뷰 자료로 보내지 않는다


def _cached_page(path: Path, key: str, abstract: str, projects: list[str], sections: list[str] | None = None) -> dict | None:
    """저장된 정리를 지금 기준(모양·초록 근거·분량·열쇠)으로 다시 본다. 깨졌거나 낡으면 None — 그 논문만 다시 만든다."""
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(saved, dict) or saved.get("key") != key or check_page(saved.get("page"), abstract, projects, sections):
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
    cfg = with_project_status(cfg, log)            # ③ 을 고정 설명이 아니라 지금 과제 상태로(2026-12-15)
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
        return {"theme": theme["name"], "items": [], "dropped": dropped, "sources": sources, "short": len(chosen), "roles": {}}
    items = []
    limit = int(theme.get("papers") or cfg["papers_per_batch"])      # 회차마다 편수를 따로 둘 수 있다(메모리 7편, 2026-11-30 사용자 결정)
    roles = theme.get("roles") or {}

    def entry(pid: str, meta: dict) -> dict:
        return {"name": roles.get(pid, {}).get("name") or meta.get("title") or pid, "role": roles.get(pid, {}).get("role") or ""}

    for k, (pid, meta, venue) in enumerate(chosen):
        if len(items) >= limit:
            break
        # 회차 구성은 지금까지 실린 논문 + 남은 후보로 매번 다시 짠다 — 처음 구성을 고정하면 앞 논문이 빠졌을 때 뒤 논문의 '선행 연구 보완사항'이
        # 실리지도 않은 논문을 앞 논문으로 불렀고 순번도 문서와 달랐다(Codex 검토 2026-12-08, 합성 재현). 순번은 문서의 번호(실린 순서)와 같다.
        upcoming = [entry(p, m) for p, m, _v in chosen[k:k + limit - len(items)]]
        round_info = {"order": len(items) + 1, "papers": [entry(it["pid"], it["meta"]) for it in items] + upcoming}
        path = pages_dir / f"{pid}.json"
        sections = fetch_sections(meta, base, network=time.monotonic() - started <= deadline_s)
        key = cache_key(meta["abstract"], cfg, theme["name"], sections, round_info)
        page = _cached_page(path, key, meta["abstract"], projects, sections)
        if page is None:
            if time.monotonic() - started > deadline_s:
                dropped.append((meta["title"], "마감 — 다음 실행에서"))
                continue
            paper = {"title": meta["title"], "authors": _authors(meta), "venue": venue["shown"], "year": meta.get("year"),
                     "abstract": meta["abstract"], "sections": sections}
            try:
                page = write_page(paper, cfg, runner, theme["name"], deadline=started + deadline_s, round_info=round_info)
            except ReviewError as error:
                # 로그에는 오류 종류만 — 자세한 문제 목록은 모델에게만 갔다(과제 설명이 로그에 남지 않게, Codex 검토 2026-11-29)
                dropped.append((meta["title"], f"정리 실패({error.code})"))
                continue
            _write_json(path, {"key": key, "page": page})
        items.append({"pid": pid, "meta": meta, "venue": venue, "cocited": counts.get(pid, 0), "sources": sources, "page": page,
                      "keys": identity_keys(meta),
                      **_paper_facts(meta, roles.get(pid) or {}, deadline=started + deadline_s)})
    return {"theme": theme["name"], "items": items, "dropped": dropped, "sources": sources, "short": None, "roles": theme.get("roles") or {}}


# ── 한 편 리뷰 ────────────────────────────────────────────────────────────────
# 2026-12-13 사용자 결정: 격주 리뷰는 사용자가 직접 고른 논문 한 편이다(첫 편 DexGraspVLA). 다섯 편을 고르는 묶음은 사용자가 고를 논문을
# 찾을 때만 쓴다. 정리·검사·지표·한글 양식은 묶음과 같은 것을 쓰고, Ⅰ 절(선정 배경·흐름 표)만 뺀다.

def _cited_by(cache: dict[str, list], arxiv: str) -> int:
    """참고문헌 기록에서 그 arXiv 논문을 인용한 메일 논문 수 — 신원은 arXiv id 로만 맞춘다(S2 id 는 대체 경로에서 다를 수 있다)."""
    return sum(1 for refs in cache.values()
               if any(ids_of(((r or {}).get("citedPaper") or {}).get("externalIds"))["arxiv"] == arxiv for r in refs or []))


def single_review(arxiv: str, cfg: dict, base: Path, runner: Runner, today: date, log: Callable[[str], None] = print) -> dict:
    """한 편 리뷰의 묶음(items 1개). 서지는 S2 → OpenAlex(arXiv DOI 로 신원 확인) 순서, ③ 은 설정 review_projects 의 과제만(없으면 전부).
    입력 id 는 판 번호를 떼고 쓴다 — 2502.20900v2 로 부르면 참고문헌 쪽(판 번호 없음)과 맞지 않아 인용 0편으로 셌다(Codex 검토 2026-12-13)."""
    # 사람이 넣은 id 는 통째로 맞춰 본다 — 부분 일치(_arxiv_bare)면 '2502.209001'·'garbage2502.20900' 이 다른 논문으로 바뀌어 들어갔다(Codex 2차 검토)
    whole = re.fullmatch(r"(?:arxiv:)?(\d{4}\.\d{4,5})(?:v\d+)?", str(arxiv or "").strip(), re.IGNORECASE)
    if not whole:
        raise ReviewError("bad_arxiv_id", str(arxiv)[:40])
    arxiv, pid = whole.group(1), f"ARXIV:{whole.group(1)}"
    try:
        metas = _s2_meta([pid])
    except Exception:  # noqa: BLE001 — S2 가 막히면 OpenAlex 로
        metas = {}
    meta = next(iter(metas.values()), None)
    if not meta:
        meta = _openalex_meta(pid, "", {"arxiv": arxiv, "doi": None})
    elif not (meta.get("abstract") or "").strip():
        # S2 가 서지만 주고 초록을 비우는 일이 있다(출판사 요청) — 그때는 OpenAlex(같은 arXiv DOI)에서 초록만 채운다(Codex 검토 2026-12-13 재현).
        # 서지 전체를 바꾸면 S2 의 워크숍 게재처·인용 출처가 사라져 본 학회 등급이 붙을 수 있었다(Codex 2차 검토).
        alt = _openalex_meta(pid, "", {"arxiv": arxiv, "doi": None}) or {}
        meta = {**meta, "abstract": alt.get("abstract")}
    if not meta or not (meta.get("abstract") or "").strip():
        raise ReviewError("meta_unavailable", arxiv)
    wanted = cfg.get("review_projects") or [p["name"] for p in cfg["projects"]]
    one = with_project_status({**cfg, "projects": [p for p in cfg["projects"] if p["name"] in wanted]}, log)
    venue = resolve_venue(meta, cfg["jcr_q1"])
    sections = fetch_sections(meta, base)
    name = (meta.get("title") or arxiv).split(":")[0].strip()
    paper = {"title": meta["title"], "authors": _authors(meta), "venue": venue["shown"], "year": meta.get("year"),
             "abstract": meta["abstract"], "sections": sections}
    theme, round_info = cfg.get("review_theme") or "VLA·에이전트 스케줄링", {"order": 1, "papers": [{"name": name, "role": ""}]}
    # 묶음과 같은 저장 규칙 — 초록·과제 설명·프롬프트·목차가 같으면 저장한 정리를 쓴다(문구만 고쳐 문서를 다시 만들 때 모델을 또 부르지 않게)
    path = base / "pages" / f"single_{arxiv}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    key = cache_key(meta["abstract"], one, theme, sections, round_info)
    page = _cached_page(path, key, meta["abstract"], [p["name"] for p in one["projects"]], sections)
    if page is None:
        page = write_page(paper, one, runner, theme, round_info=round_info)
        _write_json(path, {"key": key, "page": page})
    try:
        cache = json.loads((base / "refs_cache.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        cache = {}
    ids = set(source_papers(storage.DB_PATH, cfg["source_profiles"], days=cfg["source_days"])) if cache else set()
    # 발송 표본이 비면 0편이다 — 그때 캐시 전체를 세면 표본 밖 옛 논문이 분모·분자로 들어갔다(Codex 검토 2026-12-13 재현)
    cache = {k: v for k, v in cache.items() if k in ids}
    item = {"pid": meta.get("paperId") or pid, "meta": meta, "venue": venue, "cocited": _cited_by(cache, arxiv), "sources": len(cache),
            "page": page, "keys": identity_keys(meta), **_paper_facts(meta, {})}
    review_labels = {p["name"]: p.get("label") or p["name"] for p in one["projects"]}
    log(f"  [핵심 논문] {name} 정리 완료 — 게재처 {venue['shown']}, 메일 논문 {item['sources']}편 중 {item['cocited']}편이 인용")
    return {"name": name, "arxiv": arxiv, "items": [item], "projects": one["projects"], "labels": review_labels}


def single_doc(review: dict, today: date) -> dict:
    """한 편 리뷰의 한글 문서 내용 — 묶음 문서에서 Ⅰ 절을 빼고(None) 제목·표 제목을 한 편에 맞춘다."""
    roles = {review["items"][0]["pid"]: {"name": review["name"], "role": ""}}
    # 과제 표시 이름(설정 projects.label, 예: '로봇 작업 스케줄링(VLA)') — 최종 양식의 ③ 머리와 같게. 빠지면 이름만 실렸다(2026-12-13 첫 문서).
    doc = hwp_doc(review["name"], review["items"], today, roles, ctx={"intro_lead": "", "areas": [], "theme_label": "", "lineage": DEFAULT_LINEAGE,
                                                                         "project_labels": review.get("labels") or {}})
    doc.update(title=f"핵심 논문 리뷰 — {review['name']}", selection_heading=None, intro_lead="", areas=[], intro=None, flow=None,
               overview_heading="논문 정보")
    return doc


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


_UNSAFE_NAME = re.compile(r'[\\/:*?"<>|]+')


HWP_FORMAT = "final-2026-12-09"   # hwp_doc 의 모양 버전 — 생성기(base_review_hwp)가 읽는 칸이 바뀌면 올린다


def save_hwp(base: Path, cfg: dict, slot: str, theme: str, doc: dict) -> dict:
    """회차 한글 문서를 outbox 에 만들고 설정의 `hwp_copy_dir`(바탕화면)에 복사한다(2026-12-08 사용자 결정 — 메일 + 바탕화면).
    실패해도 메일은 나간다(규칙 6). 복사 위치에 같은 이름이 있으면 덮어쓰지 않고 번호를 붙인다 — 사용자가 열어 고친 판일 수 있다."""
    if doc.get("format") != HWP_FORMAT:
        # 양식 이전에 저장한 회차 글은 지금 생성기가 읽는 칸이 없다 — KeyError 대신 이유를 남긴다(Codex 검토 2026-12-09)
        return {"status": "failed", "why": f"old_format:{doc.get('format') or 'page-v5'}"}
    return save_hwp_named(base, cfg, base / "outbox" / f"{slot}.hwpx", f"기초논문리뷰_{slot}_{_UNSAFE_NAME.sub('_', theme)}", doc)


def save_hwp_named(base: Path, cfg: dict, out: Path, stem: str, doc: dict) -> dict:
    """한글 문서를 out 에 만들고 설정의 hwp_copy_dir 에 stem 이름으로 복사한다(같은 이름이 있으면 번호를 붙인다 — 사용자가 고친 판일 수 있다).
    정기 회차(save_hwp)와 한 편 리뷰(--single)가 같이 쓴다."""
    try:
        import base_review_hwp
        base_review_hwp.build_hwpx(doc, out)
    except Exception as error:  # noqa: BLE001
        return {"status": "failed", "why": type(error).__name__}
    copy_dir = cfg.get("hwp_copy_dir")
    if not copy_dir:
        return {"status": "made", "path": str(out)}
    try:
        data, n = out.read_bytes(), 1
        while True:
            dest = Path(copy_dir) / (f"{stem}.hwpx" if n == 1 else f"{stem}_{n}.hwpx")
            try:
                with open(dest, "xb") as fh:       # 있는지 보고 복사하면 그 사이에 저장된 사용자 판을 덮는다 — 만들기 자체를 배타적으로(Codex 검토)
                    fh.write(data)
                break
            except FileExistsError:
                n += 1
    except Exception as error:  # noqa: BLE001 — 경로 문자열이 이상해도(ValueError 등) 메일 발송까지 가야 한다(규칙 6, Codex 검토)
        return {"status": "made_copy_failed", "path": str(out), "why": type(error).__name__}
    return {"status": "copied", "path": str(out), "copy": dest.name}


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
    if cfg.get("hold") is True:
        # 사람이 회차를 잠시 멈춘다 — 2026-12-13 사용자 결정으로 주제 방향이 VLA·에이전트 스케줄링으로 바뀌어, 옛 계획의 준비된 회차가
        # 다음 날 새벽에 나가지 않게 했다. 회차를 지우지 않으니 따라잡기 창(근무일 사흘) 안에 풀면 그 회차로 나간다. 참고문헌 수집은 계속한다.
        fetch_references(ids, base / "refs_cache.json", budget_s=DAILY_REF_BUDGET_S)
        return {"status": "held", "slot": slot.isoformat()}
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
        if isinstance(mail.get("hwp_doc"), dict) and not (base / "outbox" / f"{slot.isoformat()}.hwpx").exists():
            # 첫 실행에서 한글 문서만 실패했으면 다음 실행에서 저장한 글로 다시 만든다 — 그대로 두면 회차 문서가 영영 안 생겼다(Codex 검토)
            hwp = save_hwp(base, cfg, slot.isoformat(), mail.get("theme") or "", mail["hwp_doc"])
            print(f"    - 한글 문서(다시): {json.dumps(hwp, ensure_ascii=False)}")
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
        round_no = len({r.get("slot") for r in rows if r.get("event") == "batch"}) + 1
        ctx = doc_context(cfg, theme_id)
        text, body = render(batch["theme"], batch["items"], today, batch.get("roles"), round_no, ctx)
        # 한글 문서의 내용도 같이 저장한다 — 다시 만들 때(`--hwp`) 서지·정리를 다시 받지 않고 보낸 메일과 같은 글로 만든다.
        mail = {"subject": f"[VLA·에이전트 핵심 논문] {batch['theme']} · {today.isoformat()}", "text": text, "html": body,
                "theme": batch["theme"], "count": len(batch["items"]),
                "hwp_doc": hwp_doc(batch["theme"], batch["items"], today, batch.get("roles"), round_no, ctx)}
        outbox.parent.mkdir(parents=True, exist_ok=True)
        _write_json(outbox, mail)
        _append(base, {"event": "batch", "slot": slot.isoformat(), "theme_id": theme_id,
                       "papers": [it["meta"]["paperId"] for it in batch["items"]],
                       "keys": sorted({k for it in batch["items"] for k in it["keys"]}), "made_on": today.isoformat()})
        rows = ledger(base)
        hwp = save_hwp(base, cfg, slot.isoformat(), mail["theme"], mail["hwp_doc"])
        print(f"    - 한글 문서: {json.dumps(hwp, ensure_ascii=False)}")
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


def _single_main(arxiv: str, base: Path) -> int:
    """--single 한 번 — 정리·검사 → HTML·글·JSON·한글 문서를 data/base_review/single/ 에, 한글 문서는 바탕화면에도 둔다(발송 없음)."""
    import work_calendar
    cfg = load_config(base)
    today = work_calendar.today()
    review = single_review(arxiv, cfg, base, HeadlessRunner(), today, log=lambda *_: None)   # 완료 줄은 저장이 끝난 뒤 하나만
    out_dir = base / "single"
    out_dir.mkdir(exist_ok=True)
    # 이름은 80자까지 — 날짜·arXiv id·'.json.tmp' 를 붙여도 파일 이름 상한(255바이트)을 안 넘게(Codex 2차 검토: 긴 제목이 id 를 붙인 뒤 넘쳤다)
    shown = f"{today.isoformat()}_{_UNSAFE_NAME.sub('_', review['name'])[:80].strip()}"
    # 작업 폴더 이름엔 arXiv id 를 넣는다 — 같은 날 'Survey: A'·'Survey: B' 가 둘 다 'Survey' 로 줄어 서로 덮어썼다(Codex 검토 2026-12-13).
    # 바탕화면 이름은 사람이 읽는 이름 그대로 두고, 겹치면 save_hwp_named 가 번호를 붙인다.
    stem = f"{shown}_{review['arxiv']}"
    roles = {review["items"][0]["pid"]: {"name": review["name"], "role": ""}}
    text, body = render(review["name"], review["items"], today, roles)
    (out_dir / f"{stem}.html").write_text("<!doctype html><meta charset='utf-8'><body style='background:#F7F9FA;padding:16px;'>" + body
                                          + "</body>", encoding="utf-8")
    (out_dir / f"{stem}.txt").write_text(text, encoding="utf-8")
    doc = single_doc(review, today)
    _write_json(out_dir / f"{stem}.json", {"name": review["name"], "arxiv": review["arxiv"], "doc": doc})
    made = save_hwp_named(base, cfg, out_dir / f"{stem}.hwpx", f"핵심논문리뷰_{shown}", doc)
    if made["status"] in ("failed", "made_copy_failed"):
        # 한 편 리뷰의 결과물은 바탕화면 문서다 — 복사가 안 됐으면 실패로 알린다(정기 회차와 달리 뒤에 이어질 발송이 없다)
        print(f"  [핵심 논문] 실패: {made['status']} {made.get('why', '')}".rstrip())
        return 1
    item = review["items"][0]
    print(f"  [핵심 논문] {review['name']} — 게재처 {item['venue']['shown']}, 메일 논문 {item['sources']}편 중 {item['cocited']}편이 인용, "
          f"{json.dumps(made, ensure_ascii=False)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="VLA·에이전트 핵심 논문 리뷰")
    # 실행 모드는 하나만 — --single 과 --due 를 같이 주면 '발송 없음' 이라던 --single 이 정기 회차를 먼저 보냈다(Codex 검토 2026-12-13)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sample", metavar="THEME", help="주제 하나로 견본을 만든다(발송 없음)")
    parser.add_argument("--out", type=Path, help="견본 HTML 저장 위치")
    parser.add_argument("--no-fetch-refs", action="store_true", help="참고문헌을 새로 받지 않고 저장분만 쓴다")
    mode.add_argument("--due", action="store_true", help="오늘이 발송 회차면 보낸다(아침 체인용, 실패해도 0)")
    mode.add_argument("--hwp", metavar="SLOT", help="보낸 회차(YYYY-MM-DD)의 한글 문서를 저장한 글로 다시 만든다")
    mode.add_argument("--single", metavar="ARXIV_ID", help="사용자가 고른 논문 한 편의 리뷰 문서를 만든다(발송 없음, 바탕화면 복사)")
    args = parser.parse_args(argv)
    base = default_base()
    if args.hwp:
        cfg = load_config(base)
        try:
            mail = json.loads((base / "outbox" / f"{args.hwp}.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            print(f"  [기초 논문] {args.hwp} 회차의 저장된 글이 없음")
            return 1
        if not isinstance(mail.get("hwp_doc"), dict):
            print(f"  [기초 논문] {args.hwp} 회차는 한글 문서 양식 이전(page-v5 전)에 보낸 회차라 다시 만들 수 없음")
            return 1
        made = save_hwp(base, cfg, args.hwp, mail.get("theme") or "", mail["hwp_doc"])
        print(f"  [기초 논문] {json.dumps(made, ensure_ascii=False)}")
        return 1 if made["status"] == "failed" else 0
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
    if args.single is not None:
        # 설정 읽기부터 저장까지 실패는 한 줄과 1 로 — traceback 으로 빠지지 않게(Codex 검토 2026-12-13)
        try:
            return _single_main(args.single, base)
        except ReviewError as error:
            print(f"  [핵심 논문] 실패: {error.code}")
        except Exception as error:      # noqa: BLE001
            print(f"  [핵심 논문] 실패: {type(error).__name__}")
        return 1
    cfg = load_config(base)
    if args.sample:
        import work_calendar
        today = work_calendar.today()
        batch = build_batch(args.sample, cfg, base, db_path=storage.DB_PATH, runner=HeadlessRunner(), today=today,
                            fetch_refs=not args.no_fetch_refs)
        ctx = doc_context(cfg, args.sample)
        text, body = render(batch["theme"], batch["items"], today, batch.get("roles"), ctx=ctx)
        out = args.out or base / f"sample_{args.sample}_{today.isoformat()}.html"
        if out.suffix.lower() in (".hwpx", ".txt"):
            out = out.with_suffix(".html")        # 한글 문서·평문과 같은 경로에 HTML 을 덮어쓰지 않게
        try:
            import base_review_hwp
            base_review_hwp.build_hwpx(hwp_doc(batch["theme"], batch["items"], today, batch.get("roles"), ctx=ctx), out.with_suffix(".hwpx"))
        except Exception as error:  # noqa: BLE001 — 견본 HTML 은 남긴다
            print(f"  [기초 논문] 견본 한글 문서 실패: {type(error).__name__}")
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
