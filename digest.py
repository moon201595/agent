"""digest.py — Fast Layer 다이제스트 생성 (설계 문서 §6).

LLM을 쓰지 않는다 — profile_scoring이 이미 계산해둔 core_hits/domain_hits/
venue_hit로 "왜 이 논문이 걸렸는지"를 결정론적으로 설명하고, 초록은 그대로
발췌해서 보여준다. "요약"이 아니라 "발췌"라고 정직하게 표시한다 — LLM
초록 요약은 아직 안 붙였다(붙이려면 이 함수의 발췌 자리만 LLM 호출로
바꾸면 되게 분리해뒀다). 지금은 API 호출 없이 다이제스트 생성 전체가
도는지부터 확인하는 게 우선이라 미룬다(2026-08-24, "GPU/API 얘기로 옆길로
새지 말고 전체 흐름부터" 지적과 같은 이유).

⑥ 원칙과의 관계: 이 다이제스트는 ⑥ 사람 승인을 대신하지 않는다 — "이런
논문이 나왔다"는 알림일 뿐이고 검증 전이라는 걸 항상 명시한다(설계 문서
§5-1: "발견은 빠르게, 검증은 필요한 것부터 깊게").

M2(2026-08-28): M1이 Deep Layer(④⑤⑦)를 붙이면서 이제 논문마다 실제
검증·재현 결과가 DB에 생긴다. 그 상태를 항목마다 라벨로 붙인다 —
"[미검증·초록 기반]"만 있던 다이제스트가 "검증·재현 상태가 달린
다이제스트"가 된다. 여기서도 LLM은 안 쓴다: DB SELECT 와 마커 파일
존재 확인뿐이고, 이 모듈은 아무것도 쓰지 않는다(읽기 전용).

**재현 상태(2026-09-10 개정)**: 다이제스트는 생성 시점의 DB 상태를 그대로 보여준다. 처음엔
T+1 지연 보고(기다리지 않고 "실행중"으로 내보냄)였으나 2026-09-10 부터 run_profile_scan 이
오늘 보낼 논문의 ⑦ 종료를 논문당 최대 60분(batch_summarize.REPRO_WAIT_SECONDS) 기다린 뒤
이 모듈을 부른다 — 이 모듈 자체는 여전히 기다리지도 쓰지도 않는다. 2026-09-14 외부 검토가
옛 설명이 남아 있음을 잡았다.
"""

from __future__ import annotations

from contextlib import closing

from fractions import Fraction
import json
import re

import textutil
import link_policy
import mail_document
import mail_layout
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import research_profile
import title_ko
import storage

# 2026-10-22: 저장된 옛 메일도 같은 표시 함수를 쓴다. 원본·판정·링크는 바꾸지 않는다.
REPRO_STAGES = {
    "clone": "코드 내려받기", "build": "설치", "no_target": "설치·실행 대상 확인",
    "install_only": "설치 후 실행 대상 확인", "run": "실행",
}
REPRO_REASONS = {
    "unsupported_host": "자동으로 코드를 내려받을 수 없는 사이트",
    "clone_timeout": "코드 내려받기 제한 시간 초과",
    "repo_not_found": "저장소를 찾을 수 없거나 접근할 수 없음",
    "clone_failed": "코드를 내려받지 못함",
    "repo_too_large": "저장소가 커서 건너뜀(2026-09-21 이전 기준)",
    "no_install_target": "설치할 대상 파일과 실행할 프로그램을 찾지 못함",
    "build_failed": "설치 단계에서 실패",
    "install_only_no_run_target": "설치는 완료했으나 실행할 프로그램을 찾지 못함",
    "run_timeout": "실행 제한 시간 초과",
    "run_network_suspected": "실행 중 오류가 났으며 네트워크 차단 영향이 의심됨",
    "run_nonzero_exit": "프로그램이 정상 종료되지 않음",
}
_RELATION_HELP = {"이어짐": "같은 문제에 대한 연구가 이어짐", "확장": "다루는 범위가 넓어짐",
                  "갈라짐": "같은 문제에 다른 접근이 나옴"}
_SIDE_GUIDE = "핵심 논문과 위 연구 흐름에 포함되지 않은 다른 관련 논문입니다."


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


PLAIN_KO_PREFIX = "쉽게 말하면: "     # plain_ko.PREFIX 와 같다(테스트가 본다) — 이 모듈은 LLM 모듈을 import 하지 않는다


def _plain_ko_html(text: str) -> str:
    """카드의 "쉽게 말하면" 줄(2026-10-22, `plain_ko`). 기술적 요지보다 먼저 보이게 둔다 — 처음 읽는 사람이 먼저 읽을 곳이다."""
    return (f'<div style="background-color:#F3F6F8;color:#22313F;font-size:13.5px;line-height:1.7;border-radius:6px;'
            f'padding:8px 10px;margin:6px 0 8px;"><span style="font-weight:700;color:#0B5F68;">쉽게 말하면</span> '
            f'{_esc(text)}</div>')


# 카드의 "우리 연구에 쓸 수 있는가"(2026-10-23, `research_value`). 키 → 평문 머리. 순서가 곧 카드 안 순서다 — 평문·실시간 HTML·저장 HTML 이
# 이 표 하나를 본다. 셋 다 모델 해석이다 — 코드 공개 사실은 카드의 기존 코드 칸이 말한다(10/23 미리보기: 따로 싣자 같은 말이 두 번 나왔다).
RESEARCH_VALUE_FIELDS = (("idea", "핵심 아이디어: "), ("use", "활용 가능성: "), ("seminar", "세미나에서 볼 점: "))
RESEARCH_VALUE_PREFIXES = tuple(prefix for _key, prefix in RESEARCH_VALUE_FIELDS)


def research_value_lines(paper: dict) -> list[tuple[str, str]]:
    """[(평문 머리, 글)] — 있는 것만. 글은 한 물리적 줄로 정규화한다(저장 평문에서 줄이 갈리면 다른 칸으로 읽힌다)."""
    value = paper.get("research_value") or {}
    return [(prefix, " ".join(str(value[key]).split())) for key, prefix in RESEARCH_VALUE_FIELDS
            if str(value.get(key) or "").strip()]


def research_value_html(pairs: list[tuple[str, str]]) -> str:
    """세 경로(새 메일·저장 메일 재렌더)가 같은 상자를 그린다. 저장 메일은 당시 문장 그대로다 — 다시 계산하지 않는다."""
    if not pairs:
        return ""
    rows = "".join(f'<div style="margin:2px 0;"><span style="font-weight:700;color:#0B5F68;">{_esc(prefix.rstrip(": ").rstrip(":"))}</span> '
                   f'{_esc(text)}</div>' for prefix, text in pairs)
    return (f'<div style="background-color:#FBF8F1;color:#22313F;font-size:13.5px;line-height:1.7;border-left:3px solid #C99A2E;'
            f'border-radius:4px;padding:8px 10px;margin:6px 0 8px;">{rows}</div>')


def reader_guide(count: int, buttons: bool = False, values: bool = False) -> list[str]:
    """2026-10-22 처음 받는 동료들이 "무슨 말인지 모르겠다" — 구성과 표시의 뜻을 맨 위에 짧게 둔다.
    별점은 2026-09-15 사용자 결정으로 메일에서 뺐으므로 언급하지 않는다. 버튼 문장은 버튼이 실린 메일에만 쓴다."""
    lines = ["이 메일 읽는 법",
             "① 연구 동향: 최근 3주 동안의 브리핑을 바탕으로 주제가 어떻게 바뀌어 왔는지 설명합니다.",
             "② 오늘의 연구 흐름: 오늘 찾은 논문들을 같은 문제끼리 묶어 무엇이 나왔는지 설명합니다.",
             f"③ 오늘의 핵심 논문 {count}편: 관련도가 가장 높은 논문의 요약입니다. ‘상세 분석’을 펼치면 방법·실험·결과가 나옵니다.",
             "흐름마다 아래에 근거가 된 논문 목록이 있습니다. (해석)이 붙은 문장은 에이전트의 해석입니다."]
    if values:
        lines.append("카드의 ‘핵심 아이디어·활용 가능성·세미나에서 볼 점’은 에이전트의 해석이고, 활용 가능성의 ‘제안’은 논문 내용이 아닙니다.")
    if buttons:
        lines.append("논문마다 ‘더 보고 싶음 · 유용함 · 관심 밖’을 누르면 다음 날부터 논문 선정에 반영됩니다.")
    return lines


def reader_guide_html(count: int, buttons: bool = False, values: bool = False) -> str:
    return ('<div style="background-color:#F3F6F8;color:#394B5A;border:1px solid #DFE5E9;'
            'border-radius:8px;padding:12px 16px;margin:14px 0;font-size:13px;line-height:1.7;">'
            + '<br>'.join(_esc(line) for line in reader_guide(count, buttons, values)) + '</div>')


def readable_label(text: str) -> str:
    """Python 이 만든 라벨만 바꾼다. 모르는 상태 코드는 지우지 않고 괄호로 남긴다."""
    def repro(m: re.Match) -> str:
        stage, reason = m[1], m[2]
        stage = REPRO_STAGES.get(stage, f"단계 미확인({stage})" if re.fullmatch(r"[a-z_]+", stage) else stage)
        reason = REPRO_REASONS.get(reason, f"사유 미확인({reason})" if re.fullmatch(r"[a-z_]+", reason) else reason)
        return f"코드 동작을 확인하지 못함 — {stage}: {reason}"
    text = re.sub(r"코드 재현 실패 — ([^·\]\n]+?) · ([^\]\n]+)", repro, text)
    text = text.replace("코드 저장소를 찾지 못해 재현하지 못함", "코드 저장소를 찾지 못해 동작을 확인하지 못함")
    # 관심 키워드 문장은 지운다 — 카드 아래 키워드 칩과 겹친다(2026-11-19 사용자: "고른 이유는 타당한 이유가 있을 때만").
    text = re.sub(r"(읽을 포인트 — )`[^`]+` 관심축과 직접 연관\.\s*", r"\1", text)
    text = text.replace("읽을 포인트 — ", "고른 이유: ")
    if text.strip() in ("고른 이유:", "읽을 포인트 —"):
        return ""          # 키워드 문장만 있던 옛 줄 — 비운 머리말만 남기지 않는다
    text = re.sub(r"⚠ 원문 (\d+)%만 반영", r"⚠ 요약할 때 원문 중 \1%만 사용", text)
    if text.startswith("코드:"):
        text = text.replace("이 논문의 저장소는 없음", "이 논문의 코드 저장소를 찾지 못함")
        text = re.sub(r"같은 과제\('([^']*)'\)의 참고 구현", r"같은 주제('\1')로 찾은 다른 공개 코드:", text)
        text = text.replace("이 논문을 재현한 것이 아니다", "이 논문과 별개이며, 이 논문을 재현한 코드가 아님")
        text = re.sub(r"★([\d,]+)", r"GitHub 관심 표시 \1개", text)
    return text


def readable_heading(text: str) -> str:
    text = text.replace("전체 후보", "검토 후보(중복·기발송 제외)")
    text = re.sub(r"원문 분석 (\d+)", r"원문을 읽고 요약한 논문 \1편", text)
    text = text.replace("이번 창의 키워드별 적중 편수", "이번 검색에서 관심 키워드에 해당한 논문 수")
    text = text.replace("이번 실행에서 걸러진 것", "이번 검색에서 선정하지 않은 이유")
    text = text.replace("조건 불일치", "제목·초록에서 관심 키워드가 확인되지 않음(문맥 검사 포함)")
    text = text.replace("위에서 이름으로 부른 논문", "연구 흐름에서 언급한 다른 논문과 원문 링크")
    return text


def readable_history(line: str) -> str:
    m = re.fullmatch(r"(\s*)(?:↳ )?지난 관측 (\d{4}-\d{2}-\d{2})(?: · (.*?))? · (이어짐|확장|갈라짐)( · 오늘 1편의 후속 관측)? — (.*)", line)
    if not m:
        return line
    name = f"의 '{m[3]}' 흐름" if m[3] else "의 연구 흐름"
    single = " · 오늘 논문 1편으로 살펴본 후속 연구" if m[5] else ""
    return f"{m[1]}↳ {m[2]} 메일{name}과 비교 — {m[4]}({_RELATION_HELP[m[4]]}){single}: {m[6]}"


def readable_narrative(text: str) -> str:
    """연구 흐름 화면용: 근거 표지를 빼고 이어짐 줄을 문장으로 푼다.

    본문의 "P5" 같은 낱말은 바꾸지 않는다 — 내부 번호인지 실제 모델·논문 이름(P5 추천 모델 등)인지 가를 수 없어서, 치환하면
    다른 논문 이름과 링크로 바뀐다(Codex 검토 2026-10-22 재현). 지시문이 본문에서는 약칭으로 부르게 한다."""
    item = re.compile(r"(\s*[-•] .+?)\s+\[P\d+:(?:[ART]|S\d+)\]\s*$")
    out = []
    skipping = False
    for line in text.splitlines():
        # "우리 연구에서 볼 것" 절은 2026-10-22 사용자 결정으로 뺐다 — 그 전에 저장된 글을 다시 그릴 때도 숨긴다(다음 소제목까지).
        heading = _HEADING_ORNAMENT_RE.sub("", _plain(line)).strip()
        if heading == "우리 연구에서 볼 것":
            skipping = True
            continue
        if skipping and _plain(line).lstrip().startswith("■"):
            skipping = False
        if skipping:
            continue
        line = readable_history(line)
        # 목록 줄은 그 줄의 논문 자신을 가리키는 표지라, 바꾸면 제목이 두 번 나온다 — 지운다.
        line = item.sub(r"\1", line)
        # 문장 끝 근거 표지는 화면에서 뺀다(2026-10-22 사용자: "근거 번호를 쓰지 말까" — 흐름마다 논문 목록이 이미 붙어 있다).
        # 모델은 계속 근거 ID 를 달고 Python 이 그것으로 검사한다 — 저장 본문·감사 기록에는 남는다.
        line = re.sub(r"[ \t]*\[P\d+:(?:[ART]|S\d+)\](?:[ \t]*\[P\d+:(?:[ART]|S\d+)\])*", "", line)
        line = re.sub(r"[ \t]+([.,])", r"\1", line)
        out.append(line)
    return "\n".join(out)


def readable_card_lines(lines: list[str]) -> list[str]:
    """카드 줄의 라벨만 바꾼다. 원문 문장 번호([S…])는 근거 추적용이라 그대로 둔다."""
    return [line[:len(line) - len(line.lstrip())] + readable_label(line.strip()) for line in lines]


def readable_mail_text(body: str) -> str:
    """파싱 계약을 보존하도록 절을 나눈 뒤 표시만 바꾼다."""
    lines = body.splitlines()
    if not lines:
        return body
    card_head = next((i for i, line in enumerate(lines) if line.startswith("■ 오늘의 핵심 논문 ")), len(lines))
    story_start = next((i for i, line in enumerate(lines) if line == "■ 오늘의 연구 흐름"), card_head)
    lines[story_start:card_head] = readable_narrative("\n".join(lines[story_start:card_head])).splitlines()
    out, card, in_cards = [], [], False
    for line in lines:
        if line.startswith("■ "):
            if card:
                out += [card[0]] + readable_card_lines(card[1:])
                card = []
            in_cards = line.startswith("■ 오늘의 핵심 논문 ")
            out.append(readable_heading(line))
        elif in_cards and re.match(r"\d+\. ", line):
            if card:
                out += [card[0]] + readable_card_lines(card[1:])
            card = [line]
        elif card:
            card.append(line)
        else:
            out.append(readable_heading(line) if line.strip().startswith("▸ 위에서 이름으로 부른 논문") else line)
            if line.strip() == "■ 주변 신호" and _SIDE_GUIDE not in body:
                out.append("   " + _SIDE_GUIDE)
    if card:
        out += [card[0]] + readable_card_lines(card[1:])
    count = re.search(r"■ 오늘의 핵심 논문 (\d+)편", body)
    if count and "■ 이 메일 읽는 법" not in body and lines[0].startswith("연구 동향 브리핑"):     # 메일 전체일 때만
        guide = reader_guide(int(count[1]), values=any(line.strip().startswith(RESEARCH_VALUE_PREFIXES) for line in lines))
        out[1:1] = ["", "■ " + guide[0], *("   " + g for g in guide[1:]), ""]
    return "\n".join(out) + ("\n" if body.endswith("\n") else "")


def _readable_card_html(parts: list[str]) -> list[str]:
    """링크 속성과 제목은 보존하고 카드의 표시 텍스트만 바꾼다."""
    from html import unescape
    out = []
    for part in parts:
        chunks = re.split(r"(<[^>]+>)", part)
        out.append(''.join(chunk if i % 2 else (_esc(readable_label(unescape(chunk))) if chunk.strip() else chunk)
                           for i, chunk in enumerate(chunks)))
    return out


_ABSTRACT_EXCERPT_CHARS = 220

# 별점(★★★/★★/★)은 2026-09-15 사용자 요청으로 뺐다("보기 안 좋다"). 분류 정보는 바로 아래 적중 키워드 줄이 그대로 말한다.
# 옛 기준(핵심 키워드 최대 가중치·적중 수)은 git 이력과 PROGRESS §8 에 있다.


def _why_matched(score: dict) -> str:
    parts = []
    if score.get("core_hits"):
        parts.append("핵심 키워드: " + ", ".join(score["core_hits"]))
    if score.get("domain_hits"):
        parts.append("도메인 일치: " + ", ".join(score["domain_hits"]))
    if score.get("venue_hit"):
        parts.append("관심 venue")
    return " / ".join(parts) if parts else "(매칭 근거 없음)"


def _abstract_excerpt(paper: dict) -> str:
    abstract = (paper.get("abstract") or "").strip()
    if not abstract:
        return "(초록 없음)"
    if len(abstract) <= _ABSTRACT_EXCERPT_CHARS:
        return abstract
    return abstract[:_ABSTRACT_EXCERPT_CHARS] + "…"


# ---------------------------------------------------------------- 요약정리 발췌
#
# 여기서도 LLM을 부르지 않는다. ④가 이미 만들어 ⑤ 검증까지 통과한 요약
# 파일(data/summaries/<arxiv_id>.md)을 **읽기만** 한다 — 다이제스트가
# 무엇을 보여주든 그 근거는 이미 검증된 저장물이어야 한다는 원칙(CLAUDE.md 7)
# 이 그대로 유지된다. 메일에서 새로 생성되는 문장은 하나도 없다.
#
# 왜 필요했나: 2026-08-31 이전 다이제스트는 제목 + 초록 발췌만 보냈다.
# 논문마다 검증된 요약이 DB에 멀쩡히 있는데도 메일에는 안 실려서, 받는
# 사람이 결국 arXiv를 다시 열어야 했다.

_SECTION_RE = None  # 아래에서 정의(모듈 상단 import 순서 유지)

# 2026-09-02: 메일이 요약의 25%만 싣고 있었다. 절 단위로 재보니 4,000자
# 요약에서 1,212자만 쓰였고, **수치가 들어 있는 본문 `결과` 절(875자)을
# 통째로 건너뛰고** 결론의 압축본만 실었다. `방법 상세`·`실험 설정`도
# 안 실렸다. 받는 사람이 결국 arXiv 를 열어야 하는 상태였다.
#
# 상한은 Gmail 클리핑(약 102KB)에서 역산한다 — 논문당 약 3,000자면 8편에
# 24,000자, UTF-8 한글로 약 72KB 에 마크업을 더해도 들어간다. 회귀 테스트가
# 실제 요약 8편으로 이 상한을 잠근다.
_ONE_LINER_CHARS = 300
_OVERVIEW_BULLETS, _OVERVIEW_CHARS = 3, 350
_METHOD_BULLETS, _METHOD_CHARS = 5, 300   # 입력·출력을 두 줄로 나눠(2026-11-19) 다섯 항목 — 넷이면 재현 자원(GPU·학습 시간)이 잘린다(Codex 검토)
_SETUP_BULLETS, _SETUP_CHARS = 4, 300
_RESULT_BULLETS, _RESULT_CHARS = 3, 500
_LIMIT_CHARS = 350

# 논문 한 편이 메일에서 차지하는 본문 길이(2026-09-05 개편).
# 목록은 훑는 것이라 한 줄이면 된다 — 종합은 맨 아래 동향 절이 맡는다.
_GIST_CHARS = 200


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


# 절 제목 줄. `##`~`####` 를 다 받고 앞뒤 장식·굵게는 벗긴다.
#
# **2026-09-08 정정.** 예전에는 `line.startswith("### ")` 하나였다. 그래서
# `### **결과**` 는 제목이 "**결과**" 로 잡혀 조회에 안 걸렸고, `## 결과` 는
# 절 자체를 인식 못 해 요약이 통째로 비었다. **일부 절만 실패하면 나머지는
# 그대로 표시되므로 누락 안내조차 없다** — 화면이 LLM 출력 형태에 조용히
# 의존하던 가장 큰 덩어리였다(외부 검토가 재현).
_HEADING_LINE_RE = re.compile(r"^\s{0,3}(#{2,6})\s+(.+?)\s*$")
_HEADING_DEPTH_RE = re.compile(r"^\s{0,3}(#{2,6})\s+\S", re.MULTILINE)

# 절 이름의 별칭. 프롬프트가 시킨 이름을 모델이 조금씩 바꿔 쓴다.
_SECTION_ALIASES = {
    "핵심 결과": "결과", "주요 결과": "결과", "실험 결과": "결과",
    "한계": "논문의 한계점", "한계점": "논문의 한계점",
    "개요": "연구 개요", "방법": "방법 상세", "실험 셋업": "실험 설정",
}


def _canonical_section(title: str) -> str:
    """제목에서 장식을 벗기고 별칭을 표준 이름으로."""
    name = _MD_BOLD_RE.sub(r"\1", title).strip().strip("*_`").strip()
    name = re.sub(r"^[0-9]+[.)]\s*", "", name).strip()
    return _SECTION_ALIASES.get(name, name)


def _split_sections(markdown: str) -> dict[str, str]:
    """제목 단위로 쪼갠다. 표제 형식이 달라져도 내용이 사라지지 않게,
    굵게·번호·별칭을 정규화해 담는다.

    **절의 깊이는 문서가 정한다**(2026-09-08 정정). `##`~`####` 를 전부 절로
    보면 절 **안의 하위 제목**까지 최상위로 올라가 부모 절이 비어 버린다 —
    실측: `pdf-f9518e4d9d` 는 `### 결과` 아래에 `#### ...` 네 개를 두는데,
    그렇게 쪼개니 `결과` 의 내용이 0개가 됐다. 그래서 **문서에 나오는 가장
    얕은 제목 깊이**를 절로 삼고 그보다 깊은 제목은 본문으로 둔다. 모델이
    전체를 `##` 로 낮춰 써도, `###` 안에 `####` 를 써도 둘 다 맞게 나뉜다.

    같은 표준 이름이 두 번 나오면 **먼저 나온 것을 남긴다** — 뒤에 오는
    "파싱 품질 노트" 같은 부록이 본문을 덮어쓰지 않게.
    """
    levels = [len(m.group(1)) for m in _HEADING_DEPTH_RE.finditer(markdown)]
    if not levels:
        return {}
    top = min(levels)

    sections: dict[str, str] = {}
    current, buf = None, []

    def flush():
        if current and current not in sections:
            sections[current] = "\n".join(buf).strip()

    for line in markdown.splitlines():
        m = _HEADING_LINE_RE.match(line)
        if m and len(m.group(1)) == top:
            flush()
            current, buf = _canonical_section(m.group(2)), []
        elif current:
            buf.append(line)
    flush()
    return sections


