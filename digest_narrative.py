"""⑨ 배달 — 옛 메일 양식의 동향 서술과 연구 동향 상자. 네트워크·LLM·DB 미사용.

2026-12-31 `digest.py` 에서 갈라 나왔다(본문 그대로). `digest_base` 만 import 한다.
"""

from __future__ import annotations

import re

import mail_layout
import research_profile
import title_ko
from digest_base import (
    _ACCENT, _ACCENT_DARK, _block, _esc, _guide_html, _HEADING_ORNAMENT_RE, _INK, _MUTED, _PAPER_BG, paper_link, _plain, readable_narrative,
    _SIDE_GUIDE,
)


RESEARCH_TRENDS_HEADING = "연구 동향 (최근 3주)"
_TREND_STAT_RE = re.compile(r"(\d+)일 · 논문 (\d+)편 · (\d{2}/\d{2}) ~ (\d{2}/\d{2})")


def _md(day: str) -> str:
    return f"{day[5:7]}/{day[8:10]}"


def research_trends_lines(trends: list[dict]) -> list[str]:
    """연구 동향 절의 평문(저장되는 모양). 2026-10-22 사용자: "연구 동향과 오늘의 연구 흐름을 딱딱 보여주는 게 맞다".
    며칠·몇 편·날짜·경과는 `trend_chains` 가 센 값이고, 제목·본문만 모델 글이다(없으면 경과만 남는다)."""
    if not trends:
        return []
    lines = ["", "─" * 62, f"■ {RESEARCH_TRENDS_HEADING}", ""]
    for t in trends:
        lines.append(f"   ▸ {t['title']}")
        lines.append(f"     {t['days']}일 · 논문 {t['papers']}편 · {_md(t['first'])} ~ {_md(t['last'])}")
        lines += [f"     {p}" for p in (t.get("body") or "").split("\n") if p.strip()]
        lines.append("     경과: " + " → ".join(f"{_md(day)} {name}" for day, name in t["steps"]))
        lines.append("")
    return lines


def research_trends_html(lines: list[str]) -> str:
    """저장 평문 줄 → HTML. 새 메일도 형식 수정본도 이 함수 하나로 그린다(두 판이 갈라지지 않게)."""
    items: list[dict] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("─"):
            continue
        if line.startswith("▸ "):
            items.append({"title": line[2:], "stat": "", "body": [], "steps": ""})
        elif items and not items[-1]["stat"] and _TREND_STAT_RE.fullmatch(line):
            items[-1]["stat"] = line
        elif items and line.startswith("경과: "):
            items[-1]["steps"] = line[len("경과: "):]
        elif items:
            items[-1]["body"].append(line)
    out = ""
    for it in items:
        body = "".join(f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:15px;line-height:1.7;'
                       f'text-indent:1em;margin:6px 0;">{_esc(p)}</div>' for p in it["body"])
        out += (f'<div style="background-color:{_PAPER_BG};margin:0 0 18px;">'
                f'<div style="background-color:{_PAPER_BG};color:{_ACCENT};font-size:15px;font-weight:700;margin:4px 0 2px;">{_esc(it["title"])}</div>'
                f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;margin:0 0 6px;">{_esc(it["stat"])}</div>'
                f'{body}'
                + (f'<div style="background-color:#F3F6F8;color:{_MUTED};font-size:12.5px;line-height:1.6;border-radius:6px;'
                   f'padding:6px 10px;margin:8px 0 0;">경과 · {_esc(it["steps"])}</div>' if it["steps"] else "")
                + '</div>')
    return _block(out) if out else ""


_TREND_KEYWORDS_SHOWN = 12


def _trend_line(scan_result: dict) -> str:
    """상위 몇 편이 아니라 **후보 전체**에서 어떤 주제가 몇 편이었는지.

    "이번 주 무엇이 늘었나"는 상위 5편만 봐서는 알 수 없는데, 그 질문에는
    LLM 없이 셈만으로 답할 수 있다(CLAUDE.md 7). 실제로 이 값은
    profile_scoring.score_and_rank 가 top_k 로 자르기 전에 세어 둔 것이다.
    """
    counts = scan_result.get("core_hit_counts") or {}
    if not counts:
        return ""
    top = list(counts.items())[:_TREND_KEYWORDS_SHOWN]
    return " · ".join(f"{kw} {n}" for kw, n in top)


