"""⑨ 기초 논문 리뷰 — 게재처 이름을 2024 한국정보과학회 우수학술대회 등급(최우수 S·우수 A)에 맞춘다. 결정적 규칙, 네트워크·LLM 미사용.

2026-11-26 사용자 전달: 기초 논문은 "JCR Q1 급" 으로. JCR 은 학술지 지표라 학회 논문에는 없고, 에이전트 베이스 논문은 대부분 학회 논문이다
(시범 후보 61편 중 학술지 8편, PROGRESS §281). 국내 컴퓨터 분야에서 학회 수준을 가르는 공식 목록이 정보과학회 목록이라 그걸 쓴다.
원문은 `reference/kiise_2024_venues.json`(216개, PDF 글자 추출). 목록에 없으면 None — 등급을 지어내지 않는다(규칙 7).

맞추는 순서: ① 약칭 정확 일치(S2 의 다른 이름에 NeurIPS·ICLR 같은 약칭이 있다) ② 정규화한 정식 이름이 같거나 목록 이름이 후보로 끝남(세 낱말 이상).
워크숍·데모·학생·동반 행사는 본 학회 등급을 받지 않는다. Findings 는 본 학회(S)가 아니라 Findings 행(A)으로만 간다.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

REFERENCE = Path(__file__).resolve().parent / "reference" / "kiise_2024_venues.json"
LIST_NAME = "정보과학회 2024"
GRADE_LABEL = {"S": "최우수(S)", "A": "우수(A)"}

# 약칭이 바뀌었거나 흔히 다르게 쓰는 것만 — 목록에 없는 학회를 여기서 만들지 않는다.
_ALIASES = {"nips": "NeurIPS", "esec/fse": "FSE", "esec fse": "FSE", "the web conference": "WWW", "www": "WWW",
            "robotics: science and systems": "RSS",
            "advances in neural information processing systems": "NeurIPS"}   # NeurIPS 공식 논문집 이름(SWE-agent 가 이 이름으로 왔다, 2026-11-29)
# 같은 약칭이 두 분야에 있다(FSE: 소프트웨어 공학 S·암호 A). 약칭만으로는 고르지 않고 정식 이름으로 가른다.
_SIDE_EVENTS = re.compile(r"\b(workshops?|demo(nstration)?s?|student|companion|tutorials?|doctoral|posters? session)\b", re.I)
# AAAI 는 학회 이름 자체라 지우지 않는다 — 지웠더니 ECAI(European Conference on AI)가 AAAI(S)로 잡혔다(2026-11-29 실측).
_PUBLISHER = re.compile(r"\b(ieee/cvf|ieee/acm|ieee/rsj|ieee/ifip|acm/ieee|acm sig\w+|ieee|acm|siam|usenix)\b", re.I)


def norm(name: str) -> str:
    return _norm(name)


def _norm(name: str) -> str:
    text = name.lower().replace("&amp;", "&")
    text = re.sub(r"\bproceedings of\b|\bthe\b|\bannual\b|\b(19|20)\d{2}\b|\b\d+(st|nd|rd|th)\b", " ", text)
    text = _PUBLISHER.sub(" ", text)
    text = re.sub(r"(?<=[a-z])-(?=[a-z])", "", text)        # multi-agent = multiagent
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return " ".join(text.split())


@lru_cache(maxsize=1)
def rows() -> tuple[dict, ...]:
    return tuple(json.loads(REFERENCE.read_text(encoding="utf-8"))["rows"])


def _findings(name: str) -> dict | None:
    low = name.lower()
    for row in rows():
        if row["abbr"].endswith(" Findings") and re.search(rf"\b{re.escape(row['abbr'].split()[0].lower())}\b", low):
            return row
    return None


def is_side_event(name: str) -> bool:
    return bool(_SIDE_EVENTS.search(name or ""))


def match(names: list[str | None]) -> dict | None:
    """게재처 이름 후보들(S2 venue·정식 이름·다른 이름, OpenAlex 출처) 중 하나라도 목록 행에 맞으면 그 행. 맞는 게 없으면 None."""
    cleaned = [n.strip() for n in names if isinstance(n, str) and n.strip()]
    if any(_SIDE_EVENTS.search(n) for n in cleaned):
        return None
    for n in cleaned:
        if "findings" in n.lower():
            return _findings(n)
    by_abbr: dict[str, list[dict]] = {}
    for row in rows():
        by_abbr.setdefault(row["abbr"].lower(), []).append(row)
    for n in cleaned:
        key = _ALIASES.get(n.lower(), n).lower()
        found = by_abbr.get(key) or []
        if len(found) == 1:
            return found[0]
    for n in cleaned:
        cand = _norm(n)
        if len(cand.split()) < 3:
            continue
        exact = [row for row in rows() if _norm(row["name"]) == cand]
        if exact:
            return exact[0] if len({r["code"] for r in exact}) == 1 else None
        # 목록 이름이 후보로 끝날 때만(S2 의 줄인 이름 "Neural Information Processing Systems"). 반대 방향은 안 본다 — 다른 학회 이름 끝이
        # 목록 이름과 겹쳐 잘못 잡힌다. 끝이 맞는 행이 둘 이상이면(예: "Conference on Artificial Intelligence" → AAAI·IJCAI) 고르지 않는다(Codex 검토 2026-11-29).
        tail = [row for row in rows() if _norm(row["name"]).endswith(" " + cand)]
        if len(tail) == 1:
            return tail[0]
    return None


def label(row: dict | None) -> str:
    """메일 머리 표기. 목록 밖이면 그렇게 쓴다 — 빈칸으로 두면 확인 안 한 것과 구별이 안 된다."""
    if not row:
        return f"{LIST_NAME} 목록 밖"
    return f"{LIST_NAME} {GRADE_LABEL[row['grade']]}"
