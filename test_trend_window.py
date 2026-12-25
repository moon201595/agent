"""① 최근 7일 창 — 매일 메일에 기간 비교를 붙인 것(2026-09-18 사용자 요청).

그전까지 매일 메일의 동향은 **그날 실린 5편**만 보고 쓴 스냅숏이었고, 기간 비교는 월요일 주간 리뷰에만
있었다(그마저 9/21 이 첫 발송이라 한 번도 안 나갔다). 여기서 지키는 계약은 두 가지다 —
수치는 Python 이 세고, **직전 구간에 관측이 없으면 증감을 만들지 않는다**."""
from datetime import datetime, timedelta, timezone

import pytest

import digest
import research_profile
import trend_report

NOW = datetime(2026, 9, 18, 4, 0, tzinfo=timezone.utc)


def _profile(db, pid="p1"):
    import storage
    research_profile.init_db(db)
    storage.init_storage(db)     # observed_rows 가 summaries·papers 를 LEFT JOIN 한다
    # 동반어 가드가 걸린 키워드(`world model` 등)는 픽스처로 쓰지 않는다 — 가드 때문에 안 걸리는 것을
    # 창 집계의 결함으로 오해하게 된다(2026-09-18 실제로 그렇게 헤맸다).
    research_profile.create_profile(db, pid, "테스트", core_topics=["defect detection", "anomaly detection"])
    return research_profile.get_profile(db, pid)