def _filtered_line(scan_result: dict) -> str:
    """이번 실행에서 무엇이 걸러졌는지. 겹치는 창을 다시 조회하게 되면서
    (§8-26) "이미 보낸 논문"이 새로운 항목으로 생겼다 — 조용히 빼면 후보
    수가 왜 줄었는지 설명이 안 된다."""
    parts = []
    deferred = scan_result.get("deferred_count", 0)
    if deferred:
        # 이건 "걸러졌다"가 아니라 "아직 안 했다"이므로 표현을 구분한다 —
        # 내일 후보에 다시 올라와 그때 제대로 실린다(§8-14, §8-26).
        parts.append(f"시간 예산으로 내일로 미룸 {deferred}건")
    seen = scan_result.get("already_seen_count", 0)
    if seen:
        parts.append(f"이미 보낸 논문 {seen}건")
    excluded = scan_result.get("excluded_count", 0)
    if excluded:
        # 제목 규칙도 이 합계에 들어가므로 제외어만 센 것처럼 보이지 않게 밝힌다(2026-10-06).
        parts.append(f"제외 규칙 {excluded}건(제외어·비연구 제목)")
    unmatched = scan_result.get("unmatched_count", 0)
    if unmatched:
        parts.append(f"조건 불일치 {unmatched}건")
    return ", ".join(parts)


# ---------------------------------------------------------------- 서술이 부른 논문
#
# 2026-09-07 §8-68 에서 "그 밖에 걸린 논문" 목록을 뺐다. 그 논문들은 여전히
# `title_only_papers` 로 서술 입력에 들어가고, 실제로 09-06 서술은 각주에
# 있던 ZETA·HINT·RoboTok 을 **이름으로** 불렀다. 그런데 목록이 없으니
# **읽는 사람이 그 논문에 갈 방법이 사라졌다** — 내가 목록을 빼면서 만든
# 결함이다.
#
# 되살리는 건 목록이 아니라 **링크**다. 서술이 부른 것만 붙인다. 판정은
# 문자열 대조이고(규칙 7 이 허용하는 위조 불가능한 대조) LLM 을 다시 부르지
# 않는다. 부르지 않은 논문은 안 붙는다 — 목록을 뺀 이유가 그대로 유지된다.

# 제목 앞머리의 약칭(예: "ZETA: Zero-shot ..." 의 ZETA). 서술은 보통 이걸로
# 논문을 부른다. 두 글자 이하는 흔한 단어와 부딪히므로 안 쓴다.
_ACRONYM_RE = re.compile(r"^([A-Za-z][A-Za-z0-9\-]{2,19})\s*[:：]")


def _mention_keys(title: str) -> list[str]:
    """이 논문을 서술에서 찾을 때 쓸 열쇠들. 긴 것부터."""
    title = (title or "").strip()
    if not title:
        return []
    keys = [title]
    head = title.split(":")[0].split("：")[0].strip()
    # 콜론 앞이 여러 낱말이면 그 구절도 열쇠다 — 프롬프트가 "제목 앞부분을
    # 그대로 인용"하라고 하므로 서술이 `Deep Microcompression은…` 처럼 쓴다.
    # 짧은 구절은 흔한 말과 부딪히므로 12자 이상·2낱말 이상만 받는다.
    if head != title and len(head) >= 12 and len(head.split()) >= 2:
        keys.append(head)
    m = _ACRONYM_RE.match(title)
    if m:
        token = m.group(1)
        # **대문자 두 개 이상**이어야 약칭으로 본다(2026-09-08 정정).
        # 그전엔 "하나라도"였는데 그러면 `Towards: Better Detection` 의
        # "Towards" 가 통과해 평범한 문장의 "Towards efficient inference" 에
        # `(논문 1)` 이 붙었다 — 외부 검토가 재현했다. 주석은 막는다고
        # 말하고 있었지만 코드가 안 막고 있었다.
        if sum(1 for c in token if c.isupper()) >= 2:
            keys.append(token)
    return keys


def _is_mentioned(title: str, narrative_text: str) -> bool:
    """서술이 이 논문을 이름으로 불렀는가. 순수 문자열 대조."""
    if not narrative_text:
        return False
    for key in _mention_keys(title):
        if len(key) > 24:
            # 제목 전체는 서술에 그대로 나오는 일이 드물지만, 나오면 확실하다.
            if key.lower() in narrative_text.lower():
                return True
            continue
        # 약칭은 단어 경계로 본다. 대소문자를 구분한다 — 'HINT' 와 'hint' 는
        # 다른 것이고, 구분을 풀면 평범한 문장이 논문 이름으로 오인된다.
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])", narrative_text):
            return True
    return False