# 불릿 기호. `-` 만 받다가 `*`·`•`·`·`·번호 목록에서 내용이 통째로 빠졌다.
_BULLET_LINE_RE = re.compile(r"^\s*(?:[-*•·–—]|[0-9]+[.)])\s+(.*)$")


def _bullets(body: str, after: str | None = None) -> list[str]:
    lines = body.splitlines()
    if after is not None:
        for i, line in enumerate(lines):
            if after in line:
                lines = lines[i + 1:]
                break
        else:
            return []
    out = []
    for line in lines:
        m = _BULLET_LINE_RE.match(line)
        if m:
            out.append(_MD_BOLD_RE.sub(r"\1", m.group(1)).strip())
        elif out and not line.strip():
            break
    if out:
        return out
    # **불릿이 하나도 없으면 산문을 쓴다**(2026-09-08). 실측: `pdf-f9518e4d9d`
    # 의 `결과` 절은 `####` 하위 제목 아래 문단으로만 쓰여 있어 불릿이 0개였고,
    # 그 논문의 결과는 메일에도 동향에도 **한 번도 실린 적이 없다.** 형식이
    # 다르다고 내용을 버리지 않는다 — 하위 제목 줄은 본문이 아니므로 뺀다.
    for line in lines:
        text = line.strip()
        if not text or _HEADING_LINE_RE.match(line):
            continue
        out.append(_MD_BOLD_RE.sub(r"\1", text))
    return out


_BULLET_RE = re.compile(r"^\s*[-*•]\s+")


def _paragraphs(body: str) -> list[str]:
    """`결과` 절을 항목 단위로 자른다. 빈 줄로도 자르고 **불릿으로도 자른다**.

    처음엔 빈 줄로만 잘랐다 — "결과 절은 불릿이 아니라 산문 문단"이라는
    전제였다. **그 전제가 항상 참이 아니다**(2026-09-04 실측, 2608.28070):
    같은 템플릿인데 모델이 불릿 세 줄로 쓸 때가 있고, 그러면 빈 줄이 없어
    셋이 한 문단으로 뭉친 뒤 렌더러가 앞에 불릿을 하나 더 붙여 메일에
    `- - CF-YOLO는 … - 컴포넌트 소거 … - 외부 검증용 …` 이 찍혔다.

    모델이 어느 형식으로 쓸지에 의존하지 않게 **둘 다 받는다** — `_plain` 을
    넣은 것과 같은 이유다(형식이 모델의 지시 준수에 의존하면 안 된다).
    """
    out, buf = [], []

    def flush():
        if buf:
            out.append(" ".join(buf))
            buf.clear()

    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
        elif _BULLET_RE.match(line):
            flush()                              # 불릿은 언제나 새 항목이다
            buf.append(_BULLET_RE.sub("", stripped))
        else:
            buf.append(stripped)                 # 이어지는 줄은 같은 항목
    flush()
    return [p for p in out if p]


def summary_sections(arxiv_id: str) -> dict:
    """저장된 요약에서 메일에 실을 부분만 뽑는다.

    returns {} 이면 호출부는 예전처럼 초록 발췌로 떨어진다 — 요약이 아직
    없거나(Deep Layer 실패) 파일이 사라진 경우다. "요약이 없다"를 조용히
    빈 요약으로 보여주지 않는다.
    """
    try:
        with closing(storage.db()) as con, con:
            row = con.execute(
                "SELECT path FROM summaries WHERE arxiv_id=?", (arxiv_id,)
            ).fetchone()
    except sqlite3.Error:
        return {}
    if row is None or not row["path"]:
        return {}
    try:
        markdown = Path(row["path"]).read_text(encoding="utf-8")
    except OSError:
        return {}

    sec = _split_sections(markdown)
    conclusion = sec.get("결론", "")

    one_liner = ""
    for line in conclusion.splitlines():
        if "한 줄 요약" in line and ":" in line:
            one_liner = _clip(line.split(":", 1)[1], _ONE_LINER_CHARS)
            break

    overview = [_clip(b, _OVERVIEW_CHARS)
                for b in _bullets(sec.get("연구 개요", ""))[:_OVERVIEW_BULLETS]]
    method = [_clip(b, _METHOD_CHARS)
              for b in _bullets(sec.get("방법 상세", ""))[:_METHOD_BULLETS]]
    setup = [_clip(b, _SETUP_CHARS)
             for b in _bullets(sec.get("실험 설정", ""))[:_SETUP_BULLETS]]
    # "④ 결과" 는 불릿일 때도 있고 문단일 때도 있다(둘 다 실제 저장물에서
    # 관측됨 — 2026-08-31). 불릿만 보면 문단 형식 논문의 결과가 통째로
    # 빠지는데, 그게 메일에서 제일 중요한 줄이다.
    # 본문 `결과` 절을 우선한다 — 근거 태그가 붙은 실제 수치가 여기 있다.
    # 결론 ④ 는 그걸 한두 줄로 압축한 것이라, 그것만 실으면 메일에서 수치가
    # 거의 사라진다(2026-09-02 실측: 875자 절이 통째로 빠지고 있었다).
    results = [_clip(b, _RESULT_CHARS)
               for b in _paragraphs(sec.get("결과", ""))[:_RESULT_BULLETS]]
    if not results:
        conclusion_lines = conclusion.splitlines()
        for i, line in enumerate(conclusion_lines):
            if "결과" not in line or ":" not in line:
                continue
            inline = line.split(":", 1)[1].strip()
            found = [inline] if inline else _bullets("\n".join(conclusion_lines[i + 1:]))
            results = [_clip(b, _RESULT_CHARS) for b in found[:_RESULT_BULLETS]]
            break

    # 저자 진술과 모델의 비판은 근거 수준이 다르다(2026-09-09).
    limits, author_limits = "", ""
    for line in sec.get("논문의 한계점", "").splitlines():
        plain = _plain(line)
        if ":" not in plain:
            continue
        label, value = plain.split(":", 1)
        if "요약자가 판단한 한계" in label:
            limits = _clip(value, _LIMIT_CHARS)
        elif "저자" in label and "한계" in label:
            author_limits = _clip(value, _LIMIT_CHARS)

    if not (one_liner or overview or results):
        return {}
    return {"one_liner": one_liner, "overview": overview, "method": method,
            "setup": setup, "results": results, "limits": limits,
            "author_limits": author_limits}


def verification_label(arxiv_id: str) -> str:
    """⑤ 검증 상태 라벨. summaries 의 numbers_total/numbers_matched 만 읽는다
    — flag 건수는 total-matched 로 나오므로 스키마를 늘릴 필요가 없었다
    (M2 착수 전 확인). verify.py 의 grounded 는 DB 에 저장되지 않는 참고용
    값이라 여기서 쓰지 않는다.

    정직성(CLAUDE.md 8): "데이터 없음"과 "통과"를 절대 같게 표시하지
    않는다. 특히 numbers_total=0 은 VerificationReport.pass_ratio 가 1.0 을
    돌려주는 자리라(실측: 저장된 요약 52편 중 1편이 이 경우) 그대로 쓰면
    "검증할 숫자가 하나도 없었다"가 "완벽 통과"로 둔갑한다 — 따로 표기한다.
    """
    try:
        with closing(storage.db()) as con, con:
            row = con.execute(
                "SELECT numbers_total, numbers_matched FROM summaries WHERE arxiv_id=?",
                (arxiv_id,),
            ).fetchone()
    except sqlite3.Error:
        # DB·테이블이 아직 없는 환경(새 클론 등)에서도 다이제스트 생성은
        # 계속돼야 한다. 조용히 통과로 만드는 게 아니라 "데이터 없음"으로
        # 정직하게 떨어지는 것이라 이 예외 삼킴은 원칙과 안 부딪힌다.
        return "[검증 데이터 없음]"
    if row is None or row["numbers_total"] is None or row["numbers_matched"] is None:
        return "[검증 데이터 없음]"
    total, matched = row["numbers_total"], row["numbers_matched"]
    if total == 0:
        return "[검증할 수치 없음]"
    label = f"[검증 {matched}/{total} 통과]"
    flag = total - matched
    if flag > 0:
        label += f"  ⚠ flag {flag}건"
    return label


# 커버리지가 이 값 밑이면 표시한다. 1.0 미만을 전부 표시하면 문장 하나
# 차이로도 라벨이 붙어 노이즈가 된다.
_COVERAGE_WARN_BELOW = 0.98


def coverage_label(arxiv_id: str) -> str:
    """요약이 원문의 몇 할을 보고 쓰였는지 (§8-25).

    Groq 폴백 경로는 청크 상한에 걸리면 긴 논문의 뒤를 통째로 안 본다 —
    실측: 188,412자 논문이 원문 문장의 40.2% 만 보고 요약됐다. 그런데
    **⑤ 검증이 이걸 못 잡는다**: 검증기는 인용한 문장이 원문에 있는지만
    보므로 앞부분만 보고 쓴 요약도 pass_ratio 1.0 이 나온다. 그래서
    "검증 통과"와 "원문을 다 봤다"를 나란히 보여줘야 오해가 없다.

    엔진을 모르는 구형 요약은 커버리지도 NULL 이다 — 빈 문자열을 돌려
    아는 척하지 않는다.
    """
    try:
        with closing(storage.db()) as con, con:
            row = con.execute(
                "SELECT coverage_ratio, coverage_kind FROM summaries WHERE arxiv_id=?",
                (arxiv_id,),
            ).fetchone()
    except sqlite3.Error:
        return ""
    if row is None or row["coverage_ratio"] is None:
        return ""
    ratio = float(row["coverage_ratio"])
    if ratio >= _COVERAGE_WARN_BELOW:
        return ""
    # 값의 뜻을 같이 말한다(2026-09-07, §8-70). 'planned' 는 그 엔진 설정의
    # 상한이라 실제로 그만큼 봤다는 보장이 없다 — 실측과 같은 말투로 쓰면
    # 재지 않은 값을 잰 값이라 부르는 게 된다(규칙 8).
    # 'measured' 만 실측 말투를 쓴다. 'planned' 와 NULL(2026-09-07 이전에
    # 저장된 행 — 전부 계획값으로 계산됐다)은 "그 설정의 상한"이지 실제로
    # 그만큼 봤다는 근거가 아니다. 여기서 말투를 안 가르면 예전 거짓말이
    # 레거시 행을 통해 그대로 이어진다(규칙 8).
    kind = row["coverage_kind"] if "coverage_kind" in row.keys() else None
    if kind != "measured":
        return f"⚠ 원문 {ratio * 100:.0f}%까지만 볼 수 있는 설정 (실측 아님)"
    return f"⚠ 원문 {ratio * 100:.0f}%만 반영"


# 파이프라인이 어디까지 갔는지의 순서. 여러 후보를 시도했으면 **가장 멀리 간**
# 시도가 그 논문에 대해 제일 많은 것을 말해준다 — clone 도 못 한 후보 두 개보다
# 실제로 실행까지 간 후보 하나가 정보량이 크다.
# install_only 는 build 성공 뒤 실행 대상이 없어 멈춘 상태다 — build 실패보다
# 멀리 갔지만, 실제로 코드를 돌려본 run 보다는 정보량이 적다.
_STAGE_DEPTH = {"clone": 0, "no_target": 1, "build": 2, "install_only": 3, "run": 4}

# (stage, fail_detail) → 라벨. **실패 / 부분 / – 의 구분이 이 표의 핵심이다**:
#   실패 = 코드를 실제로 돌렸는데 실패했다        → 저자 코드에 대한 판정
#   부분 = 의존성 설치까지는 됐으나 실행 대상이 없다 → 판정 불가, 다만 "설치되는
#          진짜 코드"라는 약한 신호는 있다(2026-09-02)
#   –    = 돌려보지도 못했다                      → 저자 코드에 대한 판정이 아님
# 2026-09-01 이전에는 앞의 둘이 한 라벨이었고, 그래서 "저자가 코드를 안 올렸다(404)"가
# "저자 코드가 안 돈다"로 읽혔다(실측: 2608.25176).
#
# 2026-09-20 사용자 요청으로 기호(✓·✗·◐)를 글자로 바꿨다 — 성공만 글자로 두면 한 메일 안에서
# "재현 성공" 과 "재현 ✗" 가 섞여 더 어색하다. 판정의 구분은 그대로 유지한다.
_REPRO_LABELS = {
    ("run", "run_network_suspected"): "[재현 실패 · 네트워크 차단 의심]",
    ("run", "run_timeout"): "[재현 실패 · 시간 초과]",
    ("run", "run_nonzero_exit"): "[재현 실패 · 실행 오류]",
    ("build", "build_failed"): "[재현 실패 · 설치]",
    ("install_only", "install_only_no_run_target"): "[재현 부분 · 설치만 확인]",
    ("no_target", "no_install_target"): "[재현 – 실행 대상 없음]",
    ("clone", "repo_not_found"): "[재현 – 저장소 없음(404)]",
    ("clone", "clone_timeout"): "[재현 – 클론 시간 초과]",
    ("clone", "clone_failed"): "[재현 – 클론 실패]",
    ("clone", "unsupported_host"): "[재현 – 클론 불가 호스트]",
    # 2026-09-21 에 크기 거부를 없앴다 — **새로 생기지 않는 값**이지만 옛 기록(4건)이 DB 에 남아 있어
    # 라벨은 둔다. 지우면 지난 메일·운영 화면이 "알 수 없음"으로 바뀐다.
    ("clone", "repo_too_large"): "[재현 – 저장소가 커서 건너뜀 (2026-09-21 이전 기준)]",
}

# fail_detail 이 없는 구형 행(2026-09-01 이전 29건)은 stage 만으로 판정한다.
# 데이터가 없는 것을 아는 척하지 않되, 그렇다고 전부 [재현 ✗] 로 되돌리지도
# 않는다 — stage 만으로도 "돌려봤는가"는 알 수 있기 때문이다.
_REPRO_LABELS_BY_STAGE = {
    "run": "[재현 실패 · 실행 오류]",
    "install_only": "[재현 부분 · 설치만 확인]",
    "build": "[재현 실패 · 설치]",
    "no_target": "[재현 – 실행 대상 없음]",
    "clone": "[재현 – 클론 실패]",
}


def _verified_kind(arxiv_id: str) -> str:
    """성공한 재현이 **실제로 무엇을 확인했는지**. 로그를 읽기만 한다.

    2026-09-04 실측 — "재현을 진짜 하냐"는 질문에 성공 3건을 열어봤더니:

      2609.02212  `fudu --help`          → CLI 사용법이 출력됨 (2.6초)
      2110.15045  `python -c "import models"` → **출력 없음, exit 0** (1.3초)
      2405.15793  같은 형태

    **이건 "논문 결과가 재현됐다"가 아니다.** 설치가 되고 임포트가 되거나
    진입점이 응답한다는 뜻이다. 그런데 라벨은 그냥 `[재현 ✓]` 였다 —
    읽는 사람은 결과가 재현된 줄 안다.

    이 프로젝트가 계속 없애 온 뭉갬과 같은 종류다(§8-23·24·33·41):
    서로 다른 상태를 한 기호로 덮으면 안 된다. TSPulse 거짓 성공(§5)이
    바로 이 실패였고, 규칙 7 이 막으려는 것도 정확히 이것이다.

    `docker_runner` 를 고치지 않는다(민감 모듈, 규칙 13) — 이미 로그에
    `plan.run_cmd` 가 남아 있어서 읽기만 하면 된다.
    """
    path = Path(storage.REPRO_DIR) / f"{arxiv_id}.log"
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    # 로그 파일 앞부분은 평문이다(후보 탐색 로그 등). JSON 은 그 뒤에 붙는다 —
    # 실측(2609.02212): 통째로 파싱하면 실패해서 라벨이 조용히 뭉뚱그려졌다.
    data = None
    for start in (0, raw.find("\n{")):
        if start < 0:
            continue
        try:
            data = json.loads(raw[start:])
            break
        except ValueError:
            continue
    if not isinstance(data, dict):
        return ""
    for attempt in data.get("log") or []:
        if not attempt.get("success"):
            continue
        run_cmd = ((attempt.get("plan") or {}).get("run_cmd") or "")
        if "--help" in run_cmd:
            return "설치·진입점 확인"
        if run_cmd.startswith("python -c") and "import" in run_cmd:
            return "설치·임포트 확인"
        return ""
    return ""


def repro_label(arxiv_id: str) -> str:
    """⑦ 재현 상태 라벨.

    "실행중"은 docker_runner.launch_background 가 만드는 .running 마커로
    판정한다(같은 규칙: arxiv_id 의 '/'를 '_'로 치환). 마커를 먼저 보는
    이유는, 재현이 도는 중에는 repro_results 에 아직 행이 없어서 DB만
    보면 "기록없음"과 구분이 안 되기 때문이다.

    실패했을 때는 사유까지 말한다(2026-09-01). 예전에는 서로 완전히 다른
    네 가지 사실이 [재현 ✗] 하나로 뭉개졌다 — 저장소가 404 인 것, 클론은
    됐는데 실행 대상이 없는 것, 설치가 실패한 것, 실행이 네트워크 차단으로
    죽었을 수 있는 것. 앞의 둘은 저자 코드에 대한 판정이 아예 아닌데도
    "저자 코드가 안 돈다"로 읽혔다.
    """
    marker = storage.REPRO_DIR / f"{arxiv_id.replace('/', '_')}.running"
    if marker.exists():
        return "[재현 ⏳ 실행중]"
    try:
        with closing(storage.db()) as con, con:
            rows = con.execute(
                "SELECT success, stage, fail_detail FROM repro_results WHERE arxiv_id=? "
                "ORDER BY attempt",
                (arxiv_id,),
            ).fetchall()
    except sqlite3.Error:
        # 구형 스키마(fail_detail 컬럼 없음)에서도 다이제스트는 계속 나가야 한다.
        return _repro_label_legacy(arxiv_id)
    if not rows:
        return "[재현 –]"
    if any(r["success"] for r in rows):
        # 기호보다 단어가 빨리 읽힌다는 2026-09-20 사용자 피드백에 따라 성공을 글자로 쓴다.
        # **무엇을 확인했는지까지 말한다.** 성공만 쓰면 논문 성능 수치까지 재현한 것으로 읽힐 수 있다.
        kind = _verified_kind(arxiv_id)
        return f"[재현 성공 · {kind}]" if kind else "[재현 성공]"

    deepest = max(rows, key=lambda r: _STAGE_DEPTH.get(r["stage"], -1))
    stage, detail = deepest["stage"], deepest["fail_detail"]
    if detail:
        label = _REPRO_LABELS.get((stage, detail))
        if label:
            return label
    return _REPRO_LABELS_BY_STAGE.get(stage, "[재현 실패]")


def _repro_label_legacy(arxiv_id: str) -> str:
    """fail_detail 컬럼이 아직 없는 DB용 폴백 — 예전 동작 그대로."""
    try:
        with closing(storage.db()) as con, con:
            rows = con.execute(
                "SELECT success FROM repro_results WHERE arxiv_id=?", (arxiv_id,)
            ).fetchall()
    except sqlite3.Error:
        return "[재현 –]"
    if not rows:
        return "[재현 –]"
    if any(r["success"] for r in rows):
        return "[재현 성공]"
    return "[재현 실패]"


def frontier_lines(paper: dict) -> list[tuple[str, str]]:
    """성능 동향 줄(2026-09-30) — `research_frontier` 가 붙인 `_frontier` 가 있으면 그 근거 수준 문구를, 없으면 옛 SOTA 주장 한 줄.
    [(글, 링크)]. 비어 있으면 싣지 않는다."""
    fr = paper.get("_frontier")
    if fr:
        try:
            import research_frontier
            return research_frontier.block_lines(fr)
        except Exception:  # noqa: BLE001 — 성능 동향이 깨져도 논문 카드는 나간다
            pass
    line = sota_claim_line(paper)
    if not line:
        return []
    claims = paper.get("_sota_claims") or []
    ko = claims[0].get("sentence_ko") if claims and isinstance(claims[0], dict) else None
    import paper_observations
    return [(line, "")] + ([(paper_observations.QUOTE_KO_PREFIX + ko, "")] if ko else [])


def reading_point(paper: dict) -> str:
    """`읽을 포인트` — 관심축 연관 + 확인 범위(research_frontier.reading_point). 실패하면 빈 문자열."""
    try:
        import research_frontier
        return research_frontier.reading_point(paper)
    except Exception:  # noqa: BLE001
        return ""


def signals_text(paper: dict) -> str:
    """`외부 신호` — 인용·공식 GitHub·HF 관측값(판정어 없음). 모은 게 없으면 빈 문자열."""
    sig = paper.get("_signals")
    if not sig:
        return ""
    try:
        import adoption_signals
        import paper_observations
        return adoption_signals.signals_line(sig) if paper_observations.has_signals(sig) else ""
    except Exception:  # noqa: BLE001
        return ""


def _observation_sections(paper: dict) -> list[tuple[str, list[tuple[str, str]]]]:
    """관측 부가 정보가 깨져도 제목·분석·배달은 이어져야 한다."""
    try:
        import paper_observations
        return paper_observations.sections(paper)
    except Exception:  # noqa: BLE001 — 부가 정보 때문에 메일을 막지 않는다
        return []


def _comparison_rows(paper: dict) -> list[tuple[str, str]]:
    """비교는 부가 표시이므로 불완전한 관측이 있어도 원래 분석과 메일은 나간다."""
    try:
        import paper_observations
        return paper_observations.comparison_rows(paper)
    except Exception:  # noqa: BLE001 — 불완전한 비교 자료로 원래 분석을 막지 않는다
        return []


def _comparison_block_html(paper: dict) -> str:
    """실제 관측값과 출처만 기존 표의 한 행에 넣어 표시 구조를 유지한다."""
    rows = _comparison_rows(paper)
    if not rows:
        return ""
    body = ''.join('<div style="margin:6px 0;">'
                   + (f'<a href="{_esc(url)}" style="color:#0B5F68;">{_esc(text)} ↗</a>' if url else _esc(text))
                   + '</div>' for text, url in rows)
    return mail_document.section("성능 비교", body)


def _observation_blocks_html(paper: dict) -> str:
    """논문 보고와 외부 신호는 토글 밖에 둔다. 비신뢰 원문·저장소 이름을 HTML로 해석하지 않는다."""
    return _render_observation_sections(_observation_sections(paper))


# 값 칸은 공백을 품을 수 있다("80.3 ± 1.1"·"78.2 +8.0") — 2026-10-13 `\S+` 라서 HMA 카드가 표가 아니라 줄 나열로 그려졌다.
# 칸 사이 구분자 " · " 는 `paper_observations._field` 가 칸 안에서 지운다.
# 값 칸은 수치로 시작하는 꼴만 받는다(오차·개선량·각주 꼬리 하나 허용) — 아무 글이나 받으면 "같은 표 · Alpha · Beta Model · 62.0" 을
# 방법 Alpha·값 "Beta Model" 로 나눈다(Codex 검토 P2). 안 맞으면 표 대신 줄 나열이다.
_COMPARISON_VALUE = r"[-+−]?\.?\d[^\s·]*(?: (?:±|∓|[+−-]|\() ?[^\s·]+)?"
_COMPARISON_ROW_RE = re.compile(r"(이 논문|같은 표|다른 구획 참고|외부 논문|기존 관측) · (.+?) · (" + _COMPARISON_VALUE + r")(?: · (.+))?")


