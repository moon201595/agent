"""⑨ 배달 — "이번 주 인기 논문" 칸과 주간 점검(2026-12-29 사용자 확정). Hugging Face Papers 최근 7일의 upvote 상위를 Python 이 직접 받는다.

왜 따로 두나: 에이전트 관련 인기 논문 24편 가운데 24편이 검색에 들어왔는데 핵심 논문으로 실린 것은 2편이었다(12/22~12/28). 검색이 아니라 순위에서 밀린
것이라 핵심 5편의 순위 정책은 두고 칸을 따로 만든다. 정찰 지시문을 분야 동향 위주로 바꾼 시험은 upvote 3~17 논문만 찾았다(§309) — 모델에게 찾게 하지 않는다.

- 선정: 핵심 키워드 일치 **또는** 제목의 분야 용어. 키워드만 요구하면 upvote 237·222 논문이 빠졌다. 로봇 논문은 로봇 메일에만 싣는다.
- upvote 는 관심도다. 순위(`profile_scoring.rank_key`)나 가중치에 넣지 않는다.
- 한 줄 설명은 구독 CLI 가 초록만 보고 쓰고, 초록에 없는 숫자가 있으면 버린다. 못 쓰면 제목만 싣는다. 받기부터 실패하면 칸이 없다(규칙 6).
- 실은 논문은 `<data>/mail_brief/hot/<프로필>.json` 에 남겨 다시 싣지 않는다. DB 표를 늘릴 만큼의 자료가 아니다.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import profile_scoring
import research_profile

API = "https://huggingface.co/api/daily_papers"
NAME = "이번 주 인기 논문"
WINDOW_DAYS = 7
MIN_UPVOTES = 20
PER_MAIL = 2
FETCH_BUDGET_S = 60.0
MAX_BYTES = 5_000_000
LINE_BUDGET_S = 150.0
LINE_CHARS = 180
MAX_BRIEF_ITEMS = 8                 # 주간 관리에 넘기는 미수집·키워드 불일치 논문
MISSED = ("not_retrieved", "no_core_hit")
NOT_JUDGED = ("not_yet_evaluable", "before_monitoring")
# 위에 있는 프로필이 먼저 가져간다. 여기 없는 프로필에는 칸이 없다.
FIELDS = {"team_robot": re.compile(r"\brobot|embodied|humanoid|vision-language-action|\bVLAs?\b", re.I),
          "team_agent": re.compile(r"\bagent(?:s|ic)?\b", re.I)}
_ID_RE = re.compile(r"\d{4}\.\d{4,5}")
_CACHE: dict[str, list[dict]] = {}     # 한 실행에서 두 프로필과 주간 관리가 같은 목록을 쓴다


# ── 받기 ──────────────────────────────────────────────────────────────────────────────
def _get(day: str, timeout: float) -> list:
    """하루치 목록. 크기나 시간 상한을 넘으면 버린다. httpx 의 timeout 은 조각 사이만 재므로 조금씩 끊어 보내는 응답은 따로 잰다(Codex 검토). 테스트는 conftest 가 막는다."""
    import httpx
    start = time.monotonic()
    with httpx.stream("GET", API, params={"date": day, "limit": 100}, timeout=timeout, headers={"User-Agent": "paper-harness/1.0"}) as resp:
        resp.raise_for_status()
        body = b""
        for part in resp.iter_bytes():
            body += part
            if len(body) > MAX_BYTES:
                raise ValueError("응답이 너무 큼")
            if time.monotonic() - start > timeout:
                raise TimeoutError("응답이 너무 느림")
    rows = json.loads(body)
    if not isinstance(rows, list):
        raise ValueError("목록이 아님")
    return rows


def _published(value: object) -> str:
    """공개 시각. 자정은 날짜만 아는 값이라 그날 끝으로 본다 — 검색한 날 나온 논문을 놓친 것으로 세지 않게."""
    text = str(value or "")[:32]
    return text[:10] + "T23:59:59+00:00" if re.fullmatch(r"\d{4}-\d\d-\d\d(?:T00:00:00(?:\.0+)?(?:Z|\+00:00))?", text) else text


def _clean(row: object, day: str) -> dict | None:
    """외부 응답 → 쓰는 필드만. 모양이 틀린 항목은 버린다."""
    p = row.get("paper") if isinstance(row, dict) else None
    if not isinstance(p, dict) or not _ID_RE.fullmatch(str(p.get("id") or "")):
        return None
    title, abstract, votes = p.get("title"), p.get("summary"), p.get("upvotes")
    if not isinstance(title, str) or not title.strip() or not isinstance(abstract, str) or type(votes) is not int:
        return None
    repo = p.get("githubRepo")
    out = {"arxiv_id": p["id"], "title": " ".join(title.split())[:300], "abstract": " ".join(abstract.split())[:6000], "upvotes": votes, "day": day,
           "published": _published(p.get("publishedAt")), "repo": repo if isinstance(repo, str) else None}
    try:                                                    # 짝 없는 서로게이트 하나가 메일 인코딩과 브리프 해시를 통째로 실패시킨다(Codex 검토)
        json.dumps(out, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:
        return None
    return out


def _within(work, seconds: float):
    """절대 시간 상한. 조각을 받을 때만 시계를 보면 15초 제한이 28초가 된다(Codex 검토). 넘기면 버리고 간다 — 남은 스레드는 `_get` 의 상한에서 끝난다."""
    box: dict = {}

    def run() -> None:
        try:
            box["value"] = work()
        except Exception as error:  # noqa: BLE001
            box["error"] = error
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError("시간 상한")
    if "error" in box:
        raise box["error"]
    return box["value"]


def fetch(now: datetime) -> list[dict]:
    """최근 7일 목록, upvote 순. 날짜 하나가 실패하면 나머지로 간다. 날짜는 UTC — KST 새벽의 '오늘'은 아직 없는 날이라 400 이 온다."""
    today = now.astimezone(timezone.utc).date()
    if today.isoformat() in _CACHE:
        return _CACHE[today.isoformat()]
    deadline, got, failed = time.monotonic() + FETCH_BUDGET_S, {}, 0
    for k in range(WINDOW_DAYS):
        day, left = (today - timedelta(days=k)).isoformat(), deadline - time.monotonic()
        if left <= 1:
            failed += 1
            continue
        try:
            limit = min(15.0, left)
            rows = _within(lambda: _get(day, limit), limit)
        except Exception:  # noqa: BLE001
            failed += 1
            continue
        for paper in filter(None, (_clean(r, day) for r in rows)):
            got.setdefault(paper["arxiv_id"], paper)
    if failed:
        print(f"  [인기 논문] {WINDOW_DAYS}일 중 {failed}일 받기 실패")
    out = sorted(got.values(), key=lambda p: (-p["upvotes"], p["arxiv_id"]))
    _CACHE[today.isoformat()] = out                        # 전부 실패한 날도 남긴다 — 다음 프로필이 같은 60초를 또 쓰지 않게
    return out


# ── 고르기 ────────────────────────────────────────────────────────────────────────────
def in_field(db: Path, profile_id: str, papers: list[dict]) -> list[dict]:
    """이 프로필 몫의 인기 논문. 두 메일에 같은 논문이 겹치지 않게 `FIELDS` 순서로 하나에만 준다."""
    if profile_id not in FIELDS:
        return []
    core = {}
    for pid in FIELDS:
        profile = research_profile.get_profile(db, pid)
        core[pid] = list(profile["core_topics"]) if profile else []
    out = []
    for p in papers:
        if p["upvotes"] < MIN_UPVOTES:
            continue
        text = f"{p['title']}. {p['abstract']}"
        for pid, field in FIELDS.items():
            hits = [k for k in core[pid] if profile_scoring.mentions(k, text)]
            if hits or field.search(p["title"]):
                if pid == profile_id:
                    out.append({**p, "hits": hits})
                break
    return out


def judged(db: Path, profile_id: str, now: datetime) -> list[dict]:
    """이 프로필 몫 전부에 우리 검색의 단계(`external_scout.gap_stage`)를 붙인다."""
    import external_scout
    return [{**p, "stage": external_scout.gap_stage(db, profile_id, {"arxiv_id": p["arxiv_id"], "title": p["title"],
             "official": {"title": p["title"], "published": p["published"]}}, now)[0]} for p in in_field(db, profile_id, fetch(now))]


def _state(base: Path, profile_id: str) -> Path:
    return base / "hot" / f"{profile_id}.json"


def shown(base: Path, profile_id: str) -> dict[str, str]:
    try:
        data = json.loads(_state(base, profile_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_shown(base: Path, profile_id: str, items: list[dict], day: str) -> None:
    """메일이 실제로 나간 뒤에만 부른다 — 못 보낸 날의 논문은 다음 메일에 다시 후보가 된다."""
    path = _state(base, profile_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {**shown(base, profile_id), **{p["arxiv_id"]: day for p in items}}
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    temp.replace(path)


def same_paper(paper: dict) -> set[str]:
    """신원 비교용 이름들. DOI 로 들어온 논문은 arXiv 번호가 없어 제목도 본다."""
    import external_scout
    return {str(paper.get("arxiv_id") or "") or "-", "title:" + external_scout._norm_title(str(paper.get("title") or ""))} - {"-", "title:"}


def pick(rows: list[dict], used: set[str], today: list[set[str]] = ()) -> list[dict]:
    """upvote 순 두 편. 핵심 논문으로 보낸 것, 이 칸에 실었던 것, 오늘 메일에 있는 것은 뺀다. 모자라면 모자란 대로 싣는다."""
    import external_scout
    return [p for p in rows if p["stage"] != "already_captured" and p["arxiv_id"] not in used
            and not any(external_scout.same_work(same_paper(p), t) for t in today)][:PER_MAIL]


# ── 한 줄 설명 ────────────────────────────────────────────────────────────────────────
# 부호는 바로 앞이 글자·숫자가 아닐 때만 부호다("GPT-4"·"3-5" 는 아니다). 한글과 "=" 뒤는 부호다("정확도+5%", "score=-3.5%")
_NUM_RE = re.compile(r"(?:(?<![A-Za-z0-9.%)\]}])([+\-−]))?(\d{1,3}(?:,\d{3})+(?:\.\d+)?(?!\d)|\d+(?:\.\d+)?)")
# 설명에서 이 단위가 붙은 숫자는 초록에서도 같은 뜻의 단위가 붙어 있어야 한다. 개·건·편처럼 세는 말은 보지 않는다.
_UNITS = {"%p": r"%\s?-?points?|percent(?:age)?[\s-]points?|points?\b|pp\b|%p", "%": r"%(?!\s?-?p)|percent(?!age|[\s-]point)", "ms": r"ms\b|milliseconds?", "배": r"x\b|×|times|-?\s?fold",
          "초": r"s\b|secs?\b|seconds?", "분": r"min\b|mins\b|minutes?", "시간": r"h\b|hrs?\b|hours?", "GB": r"GB", "MB": r"MB"}
# 영문 단위 뒤의 한글 조사("10ms로")에서는 \b 가 서지 않는다. "5분류"·"3배치"는 단위가 아니다
_UNIT_RE = re.compile(r"\s*(%p|%|ms(?![A-Za-z])|배(?![치포경열])|초|분(?=\s|$|[간에을이만로당,.)·~]|마다|부터|까지|짜리|가량)|시간|GB|MB)")
# "7.3 to 26.1%", "5, 10, and 20 ms" 처럼 단위가 끝에만 붙은 나열도 같은 단위다
_LIST = r"(?:\s*(?:,\s*(?:and\s|or\s)?|to\s|and\s|or\s|–|-|~|/)\s*[+\-−]?\d[\d.,]*(?<![.,]))*"


def _numbers(text: str) -> list[tuple[str, str, str]]:
    """[(부호, 쉼표 없는 숫자, 뒤에 이어지는 글)]. 천 단위 쉼표만 숫자의 일부로 본다 — "[10,20]" 은 두 숫자다."""
    return [((m[1] or "").replace("−", "-"), m[2].replace(",", ""), text[m.end():m.end() + 60]) for m in _NUM_RE.finditer(text)]


def _number_errors(text: str, source: str) -> list[str]:
    """부호와 단위는 초록의 **한 숫자**가 함께 맞춰야 한다 — "latency -5 ms, score +5%" 에서 "-5%" 를 짜 맞추지 못하게."""
    known, out = _numbers(source), []
    for sign, number, after in _numbers(text):
        same = [(s, rest) for s, n, rest in known if n == number]
        if not same:
            out.append(f"초록에 없는 숫자 {number}")
            continue
        same = [(s, rest) for s, rest in same if not sign or s == sign]
        if not same:
            out.append(f"초록과 다른 부호 {sign}{number}")
            continue
        unit = _UNIT_RE.match(after)
        if unit and not any(re.match(rf"[\\$]*{_LIST}[\\$\s-]*(?:{_UNITS[unit[1]]})", rest, re.I) for _, rest in same):
            out.append(f"초록과 다른 단위 {sign}{number}{unit[1]}")
    return out


def line_errors(text: str, paper: dict) -> list[str]:
    """설명 하나의 어긋난 점. 숫자는 초록·제목에 있어야 하고 부호와 단위도 맞아야 한다."""
    import lang_guard
    source = f"{paper['title']} {paper['abstract']}"
    out = _number_errors(text, source)
    if not re.search(r"[가-힣]", text):
        out.append("한국어 없음")
    if len(text) > LINE_CHARS:
        out.append(f"{LINE_CHARS}자 넘음")
    if re.search(r"(?:다|(?<![결포])함|됨|[었았했]음)\s*(?:\.|$)", text):
        out.append("명사로 끝나지 않음")
    try:
        lang_guard.require_korean(text, source, "인기 논문 설명")
    except lang_guard.NonKoreanOutput:
        out.append("한국어 아닌 글자")
    return out


def write_lines(papers: list[dict], deadline: float) -> dict[str, str]:
    """{arxiv_id: 설명}. 규칙에 어긋난 편은 한 번 다시 쓰게 하고 그래도 어긋나면 뺀다."""
    import brief_cards as C
    by_id = {p["arxiv_id"]: p for p in papers}

    def check(raw: dict) -> tuple[dict[str, str], list[str]]:
        good, errors = {}, []
        rows = raw.get("lines")
        for row in rows if isinstance(rows, list) else []:
            aid, text = (row.get("id"), row.get("text")) if isinstance(row, dict) else (None, None)
            if aid not in by_id or not isinstance(text, str):
                continue
            text = " ".join(text.split()).rstrip(".")
            wrong = line_errors(text, by_id[aid])
            errors += [f"{aid}: {w}" for w in wrong]
            if not wrong:
                good[aid] = text
        errors += [f"{aid}: 설명 없음" for aid in by_id if aid not in good and not any(x.startswith(aid) for x in errors)]
        return good, errors
    data = {"papers": [{"id": p["arxiv_id"], "title": p["title"], "abstract": p["abstract"]} for p in papers]}
    prompt = (C.PROMPTS / "hot_papers_v1.md").read_text(encoding="utf-8")
    _raw, (good, _errors) = C.ask_twice(prompt, data, C.obj(lines=C.arr(C.obj(id=C.S, text=C.S), PER_MAIL)), check, deadline)
    return good


# ── 메일 자료 ─────────────────────────────────────────────────────────────────────────
def build(db: Path, profile_id: str, result: dict, now: datetime, base: Path, weekly: bool = False) -> dict | None:
    """메일 한 통의 자료. 네트워크와 모델을 쓴다 — 이벤트 루프 밖(스레드)에서 부른다. 실을 것이 없으면 None."""
    rows = judged(db, profile_id, now)
    today = [same_paper(p) for p in list(result.get("papers") or []) + list(result.get("title_only_papers") or [])]
    items = pick(rows, set(shown(base, profile_id)), today)
    if items:
        try:
            lines = write_lines(items, time.monotonic() + LINE_BUDGET_S)
        except Exception as error:  # noqa: BLE001
            print(f"  [인기 논문] 설명 실패(제목만): {type(error).__name__}")
            lines = {}
        items = [{**p, "line": lines.get(p["arxiv_id"], "")} for p in items]
    out = {"items": items, "check": summary(rows) if weekly else None}
    print(f"  [인기 논문] 분야 {len(rows)}편, 게재 {len(items)}편, 설명 {sum(bool(p['line']) for p in items)}편")
    return out if items or out["check"] else None


def summary(rows: list[dict]) -> dict | None:
    """주간 점검의 셈. 검색할 기회가 없었던 논문은 놓친 것으로 세지 않는다."""
    seen = [p for p in rows if p["stage"] not in NOT_JUDGED]
    if not seen:
        return None
    got = [p for p in seen if p["stage"] != "not_retrieved"]
    hit = [p for p in got if p["stage"] not in ("no_core_hit", "excluded")]
    return {"total": len(seen), "retrieved": len(got), "core_hit": len(hit), "delivered": sum(p["stage"] == "already_captured" for p in seen),
            "skipped": len(rows) - len(seen),
            "missed": [{k: p[k] for k in ("arxiv_id", "title", "upvotes", "stage")} for p in seen if p["stage"] != "already_captured"]}


def for_brief(db: Path, profile_id: str, now: datetime) -> list[dict]:
    """주간 관리의 외부 근거(E)로 넘길 논문 — 검색이 못 가져왔거나 **지금** 키워드에도 안 걸리는 것만. 실패하면 빈 목록."""
    if profile_id not in FIELDS:
        return []
    try:
        return [p for p in judged(db, profile_id, now) if p["stage"] in MISSED and not p["hits"]][:MAX_BRIEF_ITEMS]
    except Exception as error:  # noqa: BLE001
        print(f"  [인기 논문] 주간 근거 생략: {type(error).__name__}")
        return []


# ── 그리기 ────────────────────────────────────────────────────────────────────────────
LINE_EDGE = "#8FB3D6"
NOTE = "초록 기반 모델 요약, upvote는 관심도이며 성능·품질의 근거 아님"


def _link(paper: dict) -> str:
    return f"https://arxiv.org/abs/{paper['arxiv_id']}"


def teaser(hot: dict | None) -> str:
    """메일 첫 화면의 안내. 칸은 긴 카드 다섯 장 아래라 여기 없으면 못 보고 지나간다."""
    from mail_brief import INK, NAVY, e
    items = (hot or {}).get("items") or []
    if not items:
        return ""
    rows = "".join(f'<li>{e(p["title"].split(":")[0])} <b>upvote {p["upvotes"]}</b></li>' for p in items)
    return (f'<div style="background:#FFF;border:1px solid {LINE_EDGE};color:{INK};padding:10px 16px;margin:0 0 26px;">'
            f'<a href="#hot" style="color:{NAVY};font-weight:700;font-size:18px;">{NAME} {len(items)}편</a><ul style="margin:4px 0 0;padding-left:20px;">{rows}</ul></div>')


def section(hot: dict | None) -> str:
    """제목 줄만 하늘색, 내용은 흰색, upvote 는 남색 사각형(2026-12-29 사용자 확정 — 주황·노랑은 쓰지 않는다)."""
    import link_policy
    from mail_brief import ACC, EDGE, INK, NAVY, SKY, SUB, _md, e, url_attr
    items = (hot or {}).get("items") or []
    if not items:
        return ""
    rows = ""
    for k, p in enumerate(items):
        top = f"border-top:1px solid {EDGE};" if k else ""
        repo = link_policy.safe_link(p["repo"]) if p.get("repo") else None
        meta = f'{_md(p["day"])} 등록' + (f' · <a href="{url_attr(repo)}" style="color:{ACC};">코드 저장소</a>' if repo else "")
        line = f'<div style="margin-top:4px;">{e(p["line"])}</div>' if p.get("line") else ""
        rows += (f'<tr valign="top"><td width="76" style="{top}padding:14px 0 14px 16px;"><div style="background:{NAVY};color:#FFFFFF;text-align:center;padding:8px 2px;">'
                 f'<div style="font-size:24px;font-weight:700;line-height:1.2;">{p["upvotes"]}</div><div style="font-size:14px;line-height:1.3;">upvote</div></div></td>'
                 f'<td style="{top}padding:14px 16px;color:{INK};"><div style="font-size:18px;font-weight:700;line-height:1.45;"><a href="{url_attr(_link(p))}" style="color:{ACC};">{e(p["title"])}</a></div>'
                 f'{line}<div style="color:{SUB};font-size:15px;margin-top:2px;">{meta}</div></td></tr>')
    return (f'<div id="hot" style="background:#FFF;border:1px solid {LINE_EDGE};margin:0 0 18px;"><div style="background:{SKY};color:{NAVY};padding:12px 16px;">'
            f'<span style="font-size:22px;font-weight:700;">{NAME}</span> <span style="font-size:15px;color:{SUB};">Hugging Face Papers 최근 {WINDOW_DAYS}일 upvote 상위</span></div>'
            f'<table role="presentation" cellpadding="0" cellspacing="0" width="100%" bgcolor="#FFFFFF" style="border-collapse:collapse;font-size:16px;">{rows}</table>'
            f'<div style="color:{SUB};font-size:15px;padding:0 16px 12px;">{NOTE}</div></div>')


def plain(hot: dict | None) -> str:
    """메일의 평문 파트에만 붙인다. 저장 평문에는 넣지 않는다 — `saved_digest` 가 그 글자를 되읽는다."""
    items = (hot or {}).get("items") or []
    if not items:
        return ""
    out = [f"■ {NAME} (Hugging Face Papers 최근 {WINDOW_DAYS}일 upvote 상위)"]
    for p in items:
        out += [f"- {p['title']} (upvote {p['upvotes']})"] + ([f"  {p['line']}"] if p.get("line") else []) + [f"  {_link(p)}"]
    return "\n".join(out + [NOTE])