def mentioned_papers(scan_result: dict) -> list[dict]:
    """서술이 이름으로 부른 논문 중 **본문에 상자가 없는 것**.

    내용 자리에 실린 논문(`papers`)은 이미 번호·제목·링크를 갖고 있으므로
    여기 또 넣지 않는다. 목록에서 빠진 `title_only_papers` 만 대상이다.
    """
    story = scan_result.get("narrative")
    if not story:
        return []
    text = story[0] if isinstance(story, (tuple, list)) else str(story)
    # 2026-09-17: 키는 research_profile.paper_key 하나 — 상위 논문이 본문 처리 뒤 `pdf-` 합성 ID 를 달아도 DOI 로 같은 논문임을 안다.
    shown_ids = {research_profile.paper_key(p) for p in (scan_result.get("papers") or [])}
    out = []
    for paper in scan_result.get("title_only_papers") or []:
        key = research_profile.paper_key(paper)
        if key in shown_ids:
            continue
        if _is_mentioned(paper.get("title") or "", text):
            out.append(paper)
            shown_ids.add(key)
    return out


def _narrative_section(scan_result: dict) -> list[str]:
    """오늘의 동향 서술. 셈 절과 **섞지 않고** 라벨을 붙인다.

    2026-09-04: 그전까지 "동향" 절은 키워드 빈도표 한 줄이었다
    (`quantization 22 · vision-language-action 16 · …`). 무엇이 몇 편인지는
    알려주지만 무엇이 어디로 가는지는 못 말한다 — 사용자 지적("논문 제목에
    별표만 친 게 왜 동향이야?")이 정확했다.

    숫자는 위 빈도표가 정확히 갖고 있고, 여기는 글이다. 둘을 한 문단에 섞으면
    어디까지가 측정이고 어디부터가 해석인지 구분이 안 된다(§8-23·24·33).
    """
    story = scan_result.get("narrative")
    if not story:
        return []
    text, ungrounded = story
    # 머리말 두 줄(출처 라벨 · "기간 비교 없는 수집 표본…")은 2026-09-20 사용자 요청으로 뺐다.
    # 매일 같은 문장이 글 앞을 막아 정작 동향이 두 줄 아래에서 시작했다. 라벨 계산(`narrative_source_label`)
    # 과 감사 결과는 그대로 돌고 `narrative_store` 에 남는다 — 화면에서 안 보일 뿐 기록은 있다.
    # 절 이름은 "동향"이 아니라 "연구 흐름"(2026-10-01) — 하루 표본의 공통축이지 기간 비교가 아니다. 증감은 주간 브리프의 몫.
    lines = ["", "─" * 62, "■ 오늘의 연구 흐름", ""]
    # 서술이 부른 논문 뒤에 `(논문 3)` 을 붙인다 — "이 정리가 어디서 왔나"를
    # 읽는 사람이 바로 알 수 있게(2026-09-08 사용자 요청).
    text = annotate_numbers(reflow_branch_lists(normalise_interpretation_marks(text)), numbered_mentions(scan_result), len(scan_result.get("papers") or []))
    # 갈래 목록은 제목으로만 이뤄져 있어 실제로 읽기 어려운 자리다 — 한국어 제목을 처음 부른 자리에만 붙인다.
    text = title_ko.annotate(text, list(scan_result.get("papers") or [])
                             + list(scan_result.get("title_only_papers") or []))
    # 근거 ID 경고는 2026-09-20 사용자 요청으로 뺐다 — 거의 매일 떠서 경고로서 힘이 없었다.
    # `citation_audit` 은 그대로 재서 `narrative_store.audit_json` 에 남는다.
    # **"원문에 없는 숫자" 경고는 그대로 둔다** — 그건 지어낸 값이라 성격이 다르다(규칙 7).
    for ln in text.strip().splitlines():
        flat = _plain(ln)
        if not flat:
            continue
        # 갈래 아래 한국어 제목 줄은 더 들여쓴다 — 제목에 딸린 것이지 새 항목이 아니다.
        lines.append(f"        {flat[len(title_ko.CONT):].strip()}" if flat.startswith(title_ko.CONT)
                     else f"   {flat}")
    if ungrounded:
        lines.append(f"   ⚠ 원문에 없는 숫자가 섞여 있다: {', '.join(ungrounded)} — 믿지 말 것")

    named = mentioned_papers(scan_result)
    if named:
        lines += ["", "   ▸ 위에서 이름으로 부른 논문"]
        for paper in named:
            url = paper_link(paper)
            title = (paper.get("title") or "").strip()
            # HTML 판과 같은 판정을 쓴다(2026-09-20 Codex 검토 #6) — 약칭으로만 부른 각주 논문은
            # 이 목록이 번역을 볼 유일한 자리인데 평문에만 빠져 있었다. §8-70 과 같은 병이다.
            korean = title_ko.label(paper)
            lines.append(f"      · {title}" + (f" ({korean})" if korean else "")
                         + (f" — {url}" if url else ""))
    return lines