def _comparison_table_html(heading: str, entries: list[tuple[str, str]]) -> str | None:
    """성능 비교 상자(2026-10-13) — 행 문법이 맞으면 표 + 문장으로, 하나라도 안 맞으면 None(호출부가 줄 나열로 그린다).
    평문 저장 글에서 되살린 행도 같은 함수를 타므로 형식 수정본이 아침 메일과 같다."""
    import paper_observations
    rows, notes, leads = [], [], []
    for text, url in entries:
        if text.startswith(paper_observations.LEAD_PREFIX):
            leads.append(text.removeprefix(paper_observations.LEAD_PREFIX))
            continue
        if text.startswith("→ "):
            notes.append((text[2:], url))
            continue
        m = _COMPARISON_ROW_RE.fullmatch(text)
        if not m:
            return None
        rows.append((m[1], m[2], m[3], m[4] or "", url))
    if not rows or rows[0][0] != "이 논문":
        return None
    th = 'style="text-align:left;font-size:12px;font-weight:600;color:#526675;padding:4px 8px;border-bottom:1px solid #DFE5E9;"'
    body = ""
    for kind, model, value, note, url in rows:
        kind = paper_observations.readable_kind(kind)
        note = paper_observations.readable_conditions(note)
        mine = kind == "이 논문"
        weight = "700" if mine else "400"
        bg = "#EEF6F7" if mine else "#FFFFFF"
        name = (f'<a href="{_esc(url)}" style="color:#0B5F68;text-decoration:none;">{_esc(model)} ↗</a>' if url else _esc(model))
        td = f'style="font-size:13px;padding:5px 8px;border-bottom:1px solid #EEF2F5;background-color:{bg};font-weight:{weight};vertical-align:top;"'
        # 값은 앞 수치와 뒤 꼬리("(+25.2)"·"± 1.0")를 다른 칸에 — 앞 수치끼리 세로로 맞는다(2026-10-14 사용자: "칸은 맞추고").
        lead, _, tail = value.partition(" ")
        body += (f'<tr><td {td.replace("vertical-align:top;", "vertical-align:top;white-space:nowrap;")}>{_esc(kind)}</td><td {td}>{name}</td>'
                 f'<td {td.replace("vertical-align:top;", "vertical-align:top;text-align:right;white-space:nowrap;padding-right:2px;")}>{_esc(lead)}</td>'
                 f'<td {td.replace("vertical-align:top;", "vertical-align:top;white-space:nowrap;padding-left:2px;").replace(f"font-weight:{weight};", f"font-weight:{weight};color:#526675;")}>{_esc(tail)}</td>'
                 f'<td {td.replace(f"font-weight:{weight};", "font-weight:400;color:#526675;")}>{_esc(note)}</td></tr>')
    table = (f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;margin-top:6px;">'
             f'<tr><th {th}>구분</th><th {th}>방법</th><th colspan="2" {th.replace("text-align:left", "text-align:right")}>값</th><th {th}>출처·조건</th></tr>'
             f'{body}</table>')
    sentences = ''.join(f'<div style="font-size:13.5px;line-height:1.65;margin-top:6px;color:#162536;">'
                        + (f'<a href="{_esc(url)}" style="color:#0B5F68;">{_esc(text)} ↗</a>' if url else _esc(text)) + '</div>'
                        for text, url in notes)
    lead = ''.join(f'<div style="font-size:14px;line-height:1.6;margin-top:6px;color:#162536;font-weight:600;">{_esc(text)}</div>' for text in leads)
    return ('<div style="border:1px solid #E3E8EC;border-radius:8px;padding:10px 12px;margin-top:8px;">'
            f'<div style="font-size:13.5px;font-weight:700;color:#0B5F68;">{_esc(heading)}</div>{lead}{table}{sentences}</div>')


def _render_observation_sections(sections: list[tuple[str, list[tuple[str, str]]]]) -> str:
    """평문에서 복원한 관측도 원래 관측 상자에 넣는다. 수치와 출처는 입력 그대로다."""
    import paper_observations
    blocks = []
    for heading, entries in sections:
        if heading.startswith(paper_observations.COMPARISON_PREFIX):
            table = _comparison_table_html(heading, entries)
            if table:
                blocks.append(table)
                continue
        # 원문 인용 아래의 한국어 병기 줄은 흐린 글씨로 들여 쓴다(2026-10-20) — 근거는 원문, 번역은 참고라는 위계가 보이게.
        rows = ''.join(('<div style="font-size:13px;line-height:1.65;margin:2px 0 0 12px;color:#526675;word-break:break-word;">'
                        if text.startswith(paper_observations.QUOTE_KO_PREFIX) and not url else
                        '<div style="font-size:13.5px;line-height:1.7;margin-top:5px;word-break:break-word;">')
                       + (f'<a href="{_esc(url)}" style="color:#0B5F68;">{_esc(text)} ↗</a>' if url else _esc(text))
                       + '</div>' for text, url in entries)
        if heading == "외부 관측 신호":
            blocks.append(mail_document.info(heading, rows))
            continue
        blocks.append('<div style="border:1px solid #E3E8EC;border-radius:8px;padding:10px 12px;margin-top:8px;">'
                      + f'<div style="font-size:13.5px;font-weight:700;color:#0B5F68;">{_esc(heading)}</div>'
                      + rows + '</div>')
    return ''.join(blocks)


def sota_claim_line(paper: dict) -> str:
    """SOTA 주장 한 줄(2026-09-16) — run_profile_scan 이 붙인 `_sota_claims` 만 쓴다(여기서 원문을 다시 읽지 않는다). 없으면 빈 문자열."""
    try:
        import sota_claims
        return sota_claims.mail_line(paper.get("_sota_claims") or [])
    except Exception:  # noqa: BLE001
        return ""


def code_ladder_line(arxiv_id: str) -> str:
    """⑦ 사다리 한 줄(2026-09-16). 공식 코드가 있으면 재현 라벨이 이미 말하므로 빈 문자열. 조회 실패도 빈 문자열 — 메일은 나간다."""
    try:
        import code_ladder
        return code_ladder.mail_line(arxiv_id)
    except Exception:  # noqa: BLE001
        return ""


def retraction_label(arxiv_id: str) -> str:
    """⑧ 철회 상태 라벨(M5). 0(정상)·NULL(미조회)은 **아무것도 표시하지
    않는다** — "철회 아님"이라고 쓰면 조회조차 못 한 논문을 검증된 정상으로
    보이게 만든다(CLAUDE.md 8). 위험을 알릴 때만 말한다."""
    try:
        with closing(storage.db()) as con, con:
            row = con.execute(
                "SELECT is_retracted FROM papers WHERE arxiv_id=?", (arxiv_id,)
            ).fetchone()
    except sqlite3.Error:
        return ""
    if row is None or row["is_retracted"] is None:
        return ""
    if row["is_retracted"] == 1:
        return "[⚠ 철회된 논문]"
    if row["is_retracted"] == 2:
        return "[주의: 정정/우려 표명 이력]"
    return ""


def injection_label(arxiv_id: str) -> str:
    """③ 인젝션 사전 스캔 결과(M7). 걸린 게 없으면 빈 문자열.

    오탐이 구조적으로 존재한다는 걸 라벨 문구에 담는다 — 인젝션을 연구하는
    논문은 본문에 공격 문구를 그대로 인용하므로 정직하게 걸린다. "위험"이
    아니라 "확인 필요"로 쓴다(injection_scan.py 참고)."""
    try:
        with closing(storage.db()) as con, con:
            row = con.execute(
                "SELECT injection_suspect FROM papers WHERE arxiv_id=?", (arxiv_id,)
            ).fetchone()
    except sqlite3.Error:
        return ""
    if row is None or not row["injection_suspect"]:
        return ""
    return "[⚠ 본문에 모델 대상 지시로 보이는 패턴 — 확인 필요]"


def paper_link(paper: dict) -> str:
    """논문으로 가는 링크. arXiv 논문이면 abs 페이지, 아니면 DOI.

    2026-09-03 실측: S2 로 들어온 저널 논문에 arxiv_id 가 없어 메일에
    `https://arxiv.org/abs/None` 이 찍혔다 — 클릭하면 404 다. 소스가 둘이
    됐으면 링크도 둘이어야 한다.
    """
    arxiv_id = paper.get("arxiv_id")
    if arxiv_id and not str(arxiv_id).startswith("pdf-"):
        return f"https://arxiv.org/abs/{arxiv_id}"
    doi = paper.get("doi")
    if doi:
        return f"https://doi.org/{doi}"
    # 출처가 준 임의 URL 은 허용 목록(link_policy)을 통과할 때만 싣는다(2026-09-16 보안) — 못 통과하면 링크 없이 나간다.
    import link_policy
    return link_policy.safe_link(paper.get("open_access_pdf") or "") or ""


# 초록 정리의 앞 라벨. 프롬프트가 시키는 문구라 목록으로 셀 수 있다.
_GIST_LABELS = (
    "무엇을 하려 했는가", "무엇을 하려 했다는가", "어떻게 했는가", "무엇을 보였는가",
    "무엇을·어떻게", "한 줄 요약", "요지", "개요", "핵심", "결론",
)


def _strip_leading_label(text: str) -> str:
    """`무엇을 하려 했는가 : ...` 같은 **라벨만** 떼고 본문은 지키다.

    **2026-09-08 정정.** 예전에는 첫 ` : ` · `: ` · ` — ` 앞을 라벨인지 확인하지
    않고 버렸다. 그래서 `기존 접근은 실패한다 — 제안 기법은 이를 해결한다.` 가
    `제안 기법은 이를 해결한다.` 로 잘렸다 — **문장의 앞 절반이 사라진 것**이고
    읽는 사람은 잘린 줄도 모른다(외부 검토가 재현).

    이제 앞부분이 (a) 알려진 라벨이거나 (b) 짧고 문장 부호가 없는 이름꼴일
    때만 뗀다. 판단이 안 서면 **그대로 둔다** — 지우는 쪽이 손해가 크다.
    """
    for sep in (" : ", ": ", " — "):
        head, found, rest = text.partition(sep)
        if not found or not rest.strip():
            continue
        label = head.strip().strip("*_`").strip()
        known = any(label.startswith(x) for x in _GIST_LABELS)
        # 이름꼴: 짧고, 문장을 끝내는 부호가 없고, 조사로 끝나지 않는다.
        name_like = (len(label) <= 14 and not re.search(r"[.!?。]", label)
                     and not re.search(r"(다|요|음|함)$", label))
        if known or name_like:
            return rest.strip()
        break      # 첫 구분자가 라벨이 아니면 뒤도 볼 것 없다
    return text


def _one_line_gist(paper: dict, sections: dict) -> str:
    """"이게 무슨 논문인가" 한 줄. 메일 본문에 논문마다 들어가는 전부다.

    **2026-09-05 개편.** 그전에는 논문마다 `무엇을·어떻게`·`방법 상세`·
    `실험 설정`·`핵심 결과`·`한계` 를 다 실었다. 논문 하나가 8~24줄이라
    6편이면 메일이 100줄을 넘었고, **읽는 사람이 "오늘 뭐가 있었나"를
    한눈에 못 봤다.**

    사용자 지적: "논문별로는 간단하게 뭐하는 논문인지만 써주고, 맨 아래에
    전체적인 동향 정리를 해줘야지."

    맞는 구조다. 논문 목록은 **훑는 것**이고 종합은 **읽는 것**이다. 둘을
    같은 밀도로 쓰면 둘 다 안 읽힌다. 자세한 내용은 저장된 요약 파일에
    그대로 남아 있고 링크로 원문에 간다 — 메일에서 빠질 뿐 사라지지 않는다.

    우선순위: 본문 요약의 한 줄 > 본문 요약의 첫 항목 > 초록 정리의 첫 항목.
    """
    if sections.get("one_liner"):
        return _plain(sections["one_liner"])
    if sections.get("overview"):
        return _plain(sections["overview"][0])
    brief = (paper.get("abstract_brief") or "").strip()
    for line in brief.splitlines():
        cleaned = _plain(_BULLET_RE.sub("", line.strip()))
        if not cleaned:
            continue
        cleaned = _strip_leading_label(cleaned)
        if cleaned:
            return cleaned
    return ""


def _paper_retraction_label(paper: dict) -> str:
    state = paper.get("_delivered_state")
    if state is None:
        return retraction_label(paper.get("arxiv_id", "?"))
    return {1: "[⚠ 철회된 논문]", 2: "[주의: 정정/우려 표명 이력]"}.get(state["retraction"], "")


def _paper_repro_label(paper: dict) -> str:
    outcome = paper.get("repro_outcome")
    if outcome is not None:
        status = outcome.get("status")
        if status == "timeout":
            return "[코드 재현 대기 시간 초과 — " + outcome["reason"] + "]"
        if status == "not_attempted":
            return "[" + outcome["reason"] + "]"
        if outcome.get("success"):
            reused = "기존 " if status == "cached" else ""
            return f"[{reused}코드 설치·실행 성공 — 논문 성능 수치 재현은 미확인]"
        if status == "unconfirmed":
            return "[코드 재현 결과 미확인 — 작업 종료 후 결과 기록 없음]"
        if outcome.get("reason") == "저장소 후보 없음":
            return "[코드 저장소를 찾지 못해 재현하지 못함]"
        attempts = outcome.get("log") or []
        last = attempts[-1] if attempts else {}
        detail = last.get("fail_detail") or outcome.get("reason") or "상세 기록 없음"
        return f"[코드 재현 실패 — {last.get('stage', '종료')} · {detail}]"
    state = paper.get("_delivered_state")
    if state is None:
        return repro_label(paper.get("arxiv_id", "?"))
    import evidence_state
    return "[" + evidence_state.state_label(state, "repro") + "]"


def _state_update_lines(result: dict) -> list[str]:
    """2026-09-10: 과거 상태 소식은 보내지 않는다. 오래된 미리보기 입력도 차단한다."""
    return []


def _date_label(paper: dict) -> str:
    """발표·관측·처리는 날짜가 같을 때도 서로 다른 사건이다."""
    def value(key: str) -> str:
        return str(paper.get(key) or "미기록")
    return (f"발표 {value('published')} · 최초 발견 {value('first_seen')} · "
            f"요약 생성 {value('summarized_at')}")


def _scope_lines(result: dict) -> list[str]:
    """집계 범위 밖의 연구 동향을 단정하지 않도록 매일 같은 경계를 알린다."""
    lines = ["■ 수집 범위와 해석 한계",
             "이번 수집 표본의 관찰이다. 분야 전체의 증가·감소를 뜻하지 않는다."]
    if result.get("since") or result.get("until"):
        lines.append(f"검색 창: {result.get('since', '미기록')} ~ {result.get('until', '미기록')}")
    for source, status_key, count_key in (("arxiv", "run_status", "arxiv_count"),
                                          ("s2", "s2_status", "s2_count")):
        if status_key in result:
            signature = (result.get("search_signatures") or {}).get(source, "미기록")
            lines.append(f"{source}: {result[status_key]} · 수집 {result.get(count_key, '미기록')}편 "
                         f"· 검색 지문 {signature}")
    lines.append("검색 설정·출처 장애·색인 지연에 따라 표본이 달라진다. done도 분야 전체 수집을 보장하지 않는다.")
    return lines


def _evidence_lines(result: dict) -> list[str]:
    """실제 인용된 자료만 대조용으로 싣는다. ID 존재를 의미 검증으로 부르지 않는다."""
    audit = result.get("citation_audit")
    if not audit:
        return []
    lines = ["■ 서술 근거 대조", "A=초록 · R=요약 결과 · S=원문 문장(인접 문장 포함)",
             f"인용 표시가 있는 본문 줄 {audit['cited_lines']}/{audit['lines']} · 주장 지지 여부는 미평가"]
    if audit["unknown"]:
        lines.append("⚠ 제공 자료에 없는 근거 ID: " + ", ".join(audit["unknown"]))
    if audit["title_only"]:
        lines.append("⚠ 제목만 인용한 주장 — 내용 근거가 아니다: " + ", ".join(audit["title_only"]))
    if audit["cited_lines"] < audit["lines"]:
        lines.append("⚠ 근거 ID가 없는 본문 줄이 있다. 원문 대조가 필요하다.")
    catalog = result.get("evidence_catalog") or {}
    for tag in audit["cited"]:
        item = catalog.get(tag)
        if item:
            snippet = _clip(item["text"], 600)
            if len(item["text"]) > 600:
                snippet += " (대조 발췌 일부)"
            lines.append(f"{tag} {item['title']} — {snippet}")
            if item.get("url"):
                lines.append(item["url"])
    return lines


# 카드의 깊이(2026-10-01 사용자 결정). 자리는 관련도가 정하고(§8-86), **깊이는 카드마다 분명히** 말한다 —
# "최종 5편 = 본문 논문만"으로 순위를 뒤집지 않는 대신, 원문을 읽은 카드와 초록만 본 카드가 한눈에 갈려야 한다.
# "원문 분석 완료"는 저장된 요약이 **실제로 있을 때만** 쓴다. 원문 일부만 반영된 요약이면 "원문 일부 분석"이다(규칙 7).
DEPTH_FULL = "원문 분석 완료"
DEPTH_PARTIAL = "원문 일부 분석"
DEPTH_ABSTRACT = "초록 기반 · 미검증"


def depth_label(paper: dict) -> str:
    """카드의 깊이 라벨. 처리 실패·요약 없음은 빈 문자열 — 그 카드는 기존 "미검증" 표시가 말한다."""
    deep_status = str(paper.get("deep_status") or "")
    if deep_status == "abstract_only" and (paper.get("abstract_brief") or "").strip():
        return DEPTH_ABSTRACT
    if deep_status.startswith("failed"):
        return ""
    arxiv_id = str(paper.get("arxiv_id") or "")
    if not arxiv_id or not summary_sections(arxiv_id):
        return ""
    return DEPTH_PARTIAL if coverage_label(arxiv_id) else DEPTH_FULL


def depth_counts(papers: list[dict]) -> str:
    """제목 옆 괄호 — "원문 분석 3 · 초록 기반 2". 라벨을 실제로 단 카드만 센다."""
    labels = [depth_label(p) for p in papers]
    full = sum(1 for x in labels if x in (DEPTH_FULL, DEPTH_PARTIAL))
    abstract = sum(1 for x in labels if x == DEPTH_ABSTRACT)
    parts = ([f"원문 분석 {full}"] if full else []) + ([f"초록 기반 {abstract}"] if abstract else [])
    return " · ".join(parts)


def _paper_entry(idx: int, paper: dict) -> str:
    score = paper.get("_score", {})
    arxiv_id = paper.get("arxiv_id", "?")
    korean = title_ko.label(paper)          # 원제는 지우지 않는다 — 번역은 해석이고 원제가 사실이다
    lines = [
        f"{idx}. {paper.get('title') or '(제목 없음)'}" + (f" ({korean})" if korean else ""),
    ]
    # 경고는 제목 바로 밑, 다른 어떤 정보보다 먼저 보여준다(M5 철회 / M7 인젝션).
    for warning in (_paper_retraction_label(paper), injection_label(arxiv_id)):
        if warning:
            lines.append(f"   {warning}")
    lines.append(f"   {_why_matched(score)}")   # "왜 걸렸나 :" 머리말은 뺐다(2026-09-15 사용자 요청) — 핵심 키워드부터 보인다
    if paper.get("plain_ko"):
        lines.append(f"   {PLAIN_KO_PREFIX}{' '.join(str(paper['plain_ko']).split())}")
    lines += [f"   {prefix}{text}" for prefix, text in research_value_lines(paper)]
    for heading, entries in _observation_sections(paper):
        lines.append(f"   {heading}")
        lines += [f"     {text}" + (f" <{url}>" if url else "") for text, url in entries]

    # Deep Layer(M1)가 실패한 논문만 예전의 "미검증 · 초록 기반"으로 남는다
    # — 나머지는 DB 에 실제 검증·재현 결과가 있으므로 그걸 그대로 보여준다.
    # deep_status 키 자체가 없는 경우(M1 이전 경로로 만들어진 결과)도
    # DB 조회 결과가 곧 사실이라 같은 경로로 보낸다.
    deep_status = str(paper.get("deep_status") or "")
    if deep_status == "abstract_only" and (paper.get("abstract_brief") or "").strip():
        # 본문을 못 받았지만 초록으로 정리는 했다(2026-09-04). **본문 요약과
        # 라벨을 절대 같이 쓰지 않는다**(규칙 8) — ⑤ 검증을 통과한 게 아니다.
        lines.append("   본문 비공개 — 초록만 보고 정리한 것이다")
        for ln in paper["abstract_brief"].strip().splitlines():
            if _plain(ln):
                lines.append(f"     {_reader(ln)}")
        lines.append(f"   [{DEPTH_ABSTRACT}]")
    elif deep_status.startswith("failed"):
        reason = deep_status.split(":", 1)[1].strip() if ":" in deep_status else "사유 미상"
        # S2 tldr 이 있으면 초록 발췌 대신 그걸 쓴다(M6) — 다만 S2 모델이 만든
        # 요약이지 우리 ⑤를 통과한 게 아니라 라벨을 다르게 단다. 검증된 요약과
        # 절대 같은 라벨을 쓰지 않는다(CLAUDE.md 8).
        tldr = paper.get("s2_tldr")
        if tldr:
            lines.append(f"   S2 한줄요약 : {tldr}")
            lines.append(f"   [미검증 · S2 TLDR] 처리 실패: {reason}")
        else:
            lines.append(f"   초록 발췌 : {_abstract_excerpt(paper)}")
            lines.append(f"   [미검증 · 초록 기반] 처리 실패: {reason}")
    else:
        # 검증된 요약이 있으면 그걸 싣는다. 없으면(요약 파일 유실 등) 예전처럼
        # 초록 발췌로 떨어진다 — "요약 없음"을 빈 요약으로 보여주지 않는다.
        sections = summary_sections(arxiv_id)
        if sections:
            # 요지 한 줄 → 그 아래 요약본 전체.
            #
            # **평문 메일에는 토글이 없다**(2026-09-05). HTML 판은 <details> 로
            # 접어 두고 펼치면 요약본이 나오지만, 평문은 접을 수가 없다.
            # 그렇다고 한 줄만 남기면 **HTML 을 차단한 사람만 내용이 없는 메일을
            # 받는다** — 그건 안 된다. 평문은 길어도 다 싣는다.
            gist = _one_line_gist(paper, sections)
            if gist:
                lines.append(f"   {mail_document.reader_text(_clip(gist, _GIST_CHARS))}")
            point = reading_point(paper)
            if point:
                lines.append(f"   읽을 포인트 — {point}")
            for label, key in (("무엇을·어떻게", "overview"), ("방법 상세", "method"),
                               ("실험 설정", "setup"), ("핵심 결과", "results")):
                if sections.get(key):
                    lines.append(f"   {label} :")
                    lines += [f"     - {_reader(b)}" for b in sections[key]]
            comparisons = _comparison_rows(paper)
            if comparisons:
                lines.append("   성능 비교 :")
                lines += [f"     - {text}" + (f" <{url}>" if url else "") for text, url in comparisons]
            if sections.get("author_limits"):
                lines.append(f"   저자가 명시한 한계 : {_reader(sections['author_limits'])}")
            if sections["limits"]:
                lines.append(f"   요약자의 해석 : {_reader(sections['limits'])}")
        else:
            lines.append(f"   초록 발췌 : {_abstract_excerpt(paper)}")
        # 수치 검증 표시("[검증 22/22 통과]")는 메일에서 뺐다(2026-09-14 사용자 결정: 받는 사람에게 의미가 없다).
        # 검증 자체는 저장 때 계속 돌고(server.save_summary) verification_label 은 내부 확인용으로 남는다.
        depth = depth_label(paper)
        labels = (f"   [{depth}]" if depth else "") + f"   {_paper_repro_label(paper)}"
        cov = coverage_label(arxiv_id)
        if cov:
            labels += f"   {cov}"
        lines.append(labels)
        code = code_ladder_line(arxiv_id)
        if code:
            lines.append(f"   {code}")
    link = paper_link(paper)
    if link:
        lines.append(f"   {link}")
    lines += _feedback_buttons_text(paper)
    # 근거 번호 지우기는 요약 줄에만(아래 _reader) — 카드 전체에 걸면 제목·링크 속 대괄호까지 지웠다(Codex 검토 2026-11-19).
    return "\n".join(mail_document.nominal_line(line) for line in lines)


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


