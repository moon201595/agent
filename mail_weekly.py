"""⑨ 배달 — 새 메일 양식(mail_brief)의 주간 브리프와 부가 구역(2026-12-29 사용자 확정 시안).

그전에는 새 양식 안에 옛 양식의 HTML(`digest._external_scout_html` 등)을 그대로 끼웠다. 제목 줄이 옛 메일의 회색 바탕을 들고 와 흰 상자 안에서
띠처럼 보였고, 글자가 왼쪽 경계에 붙었다. 문구도 "가져왔으나 핵심어에 안 걸림" 같은 서술형이 남아 사용자가 두 번째로 지적했다.

- 값은 옛 양식과 같은 dict 를 읽는다. 여기서는 모양과 표시 문구만 정한다. 평문과 옛 양식(비전·형식 수정본)은 그대로다 — `saved_digest` 가 그 글자를 되읽는다.
- 표시 문구는 모두 명사형이다. 모델이 쓴 변경 사유만 예외이고, 그쪽은 프롬프트(`agent_ops_v1.md`)에 명사형을 요구한다.
- 휴대폰 폭(390px)에서 낱말이 글자 단위로 잘리지 않게 표는 세 칸까지만 쓴다.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import digest
import external_scout
from mail_brief import ACC, EDGE, GRAY, INK, NAVY, ROW, RULE, SKY, SUB, _white, e, url_attr

STAGE = {"not_retrieved": "검색 미수집", "no_core_hit": "핵심 키워드 불일치", "ranked_out": "선정 순위 미달", "excluded": "제외어 해당",
         "not_delivered": "발송 기록 없음", "already_captured": "메일 게재 완료", "not_yet_evaluable": "판정 대기", "before_monitoring": "관측 시작 이전 논문"}
_BY_LABEL = {label: STAGE[key] for key, label in external_scout.STAGE_LABELS.items()}
WHY = {"검색 미수집": "현재 검색어와 검색 소스의 수집 범위 밖", "핵심 키워드 불일치": "검색 수집 완료, 제목·초록에 핵심 키워드 없음",
       "선정 순위 미달": "핵심 키워드 일치, 당일 메일 게재 순위 밖"}
STATUS = {"watching": "추적 중", "in_profile": "검색어 채택", "dormant": "4주간 신규 근거 없음", "user_out": "추적 중단"}
FUNNEL = (("evaluable", "비교 대상"), ("retrieved", "검색 수집"), ("core_hit", "핵심 키워드 일치"), ("delivered", "메일 게재"))
IMPACT = {"잃은 논문": "적격 제외 논문", "상위 겹침": "상위 목록 일치율", "새로 걸린 논문": "신규 일치 논문", "빠진 논문": "일치 해제 논문", "Top-K 교체": "상위 목록 교체"}
ASSETS_NOTE = "화·목 게재, 공식 저장소·문서·논문 초록 기재 내용 기준, 실행 미확인"
UPDATE_MAX = 6


# ── 공용 조각 ─────────────────────────────────────────────────────────────────────────
def _h(title: str, note: str = "") -> str:
    tail = f' <span style="font-size:16px;font-weight:400;color:{SUB};">{e(note)}</span>' if note else ""
    return f'<div style="font-size:18px;font-weight:700;color:{INK};margin:26px 0 8px;">{e(title)}{tail}</div>'


def _note(text: str, margin: str = "0") -> str:
    return f'<div style="color:{SUB};font-size:15px;line-height:1.6;margin:{margin};">{e(text)}</div>'


def _table(rows: str, extra: str = "") -> str:
    return f'<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;width:100%;font-size:16px;{extra}">{rows}</table>'


def _cell(inner: str, style: str = "", bg: str = "#FFFFFF", tag: str = "td") -> str:
    return (f'<{tag} bgcolor="{bg}" style="background:{bg};border:1px solid {RULE};padding:9px 12px;text-align:left;vertical-align:top;'
            f'overflow-wrap:break-word;{style}">{inner}</{tag}>')


def _grid(head: tuple[str, ...], rows: list[tuple[str, ...]]) -> str:
    """머리글이 있는 표. 칸 내용은 이미 이스케이프한 HTML 이다."""
    return _table("<tr>" + "".join(_cell(e(h), bg=GRAY, tag="th") for h in head) + "</tr>"
                  + "".join("<tr>" + "".join(_cell(c) for c in row) + "</tr>" for row in rows))


def _facts(rows: list[tuple[str, str]]) -> str:
    """이름 칸 하나와 내용 칸 하나."""
    return _table("".join("<tr>" + _cell(f"<b>{e(k)}</b>", "width:110px;", GRAY) + _cell(v) + "</tr>" for k, v in rows))


def _stack(rows: list[tuple[str, str]]) -> str:
    """이름을 위에, 내용을 아래에 둔다 — 휴대폰에서 긴 영어 제목이 좁은 칸에 갇히지 않게."""
    return _table("".join("<tr>" + _cell(k, bg=GRAY) + "</tr><tr>" + _cell(v) + "</tr>" for k, v in rows))


def _list(items: list[str]) -> str:
    return '<ul style="margin:0;padding-left:20px;">' + "".join(f'<li style="margin:0 0 5px;">{i}</li>' for i in items) + "</ul>"


def _link(title: str, url: str) -> str:
    return f'<a href="{url_attr(url)}" style="color:{ACC};">{e(title)}</a>' if url else e(title)


def _dim(text: str) -> str:
    return f'<span style="color:{SUB};font-size:15px;">{e(text)}</span>'


def _md(day: date) -> str:
    return f"{day.month}/{day.day}"


def _week(week: str) -> str:
    """`2026-W53` → `12/28 주`. 주차 번호로는 언제인지 알 수 없다. 모르는 모양이면 그대로 둔다."""
    m = re.fullmatch(r"(\d{4})-W(\d{2})", str(week or ""))
    try:
        return f"{_md(date.fromisocalendar(int(m[1]), int(m[2]), 1))} 주" if m else str(week or "")
    except ValueError:
        return str(week)


def _noun(text: str) -> str:
    """정찰 설명의 "…하는 기술이다." → "…하는 기술". 서술격 '이다'만 뗀다 — 동사의 현재형은 '-인다'라 여기 걸리지 않는다."""
    return re.sub(r"(?<=[가-힣A-Za-z)])이다\.?$", "", str(text or "").strip())


def _stage(label: str) -> str:
    return _BY_LABEL.get(label, label)


# ── 최근 7일 흐름 ─────────────────────────────────────────────────────────────────────
def _changed_day(text: str) -> str:
    try:
        return _md(date.fromisoformat(str(text)[:10]))
    except ValueError:
        return str(text)


def _flow(result: dict) -> str:
    mv = result.get("trend_window")
    if not mv:
        return ""
    days = mv.get("days", 7)
    (now_n, prev_n), (d_now, d_prev) = mv.get("papers", (0, 0)), mv.get("days_covered", (0, 0))
    if not mv.get("comparable"):
        why = (f"{_changed_day(mv['collection_changed'])} 검색 방식 변경으로 이전 기간과의 증감 비교 제외" if mv.get("collection_changed")
               else f"직전 {days}일 관측 없음, 증감 비교 제외")
        rows = [(e(kw), f"{now:,}편") for kw, now, _prev in mv.get("keywords") or []]
        return _white(f"최근 {days}일 흐름", _note(why, "0 0 12px") + (_grid(("키워드", "논문 수"), rows) if rows else ""),
                      f"관련 논문 {now_n:,}편 · 관측일 {d_now}일")
    up, down = digest._window_moves(mv)
    body = _note(f"관측일 {d_now}일 (직전 {d_prev}일)", "0 0 4px")
    for title, moves, sign in (("비율 상승", up, "+"), ("비율 하락", down, "−")):
        if moves:
            body += _h(f"{title} {len(moves)}개") + _grid(("키워드", "비율", "논문 수"), [
                (f"<b>{e(kw)}</b>", f"{share:.1f}%<br><b>{sign}{abs(delta):.1f}%p</b>", f"{now:,}편<br>{_dim(f'직전 {prev:,}편')}")
                for kw, now, prev, share, delta in moves])
    if up or down:
        body += _note("기간별 관련 논문 중 키워드 일치 논문의 비율", "6px 0 0")
    elif now_n and prev_n:
        body += _note(f"{digest.WINDOW_SHARE_MIN_PP}%p 이상 비율 변화 없음")
    return _white(f"최근 {days}일 흐름", body, f"관련 논문 {now_n:,}편 (직전 {prev_n:,}편)")


# ── 외부 정찰 ─────────────────────────────────────────────────────────────────────────
def _funnel(sc: dict) -> str:
    cells = "".join(_cell(f'<div style="color:{SUB};font-size:15px;">{label}</div><div style="font-size:22px;font-weight:700;">{sc["capture"][key]:,}편</div>',
                          "width:25%;text-align:center;", GRAY) for key, label in FUNNEL)
    rest = sc["verified"] - sc["capture"]["evaluable"]
    return _table(f"<tr>{cells}</tr>", "table-layout:fixed;") + (
        _note(f"비교 제외 {rest}편 (마지막 검색 이후 공개 또는 관측 시작 이전 논문)", "6px 0 0") if rest > 0 else "")


def _missed(sc: dict) -> str:
    groups: dict[str, list[dict]] = {}
    for m in sc["missed"]:
        groups.setdefault(_stage(m["stage"]), []).append(m)
    if not groups:
        return ""
    total, shown = sc.get("missed_total", len(sc["missed"])), len(sc["missed"])
    rows = [(f"<b>{e(stage)} {len(items)}편</b>" + (_note(WHY[stage]) if stage in WHY else ""), _list([_link(m["title"], m["link"]) for m in items]))
            for stage, items in groups.items()]
    return _h(f"미게재 논문 {total}편", "사유별 분류" + (f", {shown}편 표시" if total > shown else "")) + _stack(rows)


def _buttons(item: dict) -> str:
    import feedback_links
    links = item.get("_feedback_links") or {}
    shown = "".join(f'<a href="{url_attr(links[action])}" style="display:inline-block;margin:0 8px 4px 0;padding:7px 14px;background:#FFF;border:1px solid {EDGE};'
                    f'color:{INK};font-size:15px;text-decoration:none;">{e(label)}</a>' for action, label in feedback_links.AXIS_ACTIONS if links.get(action))
    return f'<div style="margin:12px 0 2px;">{shown}</div>' if shown else ""


def _axis(a: dict) -> str:
    evidence = (a.get("evidence") or [])[:2]
    missed = sum((a.get("missed") or {}).values())
    count = f"<b>근거 논문 {a['papers']}편</b>" + (" " + _dim(f"미게재 {missed}편") if missed else "")
    rows = [(count, _list([f'{_link(x["title"], x.get("link") or "")} {_dim("(" + _stage(x["stage"]) + ")")}' for x in evidence]))] if evidence else []
    if isinstance(a.get("recent"), int) and isinstance(a.get("previous"), int):
        def window(n: int, total: object) -> str:
            return "기록 없음" if total == 0 else (f"{total:,}편 중 " if isinstance(total, int) else "") + f"{n:,}편"
        rows.append(("<b>검색 결과 내 출현</b>", f"최근 4주 {window(a['recent'], a.get('recent_total'))}<br>직전 4주 {window(a['previous'], a.get('previous_total'))}"))
    first = " " + _dim(f"첫 발견 {_week(a['first_week'])}") if a.get("first_week") else ""
    wanted = _note("더 보고 싶음 반응 우세, 키워드 추가 검토 대상", "0 0 8px") if a.get("reaction") == "wanted" else ""
    summary = f'<div style="margin:2px 0 10px;">{e(_noun(a["summary"]))}</div>' if a.get("summary") else ""
    return (f'<div style="border:1px solid {EDGE};background:#FFF;padding:14px 16px;margin:0 0 12px;"><div style="font-size:18px;font-weight:700;color:{NAVY};">{e(a["term"])}'
            f'<span style="font-weight:400;">{first}</span></div>{summary}{wanted}{_stack(rows) if rows else count}{_buttons(a)}</div>')


def _axes(axes: list[dict]) -> str:
    if not axes:
        return ""
    return (_h(f"신규 연구축 후보 {len(axes)}개", "현재 핵심 키워드 밖의 연구 방향") + "".join(map(_axis, axes))
            + _note("기간별 검색 조건 차이로 출현 편수의 증감 비교 제외, 분야 성장세 미확인"))


def _watch(watch: list[dict], stopped: list[str]) -> str:
    if not watch and not stopped:
        return ""
    order = {"watching": 0, "in_profile": 1, "dormant": 2}
    rows = "<tr>" + "".join(_cell(h, bg=GRAY, tag="th") for h in ("연구축", "근거 논문", "상태")) + "</tr>"
    for w in sorted(watch, key=lambda w: (-w["new_this_week"], order.get(w["status"], 3))):
        new, bg = w["new_this_week"], ROW if w["new_this_week"] else "#FFFFFF"        # 이번 주 새 근거가 있는 행만 칠한다
        rows += ("<tr>" + _cell(f'<b>{e(w["term"])}</b>{_note("첫 발견 " + _week(w["first_week"]))}{_buttons(w)}', bg=bg)
                 + _cell(f'{w["papers_total"]:,}편' + (f"<br><b>신규 {new}편</b>" if new else ""), bg=bg)
                 + _cell(e(STATUS.get(w["status"], w["status"])) + (_note("더 보고 싶음 반응 우세") if w.get("reaction") == "wanted" else ""), bg=bg) + "</tr>")
    return (_h(f"추적 중인 연구축 {len(watch)}개" if watch else "추적 연구축", "최근 8주 확인") + (_table(rows) if watch else "")
            + (_note("추적 중단 연구축 " + " · ".join(stopped), "6px 0 0") if stopped else ""))


def _rules(sc: dict, buttons: bool) -> str:
    """`agent_maintenance.validate` 와 `external_scout.watchlist` 가 실제로 강제하는 조건만 적는다. 그 절이 있을 때만 싣는다."""
    rows = []
    if sc["missed"]:
        rows.append(("키워드 추가 검토", _list(["동일 용어의 미게재 논문 2편 이상", "시작 가중치 0.7 이하", "관심 밖 표시 논문의 용어 제외"])))
    if sc.get("axes") or sc.get("watch"):
        rows.append(("연구축 추적", _list(["최근 8주 내 근거 논문 2편 이상"])))
    if buttons:
        rows.append(("반응 버튼", _list(["더 보고 싶음 우세 시 키워드 추가 검토", "관심 밖 우세 시 키워드 추가 제외 및 추적 중단", "수신자별 마지막 선택 1건 집계, 동수 시 변경 없음"])))
    return _h("반영 기준", "다음 주간 관리에 적용") + _facts(rows) if rows else ""


def _scout(result: dict) -> str:
    sc = result.get("external_scout")
    if not sc:
        return ""
    axes, watch = sc.get("axes") or [], sc.get("watch") or []
    return _white("외부 정찰", _note("자체 검색과 별도로 외부에서 찾은 연구의 수집·게재 여부 점검", "0 0 12px") + _funnel(sc) + _missed(sc) + _axes(axes)
                  + _watch(watch, sc.get("stopped") or []) + _rules(sc, any(x.get("_feedback_links") for x in axes + watch)), f"확인 논문 {sc['verified']}편")


# ── 인기 논문 점검 ────────────────────────────────────────────────────────────────────
HOT_WHY = {**WHY, "제외어 해당": "제외 키워드 일치", "발송 기록 없음": "핵심 논문 게재 기록 없음"}
HOT_LISTED = 4


def _hot_check(result: dict) -> str:
    """Hugging Face 인기 논문이 우리 검색의 어느 단계에서 빠졌나(2026-12-29). 값은 `hot_papers.summary` 가 센다."""
    c = (result.get("hot_papers") or {}).get("check")
    if not c:
        return ""
    cells = (("upvote 20 이상", c["total"]), ("검색 수집", c["retrieved"]), ("핵심 키워드 일치", c["core_hit"]), ("핵심 논문 게재", c["delivered"]))
    body = _table("<tr>" + "".join(_cell(f'<div style="color:{SUB};font-size:15px;">{a}</div><div style="font-size:22px;font-weight:700;">{n}편</div>', "width:25%;text-align:center;", GRAY)
                                   for a, n in cells) + "</tr>", "table-layout:fixed;")
    if c["skipped"]:
        body += _note(f"비교 제외 {c['skipped']}편 (마지막 검색 이후 공개 또는 관측 시작 이전 논문)", "6px 0 0")
    rows = []
    for label, why in HOT_WHY.items():
        group = [p for p in c["missed"] if STAGE[p["stage"]] == label]
        if group:
            rows.append((f"<b>{label} {len(group)}편</b> " + _dim(why),
                         _list([_link(p["title"], f"https://arxiv.org/abs/{p['arxiv_id']}") + " " + _dim(f"upvote {p['upvotes']}") for p in group[:HOT_LISTED]])
                         + (_note(f"외 {len(group) - HOT_LISTED}편") if len(group) > HOT_LISTED else "")))
    if rows:
        body += _h("미게재 논문", "사유별 upvote 상위") + _stack(rows) + _note("검색 미수집·핵심 키워드 불일치 논문은 주간 관리의 키워드 추가 검토 자료", "8px 0 0")
    return _white("인기 논문 점검", body, "Hugging Face Papers 최근 7일")


# ── 검색 기준 변화 ────────────────────────────────────────────────────────────────────
def _changes(result: dict) -> str:
    view = digest._profile_changes_view(result.get("profile_changes"))
    if not view:
        return ""
    body = ""
    if view["moves"]:
        body += _h("가중치 변화") + _grid(("키워드", "가중치", "반영 근거"), [
            (f'<b>{e(w["keyword"])}</b>', f'{w["before"]} → {w["after"]}<br><b>{"+" if w["rising"] else "−"}{w["delta"]}</b>', e(w["tags"].strip("[]").replace("][", " · ")))
            for w in view["moves"]])
    for title, items in (("신규 키워드", view["added"]), ("삭제 키워드", view["removed"])):
        if items:
            body += _h(f"{title} {len(items)}개") + _grid(("키워드", "구분"), [(f"<b>{e(kw)}</b>", e(label)) for kw, label in items])
    if view["groups"]:
        body += _h("변경 사유") + _stack([(f"<b>{e(term)}</b>" + (" " + _dim(basis) if basis else ""), e(reason)) for term, basis, reason in view["groups"]])
    if view["rows"]:
        body += _h("검색 영향") + _facts([(IMPACT.get(name, name), e(value) + ("편" if re.fullmatch(r"[\d →]*\d", str(value)) else "")) for name, value in view["rows"]])
    if view["failed"]:
        body += _note(f"주간 관리 실패 ({view['failed']}), 키워드 변경 없음", "12px 0 0")
    return _white("검색 기준 변화", body, " · ".join(x for x in (f"최근 {view['days']}일", view["tail"]) if x))


# ── 날마다 나가는 부가 구역 ───────────────────────────────────────────────────────────
def _assets(result: dict) -> str:
    """참고 자료. 상자 안은 옛 양식의 그리기 함수를 그대로 쓰고, 회색 띠로 보이던 제목 줄 · 이름 셋 · 글자 크기만 바꾼다."""
    items = result.get("research_assets") or []
    page = digest.research_assets_html(items)
    if not page:
        return ""
    # 옛 소제목은 13px 라 자료 이름이 본문보다 작았다(2026-12-31 사용자 지적). 이름은 논문 카드의 칸 제목과 같은 20px, 나머지 제목은 18px, 글은 16px.
    head = lambda text, size: digest._h2(text).replace("font-size:13px", f"font-size:{size}px")
    swaps = [(digest._h1(digest.RESEARCH_ASSETS_TITLE), ""), (digest._guide_html(digest.RESEARCH_ASSETS_NOTE), _note(ASSETS_NOTE, "0 0 10px")),
             (digest._h2("이해에 도움이 되는 부분"), head("참고 지점", 18)), (digest._h2("공식 자료에 적힌 것"), head("공식 자료 기재 내용", 18))]
    swaps += [(digest._h2(name), head(name, 20)) for name in (f"{n}. {item['name']}" for n, item in enumerate(items, 1))]
    for old, new in swaps:
        page = page.replace(old, new)
    page = re.sub(r"font-size:1[34]px;line-height:1\.55", "font-size:16px;line-height:1.6", page)
    page = page.replace('<ul style="', '<ul style="font-size:16px;line-height:1.6;')       # 글머리 줄은 크기가 없어 상자의 15px 를 물려받는다
    return _white("참고 자료", re.sub(r"border-radius:[^;\"]+;?", "", page))


def _links(result: dict) -> str:
    links = result.get("daily_links") or {}
    added, watched = links.get("added") or [], links.get("watched") or []
    body = ""
    if added:
        body += _h("최근 7일 신규 검색어") + _grid(("검색어", "반영 근거", "오늘 핵심 논문"), [
            (f'<b>{e(a["keyword"])}</b>', e(a.get("origin") or "기록 없음"), f'{a["cards"]}편 일치') for a in added]) + _note("이전 검색 조건과의 비교 없음, 변경 효과 미확인", "6px 0 0")
    if watched:
        body += _h("추적 중인 연구축") + _grid(("연구축", "검색 후보", "오늘 핵심 논문"), [
            (f'<b>{e(w["term"])}</b>', f'{w["candidates"]:,}편', f'{w["cards"]}편') for w in watched]) + _note("제목·초록의 용어 출현 기준, 관련성 미확인", "6px 0 0")
    return _white("검색 기준 변화와 오늘 논문", body) if body else ""


def _update(result: dict) -> str:
    up = result.get("profile_update") or {}
    changes, agent, body = up.get("changes") or [], up.get("agent") or [], ""
    more = lambda items: _note(f"외 {len(items) - UPDATE_MAX}건", "6px 0 0") if len(items) > UPDATE_MAX else ""
    if agent:
        labels, _fail = digest._agent_labels()
        body += _h("주간 관리 재실행", "그 주 첫 근무일 미완료분") + _list([e(digest._agent_action_line(a, labels).replace(" : ", " ")) for a in agent[:UPDATE_MAX]]) + more(agent)
    if changes:
        used = int(up.get("reactions_used") or 0)
        body += _h("가중치 조정", f"반응 {used}건 반영" if used else "") + _grid(("키워드", "이전", "변경"), [
            (f'<b>{e(c.get("keyword"))}</b>', f'{float(c.get("before") or 0):.2f}', f'<b>{float(c.get("after") or 0):.2f}</b>') for c in changes[:UPDATE_MAX]]) + more(changes)
    return _white("오늘 반영된 검색 기준", body, "오늘 검색부터 적용") if body else ""


def _banner(day: str) -> str:
    try:
        first = date.fromisoformat(day)
        when = f"{_md(first - timedelta(days=first.weekday()))} 주 · "
    except ValueError:
        when = ""
    return (f'<div style="background:{NAVY};color:#FFF;padding:16px 20px;margin:0 0 18px;"><div style="color:{SKY};">{when}주간 관리일 게재</div>'
            f'<div style="font-size:24px;font-weight:700;line-height:1.4;">{digest.WEEKLY_BRIEF_TITLE}</div></div>')


def sections(result: dict, day: str) -> str:
    """새 양식 아래쪽 구역 전부. 자료가 없는 구역은 상자도 만들지 않는다."""
    weekly = _flow(result) + _scout(result) + _hot_check(result) + _changes(result)
    return _assets(result) + _links(result) + (_banner(day) + weekly if weekly else "") + _update(result)