# 동향 서술의 소제목. 2026-10-01 story-v2 부터는 `trend_report.render_story` 가 **Python 으로** 쓴다 —
# 고정 소제목 셋과 흐름 소제목(`■ 1. 흐름 이름`). 앞의 네 개는 v1(모델이 직접 쓰던 고정 네 절)이고,
# 지난 글을 다시 그릴 일이 남아 있어 지우지 않는다. 앞의 장식을 떼고 **문자열 대조**만 하므로 판정이 아니다(규칙 7).
_NARRATIVE_HEADINGS = frozenset({
    "오늘 눈에 띄는 것", "갈래", "우리 분야와 만나는 지점", "아직 밖에 있지만 넘어올 것",
    "오늘의 요점", "오늘의 한 줄", "우리 연구에서 볼 것", "주변 신호",      # "오늘의 한 줄" 은 2026-10-06 이전 글
})
_LEAD_HEADINGS = frozenset({"오늘 눈에 띄는 것", "오늘의 한 줄", "오늘의 요점"})     # 결론 문단 — 청록 왼쪽 줄 상자에 담는다
# 흐름 소제목은 이름이 매일 달라 문구로 못 찾는다. **■ 로 시작하고 번호가 붙은 줄**만 — 본문의 "1. …" 목록과 가른다.
_THREAD_HEADING_RE = re.compile(r"^■\s*[1-9]\.\s+\S")


def _is_narrative_heading(line: str) -> bool:
    stripped = line.strip()
    return _HEADING_ORNAMENT_RE.sub("", stripped) in _NARRATIVE_HEADINGS or bool(_THREAD_HEADING_RE.match(stripped))


# ---------------------------------------------------------------- 가독성 보조 (2026-09-08)
#
# 사용자 요청 다섯 가지를 한 곳에 모은다. 전부 **문자열 대조**이고 무엇이 좋은
# 논문인가 같은 판단을 하지 않는다(규칙 7). LLM 을 다시 부르지도 않는다.
#
# 실물 메일을 보고 나온 요청이라 근거가 분명하다 — 서술이 "첫째/둘째/셋째"로
# 갈래를 나누는데 그 표시가 본문과 같은 굵기라 갈래가 안 보였고, 편수 증감이
# `(0→6, +6)` 처럼 숫자로만 있어 늘었는지 줄었는지 눈으로 안 잡혔다.

# 서술이 갈래를 여는 말.
#
# **2026-09-08 실측으로 넓혔다.** 처음엔 "첫째|둘째|셋째"만 잡았는데, 같은
# 프롬프트로 만든 두 글을 재보니 하나는 "첫 번째는"으로 썼고 다른 하나는
# 아예 안 썼다 — 이 규칙이 실제 출력에서 **한 번도 발화하지 않았다.**
# 프롬프트로 "첫째,"를 쓰라고 지시하되(형식은 그쪽에서 강제한다) 받는 쪽은
# 변이를 견디게 넓힌다. 모델이 지시를 지키는지에 표시가 의존하면 안 된다
# — `_plain()` 이 마크다운을 지우는 것과 같은 이유다.
_ENUM_RE = re.compile(
    r"^(첫\s*째|둘\s*째|셋\s*째|넷\s*째|다섯\s*째|여섯\s*째|일곱\s*째"
    r"|첫\s?번째|두\s?번째|세\s?번째|네\s?번째|다섯\s?번째|여섯\s?번째|일곱\s?번째)"
    r"([,.·:]?)")

# 편수 증감. **`(3→5, +2)` 형태 안에서만** 잡는다. `[+-]\d+` 를 통째로 잡으면
# 서술에 나오는 지수 표기(`10^-3`)나 하이픈 붙은 이름까지 물들인다 —
# 색이 뜻을 잃는다.
# 뒤에 숫자·소수점·지수가 이어지면 그건 증감이 아니다(`+2e-3` 의 `+2`).
_DELTA_RE = re.compile(r"(→\s*\d+,\s*)([+\-−]\d+)(?![\d.eE])")