# ── "그 밖에 걸린 논문" 절을 뺐다 (2026-09-07, 사용자 지시: "있어서 뭐해 저거")
#
# 관련도 순위 밖 논문 8편을 제목·키워드·링크만 한 줄씩 붙이던 절이었다.
# 뺀 근거는 그 목록이 실제로 무엇이었는지다 — 09-06 발송분 8편 전부가
# ★ 한 개(=동향어만 맞힌 논문)였고, 제목 말고는 아무 정보가 없었다.
# 메일 길이의 상당 부분을 먹으면서 "이 분야가 어디로 가는가"에는 기여하지
# 않았다.
#
# **동향을 놓치는 게 아니다.** 그 논문들은 그대로 살아 있다:
#   · 키워드별 적중 편수 집계 — 후보 전체를 세므로 편수는 그대로 나온다
#   · 오늘의 동향 정리 — trend_report.narrative 가 이 목록까지 받아서 쓰고,
#     실제로 09-06 서술이 각주에 있던 ZETA·HINT·RoboTok 을 이름으로 언급했다
# 즉 제목 나열이 사라졌을 뿐 그 논문들이 메일에서 사라진 게 아니다.
# `title_only_papers` 는 계속 만들어져 서술 입력으로 쓰인다 — 렌더링만 뺐다.


_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")

# 평문 메일에서 읽히게 만드는 최소한의 LaTeX 정리(2026-09-04 실측).
# 2608.28070 요약에 이렇게 찍혔다:
#   "입력은 산업용 부품의 표면 이미( $I_i \in \mathbb{R}^{H \times W \times C}$ )이며"
# 메일에는 MathJax 가 없으니 이건 그냥 읽을 수 없는 글자다. 요약 자체는
# 정확하고 근거 태그까지 붙어 있는데 형식 때문에 못 읽히면 손해다.
#
# **수식을 지우지 않는다** — 정보를 버리는 것이기 때문이다. 흔한 명령만
# 사람이 읽는 기호로 바꾸고 나머지는 백슬래시와 중괄호만 벗긴다.
_TEX_SYMBOLS = {
    "in": "∈", "times": "×", "leq": "≤", "geq": "≥", "neq": "≠", "le": "≤", "ge": "≥",
    "alpha": "α", "beta": "β", "gamma": "γ", "lambda": "λ", "delta": "δ", "pi": "π",
    "sigma": "σ", "mu": "μ", "theta": "θ", "epsilon": "ε", "tau": "τ", "phi": "φ",
    "cdot": "·", "approx": "≈", "sum": "Σ", "rightarrow": "→", "leftarrow": "←",
    "to": "→", "infty": "∞", "pm": "±", "sim": "~", "ll": "≪", "gg": "≫",
    "subset": "⊂", "cup": "∪", "cap": "∩", "forall": "∀", "exists": "∃",
    "partial": "∂", "nabla": "∇", "prod": "∏", "int": "∫", "sqrt": "√",
}
_TEX_MATH_RE = re.compile(r"\$+([^$]+?)\$+")
# 껍데기만 벗기는 명령(뒤의 중괄호 내용은 남긴다).
_TEX_WRAPPER_RE = re.compile(
    r"\\(?:mathbb|mathcal|mathrm|mathbf|mathit|text|textbf|textit|left|right|operatorname)\b\s*")
