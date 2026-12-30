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

**파일 나눔(2026-12-31)**: 이 파일은 논문 카드·상태 라벨과 메일 한 통의 조립만 맡는다. 공용 글·색은 `digest_base`, 동향 서술은
`digest_narrative`, 주간 브리프·참고 자료는 `digest_weekly` 다. 바깥은 계속 `digest.X` 로 쓴다 — 아래 import 가 다시 내보낸다.
테스트가 `digest.summary_sections` 등을 monkeypatch 하므로 그 이름과 그것을 부르는 함수는 이 파일에 남긴다. 옮기면 patch 가 조용히 안 먹는다.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import link_policy
import mail_document
import mail_layout
import research_profile
import storage
import title_ko
from time_policy import KST as _READER_TZ
from digest_base import (  # noqa: F401 — 바깥이 digest.X 로 쓴다
    _ACCENT, _ACCENT_DARK, _block, _BULLET_RE, _bullets, _CARD_BG, _CARD_LINE, _chip, _clip, _esc, _FLAG_INK, _GIST_CHARS, _guide_html, _h1, _h2,
    _HTML_EXCERPT_CHARS, _INK, _LIMIT_CHARS, _METHOD_BULLETS, _METHOD_CHARS, _MUTED, _NAVY, _ONE_LINER_CHARS, _OVERVIEW_BULLETS, _OVERVIEW_CHARS,
    _PAPER_BG, paper_link, _paragraphs, _plain, _readable_card_html, readable_heading, readable_label, readable_mail_text, readable_narrative,
    _reader, reader_guide, reader_guide_html, RESEARCH_VALUE_FIELDS, RESEARCH_VALUE_PREFIXES, _RESULT_BULLETS, _RESULT_CHARS, _SETUP_BULLETS,
    _SETUP_CHARS, _split_sections,
)
from digest_narrative import (  # noqa: F401 — 바깥이 digest.X 로 쓴다
    annotate_numbers, _colour_delta, _DOWN_COLOR, _emphasise_label, _ENUM_RE, _filtered_line, _is_narrative_heading, _LEAD_HEADINGS, _mention_keys,
    mentioned_papers, _narrative_boxes_html, NARRATIVE_GUIDES, _NARRATIVE_HEADINGS, _narrative_line_html, _narrative_section, narrative_source_label,
    normalise_interpretation_marks, numbered_mentions, reflow_branch_lists, RESEARCH_TRENDS_HEADING, research_trends_html, research_trends_lines,
    _trend_line, _UP_COLOR,
)
from digest_weekly import (  # noqa: F401 — 바깥이 digest.X 로 쓴다
    ACTION_PREFIX, _agent_action_line, _agent_labels, AGENT_REPORT_TITLE, AXES_ACTION, AXES_GUIDE, AXES_HEADING, AXES_NOTE, AXES_RULE,
    AXIS_BUTTON_HELP, _axis_button_text, _axis_lines, AXIS_WANTED_NOTE, daily_links_html, _daily_links_lines, _daily_links_texts, DAILY_LINKS_TITLE,
    _digest_head_html, _external_scout_html, _external_scout_lines, _has_auto_change, _keyword_hits_html, _MISS_LABELS, MISSED_ACTION, MISSED_HEADING,
    MISSED_RULE, _no_compare_line, _profile_changes_html, _profile_changes_section, _profile_changes_view, _profile_changes_view_html,
    _profile_update_html, _profile_update_lines, _reason_groups, research_assets_html, research_assets_lines, RESEARCH_ASSETS_NOTE,
    RESEARCH_ASSETS_TITLE, _reserve_html, RULES_TITLE, _saved_footer_html, SCOUT_GUIDE, _split_moves, STAGE_HELP, STOPPED_PREFIX, WATCH_GUIDE,
    WATCH_HEADING, _watch_lines, _WATCH_STATUS, WATCH_TITLE, _weekly_banner_html, WEEKLY_BRIEF_NOTE, WEEKLY_BRIEF_TITLE, _weekly_line_html,
    _weekly_review_html, _weekly_review_lines, _weekly_table_html, _window_html, _window_moves, _window_section, WINDOW_SHARE_MIN_PP,
)


PLAIN_KO_PREFIX = "쉽게 말하면: "     # plain_ko.PREFIX 와 같다(테스트가 본다) — 이 모듈은 LLM 모듈을 import 하지 않는다


def _plain_ko_html(text: str) -> str:
    """카드의 "쉽게 말하면" 줄(2026-10-22, `plain_ko`). 기술적 요지보다 먼저 보이게 둔다 — 처음 읽는 사람이 먼저 읽을 곳이다."""
    return (f'<div style="background-color:#F3F6F8;color:#22313F;font-size:13.5px;line-height:1.7;border-radius:6px;'
            f'padding:8px 10px;margin:6px 0 8px;"><span style="font-weight:700;color:#0B5F68;">쉽게 말하면</span> '
            f'{_esc(text)}</div>')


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


# 날짜는 받는 사람 시간대로 쓴다(2026-09-14, 외부 검토 A·D). 05:00 KST 실행은 UTC 로 전날 20:00 이라
# 9/14 아침 메일이 "2026-09-13" 으로 나갔다 — 주간 리뷰 요일은 이미 KST(run_profile_scan.READER_TZ)였다.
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