_UP_COLOR = "#0B7A3B"     # 늘어난 것
_DOWN_COLOR = "#B00020"   # 줄어든 것


def _emphasise_enum(escaped: str) -> str:
    """이스케이프된 본문에서 '첫째,' 같은 갈래 표시를 굵게."""
    return _ENUM_RE.sub(lambda m: f"<strong>{m.group(1)}{m.group(2)}</strong>", escaped)


def _colour_delta(escaped: str) -> str:
    """`+2` 는 초록, `-3` 은 빨강. 숫자를 바꾸지 않고 색만 입힌다."""
    def paint(m):
        head, token = m.group(1), m.group(2)
        # `(1→1, +0)` 은 **변화 없음**이다. 초록으로 칠하면 늘어난 것처럼 보인다.
        if token.lstrip("+-−") == "0":
            return m.group(0)
        colour = _DOWN_COLOR if token[0] in "-−" else _UP_COLOR
        return f'{head}<span style="color:{colour};font-weight:600;">{token}</span>'
    return _DELTA_RE.sub(paint, escaped)


def _emphasise_label(escaped: str) -> str:
    """`출처 : ...`, `엔진 : ...` 처럼 앞에 라벨이 붙은 줄은 라벨만 굵게."""
    # 갈래 표시로 시작하는 줄은 라벨이 아니다 — `첫째, 압축 : …` 을 라벨로
    # 보면 `<strong>첫째, 압축</strong>` 이 돼 설명까지 굵어진다(외부 검토).
    if _ENUM_RE.match(escaped):
        return escaped
    # 머리 길이 상한 12 → 20(2026-09-14 사용자 요청): "비교 구간(KST)"·"지난주엔 있었으나 이번주
    # 없음" 같은 주간 리뷰 라벨이 12자를 넘어 굵어지지 않았다. 구분자는 여전히 ` : `(앞뒤 공백)
    # 하나다 — 서술 속 논문 제목 "HINT: …" 은 콜론 앞 공백이 없어 라벨로 오인되지 않는다.
    head, sep, rest = escaped.partition(" : ")
    if sep and len(head) <= 20 and head.strip():
        return f"<strong>{head}</strong>{sep}{rest}"
    return escaped


def numbered_mentions(scan_result: dict) -> list[tuple[str, int]]:
    """서술이 부른 이름 → 메일에 실린 논문 번호. 긴 이름부터 본다.

    "이 동향 정리가 어디서 왔나"를 읽는 사람이 바로 알 수 있게 하려는 것이다
    (2026-09-08 사용자 요청). 판정은 §8-68 고침과 **같은 함수**(_mention_keys)를
    쓴다 — 두 곳이 다른 규칙으로 논문을 찾으면 한쪽만 맞는 일이 생긴다.
    """
    owners: dict[str, set[int]] = {}
    for i, paper in enumerate(scan_result.get("papers") or [], start=1):
        for key in _mention_keys(paper.get("title") or ""):
            owners.setdefault(key, set()).add(i)
    # **두 논문이 같은 이름을 쓰면 그 이름은 버린다**(2026-09-08). 등장 순서를
    # 논문 식별 근거로 삼으면 첫 번째 언급에 1번, 두 번째에 2번이 붙는데
    # 그건 근거 없는 배정이다 — 모르면 안 붙이는 쪽이 맞다.
    out = [(k, next(iter(v))) for k, v in owners.items() if len(v) == 1]
    return sorted(out, key=lambda kv: -len(kv[0]))


_CITE = r"\[P\d+:[^\]]+\]"
_BRANCH_TAIL_RE = re.compile(r"\s*(?:등의?\s*)?논문(?:이|들이|은|들은|도)?\s*(?:이에|여기에|이|여기)\s*(?:해당한다|속한다|묶인다|들어간다|포함된다)[.。]?\s*$")