def _seed(db, pid, rows):
    """rows: [(paper_key, 제목, 초록, first_seen)] — search_candidates 에 바로 넣는다."""
    import sqlite3
    with sqlite3.connect(db) as con:
        for key, title, abstract, seen in rows:
            con.execute(
                "INSERT OR REPLACE INTO search_candidates "
                "(profile_id, paper_key, arxiv_id, title, abstract, source, first_seen, last_seen) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (pid, key, key, title, abstract, "arxiv", seen, seen))


def test_no_previous_observations_means_no_delta(tmp_path):
    """이 테스트가 잡는 것: 직전 창이 비었을 때 0→N 을 '급증'으로 내보내는 것.
    2026-09-18 실측으로 team_robot·team_vision 은 수집 이력이 하루뿐이라 이 경로가 실제 운영 경로다."""
    db = tmp_path / "p.db"
    prof = _profile(db)
    _seed(db, "p1", [(f"a{i}", "Defect detection on wafers", "defect detection study", (NOW - timedelta(days=1)).isoformat())
                     for i in range(4)])
    mv = trend_report.window_movement(db, prof, end=NOW)
    assert mv is not None
    assert mv["comparable"] is False
    assert mv["papers"] == (4, 0)
    assert all(prev == 0 for _kw, _now, prev in mv["keywords"])
    # 메일 문안이 "비교하지 않았다"를 말해야 한다
    text = "\n".join(digest._window_section({"trend_window": mv}))
    assert "증감을 내지 않았다" in text
    assert "직전" in digest._window_html({"trend_window": mv})


def test_delta_is_reported_when_both_windows_have_observations(tmp_path):
    """이 테스트가 잡는 것: 두 구간 모두 관측이 있는데도 비교를 건너뛰는 것 · 증감 부호를 뒤집는 것."""
    db = tmp_path / "p.db"
    prof = _profile(db)
    recent = (NOW - timedelta(days=2)).isoformat()
    older = (NOW - timedelta(days=9)).isoformat()
    _seed(db, "p1", [(f"n{i}", "Defect detection paper", "defect detection", recent) for i in range(5)]
                    + [(f"o{i}", "Anomaly detection paper", "anomaly detection", older) for i in range(3)])
    mv = trend_report.window_movement(db, prof, end=NOW)
    assert mv["comparable"] is True
    assert mv["days_covered"] == (1, 1)
    moved = dict((kw, (now, prev)) for kw, now, prev in mv["keywords"])
    assert moved["defect detection"] == (5, 0)     # 이번 창에만 있다
    assert moved["anomaly detection"] == (0, 3)    # 직전 창에만 있다 — 줄어든 것도 보여 준다
    text = "\n".join(digest._window_section({"trend_window": mv}))
    # 2026-09-20 개편: 숫자 덩어리를 상승/하락으로 가르고 `▲▼` 를 붙였다. 색만으로 뜻을 나르지 않는다 —
    # 다크 모드나 색을 지우는 클라이언트에서도 화살표는 남는다.
    # 2026-10-22: 편수 차이가 아니라 그 기간 관련 논문 중 비율의 변화(%p)로 가른다 — 수집량이 줄면 다 "하락" 이던 문제. 편수는 괄호로 남긴다.
    assert "▲ defect detection" in text and "+100.0%p" in text and "(5편 / 직전 0편)" in text
    assert "▼ anomaly detection" in text and "−100.0%p" in text and "(0편 / 직전 3편)" in text     # 빼기는 U+2212
    assert text.index("상승") < text.index("하락")


def test_same_count_but_changed_share_is_shown_and_threshold_uses_unrounded_delta(tmp_path):
    """Codex 검토 2026-10-22 재현. 이 테스트가 무엇을 망가뜨리면 실패하는가: 편수 차이로 먼저 거른 목록에서 비율을 계산해
    편수가 같고 비율만 10%→20% 로 변한 키워드를 빼거나, 0.49%p 를 반올림한 뒤 판정해 "+0.5%p 상승" 으로 부르면 실패한다."""
    db = tmp_path / "p.db"
    prof = _profile(db)
    recent, older = (NOW - timedelta(days=2)).isoformat(), (NOW - timedelta(days=9)).isoformat()
    rows = [(f"nd{i}", "Defect detection paper", "defect detection", recent) for i in range(20)]
    rows += [(f"na{i}", "Anomaly detection paper", "anomaly detection", recent) for i in range(80)]
    rows += [(f"od{i}", "Defect detection paper", "defect detection", older) for i in range(20)]
    rows += [(f"oa{i}", "Anomaly detection paper", "anomaly detection", older) for i in range(180)]
    _seed(db, "p1", rows)
    mv = trend_report.window_movement(db, prof, end=NOW)
    assert ("defect detection", 20, 20) not in mv["keywords"]           # 옛 편수 기준 목록에는 없다 — 그래서 전체 셈이 따로 필요하다
    up, down = digest._window_moves(mv)
    assert [r[0] for r in up] == ["defect detection"] and up[0][3:] == (20.0, 10.0)
    assert [r[0] for r in down] == ["anomaly detection"]
    assert "▲ defect detection" in "\n".join(digest._window_section({"trend_window": mv}))
    assert digest._window_moves({"papers": (10000, 10000), "comparable": True, "keywords": [("borderline", 49, 0)]}) == ([], [])
    assert digest._window_moves({"papers": (10000, 10000), "comparable": True, "keywords": [("edge", 50, 0)]})[0][0][4] == 0.5
    # 정확히 0.5%p 인데 부동소수점으로 0.4999… 가 되는 조합(23/140 − 223/1400) — 빠지면 안 된다(Codex 2차 검토).
    assert digest._window_moves({"papers": (140, 1400), "comparable": True, "keywords": [("float", 23, 223)]})[0][0][4] == 0.5


def test_weekly_agent_evidence_does_not_carry_the_full_keyword_count(tmp_path):
    """Codex 2차 검토 2026-10-22. 이 테스트가 무엇을 망가뜨리면 실패하는가: 메일 비율 판정용 `all_keywords` 를 주간 관리 모델 입력(T 근거)에
    실어, 모델이 인용 검사 글(keywords·terms)에 없는 키워드를 T 근거로 불러 맞는 인용이 거절되게 만들면 실패한다."""
    import agent_trend_evidence
    db = tmp_path / "p.db"
    prof = _profile(db)
    recent, older = (NOW - timedelta(days=2)).isoformat(), (NOW - timedelta(days=9)).isoformat()
    _seed(db, "p1", [(f"n{i}", "Defect detection paper", "defect detection", recent) for i in range(5)]
                    + [(f"o{i}", "Anomaly detection paper", "anomaly detection", older) for i in range(3)])
    assert trend_report.window_movement(db, prof, end=NOW)["all_keywords"]
    record = next(r for r in agent_trend_evidence.collect(db, prof, NOW)["records"] if r["kind"] == "window_movement")
    assert "all_keywords" not in record["data"]
    assert all(kw in record["text"].split("\n") for kw, _n, _p in record["data"]["keywords"])


def test_narrative_context_carries_terms_but_never_numbers(tmp_path):
    """이 테스트가 잡는 것: 서술 프롬프트에 편수·증감 수치를 흘리는 것(모델이 그 숫자를 문장에 옮기면
    우리가 센 값인지 지어낸 값인지 독자가 못 가른다) · 비교 불가한데 '늘었다'고 말하게 두는 것."""
    ctx = trend_report._movement_context(
        {"comparable": True, "days": 7, "terms": [("agentic rl", 6, 2), ("shrinking", 1, 9)]})
    assert "agentic rl" in ctx
    assert "shrinking" not in ctx          # 줄어든 말은 "늘어난 말" 맥락에 넣지 않는다
    assert "6" not in ctx and "2" not in ctx
    assert trend_report._movement_context({"comparable": False, "terms": [("x", 5, 0)]}) == ""
    assert trend_report._movement_context(None) == ""


def test_window_section_is_absent_without_data():
    """이 테스트가 잡는 것: 창 집계가 없을 때 빈 절 머리만 메일에 남기는 것."""
    assert digest._window_section({}) == []
    assert digest._window_html({}) == ""


def test_boilerplate_term_lists_are_not_drawn_in_either_renderer():
    """2026-10-22 사용자 결정: "자리에 못 든 후보에서 자주 나온 말"·"핵심 키워드 밖 반복 관측" 은 논문 상투어가 올라와 뺐다.
    이 테스트가 무엇을 망가뜨리면 실패하는가: 두 목록 중 하나라도 평문이나 HTML 에 다시 그리거나, 창 집계가 없는 날 빈 절 머리를 남기면 실패한다."""
    result = {"reserve_terms": {"count": 431, "terms": [("agentic rl", 9), ("tool use", 4)]}}
    assert digest._window_section(result) == [] and digest._window_html(result) == ""
    window = {**result, "trend_window": {"days": 7, "papers": (10, 8), "days_covered": (2, 2), "comparable": True,
                                         "keywords": [("defect detection", 6, 2)], "terms": [("bridge this gap", 5, 1)]}}
    for rendered in ("\n".join(digest._window_section(window)), digest._window_html(window)):
        assert "defect detection" in rendered
        assert "자리에 못 든 후보" not in rendered and "agentic rl" not in rendered
        assert "반복 관측" not in rendered and "bridge this gap" not in rendered
        assert "최근 7일 흐름" in rendered


def test_reserve_section_absent_when_nothing_was_held_back():
    """이 테스트가 잡는 것: reserve 가 0편인 날 '0편에서 자주 나온 말' 빈 절을 남기는 것."""
    assert digest._window_section({"reserve_terms": {"count": 0, "terms": []}}) == []
    assert digest._window_html({"reserve_terms": {"count": 0, "terms": []}}) == ""


@pytest.mark.parametrize("runs, compared", [
    ([("S2 keywords×4", 9), ("S2 bulk 핵심 키워드×2", 2)], False),       # 이번 창 안에서 바뀜
    ([("S2 keywords×4", 20), ("S2 bulk 핵심 키워드×2", 10)], False),     # 직전 창 안에서 바뀜 — 직전만 부풀어 이번이 준 것처럼 보인다
    ([("S2 keywords×4", 20), ("S2 bulk 핵심 키워드×2", 15)], True),      # 두 창 모두 새 방식
    ([("S2 bulk 핵심 키워드×2", 9)], True),                              # 처음부터 새 방식
    ([("S2 keywords×4", 9), ("S2 keywords×4", 2)], True),               # 안 바뀜
])
def test_changed_search_method_blocks_the_comparison(tmp_path, runs, compared):
    """잡는 것(2026-12-25, §305): 검색 방식이 바뀌어 후보가 2~6배가 된 것을 분야의 상승·하락으로 메일·주간 관리·주간 진단에 싣는 것,
    반대로 두 구간이 다 새 방식인데 영영 비교를 멈추는 것, 저장한 메일을 다시 그릴 때 그 까닭 줄을 못 읽는 것."""
    import sqlite3
    import agent_trend_evidence, saved_digest
    db = tmp_path / "p.db"; prof = _profile(db)
    _seed(db, "p1", [(f"n{i}", "Defect detection paper", "defect detection", (NOW - timedelta(days=1)).isoformat()) for i in range(5)]
                    + [(f"o{i}", "Anomaly detection paper", "anomaly detection", (NOW - timedelta(days=9)).isoformat()) for i in range(3)])
    with sqlite3.connect(db) as con:
        for i, (query, ago) in enumerate(runs):
            con.execute("INSERT INTO search_runs (run_id, profile_id, source, query, status, started_at) VALUES (?,?,?,?,?,?)",
                        (str(i), "p1", "s2", query, "done", (NOW - timedelta(days=ago)).isoformat()))
    mv = trend_report.window_movement(db, prof, end=NOW)
    assert mv["comparable"] is compared
    review = next(r for r in agent_trend_evidence.collect(db, prof, NOW)["records"] if r["kind"] == "weekly_review")
    assert review["data"]["comparable"] is compared
    lines = digest._window_section({"trend_window": mv}); text = "\n".join(lines); html = digest._window_html({"trend_window": mv})
    assert ("▲" in text) is compared and ("▲" in html) is compared
    if not compared:
        day = (NOW - timedelta(days=runs[1][1])).strftime("%Y-%m-%d")
        why = f"{day} 에 논문 검색 방식이 바뀌어 증감을 내지 않았다."
        assert why in text and why in html
        at = next(i for i, line in enumerate(lines) if line.startswith("■"))
        again = saved_digest._window_from_lines(lines[at][2:], lines[at + 1:])["trend_window"]
        assert again["collection_changed"] == day and digest._no_compare_line(again) == why


def test_weekly_diagnostics_say_the_search_method_changed(tmp_path):
    """잡는 것: 주간 진단이 검색 방식이 바뀐 주의 증감 표를 아무 말 없이 남기는 것."""
    import asyncio, sqlite3
    db = tmp_path / "p.db"; prof = _profile(db); now = datetime.now(timezone.utc)
    _seed(db, "p1", [("n1", "Defect detection paper", "defect detection", (now - timedelta(days=1)).isoformat())])
    assert "검색 방식 변경" not in asyncio.run(trend_report.build(db, prof, client=None, with_narrative=False))
    with sqlite3.connect(db) as con:
        for i, (query, ago) in enumerate([("S2 keywords×4", 9), ("S2 bulk 핵심 키워드×2", 2)]):
            con.execute("INSERT INTO search_runs (run_id, profile_id, source, query, status, started_at) VALUES (?,?,?,?,?,?)",
                        (str(i), "p1", "s2", query, "done", (now - timedelta(days=ago)).isoformat()))
    assert "검색 방식 변경" in asyncio.run(trend_report.build(db, prof, client=None, with_narrative=False))