# \frac{a}{b} → a/b. 분수 구조를 살린다.
_TEX_FRAC_RE = re.compile(r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
# 남은 명령 이름. **\w 경계로 잡는다** — 부분 문자열 치환을 하면 안 된다.
_TEX_CMD_RE = re.compile(r"\\([A-Za-z]+)")
_TEX_BRACE_RE = re.compile(r"[{}]")


def _detex(fragment: str) -> str:
    r"""`$...$` 안쪽을 평문으로. 지우지 않고 읽히게만 만든다.

    **2026-09-08 정정.** 예전에는 `\in` → `∈` 같은 **부분 문자열 치환**을 했다.
    그래서 `\infty` 가 `∈fty` 가 되고 `\leftarrow` 가 `arrow` 가 됐다
    (`\left` 를 껍데기로 보고 지운 뒤 남은 `arrow`). `\frac{1}{2}` 는 중괄호만
    지워 `frac12` 였다. 강조가 빠지는 정도가 아니라 **무한대·방향·분수 구조가
    손상된 것**이라 읽는 사람이 뜻을 잘못 가져간다. 외부 검토가 재현했다.

    이제 명령을 **이름 단위로만** 바꾼다. 긴 이름이 짧은 이름에 먹히지 않는다.
    """
    out = _TEX_FRAC_RE.sub(r"(\1)/(\2)", fragment)
    out = _TEX_WRAPPER_RE.sub("", out)
    out = _TEX_CMD_RE.sub(lambda m: _TEX_SYMBOLS.get(m.group(1), m.group(1)), out)
    out = _TEX_BRACE_RE.sub("", out)
    return re.sub(r"\s+", " ", out).strip()


def _reader(line: str) -> str:
    """메일 요약 줄 — 마크다운을 걷고 문장 근거 번호·확인 등급을 지운다(2026-11-19 사용자: "읽는 데 방해된다")."""
    return mail_document.reader_text(_plain(line))


def _plain(line: str) -> str:
    """평문 메일에 마크다운이 새지 않게 한다.

    2026-09-04 실측: 같은 프롬프트인데 gemini-flash-latest 는 `**무엇을 하려
    했는가**` 로, gemini-flash-lite-latest 는 굵게 없이 답했다. 모델을 회전
    시키니(§8-38-1) 한 메일 안에서 두 형식이 섞여 나온다. 프롬프트로
    "굵게 쓰지 마라"를 거는 것보다 받는 쪽에서 지우는 게 확실하다 —
    모델이 지시를 지키는지에 형식이 의존하면 안 된다.
    """
    out = _MD_BOLD_RE.sub(r"\1", line)
    out = _TEX_MATH_RE.sub(lambda m: _detex(m.group(1)), out)
    return re.sub(r"\s+", " ", out).strip()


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


def _h1(text: str, note: str = "") -> str:
    """메일의 **절 제목**. 한 통 안에서 크기·굵기가 같아야 계층이 보인다(2026-09-20 사용자 지적 —
    절마다 제각각이라 어디가 새 절인지 안 보였다). `오늘의 동향 정리` 만 18px 로 한 단계 위다(머리 절)."""
    text, note = readable_heading(text), readable_heading(note)
    tail = (f'<span style="color:{_MUTED};font-size:12px;font-weight:400;margin-left:6px;">{_esc(note)}</span>'
            if note else "")
    # 2026-09-30 시안: 절마다 위에 가는 줄을 긋고 제목을 18px 로 — 메일이 길어도 절 경계가 한눈에 보인다.
    return (f'<p style="background-color:{mail_document.CANVAS_BG};color:{_INK};font-size:18px;font-weight:700;'
            f'border-top:1px solid {_LINE};padding-top:18px;margin:30px 0 10px;">{_esc(text)}{tail}</p>')


def _h2(text: str) -> str:
    """절 **안**의 소제목(상승·하락·가중치 변화·신규·이유·검색 영향…).

    굵게, 그리고 회색이 아니라 `_INK` 다 — 회색 평체로 두면 바로 아래 목록에 묻혀서
    제목인지 항목인지 구별이 안 된다."""
    # 시안의 h3 — 청록 13px 굵게. 회색 평체가 아니라서 아래 목록과 여전히 구별된다.
    return (f'<div style="background-color:{_PAPER_BG};color:{_ACCENT};font-size:13px;font-weight:700;'
            f'margin:16px 0 6px;">{_esc(text)}</div>')


# 주간 브리프의 흰 영역에는 안쪽 여백이 없어서 제목·칩·본문이 흰 바탕의 왼쪽 경계에 붙어 있었다
# (2026-10-06 사용자 지적, 받은 메일 캡처). 위쪽 논문 카드는 `mail_layout.box` 가 `12px 14px` 를 주는데
# 이 절들만 맨 div 라 그랬다. **바깥 회색 폭·본문 폭은 건드리지 않는다** — 흰 블록 안쪽만 띄운다.
_BLOCK_PAD = "12px 14px"


def _block(content: str) -> str:
    """주간 브리프 한 절의 흰 바탕을 한 겹으로 묶고 안쪽 여백을 준다.

    안에 든 조각들도 저마다 흰 바탕을 들고 있어(다크모드 대비, 위 `_h2`·`_chip`) 겹쳐도 색이 달라지지
    않는다. 빈 내용이면 빈 흰 상자를 남기지 않는다 — 제목만 뜬 빈 절과 같은 병이다(`_has_auto_change`).
    """
    if not content:
        return ""
    return f'<div style="background-color:{_PAPER_BG};padding:{_BLOCK_PAD};">{content}</div>'


WINDOW_SHARE_MIN_PP = 0.5      # 비율 변화가 이보다 작으면 상승·하락으로 부르지 않는다
WINDOW_MOVES_MAX = 8           # 상승·하락 합쳐 변화 폭이 큰 순으로 — 편수 기준일 때의 상위 8개와 같은 분량


def _no_compare_line(mv: dict) -> str:
    """증감을 안 낸 까닭 한 줄. 평문·HTML 이 같이 쓰고 `saved_digest` 가 되읽는다."""
    if mv.get("collection_changed"):
        return f"{mv['collection_changed']} 에 논문 검색 방식이 바뀌어 증감을 내지 않았다."
    return f"직전 {mv.get('days', 7)}일에는 관측이 없어 증감을 내지 않았다."


def _window_moves(mv: dict) -> tuple[list, list]:
    """(상승, 하락) — 행은 (키워드, 이번 편수, 직전 편수, 이번 비율 %, 비율 변화 %p).

    2026-10-22 내용 검토: 편수 차이로 가르니 그 주 수집량이 줄면(1,092→719편) 거의 모든 키워드가 "하락" 이었다 — 동향이 아니라 수집량이었다.
    그래서 **그 기간 관련 논문 중 그 키워드가 차지한 비율**의 변화로 가른다. 직전 구간 관측이 없으면 둘 다 비운다 — 0→N 을 급증으로 읽으면 안 된다."""
    now_n, prev_n = mv.get("papers", (0, 0))
    if not mv.get("comparable") or not now_n or not prev_n:
        return [], []
    # 전체 셈(`all_keywords`)이 있으면 그것으로 고른다 — `keywords` 는 편수 차이로 걸러 상위 8개만 남긴 것이라 편수가 같고 비율만 변한
    # 키워드가 빠진다(Codex 검토 2026-10-22). 저장 메일에서 다시 그릴 때는 저장된 줄(`keywords`)뿐이다.
    raw = []
    for kw, now, prev in (mv.get("all_keywords") or mv.get("keywords") or []):
        # 반올림 전 값으로, 분수로 판정한다 — 0.49%p 가 "+0.5%p 상승" 이 되지 않게, 정확히 0.5%p 가 부동소수점 오차(0.4999…)로 빠지지 않게(Codex 검토).
        exact = Fraction(100 * now, now_n) - Fraction(100 * prev, prev_n)
        if abs(exact) >= Fraction(str(WINDOW_SHARE_MIN_PP)):
            raw.append((kw, now, prev, 100 * now / now_n, float(exact)))
    raw.sort(key=lambda r: (-abs(r[4]), r[0]))
    rows = [(kw, now, prev, round(share, 1), round(delta, 1)) for kw, now, prev, share, delta in raw[:WINDOW_MOVES_MAX]]
    return [r for r in rows if r[4] > 0], [r for r in rows if r[4] < 0]


def _window_html(scan_result: dict) -> str:
    """최근 창 셈의 HTML 판. 값은 평문판(`_window_section`)과 같은 dict 하나에서 나온다 —
    두 판이 갈라지면 같은 메일 안에서 숫자가 달라진다(§8-70 이 그 사고였다)."""
    mv = scan_result.get("trend_window")
    if not mv:
        return ""
    days = mv.get("days", 7)
    now_n, prev_n = mv.get("papers", (0, 0))
    d_now, d_prev = mv.get("days_covered", (0, 0))
    comparable = bool(mv.get("comparable"))
    up, down = _window_moves(mv)

    head = _h2

    def move_row(kw: str, now: int, prev: int, share: float, delta: float) -> str:
        colour, arrow = (_RISE_INK, "▲") if delta > 0 else (_FALL_INK, "▼")
        sign = "+" if delta > 0 else "−"
        return (f'<div style="background-color:{_PAPER_BG};font-size:13px;margin:2px 0;padding-left:10px;">'
                f'<span style="color:{colour};">{arrow}</span> '
                f'<span style="color:{_INK};">{_esc(kw)}</span> '
                f'<span style="color:{_MUTED};">· {share:.1f}%</span> '
                f'<span style="color:{colour};">{sign}{abs(delta):.1f}%p</span> '
                f'<span style="color:{_MUTED};font-size:12px;">({now}편 / 직전 {prev}편)</span></div>')

    out = ""
    if comparable:
        out += (f'<p style="background-color:{_PAPER_BG};color:{_INK};font-size:13px;margin:0;">'
                f'관련 논문 <b>{now_n}편</b> <span style="color:{_MUTED};">(직전 {prev_n}편)</span></p>'
                f'<p style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;margin:0;">'
                f'관측일 {d_now}일 / 직전 {d_prev}일</p>')
    else:
        out += (f'<p style="background-color:{_PAPER_BG};color:{_INK};font-size:13px;margin:0;">'
                f'관련 논문 <b>{now_n}편</b> <span style="color:{_MUTED};">· 관측일 {d_now}일</span></p>'
                f'<p style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;margin:0;">'
                f'{_no_compare_line(mv)}</p>')
    up_html = (head("상승") + "".join(move_row(*row) for row in up)) if up else ""
    down_html = (head("하락") + "".join(move_row(*row) for row in down)) if down else ""
    if up_html and down_html:
        # 2026-09-30 시안: 상승·하락을 나란히. 이메일에선 flex/grid 가 안 먹으니 표 두 칸으로 편다.
        out += (f'<table role="presentation" style="width:100%;border-collapse:collapse;"><tr>'
                f'<td style="background-color:{_PAPER_BG};vertical-align:top;width:50%;padding:0 14px 0 0;">{up_html}</td>'
                f'<td style="background-color:{_PAPER_BG};vertical-align:top;width:50%;padding:0 0 0 14px;'
                f'border-left:1px solid #EEF1F3;">{down_html}</td></tr></table>')
    else:
        out += up_html + down_html
    if not comparable:
        rows = "".join(
            f'<div style="background-color:{_PAPER_BG};font-size:13px;margin:2px 0;padding-left:10px;">'
            f'<span style="color:{_INK};">{_esc(kw)}</span> '
            f'<span style="color:{_MUTED};">· {now}편</span></div>'
            for kw, now, _prev in (mv.get("keywords") or []))
        if rows:
            out += head("키워드 (이번 창 편수)") + rows
    # "핵심 키워드 밖 반복 관측"·"자리에 못 든 후보에서 자주 나온 말" 은 2026-10-22 사용자 결정으로 뺐다 — "bridge this gap",
    # "existing benchmarks" 같은 논문 상투어가 올라와 동향 정보가 아니었다(내용 검토). 집계(`terms`·`reserve_terms`)는 그대로 남는다.
    out += (f'<p style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;margin:8px 0 0;">'
            f'비율 = 그 키워드에 걸린 논문 / 그 기간 관련 논문. 수집량이 달라도 비교할 수 있게 비율로 본다.</p>') if (up or down) else ""
    return _h1(f"최근 {days}일 흐름") + _block(out)


def _reserve_html(scan_result: dict) -> str:
    """자리 밖 후보 집계의 HTML 판. 값은 평문판과 같은 dict 하나에서 나온다."""
    rv = scan_result.get("reserve_terms")
    if not rv or not rv.get("count"):
        return ""
    body = "".join(_chip(f"{term} · {n}편") for term, n in (rv.get("terms") or []))
    if body:
        body = f'<div style="background-color:{_PAPER_BG};">{body}</div>'
    if not body:
        body = (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;'
                f'margin:2px 0;padding-left:10px;">여러 편에 겹치는 말이 없었다</div>')
    return _h2(f'자리에 못 든 후보 {rv["count"]}편에서 자주 나온 말') + body


def _window_days(ch: dict) -> int:
    """절 제목에 쓸 기간. `days` **인자**가 아니라 실제 창에서 잰다 — 경계가 "지난 보고 이후"라
    (2026-09-19) 회차가 밀리면 6일, 한 주를 거르면 14일이 된다. 인자를 그대로 쓰면 제목이 거짓말을 한다."""
    try:
        start, end = (datetime.fromisoformat(t) for t in ch["window"])
        return max(1, round((end - start).total_seconds() / 86400))
    except (KeyError, TypeError, ValueError):
        return int(ch.get("days") or 7)


def _agent_labels() -> tuple[dict, dict]:
    """op·실패 사유 라벨은 `agent_maintenance` 가 주인이다 — 여기 베껴 두면 op 을 늘린 날 두 이름으로 불린다.
    늦은 import 인 이유는 `agent_maintenance` 가 무겁고(term_discovery 등) digest 를 부르는 쪽이 많아서다."""
    try:
        import agent_maintenance
        return agent_maintenance.OP_LABELS, agent_maintenance.FAIL_LABELS
    except Exception:      # noqa: BLE001 — 라벨을 못 읽어도 절은 나간다(규칙 6)
        return {}, {}


def _agent_action_line(action: dict, labels: dict) -> str:
    op = labels.get(action.get("op"), action.get("op"))
    weight = f" → {action['weight']}" if action.get("weight") is not None else ""
    if action.get("before_weight") is not None:
        weight = f" {action['before_weight']:g} → {action['weight']:g}"
    basis = _BASIS_LABEL.get(action.get("basis"), "")
    if action.get("basis") == "precision":
        from agent_maintenance import basis_label
        basis = basis_label(action)
    return f"{op} : {action.get('term')}{weight}" + (f"  [{basis}]" if basis else "")


def _shadow_line(shadow: dict) -> str:
    """검색어를 바꾼 주에만 나온다. 격리 검색으로 **실제로 다시 찾아본** 결과이고 기록만 한다(차단 없음)."""
    overlap = shadow.get("topk_overlap")
    return (f"검색어 변경을 격리 검색으로 재 보면 : 적격 {shadow.get('eligible_before')} → "
            f"{shadow.get('eligible_after')}편 (잃음 {shadow.get('eligible_lost')}편, "
            f"상위 겹침 {overlap if overlap is not None else '미측정'})")


# 눈으로 훑는 절이다(2026-09-20 사용자 요청). 그전에는 모든 변화를 문장으로 죽 늘어놨는데,
# "무엇이 올라갔고 뭐가 새로 생겼나"를 알려면 한 줄씩 읽어야 했다. 방향과 상대 크기를 먼저 보이고
# 정확한 값은 옆에 작게 둔다 — 전부는 운영 화면과 DB 에 그대로 있다.
MIN_DELTA = 0.1          # 이보다 작게 움직인 것은 건수만. 주간 메일에서 `1.0 → 1.05` 는 읽을 값이 아니다
TOP_MOVES = 3            # 방향마다 큰 것 몇 개까지. 나머지는 "그 밖에 N건"
BAR_BLOCKS = 10

_KIND_LABEL = {"core": "핵심어", "s2_seed": "검색어", "exclude": "제외어", "target": "도메인"}
# 색은 뜻이다. 아래 `_UP_COLOR`·`_NAVY`·`_FLAG_INK` 와 같은 값인데, 팔레트가 이 절보다 아래에 정의돼 있어
# 여기서는 값으로 적는다(팔레트를 위로 옮기면 이 절 말고도 딸려 오는 게 많다).
_NEW_INK = "#0B7A3B"     # 새로 들어온 것 — 이 절에서 가장 먼저 봐야 할 것이라 초록
_RISE_INK = "#12266B"    # 올라감 — 기존 본문 파랑
_FALL_INK = "#8A4B00"    # 내려감 — 빨강은 "고장"으로 읽힌다. 가중치 하락은 고장이 아니다
_ORIGIN_LABEL = {"feedback": "반응", "agent": "에이전트", "user": "사용자", "rollback": "되돌리기"}


def _origins_text(origins) -> str:
    """누가 건드렸나. 여럿이면 함께 적는다 — 하나만 적으면 나머지 기여가 사라진다."""
    names = [_ORIGIN_LABEL.get(o, o) for o in (origins or ())]
    return "·".join(names)


def _origin_tags(origins) -> str:
    return "".join(f"[{_ORIGIN_LABEL.get(o, o)}]" for o in (origins or ()))


def _auto(items) -> list:
    """자동으로 일어난 것만. 사용자가 직접 한 것은 건수로만 적는다 — 이 절의 주인공은 시스템이 배운 것이다."""
    return [x for x in (items or []) if any(o in ("feedback", "agent") for o in (x.get("origins") or ()))]


def _split_moves(ch: dict) -> tuple[list, list, int]:
    """(올라간 것, 내려간 것, 작게 움직여 감춘 수). 큰 것부터 `TOP_MOVES` 개씩."""
    moved = _auto([w for w in (ch.get("weights") or []) if w.get("origins")])
    big = [w for w in moved if abs(w["delta"]) >= MIN_DELTA]
    up = sorted([w for w in big if w["delta"] > 0], key=lambda w: -w["delta"])
    down = sorted([w for w in big if w["delta"] < 0], key=lambda w: w["delta"])
    hidden = len(moved) - len(up[:TOP_MOVES]) - len(down[:TOP_MOVES])
    return up[:TOP_MOVES], down[:TOP_MOVES], max(0, hidden)


def _bar(delta: float, biggest: float) -> int:
    """막대 칸 수. **가장 큰 변화를 기준으로 한 상대 길이**다 — 절대 눈금이 아니다."""
    if biggest <= 0:
        return 1
    return max(1, min(BAR_BLOCKS, round(BAR_BLOCKS * abs(delta) / biggest)))


def _move_facts(w: dict) -> str:
    """정확한 값은 **보조 정보**다 — 막대 아래에 작게 둔다. 소수 둘째 자리까지 고정한다:
    `:g` 는 1.0 을 `1` 로 줄여 `1 → 1.8` 처럼 자리수가 들쭉날쭉해진다."""
    sign = "+" if w["delta"] > 0 else "−"
    return f"{w['before']:.2f} → {w['after']:.2f} ({sign}{abs(w['delta']):.2f})"


_BASIS_LABEL = {"precision": "정밀도 근거", "feedback": "반응 근거", "trend": "동향 근거", "feedback+trend": "반응·동향 근거", "maintenance": "관측 근거",
                "external": "외부 정찰 근거", "feedback+external": "반응·외부 정찰 근거", "trend+external": "동향·외부 정찰 근거",
                "feedback+trend+external": "반응·동향·외부 정찰 근거"}      # agent_maintenance.BASIS_LABELS 와 같다(테스트가 본다)


def _reason_groups(applied: list) -> list[tuple[str, str, list[str]]]:
    """[(키워드, 근거 딱지, [사유…])]. 한 주에 같은 말에 가중치와 검색어가 함께 적용되는데
    (실측 `defect detection`), 행동마다 줄을 나누면 같은 이름이 두 번 나오고 이유가 쪼개진다.
    사유 문장은 모델이 쓴 그대로 옮긴다. 근거 딱지는 **무엇을 보고 정했나**라 사유와 다른 정보다."""
    groups: dict[str, list[str]] = {}
    basis: dict[str, str] = {}
    for action in applied or []:
        reason = (action.get("reason") or "").strip()
        if action.get("term") and reason:
            groups.setdefault(action["term"], []).append(reason)
            label = _BASIS_LABEL.get(action.get("basis"))
            if action.get("basis") == "precision":
                from agent_maintenance import basis_label
                label = basis_label(action)
            if label:
                basis.setdefault(action["term"], label)
    return [(term, basis.get(term, ""), reasons) for term, reasons in groups.items()]


def _impact_rows(agent: dict) -> list[tuple[str, str]]:
    """[(이름, 값)]. 라벨과 값을 가르면 눈이 값 열만 따라 내려간다 — 한 줄에 이어 붙이면 그게 안 된다."""
    rows: list[tuple[str, str]] = []
    shadow, impact = agent.get("shadow"), agent.get("impact")
    if shadow:
        rows.append(("적격 논문", f"{shadow.get('eligible_before')} → {shadow.get('eligible_after')}"))
        rows.append(("잃은 논문", str(shadow.get("eligible_lost"))))
        overlap = shadow.get("topk_overlap")
        rows.append(("상위 겹침", f"{overlap:.2f}" if isinstance(overlap, (int, float)) else "미측정"))
    if impact:
        rows.append(("새로 걸린 논문", str(impact.get("gained"))))
        rows.append(("빠진 논문", str(impact.get("lost"))))
        rows.append(("Top-K 교체", str(impact.get("topk_changed"))))
    return rows


def _has_auto_change(ch: dict) -> bool:
    """자동으로 일어난 것이 하나라도 있나. **없으면 절 자체를 넣지 않는다.**

    2026-09-20: 사용자 revision 줄을 뺀 뒤, 그 주에 사람이 직접 고친 것만 있으면 `collect` 는 값을
    돌려주는데 이 절에는 실을 게 없어 **머리말만 남았다**. 빈 제목은 "뭔가 있나" 하고 눈을 끌고
    아무것도 주지 않는다 — `pending_report` 와 같은 철학으로 통째로 뺀다.
    """
    up, down, hidden = _split_moves(ch)
    agent = ch.get("agent") or {}
    # 2026-09-20 Codex 검토 #4 는 `hidden` 자체를 여기서 참으로 셌다 — 그때는 감춘 건수가 꼬리 줄로
    # 나갔기 때문이다. 2026-10-06 사용자 요청으로 그 문구를 뺐으므로, `hidden` 만 있는 주는 **그릴 것이
    # 없다**. 그대로 두면 제목만 뜨고 아무것도 없는 빈 절이 나간다(위 docstring 의 바로 그 병).
    # 판정을 `_changes_tail` 에 맡겨 "꼬리에 실리는 것"과 "절을 띄우는 조건"이 갈라지지 않게 한다.
    return bool(up or down or _auto(ch.get("added")) or _auto(ch.get("removed"))
                or _reason_groups(agent.get("applied")) or _impact_rows(agent) or agent.get("failed")
                or _changes_tail(ch, hidden))


# ── 외부 정찰 절의 안내 문장(2026-10-12 사용자 지적: "보여주기만 하지 말고 사용자가 알아먹을 수 있게") ──────────────────
# 상자마다 (1) 이게 무엇인지 (2) 숫자가 무슨 뜻인지 (3) 에이전트가 이걸로 무엇을 하는지를 **정해진 문장**으로 붙인다. 모델이 쓰지 않는다 —
# "할 일" 문장은 `agent_maintenance.validate` 가 실제로 강제하는 조건(놓친 외부 논문 2편·가중치 0.7 이하·관심 밖 충돌)과
# `external_scout.watchlist`(8주) 그대로다. 그 상수가 바뀌면 test_external_scout 가 이 문장과 어긋난 것을 잡는다.
SCOUT_GUIDE = "매주 우리 검색과 따로 외부에서 관련 연구를 찾아 공식 자료로 확인하고, 그중 에이전트가 무엇을 놓쳤는지 점검합니다."
MISSED_HEADING = "에이전트가 놓친 연구"
STAGE_HELP = {
    "검색 소스가 못 가져옴": "우리 검색어·검색처로는 잡히지 않았습니다.",
    "가져왔으나 핵심어에 안 걸림": "검색에는 들어왔지만 제목·초록에 핵심 키워드가 없어 뒤로 밀렸습니다.",
    "관련인데 자리에서 밀림": "핵심 키워드에는 걸렸지만 그날 메일 자리 안에 들지 못했습니다.",
}
ACTION_PREFIX = "에이전트가 할 일: "
MISSED_RULE = ("같은 용어가 놓친 논문 2편 이상에 나오면 주간 관리가 그 용어를 키워드로 더할지 검토합니다"
               "(가중치 0.7 이하로 시작, 관심 밖으로 표시한 논문의 용어는 더하지 않음). 실제로 바뀐 것이 있으면 아래 '검색 기준 변화'에 나옵니다.")
MISSED_ACTION = ACTION_PREFIX + MISSED_RULE
AXES_GUIDE = ("지금 핵심 키워드에 없는 연구 방향입니다. 근거 논문은 공식 제목·초록에 그 용어가 그대로 있는지 확인한 것이고, "
              "분야 전체가 커지는지는 확인하지 않았습니다.")
AXES_RULE = ("최근 8주 정찰에서 근거 2편 이상으로 확인된 연구축을 계속 지켜봅니다. "
             "놓친 근거 논문이 2편 이상이면 주간 관리가 키워드 추가를 검토합니다.")
AXES_ACTION = ACTION_PREFIX + AXES_RULE
AXIS_BUTTON_HELP = ("연구축 버튼은 다음 주간 관리에 들어갑니다. 받는 분마다 마지막에 누른 것 하나로 세어 많은 쪽을 따르고, 같으면 바꾸지 않습니다. "
                    "더 보고 싶음이 많으면: 놓친 근거가 2편에 못 미쳐도 이 반응으로 키워드 추가를 검토합니다(이 반응만으로 더할 때 가중치 0.7 이하). "
                    "관심 밖이 많으면: 이 용어를 키워드·검색어로 더하지 않고 추적을 멈춥니다.")
WATCH_GUIDE = "이번 주 후보에는 없지만 최근 8주 정찰에서 근거가 확인돼 계속 지켜보는 연구축입니다. 채택 여부와 관계없이 지켜봅니다."
AXIS_WANTED_NOTE = "더 보고 싶음 반응 — 주간 관리가 키워드 추가를 검토합니다"
STOPPED_PREFIX = "관심 밖 반응으로 추적을 멈춘 연구축: "


def _capture_sentence(sc: dict) -> str:
    """정찰 대비 수집 세 수치를 한 문장으로. 셋은 포함 관계다(가져온 것 ⊇ 핵심어 적중 ⊇ 메일, `external_scout.capture_summary`)."""
    c = sc["capture"]
    text = (f"이번 주 확인한 외부 연구 중 우리 검색 기간과 겹치는 {c['evaluable']}편: 우리 검색이 가져온 것 {c['retrieved']}편 · "
            f"그중 핵심어에 걸린 것 {c['core_hit']}편 · 메일에 실린 것 {c['delivered']}편.")
    rest = sc["verified"] - c["evaluable"]
    if rest > 0:
        text += f" 나머지 {rest}편은 우리 마지막 검색 뒤에 나왔거나 관측 시작 전 논문이라 비교하지 않았습니다."
    return text


def _stage_help(missed: list[dict]) -> list[str]:
    """놓친 목록에 실제로 나온 단계만 설명한다(나온 순서)."""
    seen = list(dict.fromkeys(m["stage"] for m in missed if m["stage"] in STAGE_HELP))
    return [f"· {stage} — {STAGE_HELP[stage]}" for stage in seen]


def _external_scout_lines(scan_result: dict) -> list[str]:
    """외부 정찰 절(2026-09-30) — 평문. 값은 HTML 판과 같은 dict 하나(`external_scout`)."""
    sc = scan_result.get("external_scout")
    if not sc:
        return []
    lines = ["", "▶ 외부 정찰 — 이번 주 검증된 외부 연구 %d편" % sc["verified"], f"   {SCOUT_GUIDE}", f"   {_capture_sentence(sc)}"]
    if sc["missed"]:
        lines += [f"   {MISSED_HEADING}"] + [f"   {line}" for line in _stage_help(sc["missed"])]
    for m in sc["missed"]:
        lines.append(f"   - {m['title']}" + (f" ({m['venue']})" if m["venue"] else "") + f" — {m['stage']}")
        if m["link"]:
            lines.append(f"     {m['link']}")
    if sc["missed"]:
        lines.append(f"   {MISSED_ACTION}")
    if any(item.get("_feedback_links") for item in (sc.get("axes") or []) + (sc.get("watch") or [])):
        lines.append(f"   {AXIS_BUTTON_HELP}")
    for line in _axis_lines(sc.get("axes") or []):
        lines.append(f"   {line}")
    for line in _watch_lines(sc.get("watch") or [], sc.get("stopped") or []):
        lines.append(f"   {line}")
    return lines


AXES_HEADING = "관심 분야의 신규 연구축 후보 (현재 키워드 밖 · 분야 성장세는 확인하지 않음)"
_MISS_LABELS = {"not_retrieved": "검색 못 가져옴", "no_core_hit": "핵심어 불일치", "ranked_out": "순위에서 밀림"}


def _axis_rows(a: dict) -> list[str]:
    """연구축 하나의 근거 줄들(2026-10-08 외부 검토 반영). 무엇을 확인했고 무엇은 모르는지 가른다:
    근거 논문 = Python 이 공식 제목·초록에서 용어를 확인한 논문 수 · 놓친 것 = 그 근거 중 우리 검색이 놓친 단계 ·
    우리 검색 결과 = 같은 창에 우리 검색에 처음 들어온 후보 중 용어 포함 편수/전체(키워드가 바뀌면 두 창의 조건이 달라 성장세가 아니다).
    2026-10-12: 숫자를 문장으로 풀고("7/7504편" → "7편(전체 7504편 중)") 증감으로 읽지 말라고 그 줄에 적는다."""
    rows = []
    if a.get("summary"):
        rows.append(f"정찰 설명: {a['summary']}")
    missed = a.get("missed") or {}
    miss = (f" 중 우리가 놓친 것 {sum(missed.values())}편(" + " · ".join(f"{_MISS_LABELS.get(k, k)} {n}" for k, n in missed.items()) + ")"
            if missed else "")
    rows.append(f"근거 논문 {a['papers']}편{miss}")
    if isinstance(a.get("recent"), int) and isinstance(a.get("previous"), int):
        # 분모가 0 이면 "0편 나왔다"가 아니라 그 창의 후보 기록이 없는 것이다(2026-10-10 실측: 후보 기록이 9/15 부터라 첫 몇 주의 직전 창은 비어 있다).
        window = lambda n, d: "기록 없음" if d == 0 else f"{n}편" + (f"(전체 {d}편 중)" if isinstance(d, int) else "")
        rows.append(f"우리 검색 결과에서 이 용어가 나온 논문: 최근 4주 {window(a['recent'], a.get('recent_total'))} · "
                    f"직전 4주 {window(a['previous'], a.get('previous_total'))} — 검색 조건이 달라 증감으로 읽지 않습니다")
    if a.get("first_week"):
        rows.append(f"추적: {a['first_week']}부터" + (f" · {AXIS_WANTED_NOTE}" if a.get("reaction") == "wanted" else ""))
    # 대표 근거 논문(2026-10-10 외부 검토: "그래서 어떤 논문이 이 연구축을 뒷받침하나"). 링크는 발송 직전 감사를 다시 거친다.
    for e in (a.get("evidence") or [])[:2]:
        rows.append(f"근거: {e['title']} ({e['stage']})" + (f" {e['link']}" if e.get("link") else ""))
    return rows


def _axis_button_text(item: dict) -> list[str]:
    links = item.get("_feedback_links") or {}
    import feedback_links
    shown = [f"{label} {links[action]}" for action, label in feedback_links.AXIS_ACTIONS if links.get(action)]
    return ["반응 : " + " · ".join(shown)] if shown else []


def _axis_lines(axes: list[dict]) -> list[str]:
    out = [AXES_HEADING, AXES_GUIDE, AXES_ACTION] if axes else []
    for a in axes:
        out += [f"* {a['term']}"] + [f"    {row}" for row in _axis_rows(a) + _axis_button_text(a)]
    return out


WATCH_HEADING = "외부 정찰이 추적 중인 연구축"
_WATCH_STATUS = {"watching": "추적 중", "in_profile": "검색어로 채택 — 이제 일일 검색이 본다", "dormant": "4주째 새 근거 없음",
                 "user_out": "관심 밖 반응으로 추적 멈춤"}


def _watch_row(w: dict) -> str:
    """추적 목록 한 항목(2026-10-10 사용자 결정: 정찰이 찾은 연구축은 채택되지 않아도 계속 본다). 값은 external_scout.watchlist 가 센 것."""
    return (f"처음 발견 {w['first_week']} · 누적 근거 {w['papers_total']}편 · 이번 주 새 근거 {w['new_this_week']}편 · "
            f"{_WATCH_STATUS.get(w['status'], w['status'])}" + (f" · {AXIS_WANTED_NOTE}" if w.get("reaction") == "wanted" else ""))


def _watch_lines(watch: list[dict], stopped: list[str] | None = None) -> list[str]:
    out = [WATCH_HEADING, WATCH_GUIDE] if watch or stopped else []
    for w in watch:
        out += [f"* {w['term']}", f"    {_watch_row(w)}"] + [f"    {row}" for row in _axis_button_text(w)]
    if stopped:
        out.append(STOPPED_PREFIX + " · ".join(stopped))
    return out


def _axis_buttons_html(item: dict) -> str:
    """연구축 버튼 둘(2026-10-12). 논문 카드 버튼과 같은 모양이고 `_feedback_links` 가 있을 때만 싣는다."""
    links = item.get("_feedback_links") or {}
    import feedback_links
    buttons = "".join(
        f'<a href="{_esc(links[action])}" style="display:inline-block;margin:0 6px 4px 0;padding:5px 11px;'
        f'background-color:#FFFFFF;border:1px solid #BFCBD3;border-radius:6px;color:#394B5A;'
        f'font-size:12px;font-weight:400;text-decoration:none;">{_esc(label)}</a>'
        for action, label in feedback_links.AXIS_ACTIONS if links.get(action))
    return f'<div style="background-color:{_PAPER_BG};margin:5px 0 0 10px;">{buttons}</div>' if buttons else ""


def _guide_html(text: str, margin: str = "2px 0 6px") -> str:
    return f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12.5px;line-height:1.55;margin:{margin};">{_esc(text)}</div>'


# ── 외부 정찰 HTML(2026-10-19 개편) ──────────────────────────────────────────────────────────────────────────────
# 사용자: "외부정찰 결과를 좀더 가독성 있게". 그날 메일은 안내 문단 다섯 개와 "에이전트가 할 일" 두 번이 사실(놓친 논문·연구축) 사이에 끼어
# 무엇을 봐야 하는지 묻혔다. HTML 만 바꾼다 — 숫자는 한 줄 깔때기, 놓친 논문은 표, 연구축은 상자 하나에 칩·설명·근거, 추적 목록은 표,
# 규칙 설명(할 일·버튼)은 맨 아래 상자 하나로 모은다. **평문은 그대로다** — 형식 수정본(`saved_digest._scout_from_lines`)이 그 글자를 읽는다.
SCOUT_FUNNEL = (("evaluable", "비교한 외부 연구"), ("retrieved", "우리 검색이 가져옴"), ("core_hit", "핵심어에 걸림"), ("delivered", "메일에 실림"))
AXES_TITLE = "신규 연구축 후보"
AXES_NOTE = "현재 핵심 키워드 밖의 연구 방향 · 근거 논문은 공식 제목·초록에 용어가 있는지 확인한 것 · 분야 성장세는 확인하지 않음"
WATCH_TITLE = "계속 추적 중인 연구축"
RULES_TITLE = "에이전트가 이 결과로 하는 일"
_WATCH_HEAD = ("연구축", "처음 발견", "누적 근거", "이번 주 새 근거", "상태")


def _num(n: object) -> str:
    return f"{n:,}" if isinstance(n, int) else str(n)


def _text_div(inner: str, *, size: str = "13px", color: str = "", margin: str = "0") -> str:
    return (f'<div style="background-color:{_PAPER_BG};color:{color or _INK};font-size:{size};line-height:1.55;margin:{margin};">'
            f'{inner}</div>')


def _scout_link(title: str, link: str) -> str:
    return (f'<a href="{_esc(link)}" style="background-color:{_PAPER_BG};color:{_ACCENT_DARK};text-decoration:none;">{_esc(title)}</a>'
            if link else _esc(title))


def _scout_funnel_html(sc: dict) -> str:
    """정찰 대비 수집 네 수치를 칸 넷으로(포함 관계 — 가져온 것 ⊇ 핵심어 적중 ⊇ 메일). 문장은 평문판(`_capture_sentence`)이 그대로 가진다."""
    c = sc["capture"]
    cells = "".join(
        f'<td style="background-color:{_BOX_BG};border:1px solid {_CARD_LINE};border-radius:6px;padding:7px 10px;width:25%;vertical-align:top;">'
        f'<div style="background-color:{_BOX_BG};color:{_MUTED};font-size:11.5px;">{"→ " if i else ""}{_esc(label)}</div>'
        f'<div style="background-color:{_BOX_BG};color:{_INK};font-size:17px;font-weight:700;">{_num(c[key])}편</div></td>'
        for i, (key, label) in enumerate(SCOUT_FUNNEL))
    rest = sc["verified"] - c["evaluable"]
    note = (_guide_html(f"이번 주 확인한 {sc['verified']}편 중 {rest}편은 우리 마지막 검색 뒤에 나왔거나 관측 시작 전 논문이라 비교하지 않았습니다.",
                        "4px 0 0") if rest > 0 else "")
    return (f'<table role="presentation" cellpadding="0" cellspacing="4" style="width:100%;border-collapse:separate;margin:6px 0 0 -4px;">'
            f'<tr>{cells}</tr></table>' + note)


def _scout_missed_html(missed: list[dict]) -> str:
    if not missed:
        return ""
    rows = "".join(
        f'<tr><td style="background-color:{_PAPER_BG};color:{_INK};font-size:13px;line-height:1.5;padding:5px 10px 5px 0;'
        f'border-bottom:1px solid {_LINE};">{_scout_link(m["title"], m["link"])}'
        + (f' <span style="background-color:{_PAPER_BG};color:{_MUTED};">({_esc(m["venue"])})</span>' if m["venue"] else "")
        + f'</td><td style="background-color:{_PAPER_BG};padding:5px 0;border-bottom:1px solid {_LINE};white-space:nowrap;text-align:right;">'
        f'{_chip(m["stage"], "warn")}</td></tr>' for m in missed)
    legend = "".join(_guide_html(line, "1px 0") for line in _stage_help(missed))
    return (_h2(f"{MISSED_HEADING} {len(missed)}편")
            + f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;">{rows}</table>'
            + f'<div style="background-color:{_PAPER_BG};margin:6px 0 0;">{legend}</div>')


def _scout_axis_html(a: dict) -> str:
    """연구축 하나 = 상자 하나. 머리 줄에 이름과 칩(근거·놓침·추적 시작·반응), 그 아래 정찰 설명, 근거 논문, 우리 검색 관측(증감 아님) 순."""
    missed = a.get("missed") or {}
    chips = _chip(f"근거 {a['papers']}편")
    if missed:
        chips += _chip(f"우리가 놓친 것 {sum(missed.values())}편 (" + " · ".join(f"{_MISS_LABELS.get(k, k)} {n}" for k, n in missed.items()) + ")",
                       "warn")
    if a.get("first_week"):
        chips += _chip(f"{a['first_week']}부터 추적")
    if a.get("reaction") == "wanted":
        chips += _chip(AXIS_WANTED_NOTE, "ok")
    body = (f'<div style="background-color:{_CARD_BG};color:{_INK};font-size:14.5px;font-weight:700;margin:0 0 2px;">{_esc(a["term"])}</div>'
            + f'<div style="background-color:{_CARD_BG};">{chips}</div>')
    if a.get("summary"):
        body += _text_div(_esc(a["summary"]), margin="4px 0 0")
    for e in (a.get("evidence") or [])[:2]:
        body += _text_div(f'근거 · {_scout_link(e["title"], e.get("link") or "")} '
                          f'<span style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;">({_esc(e["stage"])})</span>', margin="4px 0 0")
    if isinstance(a.get("recent"), int) and isinstance(a.get("previous"), int):
        window = lambda n, d: "기록 없음" if d == 0 else f"{_num(n)}편" + (f"(전체 {_num(d)}편 중)" if isinstance(d, int) else "")
        body += _guide_html(f"우리 검색 결과에서 이 용어가 나온 논문 — 최근 4주 {window(a['recent'], a.get('recent_total'))} · "
                            f"직전 4주 {window(a['previous'], a.get('previous_total'))} (검색 조건이 달라 증감으로 읽지 않습니다)", "6px 0 0")
    return (f'<div style="background-color:{_CARD_BG};border:1px solid {_CARD_LINE};border-radius:8px;padding:10px 12px;margin:8px 0 0;">'
            f'{body}{_axis_buttons_html(a)}</div>')


def _scout_watch_html(watch: list[dict], stopped: list[str]) -> str:
    if not watch and not stopped:
        return ""
    cell = f'style="background-color:{_PAPER_BG};color:{_INK};font-size:12.5px;padding:5px 10px 5px 0;border-bottom:1px solid {_LINE};vertical-align:top;"'
    head = "".join(f'<th style="background-color:{_PAPER_BG};color:{_MUTED};font-size:11.5px;font-weight:600;text-align:left;'
                   f'padding:4px 10px 4px 0;border-bottom:1px solid {_LINE};white-space:nowrap;">{h}</th>' for h in _WATCH_HEAD)
    rows = "".join(
        f'<tr><td {cell}><b>{_esc(w["term"])}</b>{_axis_buttons_html(w)}</td><td {cell}>{_esc(w["first_week"])}</td>'
        f'<td {cell}>{_num(w["papers_total"])}편</td><td {cell}>{_num(w["new_this_week"])}편</td>'
        f'<td {cell}>{_esc(_WATCH_STATUS.get(w["status"], w["status"]))}'
        + (f'<br>{_chip(AXIS_WANTED_NOTE, "ok")}' if w.get("reaction") == "wanted" else "") + '</td></tr>'
        for w in watch)
    table = (f'<table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;">'
             f'<tr>{head}</tr>{rows}</table>') if watch else ""
    return (_h2(WATCH_TITLE) + _guide_html(WATCH_GUIDE) + table
            + (_guide_html(STOPPED_PREFIX + " · ".join(stopped), "8px 0 0") if stopped else ""))


def _scout_rules_html(sc: dict, buttons: bool) -> str:
    """규칙 설명은 사실 사이에 끼우지 않고 맨 아래 상자 하나로(2026-10-19). 문장은 `agent_maintenance.validate` 가 강제하는 조건 그대로다."""
    items = ([MISSED_RULE] if sc["missed"] else []) + ([AXES_RULE] if sc.get("axes") else []) + ([AXIS_BUTTON_HELP] if buttons else [])
    if not items:
        return ""
    lis = "".join(f'<div style="background-color:{_BOX_BG};color:{_MUTED};font-size:12px;line-height:1.55;margin:3px 0 0;">· {_esc(t)}</div>'
                  for t in items)
    return (f'<div style="background-color:{_BOX_BG};border-radius:6px;padding:9px 12px;margin:16px 0 0;">'
            f'<div style="background-color:{_BOX_BG};color:{_INK};font-size:12.5px;font-weight:700;">{RULES_TITLE}</div>{lis}</div>')


def _external_scout_html(scan_result: dict) -> str:
    """외부 정찰 절 — 에이전트가 **무엇을 왜 놓쳤는지**. 정찰의 평가·순위는 없다(관측 사실만)."""
    sc = scan_result.get("external_scout")
    if not sc:
        return ""
    axes_list = sc.get("axes") or []
    watch_list = sc.get("watch") or []
    buttons = any(item.get("_feedback_links") for item in axes_list + watch_list)
    axes = ((_h2(f"{AXES_TITLE} {len(axes_list)}개") + _guide_html(AXES_NOTE) + "".join(_scout_axis_html(a) for a in axes_list))
            if axes_list else "")
    return (_h1("외부 정찰", f"이번 주 확인한 외부 연구 {sc['verified']}편")
            + _block(_guide_html(SCOUT_GUIDE, "0 0 2px") + _scout_funnel_html(sc) + _scout_missed_html(sc["missed"]) + axes
                     + _scout_watch_html(watch_list, sc.get("stopped") or []) + _scout_rules_html(sc, buttons)))


def _profile_changes_view(ch: dict | None) -> dict | None:
    """검색 기준 변화를 **보이는 값**으로 푼다 — 형식 수정본(`saved_digest`)이 저장 평문에서 같은 모양을 되살려
    같은 HTML 함수(`_profile_changes_view_html`)로 그리게 하려는 것이다(2026-10-06 사용자 지적: 다시 보낸 메일의 이 절이
    막대·표 없이 줄 나열이었다). 저장 평문에는 dict 가 아니라 이 값들(소수 둘째 자리·막대 칸 수·딱지 글자)만 남는다."""
    if not ch or not _has_auto_change(ch):
        return None
    up, down, hidden = _split_moves(ch)
    biggest = max([abs(w["delta"]) for w in up + down] or [0])
    agent = ch.get("agent") or {}
    failed = ""
    if agent.get("failed"):
        _ops, fail_labels = _agent_labels()
        failed = str(fail_labels.get(agent["failed"], agent["failed"]))
    return {
        "days": _window_days(ch),
        "moves": [{"rising": w["delta"] > 0, "keyword": w["keyword"], "tags": _origin_tags(w["origins"]),
                   "blocks": _bar(w["delta"], biggest), "before": f'{w["before"]:.2f}', "after": f'{w["after"]:.2f}',
                   "delta": f'{abs(w["delta"]):.2f}'} for w in up + down],
        "added": [(a["keyword"], f'{_KIND_LABEL.get(a["kind"], a["kind"])} · {_origins_text(a["origins"])}')
                  for a in _auto(ch.get("added"))],
        "removed": [(r["keyword"], f'{_KIND_LABEL.get(r["kind"], r["kind"])} · {_origins_text(r["origins"])}')
                    for r in _auto(ch.get("removed"))],
        "groups": [(term, basis, " ".join(reasons)) for term, basis, reasons in _reason_groups(agent.get("applied"))],
        "rows": _impact_rows(agent),
        "failed": failed,
        "tail": " · ".join(_changes_tail(ch, hidden)),
    }


def _profile_changes_html(scan_result: dict) -> str:
    """검색 기준 변화의 HTML 판. 평문판과 **같은 dict 하나**를 읽는다 — 두 판이 갈라진 사고가 반복됐다(§8-70)."""
    view = _profile_changes_view(scan_result.get("profile_changes"))
    return _profile_changes_view_html(view) if view else ""


def _profile_changes_view_html(view: dict) -> str:
    """`_profile_changes_view` 의 값을 그린다. 일일 경로와 형식 수정본이 이 함수 하나를 쓴다."""
    head = _h2

    def move_row(w: dict) -> str:
        colour, arrow = (_RISE_INK, "▲") if w["rising"] else (_FALL_INK, "▼")
        width = int(100 * w["blocks"] / BAR_BLOCKS)
        sign = "+" if w["rising"] else "−"
        return (
            f'<div style="background-color:{_PAPER_BG};margin:0 0 10px 10px;">'
            f'<div style="color:{_INK};font-size:14px;"><span style="color:{colour};">{arrow}</span> '
            f'<b>{_esc(w["keyword"])}</b>'
            f'<span style="color:{_MUTED};font-size:12px;"> {_esc(w["tags"])}</span></div>'
            # 막대는 이미지 없이 배경색 div 하나다 — Gmail·Outlook 이 지우지 않는다.
            f'<div style="background-color:{_LINE};height:6px;width:100%;max-width:300px;'
            f'border-radius:3px;margin:4px 0 3px;">'
            f'<div style="background-color:{colour};height:6px;width:{width}%;border-radius:3px;'
            f'font-size:1px;line-height:6px;">&nbsp;</div></div>'
            f'<div style="color:{_MUTED};font-size:12px;">{w["before"]} → {w["after"]}'
            f'<span style="color:{colour};"> {sign}{w["delta"]}</span></div></div>')

    out = ""
    if view["moves"]:
        out += head("가중치 변화")
        out += "".join(move_row(w) for w in view["moves"])
    if view["added"]:
        out += head("신규")
        for keyword, label in view["added"]:
            out += (f'<div style="background-color:{_PAPER_BG};margin:0 0 6px 10px;">'
                    f'<span style="background-color:#E7F4EC;color:{_NEW_INK};font-size:11px;'
                    f'font-weight:700;padding:1px 6px;border-radius:3px;">NEW</span> '
                    f'<b style="color:{_INK};font-size:14px;">{_esc(keyword)}</b>'
                    f'<span style="color:{_MUTED};font-size:12px;"> {_esc(label)}</span></div>')
    if view["removed"]:
        out += head("삭제")
        for keyword, label in view["removed"]:
            out += (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:13px;'
                    f'margin:0 0 4px 10px;">▪ {_esc(keyword)} ({_esc(label)})</div>')
    if view["groups"]:
        out += head("이유")
        for term, basis, reasons in view["groups"]:
            tag = (f'<span style="color:{_MUTED};font-size:11px;font-weight:400;"> [{_esc(basis)}]</span>'
                   if basis else "")
            out += (f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:13px;'
                    f'font-weight:600;margin:0 0 2px 10px;">{_esc(term)}{tag}</div>'
                    f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;'
                    f'margin:0 0 8px 10px;line-height:1.55;">{_esc(reasons)}</div>')
    if view["rows"]:
        out += head("검색 영향")
        out += f'<table style="border-collapse:collapse;margin-left:10px;">'
        for name, value in view["rows"]:
            out += (f'<tr><td style="color:{_MUTED};font-size:12px;padding:1px 14px 1px 0;">{_esc(name)}</td>'
                    f'<td style="color:{_INK};font-size:13px;padding:1px 0;">{_esc(value)}</td></tr>')
        out += "</table>"
    if view["failed"]:
        out += (f'<div style="background-color:{_PAPER_BG};color:{_FLAG_INK};font-size:13px;'
                f'margin:8px 0 0 10px;">⚠ 주간 관리 실패 : '
                f'{_esc(view["failed"])} — 키워드는 그대로입니다.</div>')
    if view["tail"]:
        out += (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:11px;'
                f'margin:10px 0 0 10px;">{_esc(view["tail"])}</div>')
    return _h1(f'지난 {view["days"]}일 검색 기준 변화') + _block(out)


def _changes_tail(ch: dict, hidden: int) -> list[str]:
    """꼬리 한 줄 — 이 기간에 쓰인 반응 수.

    **감춘 작은 변화 건수(`hidden`)는 표시하지 않는다**(2026-10-06 사용자 요청). 집계는 그대로 돈다 —
    `_split_moves` 가 계속 세고, 가중치 변경과 revision 은 DB·운영 화면에 그대로 남는다. 메일에서 문구만
    뺀다: `그 밖에 작게 움직인 가중치 1건` 은 읽는 사람이 할 수 있는 일이 없는 숫자였다(§8-170 의 반대 결정).
    인자를 남겨 둔 이유는 **세는 것과 보이는 것이 다르다**는 걸 호출부에서도 보이게 하려는 것이다.
    """
    out = []
    if ch.get("reactions_used"):
        out.append(f"반영된 사용자 반응 {ch['reactions_used']}건")
    # 사용자가 직접 바꾼 revision 건수는 뺐다(2026-09-20) — 메일에서 아무 행동도 유도하지 못하고,
    # 이 절의 주인공(시스템이 스스로 바꾼 것)과 같은 무게로 보였다. 이력은 운영 화면에 그대로 있다.
    return out


# 이번 주 브리프(2026-10-01 사용자 결정). 일일 메일은 "오늘 무엇을 읽고, 오늘 논문들이 무슨 이야기를 하나", 주간 관리일 메일은
# 거기에 "한 주 동안 분야와 검색 기준이 어디로 움직였나"를 더한다 — 7일 창 셈·자리 밖 후보 용어·외부 정찰·검색 기준 변화.
# 메일을 따로 보내지 않는 이유: 발송 기록·반응 버튼·링크 감사가 회차당 한 통을 전제로 한다. 같은 메일 **아래쪽**에 띠로 가른다.
WEEKLY_BRIEF_TITLE = "이번 주 브리프"
WEEKLY_BRIEF_NOTE = "한 주 동안 분야와 검색 기준이 어떻게 움직였나 (주간 관리일에만)"


def _profile_update_text(scan_result: dict) -> str:
    """평일에 반응으로 가중치가 바뀐 날의 한 줄. 프로필이 말없이 바뀌면 "왜 오늘 결과가 달라졌나"에 메일 안에서 답할 수 없다.
    값은 `feedback_weights.update_profile` 이 이번 회차에 실제로 바꾼 것 그대로다(우리가 만든 수치가 아니다)."""
    up = scan_result.get("profile_update") or {}
    changes = up.get("changes") or []
    agent = up.get("agent") or []
    if not changes and not agent:
        return ""
    parts = []
    if agent:
        # 주간 관리 따라잡기(그 주 첫 근무일에 실패·누락된 것을 오늘 다시 했다)가 바꾼 것. 이유는 다음 주간 브리프의 검색 기준 변화가
        # 담는다 — 그 창은 지난 주간 관리일 스캔부터라 오늘 변경이 들어간다(`weekly_profile_changes.collect`).
        labels, _ = _agent_labels()
        acts = " · ".join(_agent_action_line(a, labels) for a in agent[:6]) + (f" 외 {len(agent) - 6}건" if len(agent) > 6 else "")
        parts.append(f"그 주 첫 근무일에 끝나지 않은 주간 관리를 오늘 다시 돌려 적용했다 — {acts}.")
    if not changes:
        return f"{parts[0]} 오늘 검색부터 반영했다."
    moves = []
    for c in changes[:6]:
        before, after = float(c.get("before") or 0), float(c.get("after") or 0)
        arrow = "▲" if after > before else "▼"
        moves.append(f"{c.get('keyword')} {before:.2f}→{after:.2f}{arrow}")
    more = f" 외 {len(changes) - 6}건" if len(changes) > 6 else ""
    used = int(up.get("reactions_used") or 0)
    lead = f"반응 {used}건을 반영해 " if used else ""
    # "이유는 이번 주 브리프에 싣는다" 같은 약속은 하지 않는다(2026-10-01 외부 검토) — 주간 절은 순변화와 반응 건수를 싣지만
    # 개별 반응 변경의 이유를 다시 풀어 쓰는 계약은 없다. 무엇이 어떻게 바뀌었고 언제부터인지만 말한다.
    feedback = f"{lead}{' · '.join(moves)}{more}로 조정했고 오늘 검색부터 적용했다."
    return f"{parts[0]} {feedback}" if parts else feedback


DAILY_LINKS_TITLE = "최근 검색 기준 변화·정찰과 오늘 논문"


def _daily_links_texts(scan_result: dict) -> list[str]:
    """`daily_links.collect` 가 센 **실제 겹침**만 정해진 문장으로(2026-10-10). 인과(키워드 덕분에 찾았다)는 주장하지 않는다 —
    이전 검색 조건으로 같은 날을 다시 돌려 보지 않았기 때문이다. 겹침이 없으면 빈 목록이고 절도 없다."""
    links = scan_result.get("daily_links") or {}
    out = []
    for a in links.get("added") or []:
        origin = f"({a['origin']})" if a.get("origin") else ""
        out.append(f"최근 7일 안에 더해진 검색어 '{a['keyword']}'{origin} — 오늘 핵심 논문 {a['cards']}편에 적중. "
                   f"이 변경 덕분에 새로 찾은 논문인지는 이전 검색 조건과 비교하지 않았다.")
    for w in links.get("watched") or []:
        out.append(f"외부 정찰이 추적 중인 연구축 '{w['term']}' — 오늘 우리 검색 후보 {w['candidates']}편(핵심 논문 {w['cards']}편)의 "
                   f"제목·초록에 이 용어가 나왔다. 관련 연구인지는 확인하지 않았다. 아직 핵심 키워드는 아니다.")
    return out


def _daily_links_lines(scan_result: dict) -> list[str]:
    texts = _daily_links_texts(scan_result)
    return (["", f"■ {DAILY_LINKS_TITLE}"] + [f"   · {t}" for t in texts] + [""]) if texts else []


def daily_links_html(texts: list[str]) -> str:
    """문장 목록에서 바로 그린다 — 형식 수정본이 저장 평문의 문장으로 같은 상자를 다시 그릴 수 있게."""
    if not texts:
        return ""
    rows = "".join(f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:13px;line-height:1.6;margin:3px 0;">· {_esc(t)}</div>'
                   for t in texts)
    return _h1(DAILY_LINKS_TITLE) + _block(rows)


def _profile_update_lines(scan_result: dict) -> list[str]:
    text = _profile_update_text(scan_result)
    return ["", "■ 오늘 반영된 검색 프로필 변경", f"   {text}"] if text else []


def _profile_update_html(scan_result: dict) -> str:
    text = _profile_update_text(scan_result)
    if not text:
        return ""
    return (f'<div style="background-color:{_BOX_BG};color:{_INK};font-size:12.5px;line-height:1.6;'
            f'border-radius:6px;padding:9px 14px;margin:26px 0 0;"><b>오늘 반영된 검색 프로필 변경</b> · {_esc(text)}</div>')


def _profile_changes_section(scan_result: dict) -> list[str]:
    """월요일 메일의 "지난 N일 검색 기준 변화" — 동향(분야가 어떻게 움직였나)과 **다른 질문**에 답한다.

    2026-09-19 사용자 결정으로 월요일 메일의 `주간 동향 리뷰` 자리를 이 절이 대신한다. 여기서 답하는 것은
    **"그래서 내 에이전트가 무엇을 배워 기준을 바꿨나"** 다. 주간 관리가 같은 새벽 스캔 **직전**에 돌기
    때문에(§8-163) 이 절은 회고가 아니라 아래 논문을 고른 근거다.

    2026-09-20 개편: 라벨을 문장에서 **이름**으로 줄였다(`관심이 올라갔다` → `가중치 변화`,
    `새로 들어왔다` → `신규`, `왜 바뀌었나` → `이유`). `▲`·막대·`NEW` 를 보면 이미 아는 것을 문장으로
    다시 말하고 있었고, 설명문이 정작 바뀐 값과 같은 무게로 보였다.
    """
    ch = scan_result.get("profile_changes")
    if not ch or not _has_auto_change(ch):
        return []
    days = _window_days(ch)
    up, down, hidden = _split_moves(ch)
    biggest = max([abs(w["delta"]) for w in up + down] or [0])
    lines = ["", "─" * 62, f"■ 지난 {days}일 검색 기준 변화"]

    if up or down:
        lines += ["", "   가중치 변화"]
        for w in up + down:
            arrow = "▲" if w["delta"] > 0 else "▼"
            sign = "+" if w["delta"] > 0 else "−"
            tags = _origin_tags(w["origins"])
            lines.append(f"      {arrow} {w['keyword']}" + (f"   {tags}" if tags else ""))
            bar = "━" * _bar(w["delta"], biggest)
            lines.append(f"        {w['before']:.2f} {bar} {w['after']:.2f}   {sign}{abs(w['delta']):.2f}")
            lines.append("")

    added, removed = _auto(ch.get("added")), _auto(ch.get("removed"))
    if added:
        lines += ["   신규"]
        for a in added:
            lines.append(f"      NEW  {a['keyword']}   "
                         f"{_KIND_LABEL.get(a['kind'], a['kind'])} · {_origins_text(a['origins'])}")
        lines.append("")
    if removed:
        lines += ["   삭제"]
        for r in removed:
            lines.append(f"      ▪  {r['keyword']}   "
                         f"{_KIND_LABEL.get(r['kind'], r['kind'])} · {_origins_text(r['origins'])}")
        lines.append("")

    agent = ch.get("agent") or {}
    groups = _reason_groups(agent.get("applied"))
    if groups:
        lines += ["   이유"]
        for term, basis, reasons in groups:
            lines.append(f"      {term}" + (f"   [{basis}]" if basis else ""))
            lines.append(f"        {' '.join(reasons)}")
            lines.append("")
    rows = _impact_rows(agent)
    if rows:
        lines += ["   검색 영향"]
        width = max(len(name) for name, _ in rows)
        lines += [f"      {name:<{width}}   {value}" for name, value in rows]
        lines.append("")
    if agent.get("failed"):
        _ops, fail_labels = _agent_labels()
        lines.append(f"      ⚠ 주간 관리 실패 : {fail_labels.get(agent['failed'], agent['failed'])}"
                     " — 키워드는 그대로입니다.")
        lines.append("")

    tail = _changes_tail(ch, hidden)
    if tail:
        lines.append(f"   {' · '.join(tail)}")
    return lines


def _window_section(scan_result: dict) -> list[str]:
    """최근 7일 창의 셈 — 서술(해석)과 **다른 절**로 둔다.

    2026-09-18 사용자 지적: 매일 메일의 동향은 그날 5편만 보고 쓴 스냅숏이라 "무엇이 늘었나"가 없다.
    수치는 `trend_report.window_movement` 가 DB 에서 세고 여기는 그리기만 한다. 직전 구간에 관측이
    없으면 증감을 만들지 않고 그 사실을 적는다 — 수집을 막 시작한 프로필에서 0→N 이 급증으로 보이면 안 된다.

    2026-09-20 개편: 숫자 덩어리 하나였던 키워드 목록을 **상승/하락으로 가르고** `▲▼` 를 붙였다.
    색만으로 뜻을 나르지 않는다 — 다크 모드나 색을 지우는 클라이언트에서도 화살표는 남는다.
    """
    mv = scan_result.get("trend_window")
    if not mv:
        return []
    days = mv.get("days", 7)
    now_n, prev_n = mv.get("papers", (0, 0))
    d_now, d_prev = mv.get("days_covered", (0, 0))
    comparable = bool(mv.get("comparable"))
    up, down = _window_moves(mv)
    lines = ["", "─" * 62, f"■ 최근 {days}일 흐름", ""]
    if comparable:
        lines.append(f"   관련 논문 {now_n}편 (직전 {prev_n}편)")
        lines.append(f"   관측일 {d_now}일 / 직전 {d_prev}일")
    else:
        lines.append(f"   관련 논문 {now_n}편 · 관측일 {d_now}일")
        lines.append(f"   {_no_compare_line(mv)}")

    def move_lines(rows: list, arrow: str) -> list[str]:
        width = max((len(r[0]) for r in rows), default=0)
        out = []
        for kw, now, prev, share, delta in rows:
            sign = "+" if delta > 0 else "−"
            out.append(f"      {arrow} {kw:<{width}}   {share:.1f}%   {sign}{abs(delta):.1f}%p   ({now}편 / 직전 {prev}편)")
        return out

    if up:
        lines += ["", "   상승"] + move_lines(up, "▲")
    if down:
        lines += ["", "   하락"] + move_lines(down, "▼")
    if not comparable and (mv.get("keywords") or []):
        lines += ["", "   키워드 (이번 창 편수)"]
        width = max(len(kw) for kw, _n, _p in mv["keywords"])
        lines += [f"      {kw:<{width}}   {now:>4}" for kw, now, _p in mv["keywords"]]
    # 상투어 목록 두 개는 2026-10-22 사용자 결정으로 뺐다(HTML 판 주석 참고).
    return lines


def _reserve_lines(scan_result: dict) -> list[str]:
    """오늘 순위에는 들었으나 자리가 없어 못 실린 후보의 집계(2026-09-18 사용자 요청 ②).

    그전에는 이 논문들이 흔적 없이 사라졌다 — 2026-09-18 team_agent 실측으로 내용 5편·각주 8편 뒤에
    reserve 431편이 있었다. 제목을 다 싣는 건 메일이 못 버티므로 **무슨 말이 많았는지만** 남긴다.
    """
    rv = scan_result.get("reserve_terms")
    if not rv or not rv.get("count"):
        return []
    lines = ["", f"   ▸ 자리에 못 든 후보 {rv['count']}편에서 자주 나온 말"]
    if rv.get("terms"):
        for term, n in rv["terms"]:
            lines.append(f"      {term} : {n}편")
    else:
        lines.append("      (여러 편에 겹치는 말이 없었다)")
    return lines


# 날짜는 받는 사람 시간대로 쓴다(2026-09-14, 외부 검토 A·D). 05:00 KST 실행은 UTC 로 전날 20:00 이라
# 9/14 아침 메일이 "2026-09-13" 으로 나갔다 — 주간 리뷰 요일은 이미 KST(run_profile_scan.READER_TZ)였다.
from time_policy import KST as _READER_TZ   # 2026-09-17: 시각 정책 통합


def reader_date() -> str:
    return datetime.now(_READER_TZ).strftime("%Y-%m-%d")


def source_outage_line(scan_result: dict) -> str:
    """검색 소스 장애를 받는 사람에게 한 줄로(2026-09-14, 외부 검토 D). 로그에는 "arXiv 검색 실패"가
    남는데 메일에는 없어서, 요약 0편인 날이 "조용한 날"과 구분되지 않았다. 판정은 기록된 상태값
    대조뿐이다(규칙 7). 장애가 없으면 빈 문자열."""
    parts = []
    if scan_result.get("run_status") == "failed":
        err = str(scan_result.get("arxiv_error") or "")
        code = next((c for c in ("429", "503", "502", "504") if c in err), "")
        parts.append(f"arXiv 검색 실패{f'({code})' if code else ''} — 이번 메일은 Semantic Scholar 결과만 반영했고, "
                     "arXiv 는 다음 실행이 같은 기간을 다시 조회한다")
    if scan_result.get("s2_status") == "failed":
        parts.append("Semantic Scholar 검색 실패 — 이번 메일은 arXiv 결과만 반영했다")
    if scan_result.get("run_status") == "failed" or scan_result.get("arxiv_fetch_blocked"):
        if any(p.get("deep_status") == "abstract_only" and p.get("arxiv_id") and not str(p.get("arxiv_id")).startswith("pdf-")
               for p in scan_result.get("papers") or []):
            parts.append("arXiv 논문은 본문 대신 초록으로 정리했다")
    return ("⚠ " + " · ".join(parts)) if parts else ""


RESEARCH_ASSETS_TITLE = "참고 자료"
RESEARCH_ASSETS_NOTE = ("화·목에 지금 하는 일과 닿는 공개 자료를 소개합니다. 공식 저장소·문서·논문 초록에 적힌 내용만 옮겼고, "
                        "실행해 보지는 않았습니다.")


def research_assets_lines(items: list[dict]) -> list[str]:
    """표시 필드만 옮겨 과업 ID 와 검토 원문이 저장 메일에 섞이지 않게 한다."""
    if not items:
        return []
    lines = ["", "─" * 62, "■ " + RESEARCH_ASSETS_TITLE, "", "   " + RESEARCH_ASSETS_NOTE, ""]
    for index, item in enumerate(items, 1):
        lines += [f"   {index}. {item['name']}", f"      주제: {item['topic']}",
                  "      " + item['what'], "      이해에 도움이 되는 부분", "         " + item['helps'],
                  "      공식 자료에 적힌 것"]
        lines += ["         · " + fact for fact in item['facts']]
        lines.append("      링크")
        # 비고가 없는 링크 끝에 " · " 가 매달리지 않게 한다(저장 평문 왕복은 saved_digest 가 비고 칸을 선택으로 읽는다).
        lines += [f"         {ref['label']} · {ref['url']}" + (f" · {ref['note']}" if ref.get('note') else "") for ref in item['refs']]
        lines.append("")
    lines += ["─" * 62, ""]
    return lines


def research_assets_html(items: list[dict]) -> str:
    """새 메일과 저장 메일이 같은 상자와 이스케이프를 쓰도록 한곳에서 그린다."""
    if not items:
        return ""
    out = _h1(RESEARCH_ASSETS_TITLE) + _guide_html(RESEARCH_ASSETS_NOTE)
    for index, item in enumerate(items, 1):
        content = (_chip(item['topic'], 'kw') + _h2(f"{index}. {item['name']}")
                   + _text_div(_esc(item['what']), size="14px")
                   + _h2("이해에 도움이 되는 부분") + _text_div(_esc(item['helps']), size="14px")
                   + _h2("공식 자료에 적힌 것"))
        content += '<ul style="margin:4px 0;padding-left:20px;">' + ''.join(
            '<li>' + _esc(fact) + '</li>' for fact in item['facts']) + '</ul>'
        for ref in item['refs']:
            url = link_policy.safe_link(ref['url'])
            link = f'<a href="{_esc(url)}" style="color:{_ACCENT_DARK};">{_esc(url)}</a>' if url else _esc(ref['url'])
            note = (' · ' + _esc(ref['note'])) if ref.get('note') else ''
            content += _text_div(_esc(ref['label']) + ' · ' + link + note, margin="4px 0")
        out += '<div style="margin:10px 0;">' + mail_layout.box(content) + '</div>'
    return out


def generate_digest(scan_result: dict, profile_name: str) -> str:
    """scan_result: run_profile_scan.scan_profile()의 반환값 그대로 받는다.
    returns 메일 본문으로 바로 쓸 수 있는 순수 텍스트(HTML 아님 — 렌더링
    실패 걱정 없이 항상 읽힌다는 걸 우선했다)."""
    date_str = scan_result.get("_research_assets_day") or reader_date()
    # 제목은 읽는 사람 기준이다(2026-09-11, 사용자 요청). 시스템 이름(HARNESS)이나
    # 프로필 내부 이름("우리팀 — …")은 받는 사람에게 정보가 아니다. 무엇인지
    # (연구 동향 브리핑)와 언제인지(날짜)만 둔다. 프로필 이름은 여러 프로필을
    # 받는 사람만 구분이 필요하므로 메일 제목에서만 조건부로 붙는다(_deliver).
    header = f"연구 동향 브리핑 · {date_str}"
    papers = scan_result.get("papers", [])
    candidates = scan_result.get("candidates_found", 0)

    title_only = scan_result.get("title_only_papers") or []
    empty = not papers and not title_only

    # **조기 반환을 쓰지 않는다.** 빈 다이제스트 갈래가 `return` 으로 빠져나가면
    # 뒤에 붙는 절(⑥ 주간 리뷰 등)을 그 갈래만 못 받는다 — 이 코드베이스에서
    # 조기 반환이 같은 병을 낸 게 §8-50 둘, §8-57 하나, §8-67 하나였다.
    # 갈래는 내용만 정하고 출구는 하나로 모은다(2026-09-07, §8-70 고치며).
    lines = [header, ""]
    outage = source_outage_line(scan_result)
    if outage:
        lines += [outage, ""]
    if not empty:
        lines += research_trends_lines(scan_result.get("research_trends") or [])
        lines += _narrative_section(scan_result)
        lines += _daily_links_lines(scan_result)
    if empty:
        # 빈 다이제스트일수록 **왜** 비었는지가 중요하다. 2026-09-01 에 후보
        # 0편 메일이 나갔을 때 사람이 제일 먼저 물은 게 "이게 정상이냐"였고,
        # 그 답이 메일 안에 없었다. 걸러진 내역을 여기에도 붙인다.
        reason = _filtered_line(scan_result)
        body = f"오늘은 새로 걸린 논문이 없습니다(후보 {candidates}건)."
        if reason:
            body += f"\n걸러진 것: {reason}"
        if candidates == 0 and not reason:
            body += ("\n검색 자체가 0건이었습니다 — arXiv 색인이 며칠 뒤처지므로 "
                     "최근 며칠은 다음 실행에서 다시 조회합니다.")
        lines.append(body)
    elif papers:
        depth = depth_counts(papers)
        lines += [f"■ 오늘의 핵심 논문 {len(papers)}편 ({depth + ' · ' if depth else ''}전체 후보 {candidates}건 중)", ""]
        for i, paper in enumerate(papers, start=1):
            lines.append(_paper_entry(i, paper))
            lines.append("")
    else:
        lines += [f"■ 본문을 받을 수 있는 신규 논문은 없었습니다 (전체 후보 {candidates}건 중).", ""]

    lines += research_assets_lines(scan_result.get("research_assets") or [])

    # 빈 갈래는 아래 절들을 안 받는다 — 걸러진 내역은 위 본문에 이미 들어갔고,
    # 논문이 0편이면 키워드 편수·서술도 실을 것이 없다. 예전 조기 반환이
    # 만들던 출력과 같게 유지한다.
    if not empty:
        trend = _trend_line(scan_result)
        if trend:
            lines += [f"■ 이번 창의 키워드별 적중 편수 (후보 {candidates}건 기준)",
                      f"   {trend}"]
        if lines and lines[-1] != "":
            lines.append("")

    # 이번 주 브리프(주간 관리일) 또는 오늘의 프로필 갱신 한 줄(평일) — 오늘 논문 **아래**에 둔다(2026-10-01 사용자 결정).
    # **빈 갈래도 받는다**(2026-09-20): 그날 논문이 0편이어도 주간 관리가 검색 기준을 바꿨으면 그건 "왜 0편인가"의 답일 수 있다.
    weekly = _window_section(scan_result) + _external_scout_lines(scan_result) + _profile_changes_section(scan_result)
    if weekly:
        lines += ["", "━" * 62, f"■ {WEEKLY_BRIEF_TITLE} — {WEEKLY_BRIEF_NOTE}", ""] + weekly
    lines += _profile_update_lines(scan_result)

    if not empty:
        filtered = _filtered_line(scan_result)
        if filtered:
            if lines and lines[-1] != "":
                lines.append("")
            lines.append(f"■ 이번 실행에서 걸러진 것: {filtered}")

    return "\n".join(lines).rstrip() + "\n"


# ---------------------------------------------------------------- HTML 다이제스트 (M3)
#
# 텍스트판(generate_digest)은 그대로 둔다 — multipart/alternative 의 plain
# part 로 계속 쓴다. HTML 을 못 읽거나 차단하는 환경에서도 내용이 그대로
# 읽혀야 하기 때문이다.
#
# 메일 클라이언트마다 지원 태그가 다르다. 기존 details/summary는 유지한다(2026-10-02 사용자 실사용 확인).
# 토글을 무시하는 클라이언트에서도 제목·주의·분석을 읽을 수 있게 한다.
# 기본 경계·색·여백은 인라인으로, 두 칸은 표로 그린다. Gmail은 미디어 쿼리도 지원하지만
# 이를 지우는 클라이언트에서는 inline-table의 자연 줄바꿈을 쓴다(mail_layout).
# 외부 이미지·웹폰트·JS는 넣지 않는다. 102KB 상한은 기존 회귀 테스트로 확인한다.
# https://developers.google.com/workspace/gmail/design/css
# https://www.campaignmonitor.com/dev-resources/guides/mobile/

_NAVY = "#12266B"          # 상승 화살표·키워드 칩 — 시안도 이 색을 그대로 쓴다
_ACCENT = "#086C75"        # 청록 — 번호·링크·눈썹 글·소제목
_ACCENT_DARK = "#0B5F68"   # 논문 제목 링크
_INK = "#162536"
_MUTED = "#526675"
_LINE = "#DFE5E9"
_PAPER_BG = "#FFFFFF"
_CARD_BG = "#FFFFFF"       # 회색 바탕 위 논문 카드는 흰색이다(2026-10-02 사용자 시안).
_CARD_LINE = "#E2E8EC"
_BOX_BG = "#F6F8F9"        # 칩·상자 바탕
_FLAG_BG = "#FDF6EC"
_FLAG_INK = "#8A4B00"

# 칩 다섯 가지 — (테두리, 글자, 바탕). 시안의 .chip / .ok / .warn / .bad / .kw 를 옮겼다.
_CHIP = {
    "plain": ("#CFD8DE", "#394B5A", _BOX_BG),
    "ok":    ("#9FCFC7", "#07605C", "#EEF8F6"),
    "warn":  ("#E3C29A", _FLAG_INK, _FLAG_BG),
    "bad":   ("#E7B3B3", "#9B1C1C", "#FDF1F1"),
    "kw":    ("#C9D6EE", _NAVY, "#F1F5FC"),
}

_HTML_EXCERPT_CHARS = 400  # 텍스트판(220)보다 넉넉하되 102KB 상한을 지키는 선


_esc = textutil.esc          # 2026-09-17: 세 사본 → textutil.esc 하나. 이 파일 안의 35곳 호출 이름은 그대로 둔다


def _chip(label: str, kind: str = "plain") -> str:
    """둥근 칩 하나. 배경·글자색을 **함께** 준다(위 5 — 다크모드에서 한쪽만 뒤집히지 않게)."""
    line, ink, bg = _CHIP.get(kind, _CHIP["plain"])
    return (f'<span style="display:inline-block;background-color:{bg};color:{ink};'
            f'border:1px solid {line};border-radius:999px;font-size:11.5px;font-weight:400;'
            f'padding:2px 9px;margin:3px 5px 3px 0;">{_esc(label)}</span>')


def _html_excerpt(paper: dict) -> str:
    abstract = (paper.get("abstract") or "").strip()
    if not abstract:
        return "(초록 없음)"
    if len(abstract) <= _HTML_EXCERPT_CHARS:
        return abstract
    return abstract[:_HTML_EXCERPT_CHARS] + "…"


def _status_chip(label: str, flagged: bool) -> str:
    return _chip(label, "warn" if flagged else "plain")


# 줄 머리의 "항목명 : " — 항목명은 30자 이내, 콜론 앞까지 콜론 없음, 콜론 뒤엔 공백이나 줄 끝
# (URL 의 "https:" 는 뒤가 '/' 라 안 잡힌다). 고정 목록(데이터셋·평가 지표…)이었을 땐 "조건 구분 :"
# "학습 목적 함수 :" 처럼 목록에 없는 항목만 안 굵어져 눈에 띄었다(2026-09-12 사용자 지적).
_SUMMARY_LABEL_RE = re.compile(r"^([^:：\n]{1,30}?\s*[:：])(?=\s|$)")


def _summary_label_html(text: str) -> str:
    """요약의 항목명(콜론까지)을 굵게 해 값과 구분한다(2026-09-10 사용자 요청, 2026-09-12 일반화)."""
    escaped = _esc(mail_document.mail_line(text))
    return _SUMMARY_LABEL_RE.sub(r"<strong>\1</strong>", escaped, count=1)


def _summary_block_html(arxiv_id: str, paper: dict, deep_status: str) -> str:
    """검증된 요약을 HTML 로. 없으면 예전처럼 초록 발췌로 떨어진다.

    텍스트판(_paper_entry)과 같은 판단을 쓴다 — 두 판이 다른 내용을 보여주면
    "HTML 을 차단한 사람만 다른 메일을 받는" 상황이 되므로, 분기 조건을
    한 곳(summary_sections 의 반환값 유무)으로 맞춰 둔다.
    """
    def para(text: str, *, muted: bool = False, top: int = 6) -> str:
        color = _MUTED if muted else _INK
        return (f'<div style="background-color:{_CARD_BG};color:{color};font-size:14px;margin-top:{top}px;'
                f'line-height:1.8;">{_summary_label_html(text)}</div>')

    def bullets(label: str, items: list[str]) -> str:
        lis = "".join(
            f'<li style="background-color:{_CARD_BG};color:{_INK};font-size:14px;line-height:1.8;'
            f'margin-bottom:10px;">{_summary_label_html(b)}</li>' for b in items
        )
        return mail_document.section(label, f'<ul style="margin:0;padding-left:20px;">{lis}</ul>')

    # 초록 기반 정리는 **여기서** 만든다(2026-09-07).
    #
    # 전에는 `_paper_entry_html` 맨 위의 **조기 반환**이 이 갈래를 통째로
    # 가로챘고, 그 반환값에는 `<details>` 도 `<summary>` 도 제목도 번호도
    # 링크도 없었다. 그래서 실제 메일에서 초록 기반 논문의 본문이 **앞 논문
    # 상자 밖에 벌거벗은 채로** 붙었고, 번호가 1 → 3 으로 건너뛰었다.
    # 사용자가 "맨 위 논문 아래 있는 저건 보강용이냐"고 물은 게 이것이다 —
    # 2번 논문의 내용이 1번에 붙은 것처럼 보였다.
    #
    # 평문 판(`_paper_entry`)은 처음부터 **분기**로 짜여 있어 멀쩡했다.
    # HTML 판만 조기 반환이라 깨졌다 — "HTML 을 차단한 사람만 다른 메일을
    # 받는다"의 정반대 버전이다.
    #
    # **이 코드베이스에서 조기 반환이 같은 병을 낸 네 번째다**(§8-50 에서
    # batch_summarize 둘, §8-57 에서 run_profile_scan 하나). 같은 결말로 가는
    # 길이 여럿이면 모이는 지점을 먼저 만들라는 교훈이 또 걸렸다.
    brief = (paper.get("abstract_brief") or "").strip()
    if deep_status == "abstract_only" and brief:
        body = mail_document.from_lines([_plain(ln) for ln in brief.splitlines() if _plain(ln)], para, brief=True)
        return (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;'
                f'margin-top:8px;">본문 비공개 — 초록만 보고 정리한 것이다</div>{body}')

    if deep_status.startswith("failed"):
        tldr = paper.get("s2_tldr")
        return para(tldr) if tldr else para(_html_excerpt(paper))

    sections = summary_sections(arxiv_id)
    if not sections:
        return para(_html_excerpt(paper))

    # one_liner 는 <summary>(접힌 줄)에 이미 있다 — 여기서 또 쓰면 중복이다.
    out = ""
    for label, key in (("무엇을·어떻게", "overview"), ("방법 상세", "method"),
                       ("실험 설정", "setup"), ("핵심 결과", "results")):
        if sections.get(key):
            out += bullets(label, [_plain(b) for b in sections[key]])
    out += _comparison_block_html(paper)
    if sections.get("author_limits"):
        out += mail_document.section("저자가 명시한 한계", para(_plain(sections["author_limits"]), muted=True, top=0))
    if sections["limits"]:
        out += mail_document.section("요약자의 해석", para(_plain(sections["limits"]), muted=True, top=0))
    refs = '\n'.join([line for key in ("overview", "method", "setup", "results") for line in sections.get(key, [])]
                     + [sections.get("author_limits") or "", sections.get("limits") or ""])
    return mail_document.document(out) + mail_document.evidence_footer(refs)


def _feedback_buttons_html(paper: dict) -> str:
    """반응 버튼 셋(2026-09-15, 사용자 결정 문구). `_feedback_links` 가 있을 때만 — 설정 전에는 아무것도 안 싣는다.
    링크는 feedback_links.issue_links 가 만든 서명 토큰 URL 이고 여기서는 이스케이프만 한다.

    **자리는 카드 맨 아래, 접힘 밖이다**(2026-09-30 사용자 시안). 예전엔 요약 줄(summary) 안에 넣었다 —
    Apple Mail 이 접힌 채 보여줘서. 그런데 summary 안의 링크는 누를 때 토글도 같이 열고 닫았다.
    카드를 details 밖으로 꺼냈으니 버튼은 어느 클라이언트에서든 늘 보인다."""
    links = paper.get("_feedback_links") or {}
    if not links:
        return ""
    import feedback_links
    return "".join(
        f'<a href="{_esc(links[action])}" style="display:inline-block;margin:0 6px 4px 0;padding:6px 12px;'
        f'background-color:#FFFFFF;border:1px solid #BFCBD3;border-radius:6px;color:#394B5A;'
        f'font-size:12.5px;font-weight:400;text-decoration:none;">{_esc(label)}</a>'
        for action, label in feedback_links.ACTIONS if links.get(action))


def _feedback_buttons_text(paper: dict) -> list[str]:
    links = paper.get("_feedback_links") or {}
    if not links:
        return []
    import feedback_links
    return ["   반응 : " + " · ".join(f"{label} {links[action]}" for action, label in feedback_links.ACTIONS
                                    if links.get(action))]


def _paper_entry_html(idx: int, paper: dict) -> str:
    score = paper.get("_score", {})
    arxiv_id = str(paper.get("arxiv_id", "?"))
    title = paper.get("title") or "(제목 없음)"
    deep_status = str(paper.get("deep_status") or "")

    if deep_status == "abstract_only" and (paper.get("abstract_brief") or "").strip():
        # 검증·재현 라벨을 절대 같이 쓰지 않는다(규칙 8) — ⑤ 를 통과한 게 아니다.
        chips = _status_chip(DEPTH_ABSTRACT, flagged=False)
        detail = ""
        needs_attention = False
    elif deep_status.startswith("failed"):
        reason = deep_status.split(":", 1)[1].strip() if ":" in deep_status else "사유 미상"
        chips = _status_chip("미검증 · 초록 기반", flagged=True)
        detail = f'<div style="background-color:{_CARD_BG};color:{_FLAG_INK};font-size:13px;">처리 실패: {_esc(reason)}</div>'
        needs_attention = True
    else:
        r_label = _paper_repro_label(paper)
        c_label = coverage_label(arxiv_id)
        # 수치 검증 칩은 싣지 않는다(2026-09-14 사용자 결정 — 평문판과 같다). 주의 강조는 재현 실패·커버리지만.
        needs_attention = ("✗" in r_label) or bool(c_label)
        # strip("[]") 은 양끝만 벗긴다 — 안쪽 괄호까지 뺀다(2026-09-11 메일에서 "통과]" 가 남았던 사례).
        chips = _status_chip(r_label.replace("[", "").replace("]", "").strip(), flagged="✗" in r_label)
        depth = depth_label(paper)
        if depth:
            chips = _status_chip(depth, flagged=False) + chips
        if c_label:
            # 커버리지 경고는 flag 취급한다 — "검증 통과"만 보고 요약을
            # 그대로 믿으면 안 되는 상황이라 눈에 띄어야 한다.
            chips += _status_chip(c_label, flagged=True)
        detail = ""
        code = code_ladder_line(arxiv_id)
        if code:
            detail += f'<div style="background-color:{_CARD_BG};color:{_MUTED};font-size:12.5px;margin-top:6px;">{_esc(code)}</div>'
    detail += _observation_blocks_html(paper)

    # 철회 경고(M5)는 실패 여부와 무관하게 붙고, 붙으면 무조건 펼친다 —
    # 이 항목에서 가장 중요한 정보다.
    for warning in (_paper_retraction_label(paper), injection_label(arxiv_id)):
        if warning:
            chips = _status_chip(warning.strip("[]"), flagged=True) + chips
            needs_attention = True

    # **토글은 전부 닫힌 채로 간다**(2026-09-12 사용자 요청). 예전엔 검증 flag·재현 실패가 있는
    # 논문만 열어 뒀는데, 어떤 건 열리고 어떤 건 닫힌 채 오면 오히려 어수선하다. 주의가 필요한
    # 것은 칩(needs_attention → 칩 강조)으로 보이고, 펼치는 건 읽는 사람이 한다.
    open_attr = ""

    # **텍스트 판과 같은 조건을 쓴다.** `== "ok"` 로 좁혔더니 deep_status 가
    # 비어 있는 구형 결과에서 평문에는 요약이 실리고 HTML 에는 안 실렸다 —
    # "HTML 을 차단한 사람만 다른 메일을 받는" 상황의 정반대 버전이다.
    korean = title_ko.label(paper)          # 원제는 지우지 않는다 — 번역은 해석이고 원제가 사실이다
    korean_html = (f'<span style="background-color:{_CARD_BG};color:{_MUTED};font-weight:400;font-size:14px;"> ({_esc(korean)})</span>'
                   if korean else "")
    sections = {} if deep_status == "abstract_only" else summary_sections(arxiv_id)
    gist = _one_line_gist(paper, sections)
    link = paper_link(paper)

    # 적중 키워드·도메인을 칩으로(2026-09-30 시안). 예전엔 "핵심 키워드: a, b / 도메인 일치: c" 한 줄 글이었다.
    # 별점은 싣지 않는다 — 2026-09-15 사용자 요청으로 뺐고(파일 머리), 시안(9/07)은 그 결정보다 앞선 것이다.
    kw_chips = "".join(_chip(k, "kw") for k in (score.get("core_hits") or []))
    kw_chips += "".join(_chip(f"도메인: {d}", "plain") for d in (score.get("domain_hits") or []))
    if score.get("venue_hit"):
        kw_chips += _chip("관심 venue", "plain")

    title_html = (f'<a href="{_esc(link)}" style="background-color:{_CARD_BG};color:{_ACCENT_DARK};text-decoration:none;">{_esc(title)}</a>'
                  if link else _esc(title))
    # **접힌 상태에서도 보이는 한 줄**(2026-09-05) — 제목만으론 무슨 논문인지 모르고, 다 펼쳐 두면 훑을 수가 없다.
    gist_html = (f'<div style="background-color:{_CARD_BG};color:{_INK};font-size:14px;line-height:1.7;'
                 f'margin:6px 0 8px;">{_esc(_clip(gist, _GIST_CHARS))}</div>') if gist else ""
    if paper.get("plain_ko"):
        gist_html = _plain_ko_html(" ".join(str(paper["plain_ko"]).split())) + gist_html
    # 읽을 포인트는 요지 아래, 관측값은 별도 박스로 토글 위에 둔다(2026-10-02 사용자 요청).
    point = reading_point(paper)
    if point:
        gist_html += (f'<div style="background-color:{_CARD_BG};color:{_INK};font-size:13px;line-height:1.6;margin:0 0 6px;">'
                      f'<span style="background-color:{_CARD_BG};color:{_ACCENT_DARK};font-weight:700;">고른 이유:</span> {_esc(point)}</div>')
    gist_html += research_value_html(research_value_lines(paper))
    source = link.replace("https://", "") if link else ""
    source_html = (f'<a href="{_esc(link)}" style="display:inline-block;background-color:{_CARD_BG};color:{_ACCENT};font-size:12.5px;'
                   f'text-decoration:none;margin-left:2px;">원문 {_esc(source)} ↗</a>') if link else ""
    buttons = _feedback_buttons_html(paper)
    foot = (f'<div style="background-color:{_CARD_BG};border-top:1px solid #EDF1F3;'
            f'padding-top:10px;margin-top:12px;">{buttons}{source_html}</div>') if (buttons or source_html) else ""

    # **카드는 details 가 아니라 div 다**(2026-09-30 사용자 시안). 제목·요지·칩(재현·철회·원문 N%·키워드)·반응 버튼·
    # 원문 링크는 늘 보이고, 긴 요약(무엇을·어떻게·방법·실험·결과·한계)만 접는다. Gmail 은 details 를 무시하고
    # 다 펼치므로(위 1) Gmail 에선 예전과 같이 전부 보이고, 접히는 클라이언트에선 **목록을 훑을 수 있게** 된다.
    # 접힘 표시(＋/－)는 시안이 CSS 가상요소로 그렸는데 메일에서 사라지므로 글자 ▸ 로 둔다.
    return _render_card_parts(idx, title_html, korean_html, gist_html, chips, kw_chips, detail,
                              _summary_block_html(arxiv_id, paper, deep_status), foot)


def _render_card_parts(idx: int, title_html: str, korean_html: str, gist_html: str,
                       chips: str, kw_chips: str, detail: str, analysis: str, foot: str) -> str:
    """저장 글도 같은 카드 틀을 쓴다. 내용 복원 때문에 일일 메일의 모양을 바꾸지 않는다."""
    gist_html, chips, detail, analysis = _readable_card_html([gist_html, chips, detail, analysis])
    open_attr = ""
    return (
        f'<div class="ph-card" style="background-color:{_CARD_BG};color:{_INK};border:1px solid {_CARD_LINE};'
        f'border-radius:10px;padding:18px 20px 14px;margin:18px 0 0;">'
        f'<div style="background-color:{_CARD_BG};color:{_INK};font-size:16.5px;font-weight:700;line-height:1.5;">'
        f'<span style="background-color:{_CARD_BG};color:{_ACCENT};">{idx}.</span> {title_html}{korean_html}</div>'
        f'{gist_html}'
        f'<div style="background-color:{_CARD_BG};margin:4px 0 2px;">{chips}{kw_chips}</div>'
        f'{detail}'
        f'<details{open_attr} style="background-color:{_CARD_BG};color:{_INK};border-top:1px solid #E5EAED;'
        f'margin-top:12px;padding-top:8px;">'
        # 브라우저가 그리는 ▶ 를 숨기고(display:block + list-style:none — 인라인으로 되는 두 방법을 같이 둔다)
        # 시안의 ＋ 를 글자로 둔다. 2026-09-30 실측: ▶ 와 글자 ▸ 가 나란히 두 번 보였다.
        f'<summary style="display:block;list-style:none;background-color:{_CARD_BG};color:{_ACCENT_DARK};font-size:13px;font-weight:700;'
        f'cursor:pointer;padding:4px 0;">＋ 상세 분석 펼쳐보기</summary>'
        f'{analysis}'
        f'</details>'
        f'{foot}'
        f'</div>'
    )


# 동향 서술의 소제목. 2026-10-01 story-v2 부터는 `trend_report.render_story` 가 **Python 으로** 쓴다 —
# 고정 소제목 셋과 흐름 소제목(`■ 1. 흐름 이름`). 앞의 네 개는 v1(모델이 직접 쓰던 고정 네 절)이고,
# 지난 글을 다시 그릴 일이 남아 있어 지우지 않는다. 앞의 장식을 떼고 **문자열 대조**만 하므로 판정이 아니다(규칙 7).
_NARRATIVE_HEADINGS = frozenset({
    "오늘 눈에 띄는 것", "갈래", "우리 분야와 만나는 지점", "아직 밖에 있지만 넘어올 것",
    "오늘의 요점", "오늘의 한 줄", "우리 연구에서 볼 것", "주변 신호",      # "오늘의 한 줄" 은 2026-10-06 이전 글
})
_LEAD_HEADINGS = frozenset({"오늘 눈에 띄는 것", "오늘의 한 줄", "오늘의 요점"})     # 결론 문단 — 청록 왼쪽 줄 상자에 담는다
_HEADING_ORNAMENT_RE = re.compile(r"^[■□▪●•\-*#\s]+|[:：\s]+$")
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


# ---------------------------------------------------------------- ⑥ 주간 리뷰
#
# 2026-09-07 §8-70: 주간 리뷰가 **평문 판에만** 있었다. run_profile_scan 이
# `digest_text` 에 문자열로 이어붙였고, _deliver 는 HTML 을 `result` 로 다시
# 만드는데 `result` 에는 그 값이 없었다. 메일은 multipart/alternative 이고
# Gmail 은 HTML 을 보여주므로 **사용자 화면에는 절 하나가 통째로 없었다** —
# §8-57 과 같은 종류의 평문/HTML 불일치다.
#
# 고침은 이 코드베이스가 이미 배운 교훈대로다(§8-67 "모이는 지점을 먼저
# 만들라"): 이어붙이기를 없애고 `scan_result["weekly_review"]` 하나를
# 평문·HTML 두 렌더러가 같이 읽는다. 렌더링 위치가 갈라져도 입력은 하나다.
#
# 여기서 하는 일은 trend_report.format_report 가 만든 줄 모양을 그대로
# 옮기는 것뿐이다 — 판정도 재계산도 하지 않는다(규칙 7).
_WEEKLY_NOTE_PREFIX = "※"
_WEEKLY_WARN_PREFIX = "⚠"


def _weekly_line_html(line: str, narrative: bool = False) -> str:
    """주간 리뷰 한 줄을 HTML 로. 줄 모양은 trend_report.format_report 가 정한다.

    ■ 큰 제목 · ▶ 절 제목 · ※ 각주 · ⚠ 경고 · ─── 구분선 · 그 밖은 본문.
    들여쓰기는 HTML 에서 공백이 접히므로 padding-left 로 옮긴다.
    `narrative` 면 LLM 이 쓴 서술 줄이다 — 라벨 굵게를 하지 않는다(` : ` 가 든 문장이 라벨로 굵어졌다,
    외부 검토 2026-09-14).
    """
    raw = line.rstrip()
    text = _plain(raw)
    if not text:
        # 빈 줄은 절 사이 여백이다(2026-09-14 사용자 요청: "목차별로 한 칸씩"). 예전엔 빈
        # 문자열로 버려져 평문에서 띄운 절이 HTML 에서는 붙어 보였다.
        return f'<div style="height:8px;font-size:1px;line-height:1px;">&nbsp;</div>'
    stripped = text.strip()
    if set(stripped) == {"─"}:
        return (f'<div style="border-top:1px solid {_LINE};margin:12px 0 0;'
                f'font-size:1px;line-height:1px;">&nbsp;</div>')
    # **서술 소제목을 ■ 분기보다 먼저 본다**(2026-09-08 정정). format_report 는
    # 서술 소제목도 `   ■ 갈래` 로 내보내는데, ■ 분기가 먼저 걸려 주간 리뷰
    # 제목과 같은 15px + 상단 구분선이 붙었다 — 같은 내용의 계층이 장식 하나에
    # 따라 달라졌다. 외부 검토가 잡았다.
    if _is_narrative_heading(stripped):
        return (f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:13px;'
                f'font-weight:700;margin:12px 0 3px;">'
                f'{_esc(_HEADING_ORNAMENT_RE.sub("", stripped))}</div>')
    if stripped.startswith("■"):
        return (f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:15px;'
                f'font-weight:700;margin:20px 0 6px;border-top:1px solid {_LINE};'
                f'padding-top:12px;">{_esc(stripped.lstrip("■ "))}</div>')
    if stripped.startswith("▶"):
        return (f'<div style="background-color:{_PAPER_BG};color:{_NAVY};font-size:13px;'
                f'font-weight:700;margin:16px 0 4px;">{_esc(stripped.lstrip("▶ "))}</div>')
    if stripped.startswith(_WEEKLY_WARN_PREFIX):
        return (f'<div style="background-color:{_PAPER_BG};color:#B00020;font-size:12px;'
                f'margin:3px 0;">{_esc(stripped)}</div>')
    if stripped.startswith(_WEEKLY_NOTE_PREFIX):
        return (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};font-size:11px;'
                f'margin:4px 0 2px;padding-left:8px;">{_esc(stripped)}</div>')
    indent = len(raw) - len(raw.lstrip(" "))
    pad = min(indent, 12) * 2
    escaped = _esc(stripped)
    body = _colour_delta(_emphasise_enum(escaped if narrative else _emphasise_label(escaped)))
    return (f'<div style="background-color:{_PAPER_BG};color:{_INK};font-size:12px;'
            f'margin:2px 0;padding-left:{pad}px;">{body}</div>')