def reflow_branch_lists(text: str) -> str:
    """갈래 문단 안에 "제목 [P1:A], 제목 [P4:A, P4:R] 논문이 이에 해당한다" 처럼 **문장 속에 나열된
    논문**을 설명 문장 + "- 제목 [근거]" 줄로 푼다(2026-09-12 사용자 요청: 문장 속 나열은 읽기 어렵다).
    프롬프트도 그렇게 쓰라고 하지만 모델이 지시를 지키는지에 형식이 의존하면 안 된다 — 받는
    쪽에서 결정적으로 푼다. 근거 ID 가 둘 이상 문장 안에 있을 때만 건드리고, 못 풀면 그대로 둔다."""
    out: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        first = re.search(_CITE, stripped)
        if not stripped or stripped.startswith(("■", "-", "•")) or not first:
            out.append(line); continue
        # 첫 근거 ID 가 있는 자리에서 그 제목의 시작을 찾는다: 직전 문장 끝(". ") 다음부터.
        # (항목이 둘 이상이어야 푼다 — 아래 len(items) 검사. 근거 수 선검사는 그와 겹쳐 뺐다.)
        head_end = stripped.rfind(". ", 0, first.start())
        if head_end < 0:
            out.append(line); continue
        lead, rest = stripped[:head_end + 1], stripped[head_end + 2:]
        rest = _BRANCH_TAIL_RE.sub("", rest).strip()
        items = [it.strip(" ,") for it in re.split(r"(?<=\])\s*,\s*", rest) if it.strip(" ,")]
        if len(items) < 2 or not all(re.search(_CITE + r"$", it) for it in items):
            out.append(line); continue
        indent = line[:len(line) - len(line.lstrip())]
        out.append(indent + lead)
        out.extend(f"{indent}- {it}" for it in items)
    return "\n".join(out)


# "~므로 해석이다" — 모델이 '해석' 표시를 서술어로 써서 문장이 안 된다("범위를 넘어서므로
# 해석이다", "달성될 수 있으므로 해석이다"; 2026-09-12 사용자 지적, 프롬프트로 두 번 막았는데도
# 나왔다). 한국어 활용을 되돌릴 수는 없으니 **자주 나오는 꼴만** 문장으로 고치고 "(해석)" 을 붙인다.
_INTERP_FIXES = [
    (re.compile(r"범위를 넘어서므로 해석이다"), "범위를 넘어선다 (해석)"),
    (re.compile(r"(있|없)으므로 해석이다"), r"\1다 (해석)"),
    (re.compile(r"이므로 해석이다"), "이다 (해석)"),
    (re.compile(r"하므로 해석이다"), "한다 (해석)"),
    (re.compile(r"므로 해석이다"), "므로, 이는 해석이다"),   # 그 밖의 활용 — 최소한 문장은 되게
]


def normalise_interpretation_marks(text: str) -> str:
    for pat, rep in _INTERP_FIXES:
        text = pat.sub(rep, text)
    return text


