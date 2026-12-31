"""⑨ 새 메일 양식의 주간 브리프·부가 구역(mail_weekly, 2026-12-29) — 회색 제목 띠와 서술형 문구가 다시 나오지 않게."""
import copy
import re

import pytest

import agent_maintenance
import digest
import external_scout
import feedback_links
import link_policy
import mail_brief
import mail_document
import mail_weekly as W


def _links(tag):
    return {action: f"https://example.org/{tag}-{action}" for action, _label in feedback_links.AXIS_ACTIONS}


L = external_scout.STAGE_LABELS
SCOUT = {
    "capture": {"evaluable": 4, "retrieved": 3, "core_hit": 2, "delivered": 1}, "verified": 5, "missed_total": 6,
    "missed": [{"title": "Not <found>", "venue": "V", "stage": L["not_retrieved"], "link": "https://arxiv.org/abs/2612.00001"},
               {"title": "No hit", "venue": "", "stage": L["no_core_hit"], "link": "https://arxiv.org/abs/2612.00002"},
               {"title": "Low rank", "venue": "", "stage": L["ranked_out"], "link": ""}, {"title": "Low rank two", "venue": "", "stage": L["ranked_out"], "link": ""}],
    "axes": [{"term": "Tactile Simulation", "summary": "촉각 신호를 모사하는 기술이다.", "papers": 3, "recent": 2, "previous": 0, "recent_total": 4978, "previous_total": 0,
              "missed": {"ranked_out": 1}, "first_week": "2026-W53", "reaction": "wanted", "_feedback_links": _links("axis"),
              "evidence": [{"title": "Evidence A", "link": "https://arxiv.org/abs/2612.00003", "stage": L["not_yet_evaluable"]}]}],
    "watch": [{"term": "Old axis", "first_week": "2026-W47", "papers_total": 2, "new_this_week": 0, "status": "dormant"},
              {"term": "Fresh axis", "first_week": "2027-W01", "papers_total": 3, "new_this_week": 1, "status": "watching"}],
    "stopped": ["Stopped axis"]}
CHANGES = {"window": ("2026-12-21T00:00:00+00:00", "2026-12-28T00:00:00+00:00"), "days": 7, "reactions_used": 3,
           "weights": [{"keyword": "tactile sensing", "kind": "core", "before": .8, "after": 1.0, "delta": .2, "origins": ("feedback", "agent")},
                       {"keyword": "digital twin", "kind": "core", "before": 1.0, "after": .7, "delta": -.3, "origins": ("feedback",)}],
           "added": [{"keyword": "new word", "kind": "core", "weight": .7, "origins": ("agent",)}],
           "removed": [{"keyword": "old word", "kind": "s2_seed", "weight": 1.0, "origins": ("agent",)}],
           "agent": {"applied": [{"op": "add_keyword", "term": "new word", "weight": .7, "basis": "external", "reason": "누락 연구 보완"}], "failed": "timeout",
                     "impact": {"gained": 1, "lost": 0, "topk_changed": 0}, "shadow": {"eligible_before": 5, "eligible_after": 6, "eligible_lost": 0, "topk_overlap": 1.0}}}
FLOW = {"days": 7, "papers": (719, 1092), "days_covered": (5, 4), "comparable": True, "keywords": [("world model", 90, 60), ("digital twin", 40, 150)]}


@pytest.fixture
def full():
    return copy.deepcopy({
        "external_scout": SCOUT, "profile_changes": CHANGES, "trend_window": FLOW,
        "daily_links": {"added": [{"keyword": "new word", "origin": "주간 관리", "cards": 2}], "watched": [{"term": "Fresh axis", "candidates": 31, "cards": 0}]},
        "profile_update": {"reactions_used": 2, "changes": [{"keyword": f"k{i}", "before": .8, "after": .9} for i in range(8)],
                           "agent": [{"op": "add_keyword", "term": "new word", "weight": .7, "basis": "external"}]},
        "research_assets": [{"topic": "파지", "name": "Repo", "what": "설명", "helps": "도움", "facts": ["사실"],
                             "refs": [{"label": "저장소", "url": "https://github.com/a/b", "note": ""}]}]})


def _text(page):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "\n", page))