_TABLE_SEP_RE = re.compile(r"^:?-{3,}:?$")
_NUMERIC_CELL_RE = re.compile(r"^[+\-−]?[\d,.]+%?$|^미측정$|^—$")
_DELTA_CELL_RE = re.compile(r"^[+\-−]\d+$")


def _table_cells(line: str) -> list[str] | None:
    """`| a | b |` 모양이면 칸 목록, 아니면 None. 칸이 둘 이상이어야 표다."""
    s = line.strip()
    if len(s) < 3 or not (s.startswith("|") and s.endswith("|")):
        return None
    cells = [c.strip() for c in s[1:-1].split("|")]
    return cells if len(cells) >= 2 else None


def _weekly_table_html(rows: list[list[str]], indent: int) -> str:
    """연속된 `| … |` 줄 묶음을 표 하나로. 첫 줄은 머리, `| --- |` 줄은 건너뛴다.

    2026-09-14 사용자 요청: 주제별 편수·자주 나오는 용어·시드 수율이 "라벨 값 · 값 · 값"
    나열이라 읽히지 않았다. 평문판은 파이프 표 그대로 두고(읽을 수 있다) HTML 만 표로 그린다.
    판정도 재계산도 하지 않는다 — 칸의 글자를 그대로 옮기고 숫자 칸만 오른쪽 정렬,
    증감 칸(`+3`·`-2`)만 색을 입힌다(규칙 7).
    """
    rows = [r for r in rows if not all(_TABLE_SEP_RE.match(c or "-") for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)          # 칸 수가 모자란 행은 빈 칸으로 채운다 — 칸이 밀리지 않게
    rows = [r + [""] * (width - len(r)) for r in rows]
    head, body = rows[0], rows[1:]
    th = "".join(f'<th style="text-align:left;padding:4px 10px 4px 0;color:{_MUTED};font-weight:600;'
                 f'border-bottom:1px solid {_LINE};white-space:nowrap;">{_esc(_plain(c))}</th>' for c in head)
    trs = ""
    for r in body:
        tds = ""
        for c in r:
            cell = _plain(c)
            align = "right" if _NUMERIC_CELL_RE.match(cell) else "left"
            inner = _esc(cell)
            if _DELTA_CELL_RE.match(cell) and cell.lstrip("+-−") != "0":
                colour = _DOWN_COLOR if cell[0] in "-−" else _UP_COLOR
                inner = f'<span style="color:{colour};font-weight:600;">{inner}</span>'
            tds += (f'<td style="text-align:{align};padding:3px 10px 3px 0;color:{_INK};'
                    f'border-bottom:1px solid #F0F0F0;">{inner}</td>')
        trs += f"<tr>{tds}</tr>"
    pad = min(indent, 12) * 2
    return (f'<table style="border-collapse:collapse;font-size:12px;margin:4px 0 6px {pad}px;'
            f'background-color:{_PAPER_BG};"><tr>{th}</tr>{trs}</table>')


def _weekly_review_html(scan_result: dict) -> str:
    """⑥ 주간 리뷰를 HTML 로. 없으면 빈 문자열 — 주 1회만 채워진다."""
    review = scan_result.get("weekly_review")
    if not review or not str(review).strip():
        return ""
    out: list[str] = []
    table: list[list[str]] = []
    indent = 0
    # **서술 구간에서는 표도 라벨도 만들지 않는다**(외부 검토 2026-09-14). "▶ 서술" 부터 들여쓰지 않은
    # 다음 ■ 절(관측 신호 등)까지가 LLM 이 쓴 글이다 — 그 안의 `| a | b |` 모양 줄은 표가 아니라 글이다.
    narrative = False
    for ln in str(review).splitlines():
        stripped = ln.strip()
        if stripped.startswith("▶ 서술"):
            narrative = True
        elif ln.startswith("■"):
            narrative = False
        cells = None if narrative else _table_cells(ln)
        if cells is not None:
            ind = len(ln) - len(ln.lstrip(" "))
            if table and ind != indent:        # 들여쓰기가 다르면 다른 표다
                out.append(_weekly_table_html(table, indent))
                table = []
            if not table:
                indent = ind
            table.append(cells)
            continue
        if table:
            out.append(_weekly_table_html(table, indent))
            table = []
        out.append(_weekly_line_html(ln, narrative=narrative))
    if table:
        out.append(_weekly_table_html(table, indent))
    return "".join(out)


# 옛 주간 보고 절 제목. 렌더러는 2026-09-20 에 지웠고(검색 기준 변화 절과 중복) 이름만 남긴다 —
# 옛 메일을 찾는 테스트·검색이 이 상수를 기준으로 삼는다.
AGENT_REPORT_TITLE = "이번 주 에이전트가 바꾼 것"


def _weekly_review_lines(scan_result: dict) -> list[str]:
    """⑥ 주간 리뷰를 평문 다이제스트 맨 아래에 붙일 줄들."""
    review = scan_result.get("weekly_review")
    if not review or not str(review).strip():
        return []
    return ["", str(review).strip()]


def generate_digest_html(scan_result: dict, profile_name: str) -> str:
    """텍스트판과 같은 입력으로 HTML 본문을 만든다. generate_digest()는
    그대로 두고(plain part 로 계속 쓴다) 이건 html part 전용이다.

    맨 위에 철회 경고용 슬롯을 비워둔다 — M5(retraction 체크)가 채울 자리다.
    """
    date_str = scan_result.get("_research_assets_day") or reader_date()
    papers = scan_result.get("papers", [])
    candidates = scan_result.get("candidates_found", 0)

    # 2026-09-30 사용자 시안: 남색 띠를 걷고 눈썹 글 · 큰 제목 · 프로필 · 숫자 줄로.
    # 숫자 줄은 **이 메일에 실제로 있는 값만** 싣는다. 시안의 "수치 검증 통과 n/m" 칸은 넣지 않는다 —
    # 2026-09-14 사용자 결정으로 메일에서 검증 수치를 뺐고(§8-122), 시안(9/07)은 그 결정보다 앞선 것이다.
    kpis = [("핵심 논문", f"{len(papers)}편"), ("검토 후보(중복·기발송 제외)", f"{candidates}건")]
    mv = scan_result.get("trend_window") or {}
    if mv.get("papers"):
        kpis.append((f"최근 {mv.get('days', 7)}일 관련", f"{mv['papers'][0]}편"))
    title_only_n = len(scan_result.get("title_only_papers") or [])
    if title_only_n:
        kpis.append(("제목만 실은 논문", f"{title_only_n}편"))
    head = _digest_head_html(date_str, profile_name, kpis) + reader_guide_html(
        len(papers), any(p.get("_feedback_links") for p in papers), any(research_value_lines(p) for p in papers))

    # M5 철회 경고 슬롯 — 지금은 비어 있다(주석만 남긴다).
    retraction_slot = "<!-- retraction-warnings -->"
    outage = source_outage_line(scan_result)
    if outage:
        retraction_slot += (f'<p style="background-color:{_PAPER_BG};color:#B00020;font-size:13px;'
                            f'font-weight:600;margin:10px 0 0;">{_esc(outage)}</p>')
    title_only = scan_result.get("title_only_papers") or []

    if not papers and not title_only:
        reason = _filtered_line(scan_result)
        extra = ""
        if reason:
            extra = f'<br>걸러진 것: {_esc(reason)}'
        elif candidates == 0:
            extra = ('<br>검색 자체가 0건이었습니다 — arXiv 색인이 며칠 뒤처지므로 '
                     '최근 며칠은 다음 실행에서 다시 조회합니다.')
        body = (
            f'<p style="background-color:{_PAPER_BG};color:{_INK};font-size:14px;">'
            f'오늘은 새로 걸린 논문이 없습니다 (후보 {candidates}건).{extra}</p>'
        )
    elif papers:
        entries = "".join(
            _paper_entry_html(i, p) for i, p in enumerate(papers, start=1)
        )
        body = (
            _h1(f"오늘의 핵심 논문 {len(papers)}편",
                f"({depth_counts(papers) + ' · ' if depth_counts(papers) else ''}전체 후보 {candidates}건 중)") + entries
        )
    else:
        body = (
            f'<p style="background-color:{_PAPER_BG};color:{_MUTED};font-size:13px;'
            f'margin:14px 0 10px;">본문을 받을 수 있는 신규 논문은 없었습니다 '
            f'(전체 후보 {candidates}건 중).</p>'
        )

    body += research_assets_html(scan_result.get("research_assets") or [])

    # 빈 갈래는 평문판처럼 키워드 편수·꼬리 "걸러진 것"을 싣지 않는다 — 걸러진 내역은 본문에 이미
    # 있다(2026-09-14, 외부 검토 D: HTML 만 편수를 싣고 걸러진 것을 두 번 실었다).
    empty = not papers and not title_only
    trend = "" if empty else _trend_line(scan_result)
    if trend:
        body += _keyword_hits_html(f"(후보 {candidates}건 기준)", trend)

    details_body = body
    # 과거 논문 상태나 근거 부록을 앞뒤에 붙이지 않는다(2026-09-10 사용자 요청).
    body = ""
    trend_lines = research_trends_lines(scan_result.get("research_trends") or []) if not empty else []
    if trend_lines:
        body += _h1(RESEARCH_TRENDS_HEADING) + research_trends_html(trend_lines[4:])
    story = scan_result.get("narrative")
    if story:
        text, ungrounded = story
        text = annotate_numbers(reflow_branch_lists(normalise_interpretation_marks(text)), numbered_mentions(scan_result), len(scan_result.get("papers") or []))
        # 갈래 목록은 제목으로만 이뤄져 있어 실제로 읽기 어려운 자리다 — 한국어 제목을 처음 부른 자리에만 붙인다.
        text = title_ko.annotate(text, list(scan_result.get("papers") or [])
                                 + list(scan_result.get("title_only_papers") or []))
        narrative_papers = list(papers) + list(title_only)
        paras = _narrative_boxes_html(text, narrative_papers)
        warn = ""
        if ungrounded:
            warn = (f'<div style="background-color:{_PAPER_BG};color:#B00020;font-size:12px;'
                    f'margin-top:4px;">⚠ 원문에 없는 숫자가 섞여 있다: '
                    f'{_esc(", ".join(ungrounded))} — 믿지 말 것</div>')
        # 서술이 이름으로 부른 논문에 링크를 붙인다(2026-09-07, §8-68 이 만든
        # 결함). 목록을 되살리는 게 아니라 **부른 것만** 붙인다 — 평문 판과
        # 같은 판정(mentioned_papers)을 쓰므로 두 판이 갈라지지 않는다.
        named = ""
        for paper in mentioned_papers(scan_result):
            if (paper.get("title") or "").strip() in text and paper_link(paper):
                continue
            url = paper_link(paper)
            title = _esc((paper.get("title") or "").strip())
            korean = title_ko.label(paper)
            label = (f'<a href="{_esc(url)}" style="color:{_NAVY};">{title}</a>'
                     if url else title)
            if korean:
                label += f'<span style="color:{_MUTED};"> ({_esc(korean)})</span>'
            named += (f'<div style="background-color:{_PAPER_BG};color:{_INK};'
                      f'font-size:12px;margin:2px 0;padding-left:10px;">· {label}</div>')
        if named:
            named = (f'<div style="background-color:{_PAPER_BG};color:{_MUTED};'
                     f'font-size:12px;margin:10px 0 2px;">연구 흐름에서 언급한 다른 논문과 원문 링크</div>'
                     f'{named}')

        body += (
            # 제목·본문을 한 단계씩 키웠다(2026-09-20 사용자 요청) — 이 절이 메일의 본론인데
            # 다른 절과 같은 크기라 눈에 먼저 들어오지 않았다.
            # 2026-09-30: 시안에서 모든 절 제목이 18px 이 됐으므로 같은 _h1 을 쓴다(크기 그대로, 위 가는 줄이 붙는다).
            _h1("오늘의 연구 흐름")
            + f'{paras}{warn}{named}'
        )

    if not empty:
        body += daily_links_html(_daily_links_texts(scan_result))
    body += details_body
    weekly = _window_html(scan_result) + _external_scout_html(scan_result) + _profile_changes_html(scan_result)
    if weekly:
        body += _weekly_banner_html() + weekly
    body += _profile_update_html(scan_result)

    filtered = "" if empty else _filtered_line(scan_result)
    footer = ""
    if filtered:
        footer = _saved_footer_html(f"이번 실행에서 걸러진 것: {filtered}")

    return mail_layout.frame(f"{head}{retraction_slot}{body}{footer}")



def _keyword_hits_html(note: str, trend: str) -> str:
    """키워드별 적중 편수 띠. 형식 수정본도 이 함수로 그려 두 경로의 모양이 갈라지지 않게 한다(2026-10-06)."""
    return (_h1("이번 창의 키워드별 적중 편수", note)
            + f'<p style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;margin:0;padding:12px 14px;">'
              f'{_esc(trend)}</p>')


def _weekly_banner_html() -> str:
    """두 경로가 같은 주간 구분선을 쓰므로 재표시만 다른 상자가 되지 않는다."""
    return (f'<div style="background-color:#E8F2F3;color:{_ACCENT_DARK};font-size:13px;font-weight:700;'
            f'padding:9px 14px;margin:34px 0 0;border-radius:6px;">{_esc(WEEKLY_BRIEF_TITLE)}'
            f'<span style="color:{_MUTED};font-weight:400;"> · {_esc(WEEKLY_BRIEF_NOTE)}</span></div>')


def _saved_footer_html(text: str) -> str:
    """꼬리도 원래 폭 안에서 글자만 들인다. 저장 문장의 숫자는 재계산하지 않는다."""
    text = readable_heading(text)
    return (f'<p style="background-color:{_PAPER_BG};color:{_MUTED};font-size:12px;'
            f'border-top:1px solid {_LINE};padding:10px 14px 0;">{_esc(text)}</p>')



def _digest_head_html(date_str: str, profile_name: str, kpis: list[tuple[str, str]]) -> str:
    """숫자는 호출자가 확인한 값만 쓰고 두 경로의 머리 모양을 공유한다."""
    return (
        f'<div style="background-color:{mail_document.CANVAS_BG};color:{_ACCENT};font-size:11.5px;font-weight:700;'
        f'letter-spacing:.8px;">RESEARCH BRIEF · {_esc(date_str)}</div>'
        f'<div style="background-color:{mail_document.CANVAS_BG};color:{_INK};font-size:25px;font-weight:700;'
        f'line-height:1.35;margin:4px 0 2px;">연구 동향 브리핑</div>'
        f'<div style="background-color:{mail_document.CANVAS_BG};color:{_MUTED};font-size:13px;">{_esc(profile_name)}</div>'
        + mail_layout.stats(kpis)
    )