def annotate_numbers(text: str, mentions: list[tuple[str, int]], total: int | None = None) -> str:
    """서술 안에서 부른 논문 뒤에 `(요약 논문 3/6)` 을 붙인다. 원문을 안 지운다.

    "논문 3" 만으로는 아래 요약 목록의 3번째라는 걸 모른다(2026-09-12 사용자 지적) —
    "요약 논문 3/6" 으로 어디의 몇 번째인지 적는다. total 이 없으면 "요약 논문 3".
    한 번 붙은 이름은 다시 안 붙인다 — 같은 논문이 문단마다 나오면 번호가
    도배된다. 이미 번호가 붙은 자리는 건너뛴다.
    """
    if not text or not mentions:
        return text
    done: set[int] = set()
    taken: list[tuple[int, int]] = []     # 이미 어떤 논문이 차지한 구간
    inserts: list[tuple[int, int]] = []
    for key, num in mentions:             # 긴 이름부터 — 긴 쪽이 구간을 먼저 잡는다
        if num in done or len(key) < 3:
            continue
        pattern = (re.escape(key) if len(key) > 24
                   else rf"(?<![A-Za-z0-9]){re.escape(key)}(?![A-Za-z0-9])")
        flags = re.IGNORECASE if len(key) > 24 else 0
        for m in re.finditer(pattern + r"(?!\s*\((?:요약 )?논문)", text, flags):
            # **이미 잡힌 구간 안이면 건너뛴다**(2026-09-08). 안 그러면
            # `HINT++: Better` 안의 `HINT` 가 다른 논문으로 잡혀
            # `HINT (논문 1)++: Better (논문 2)` 가 된다 — 외부 검토가 재현했다.
            if any(m.start() < e and m.end() > s for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            inserts.append((m.end(), num))
            done.add(num)
            break
    for pos, num in sorted(inserts, reverse=True):   # 뒤에서부터 넣어야 위치가 안 밀린다
        label = f"요약 논문 {num}/{total}" if total else f"요약 논문 {num}"
        text = f"{text[:pos]} ({label}){text[pos:]}"
    return text


def narrative_source_label(scan_result: dict) -> str:
    """**메일에는 2026-09-20 부터 안 찍는다**(사용자 요청 — 매일 같은 문장이 글 앞을 막았다).
    무엇을 보고 썼는지는 계속 계산하고 `narrative_store` 가 보관한다. 다시 화면에 붙일 때 이 함수를 쓴다.

    서술이 **무엇을 보고 쓴 것인지** 한 줄로. 라벨이 입력과 어긋나면 규칙 8 위반이다.

    2026-09-08 이전에는 언제나 "제목·초록만 보고 쓴 것"이었다. 이제 내용 자리
    논문에 한해 원문 요약의 결과 절까지 넣으므로(§8-73), **실제로 몇 편에
    붙었는지**를 세어 말한다. 0 편이면 예전 문장 그대로다 — 요약이 없는 날에
    "요약까지 봤다"고 하면 그게 거짓말이다.
    """
    n = int(scan_result.get("narrative_summaries") or 0)
    base = ("LLM 이 제목·초록만 보고 쓴 것." if n <= 0
            else f"LLM 이 제목·초록과, 그중 {n}편은 원문 요약의 결과까지 보고 쓴 것.")
    # 2026-09-18·19: 서술 입력이 넓어졌다. 라벨이 입력과 어긋나면 규칙 8 위반이라 실제로 들어간 것만 적는다.
    extra = []
    past_days = int(scan_result.get("narrative_past_days") or 0)
    if past_days:
        extra.append(f"지난 {past_days}일 동향 정리")
    # 주간 운영 표는 2026-09-19 오후에 서술 입력에서 뺐다 — 라벨이 "봤다"고 말하면 거짓이 된다(규칙 8).
    if extra:
        base += f" 여기에 {' · '.join(extra)}를 함께 봤다."
    return base


def _narrative_line_html(line: str) -> str:
    """서술 한 줄을 HTML 로. 소제목이면 굵게 키우고 위에 여백을 준다.

    2026-09-07 사용자 지적: 소제목이 본문과 같은 크기·굵기라 네 절이 한 덩어리로
    보였다. 글의 뼈대가 안 보이면 "그래서 무슨 일이 벌어지나"를 훑을 수가 없다.
    """
    text = _plain(line)
    if text.startswith("↳ 지난 관측 ") or re.match(r"↳ \d{4}-\d{2}-\d{2} 메일", text):
        return (f'<div style="background-color:#F3F6F8;color:{_MUTED};font-size:13px;'
                f'padding:8px 10px;margin:6px 0 10px;border-radius:6px;line-height:1.6;">{_esc(text)}</div>')
    # **정규화한 뒤 판정한다**(2026-09-08 정정). 원래 줄로 보면 `**갈래**` 가
    # 화면엔 "갈래"로 나오는데 소제목 강조만 빠졌다 — 주간 렌더러는 정규화
    # 뒤에 보고 있어 같은 글이 두 곳에서 다르게 보였다.
    # 갈래 목록 아래 한국어 제목 줄 — 제목보다 한 단계 작고 흐리게, 더 들여쓴다.
    if text.startswith(title_ko.CONT):
        return (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:13px;'
                f'margin:0 0 6px 32px;line-height:1.5;">{_esc(text[len(title_ko.CONT):].strip())}</div>')
    if _is_narrative_heading(text):
        # 2026-09-30 시안: 장식(■)을 떼고 청록 소제목으로. 판정은 여전히 장식을 뗀 문구 대조다(위 _NARRATIVE_HEADINGS).
        return (f'<div style="background-color:{_PAPER_BG};color:{_ACCENT};font-size:15px;'
                f'font-weight:700;margin:18px 0 6px;">{_esc(_HEADING_ORNAMENT_RE.sub("", text))}</div>')
    # 갈래의 논문 목록 — "- 제목 [P3:A]" 한 줄에 하나(2026-09-12). 들여쓰고 글머리를 단다.
    if re.match(r"^[-•]\s+", text):
        return (f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:15px;'
                f'margin:3px 0 3px 18px;line-height:1.6;">• {_esc(re.sub(r"^[-•]\s+", "", text))}</div>')
    # 같은 줄에 나열된 갈래도 문단으로 분리해 항목 사이 한 줄 여백을 둔다.
    parts = re.split(r"(?<=[.!?。])\s+(?=(?:첫|둘|셋|넷|다섯|여섯|일곱)\s*째|(?:첫|두|세|네)\s*번째)", text)
    # 본문 문단은 논문처럼 첫 줄을 들여쓴다(2026-10-22 사용자 요청 — 쉬운 말로 길어진 흐름에서 문단 경계가 보이게).
    return "".join(
        f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:15px;text-indent:1em;'
        f'margin:{"14px" if _ENUM_RE.match(part) else "6px"} 0;line-height:1.7;">'
        f'{_emphasise_enum(_esc(part))}</div>' for part in parts)


# 옆 칸 두 절의 안내 문장(2026-10-12 사용자 지적: "보여주기만 하지 말고 알아먹을 수 있게"). HTML 을 그릴 때 소제목 아래 붙인다 —
# 저장 서술(평문)에는 넣지 않는다. 형식 수정본도 같은 함수로 그리므로 아침 메일과 같다.
NARRATIVE_GUIDES = {
    "주변 신호": _SIDE_GUIDE,
}


def _narrative_boxes_html(text: str, papers: list[dict] | None = None) -> str:
    """Python 소제목으로만 칸을 나눈다. 짧은 절 두 개만 짝짓고 옛 자유 글은 넓게 남긴다."""
    text = readable_narrative(text)
    blocks: list[tuple[str, list[str]]] = []
    for line in text.strip().splitlines():
        if not _plain(line):
            continue
        if _is_narrative_heading(_plain(line)):
            blocks.append((line, []))
        else:
            if not blocks:
                blocks.append(("", []))
            blocks[-1][1].append(line)

    def line_html(line: str) -> str:
        html = _narrative_line_html(line)
        if _is_narrative_heading(_plain(line)):
            html = html.replace("margin:18px 0 6px", "margin:0 0 10px")
        # 목록에 이미 나온 제목을 링크로 만든다. 논문 이름을 따로 반복할 필요가 없어진다.
        links: dict[str, str] = {}
        for paper in sorted(papers or [], key=lambda p: len(p.get("title") or ""), reverse=True):
            title, url = (paper.get("title") or "").strip(), paper.get("link") or paper_link(paper)
            if title and url and title in _plain(line):
                links.setdefault(_esc(title), url)
        if links:
            pattern = re.compile('|'.join(re.escape(label) for label in links))
            # 한 줄의 제목을 모두 링크로 만든다. 태그/속성이나 이미 붙인 링크는 재치환하지 않는다.
            chunks = re.split(r'(<[^>]+>)', html)
            html = ''.join(chunk if index % 2 else pattern.sub(
                lambda m: f'<a href="{_esc(links[m[0]])}" style="color:{_ACCENT_DARK};text-decoration:none;">{m[0]}</a>', chunk)
                for index, chunk in enumerate(chunks))
        return re.sub(r"\[P\d+:(?:[ART]|S\d+)\]",
                      lambda m: f'<span style="color:{_MUTED};font-size:11.5px;white-space:nowrap;">{m[0]}</span>', html)

    out: list[str] = []
    pending: list[str] = []
    pending_kind = ""

    def flush() -> None:
        if pending:
            out.append(mail_layout.columns(pending.copy()))
            pending.clear()

    for heading, lines in blocks:
        plain = _plain(heading)
        label = _HEADING_ORNAMENT_RE.sub("", plain)
        content = (line_html(heading) if heading else "")
        if label in NARRATIVE_GUIDES:
            content += _guide_html(NARRATIVE_GUIDES[label], "0 0 8px")
        body = ''.join(line_html(line) for line in lines)
        if label in _LEAD_HEADINGS:
            body = (f'<div style="border-left:3px solid {_ACCENT};padding:6px 0 6px 14px;'
                    f'margin:6px 0;">{body}</div>')
        content += body
        kind = "thread" if _THREAD_HEADING_RE.match(plain) else "aside" if label in {"우리 연구에서 볼 것", "주변 신호"} else "wide"
        # 제목과 번역 목록도 폭을 차지한다. 긴 절은 두 칸에 억지로 넣지 않는다.
        short = sum(len(_plain(line)) for line in lines) <= 900
        if kind == "wide" or not short:
            flush()
            out.append(mail_layout.columns([content]))
            pending_kind = ""
        else:
            if pending_kind != kind:
                flush()
            pending_kind = kind
            pending.append(content)
            if len(pending) == 2:
                flush()
    flush()
    return ''.join(out)