def test_headings_do_not_carry_the_old_grey_band(full):
    """옛 제목 함수(`digest._h1`)를 새 양식에 다시 끼우면 실패한다 — 흰 상자 안 회색 띠가 그 모습이었다."""
    page = W.sections(full, "2026-12-28")
    assert mail_document.CANVAS_BG not in page and "border-radius" not in page and page.count("<div") == page.count("</div>")
    assert [t for t in ("참고 자료", "검색 기준 변화와 오늘 논문", "이번 주 브리프", "최근 7일 흐름", "외부 정찰", "검색 기준 변화", "오늘 반영된 검색 기준") if f">{t}" not in page] == []


def test_every_label_is_in_noun_form(full):
    """서술형 문구가 하나라도 새로 들어오면 실패한다. 비교하지 않는 7일 흐름의 두 갈래까지 본다."""
    pages = [W.sections(full, "2026-12-28")]
    for extra in ({"collection_changed": "2026-12-28"}, {}):
        pages.append(W.sections({"trend_window": {**FLOW, "comparable": False, **extra}}, "2026-12-28"))
    pages.append(W.sections({"trend_window": {**FLOW, "keywords": []}}, "2026-12-28"))
    for page in pages:
        lines = [x.strip() for x in re.sub(r"<[^>]+>", "\n", page).splitlines() if x.strip()]
        assert [x for x in lines if re.search(r"(니다|[가-힣]다|걸림|밀림|가져옴|실림|놓친[^\n]*|하는 일|적힌 것)\.?$", x)] == []
    assert "12/28 검색 방식 변경으로" in pages[1] and "직전 7일 관측 없음" in pages[2] and "이상 비율 변화 없음" in pages[3]


def test_every_stage_and_status_has_its_own_name():
    """정찰이 단계나 상태를 늘리고 여기를 빠뜨리면 실패한다 — 옛 서술형 이름이 그대로 새어 나온다."""
    assert set(W.STAGE) == set(external_scout.STAGE_LABELS) and set(W.WHY) == {W.STAGE[s] for s in external_scout.MISSED_STAGES}
    assert set(W.STATUS) == set(digest._WATCH_STATUS) and len(set(W.STAGE.values())) == len(W.STAGE)


def test_scout_numbers_and_groups_follow_the_data(full):
    page = W._scout(full)
    text = _text(page)
    assert re.search(r"비교 대상 4편 검색 수집 3편 핵심 키워드 일치 2편 메일 게재 1편", text) and "비교 제외 1편" in text and "확인 논문 5편" in text
    assert "미게재 논문 6편" in text and "4편 표시" in text                  # 목록은 다섯 편까지라 전체 수와 다를 수 있다
    order = [text.index(x) for x in ("검색 미수집 1편", "Not &lt;found&gt;", "핵심 키워드 불일치 1편", "No hit", "선정 순위 미달 2편", "Low rank two")]
    assert order == sorted(order) and "<found>" not in page
    assert "촉각 신호를 모사하는 기술 " in text and "근거 논문 3편 미게재 1편" in text and "(판정 대기)" in text
    assert "최근 4주 4,978편 중 2편 직전 4주 기록 없음" in text and "더 보고 싶음 반응 우세" in text and "첫 발견 12/28 주" in text
    assert text.index("Fresh axis") < text.index("Old axis") and "신규 1편" in text and "첫 발견 1/4 주" in text and "추적 중단 연구축 Stopped axis" in text
    assert "3편 신규 1편 추적 중" in text and "2편 4주간 신규 근거 없음" in text
    assert page.count(f'bgcolor="{W.ROW}"') == 3                              # 새 근거가 있는 한 행의 세 칸만


def test_reaction_buttons_only_when_links_exist(full):
    page = W._scout(full)
    assert page.count("https://example.org/axis-") == 2 and "반응 버튼" in page
    full["external_scout"]["axes"][0].pop("_feedback_links")
    page = W._scout(full)
    assert "example.org" not in page and "반응 버튼" not in page and "수신자별" not in page


def test_rules_match_what_the_code_enforces():
    """가중치 상한이 바뀌었는데 안내 문구를 그대로 두면 실패한다."""
    assert agent_maintenance.EXTERNAL_WEIGHT_MAX == 0.7 and "0.7 이하" in W._rules({"missed": [1]}, False)


