"""⑨ 배달 — 옛 메일 양식의 주간 브리프(기간 비교·외부 정찰·검색 기준 변화)와 참고 자료·꼬리말. 네트워크·LLM·DB 미사용.

2026-12-31 `digest.py` 에서 갈라 나왔다(본문 그대로). `digest_base`·`digest_narrative` 를 import 한다. 새 양식(로봇·에이전트)의 주간 구역은
`mail_weekly` 이고, 여기는 평문과 옛 양식(비전), 저장된 메일 다시 그리기(`saved_digest`)가 쓴다.
"""

from __future__ import annotations

import re
from datetime import datetime
from fractions import Fraction

import link_policy
import mail_document
import mail_layout
from digest_base import (
    _ACCENT, _ACCENT_DARK, _block, _BOX_BG, _CARD_BG, _CARD_LINE, _chip, _esc, _FLAG_INK, _guide_html, _h1, _h2, _HEADING_ORNAMENT_RE, _INK, _LINE,
    _MUTED, _NAVY, _PAPER_BG, _plain, readable_heading, _text_div,
)
from digest_narrative import (
    _colour_delta, _DOWN_COLOR, _emphasise_enum, _emphasise_label, _is_narrative_heading, _UP_COLOR,
)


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