def test_changes_and_daily_sections_keep_their_values(full):
    text = _text(W._changes(full))
    assert "0.80 → 1.00 +0.20 반응 · 에이전트" in text and "1.00 → 0.70 −0.30 반응" in text and "new word 핵심어 · 에이전트" in text and "old word 검색어 · 에이전트" in text
    assert "외부 정찰 근거 누락 연구 보완" in text and "적격 논문 5 → 6편" in text and "상위 목록 일치율 1.00 " in text and "주간 관리 실패 (시간 초과)" in text
    text = _text(W._links(full))
    assert "new word 주간 관리 2편 일치" in text and "Fresh axis 31편 0편" in text and "변경 효과 미확인" in text and "관련성 미확인" in text
    text = _text(W._update(full))
    assert "k5 0.80 0.90" in text and "k6" not in text and "외 2건" in text and "반응 2건 반영" in text and "키워드 추가 new word → 0.7" in text
    assert "실행 미확인" in W._assets(full)                                    # 돌려 보지 않았다는 사실은 줄여 써도 남긴다


def test_reference_section_text_is_large_enough(full):
    """자료 이름이 본문보다 작으면 실패한다 — 옛 소제목 13px 가 그대로 나갔다(2026-12-31 사용자 지적)."""
    items = [{**full["research_assets"][0], "name": name} for name in ("Repo", "A & B")]
    page = W._assets({"research_assets": items})
    assert not re.search(r"font-size:1[0-4]px", page)
    assert page.count('<ul style="font-size:16px') == 2
    for name in ("1. Repo", "2. A &amp; B"):
        assert re.search(r"font-size:20px[^>]*>" + re.escape(name) + "<", page)
    for label in ("참고 지점", "공식 자료 기재 내용"):
        assert len(re.findall(r"font-size:18px[^>]*>" + label + "<", page)) == 2


def test_flow_shows_rate_changes_with_sign(full):
    text = _text(W._flow(full))
    assert "비율 상승 1개" in text and "world model 12.5% +7.0%p 90편 직전 60편" in text and "digital twin 5.6% −8.2%p 40편 직전 150편" in text


def test_nothing_is_drawn_without_data():
    assert W.sections({}, "2026-12-30") == ""
    assert "이번 주 브리프" not in W.sections({"daily_links": {"added": [{"keyword": "a", "cards": 1}]}}, "2026-12-30")


def test_banner_names_the_monday_of_that_week():
    assert "12/28 주" in W._banner("2026-12-30") and "12/28 주" in W._banner("2027-01-01") and "주간 관리일" in W._banner("날짜 아님")


@pytest.mark.parametrize("text,want", [("모사하는 기술이다.", "모사하는 기술"), ("추정하는 모델", "추정하는 모델"), ("답을 탐색한다.", "답을 탐색한다."), ("", "")])
def test_noun_only_drops_the_copula(text, want):
    assert W._noun(text) == want


def test_drawing_failure_falls_back_to_the_old_sections(full, monkeypatch, capsys):
    """새 구역 하나가 깨져도 메일은 옛 모양의 구역을 싣고 나간다(규칙 6)."""
    monkeypatch.setattr(W, "_scout", lambda *a: 1 / 0)
    page = mail_brief._more_sections(full, "2026-12-28")
    assert "Not &lt;found&gt;" in page and page == mail_brief._old_sections(full) and "ZeroDivisionError" in capsys.readouterr().out


def test_brief_mail_uses_the_new_sections(full):
    brief = {"entries": {}, "lead": None, "day": "2026-12-28", "image_dir": "."}
    page, _images = mail_brief.render({**full, "papers": [], "candidates_found": 9}, "로봇", brief)
    assert "핵심 키워드 불일치" in page and "안 걸림" not in page and mail_document.CANVAS_BG not in page


def test_styles_survive_the_link_audit(full):
    page = W._scout(full)
    _t, audited, _blocked = link_policy.audit_mail("글", page.replace("https://example.org/", "https://arxiv.org/abs/2612.0000"))
    assert audited.count("style=") >= page.count("style=") - 2
