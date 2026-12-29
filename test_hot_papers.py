"""⑨ 이번 주 인기 논문 칸과 주간 점검(2026-12-29) — 겹침·되풀이 게재·지어낸 숫자를 막고, 무엇이 실패해도 메일은 나간다."""
import json
from datetime import datetime, timezone

import pytest

import agent_maintenance as am
import brief_cards
import external_scout
import hot_papers as H
import link_policy
import mail_brief
import mail_weekly
import research_profile
import scan_deliver

NOW = datetime(2026, 12, 28, 20, 0, tzinfo=timezone.utc)
CORE = {"team_agent": {"coding agent": 1.0}, "team_robot": {"robot policy": 1.0, "spatial reasoning": 1.0}}


def raw(aid, title, votes, abstract="An abstract with 53 builds.", **over):
    return {"paper": {"id": aid, "title": title, "summary": abstract, "upvotes": votes, "publishedAt": "2026-12-23T19:00:00.000Z", **over}}


ROWS = [raw("2612.00001", "GameBench: Evaluating a Coding Agent", 241, githubRepo="https://github.com/a/b"), raw("2612.00002", "Can AI Agents Rebuild Websites?", 237),
        raw("2612.00003", "Fast Flows", 91, "A robot policy for agents."), raw("2612.00004", "Embodied Agent Harness", 60),
        raw("2612.00005", "Agents at Low Votes", 19), raw("2612.00006", "Protein Folding", 500), raw("2612.00007", "Agent Swarms", 40)]


@pytest.fixture
def hub(monkeypatch):
    calls = []
    monkeypatch.setattr(H, "_get", lambda day, timeout: calls.append(day) or (ROWS if day == "2026-12-28" else []))
    monkeypatch.setattr(research_profile, "get_profile", lambda db, pid: {"name": pid, "core_topics": CORE[pid]} if pid in CORE else None)
    stages = {"2612.00001": "ranked_out", "2612.00002": "no_core_hit", "2612.00007": "already_captured"}
    monkeypatch.setattr(external_scout, "gap_stage", lambda db, pid, it, now: (stages.get(it["arxiv_id"], "not_retrieved"), None))
    return calls


def ids(rows):
    return [p["arxiv_id"] for p in rows]


# ── 받기·고르기 ──
def test_window_is_seven_utc_days_and_fetched_once_per_run(hub):
    H.fetch(NOW), H.fetch(NOW)
    assert hub == [f"2026-12-{d}" for d in range(28, 21, -1)]


def test_one_bad_day_does_not_lose_the_rest(monkeypatch):
    def get(day, timeout):
        if day == "2026-12-27":
            raise TimeoutError
        return ROWS[:1] if day == "2026-12-28" else []
    monkeypatch.setattr(H, "_get", get)
    assert ids(H.fetch(NOW)) == ["2612.00001"]


def test_malformed_rows_are_dropped():
    assert [H._clean(r, "2026-12-28") for r in (None, {}, raw("../etc", "T", 30), raw("2612.00001", "", 30), raw("2612.00001", "T", "30"), raw("2612.00001", "T", True))] == [None] * 6


def test_oversized_response_is_refused(monkeypatch):
    import httpx
    real = httpx.stream
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"[" + b" " * 50 + b"]"))
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: httpx.Client(transport=transport).stream(*a, **k))
    assert H._real_get("2026-12-28", 5) == []
    monkeypatch.setattr(H, "MAX_BYTES", 10)
    with pytest.raises(ValueError):
        H._real_get("2026-12-28", 5)
    assert real is not None


def test_lone_surrogate_drops_only_that_paper():
    assert H._clean(raw("2612.00001", "Bad \ud800 title", 30), "2026-12-28") is None
    assert H._clean(raw("2612.00001", "Good 제목 😀", 30), "2026-12-28")["title"] == "Good 제목 😀"


def test_dripping_response_hits_the_total_deadline(monkeypatch):
    import httpx
    clock = iter(range(0, 1000, 10))

    class Drip:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def raise_for_status(self): pass
        def iter_bytes(self): yield from (b" " for _ in range(50))
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: Drip())
    monkeypatch.setattr(H.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError):
        H._real_get("2026-12-28", 15)
    assert next(clock) <= 40


def test_total_failure_is_not_retried_in_the_same_run(monkeypatch):
    calls = []

    def down(day, timeout):
        calls.append(day)
        raise TimeoutError
    monkeypatch.setattr(H, "_get", down)
    assert H.fetch(NOW) == H.fetch(NOW) == [] and len(calls) == H.WINDOW_DAYS


@pytest.fixture
def ledger(tmp_path):
    """마지막 검색 12/28 20시 UTC, DOI 로 들어와 이미 보낸 논문 하나."""
    import sqlite3
    db = tmp_path / "gap.db"
    con = sqlite3.connect(db)
    con.executescript("""CREATE TABLE scan_runs(scan_id, profile_id, started_at); INSERT INTO scan_runs VALUES('s','p','2026-12-28T20:00:00+00:00');
        CREATE TABLE search_runs(profile_id, window_from, started_at); INSERT INTO search_runs VALUES('p','2026-12-01','2026-12-28T20:00:00+00:00');
        CREATE TABLE candidate_observations(profile_id, observed_at, paper_key, title, outcome, filter_reason, scan_id);
        INSERT INTO candidate_observations VALUES('p','2026-12-28T20:01:00+00:00','doi:10.1/x','Agent Reliability Study','content',NULL,'s');
        CREATE TABLE mail_issues(issue_id, profile_id, sent_at, status); INSERT INTO mail_issues VALUES('i','p','2026-12-28T20:30:00+00:00','sent');
        CREATE TABLE mail_issue_items(issue_id, position, paper_key); INSERT INTO mail_issue_items VALUES('i',1,'doi:10.1/x');""")
    con.commit(), con.close()
    return db


@pytest.mark.parametrize("title, published, stage", [
    ("Agent Reliability Study", "2026-12-20T10:00:00+00:00", "already_captured"),        # 열쇠가 DOI 여도 보낸 논문이다
    ("Agent Reliability Study", "2026-12-28T00:00:00.000Z", "already_captured"),
    ("Late Agent Paper", "2026-12-28T21:00:00.000Z", "not_yet_evaluable"), ("Late Agent Paper", "2026-12-28T00:00:00.000Z", "not_yet_evaluable"),
    ("Early Agent Paper", "2026-12-28T19:00:00.000Z", "not_retrieved"), ("Early Agent Paper", "2026-12-27T00:00:00.000Z", "not_retrieved")])
def test_gap_stage_uses_doi_mail_and_publication_time(ledger, title, published, stage):
    paper = H._clean(raw("2612.77777", title, 30, publishedAt=published), "2026-12-28")
    it = {"arxiv_id": paper["arxiv_id"], "title": title, "official": {"title": title, "published": paper["published"]}}
    assert external_scout.gap_stage(ledger, "p", it, datetime(2026, 12, 28, 22, tzinfo=timezone.utc))[0] == stage


def test_same_normalised_title_with_another_arxiv_number_is_another_paper(ledger, tmp_path, monkeypatch):
    """"C++" 와 "C#" 은 정규화하면 같은 글이다. 번호가 다르면 다른 논문이다(Codex 검토)."""
    import sqlite3
    con = sqlite3.connect(ledger)
    con.execute("INSERT INTO candidate_observations VALUES('p','2026-12-28T20:01:00+00:00','2612.10001','Benchmarking C++ Agents','content',NULL,'s')")
    con.execute("INSERT INTO mail_issue_items VALUES('i',2,'2612.10001')")
    con.commit(), con.close()

    def stage(aid, title):
        it = {"arxiv_id": aid, "title": title, "official": {"title": title, "published": "2026-12-20T10:00:00+00:00"}}
        return external_scout.gap_stage(ledger, "p", it, datetime(2026, 12, 28, 22, tzinfo=timezone.utc))[0]
    assert stage("2612.10001", "Benchmarking C++ Agents") == "already_captured" and stage("2612.10002", "Benchmarking C# Agents") == "not_retrieved"
    row = {"arxiv_id": "2612.10002", "title": "Benchmarking C# Agents", "stage": "not_retrieved"}
    assert H.pick([row], set(), [H.same_paper({"arxiv_id": "2612.10001", "title": "Benchmarking C++ Agents"})]) == [row]
    assert H.pick([row], set(), [H.same_paper({"arxiv_id": "", "title": "Benchmarking C# Agents"})]) == [] == H.pick([row], {"2612.10002"})


def test_doi_mail_wins_over_an_arxiv_reserve_row(ledger):
    """DOI 로 보낸 논문이 arXiv 번호로 다시 들어와 자리에서 밀렸어도 이미 보낸 논문이다(Codex 검토)."""
    import sqlite3
    con = sqlite3.connect(ledger)
    con.execute("INSERT INTO candidate_observations VALUES('p','2026-12-28T20:02:00+00:00','2612.77777','Agent Reliability Study','reserve',NULL,'s')")
    con.commit(), con.close()
    it = {"arxiv_id": "2612.77777", "title": "Agent Reliability Study", "official": {"title": "Agent Reliability Study", "published": "2026-12-20"}}
    assert external_scout.gap_stage(ledger, "p", it, datetime(2026, 12, 28, 22, tzinfo=timezone.utc))[0] == "already_captured"


def test_scout_papers_are_compared_by_time_too(ledger):
    official = external_scout._official_from({"title": "Late Agent Paper", "published": "2026-12-28T21:00:00Z"}, {"arxiv_id": "2612.55555"}, "arxiv")
    assert official["published"] == "2026-12-28"
    it = {"arxiv_id": "2612.55555", "title": "Late Agent Paper", "official": official}
    assert external_scout.gap_stage(ledger, "p", it, datetime(2026, 12, 28, 22, tzinfo=timezone.utc))[0] == "not_yet_evaluable"


def test_midnight_is_a_date_in_both_notations():
    assert H._published("2026-12-28T00:00:00+00:00") == H._published("2026-12-28T00:00:00Z") == H._published("2026-12-28") == "2026-12-28T23:59:59+00:00"


def test_one_slow_day_cannot_outlive_its_limit():
    import threading
    import time
    release, start = threading.Event(), time.monotonic()
    with pytest.raises(TimeoutError):
        H._within(lambda: release.wait(20), 0.1)
    release.set()
    assert time.monotonic() - start < 5 and H._within(lambda: 7, 5) == 7
    with pytest.raises(ZeroDivisionError):
        H._within(lambda: 1 / 0, 5)


def test_todays_doi_paper_is_not_repeated(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(H, "write_lines", lambda papers, deadline: {})
    today = {"papers": [{"arxiv_id": "", "title": "Can AI agents rebuild websites?"}]}
    assert ids(H.build(None, "team_agent", today, NOW, tmp_path)["items"]) == ["2612.00001"]


def test_each_paper_goes_to_one_mail_only(hub):
    rows = H.fetch(NOW)
    agent, robot = ids(H.in_field(None, "team_agent", rows)), ids(H.in_field(None, "team_robot", rows))
    assert agent == ["2612.00001", "2612.00002", "2612.00007"]          # 키워드가 없어도 제목의 분야 용어로 들어온다(237 upvote)
    assert robot == ["2612.00003", "2612.00004"]                        # 에이전트 낱말이 있어도 로봇 논문은 로봇 쪽
    assert H.in_field(None, "team_vision", rows) == []


def test_pick_skips_mailed_shown_and_todays_papers(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(H, "write_lines", lambda papers, deadline: {})
    assert ids(H.build(None, "team_agent", {}, NOW, tmp_path)["items"]) == ["2612.00001", "2612.00002"]
    H.record_shown(tmp_path, "team_agent", [{"arxiv_id": "2612.00001"}], "2026-12-28")
    assert ids(H.build(None, "team_agent", {}, NOW, tmp_path)["items"]) == ["2612.00002"]       # 00007 은 핵심 논문으로 이미 보냄
    assert H.build(None, "team_agent", {"title_only_papers": [{"arxiv_id": "2612.00002"}]}, NOW, tmp_path) is None


# ── 설명 ──
@pytest.mark.parametrize("text, ok", [("빌드 53개를 쓴 벤치마크", True), ("표면 결함", True), ("도구 호출 포함", True), ("빌드 54개를 쓴 벤치마크", False), ("빌드 53개를 평가한다", False),
                                      ("평가를 제안함", False), ("평가한다. 빌드 53개", False), ("english only", False), ("가" * 181, False)])
def test_line_rules(text, ok):
    assert (H.line_errors(text, {"title": "T", "abstract": "We use 53 builds."}) == []) is ok


def test_bad_line_is_retried_once_then_dropped(hub, monkeypatch):
    calls = []

    def ask(prompt, data, schema, deadline):
        calls.append(prompt)
        return {"lines": [{"id": "2612.00001", "text": "빌드 53개 규모의 벤치마크."}, {"id": "2612.00002", "text": "성공률 99% 달성"}, {"id": "9999.99999", "text": "없는 논문"}]}
    monkeypatch.setattr(brief_cards, "ask", ask)
    assert H.write_lines(H.fetch(NOW)[1:3], 1e12) == {"2612.00001": "빌드 53개 규모의 벤치마크"}
    assert len(calls) == 2 and "초록에 없는 숫자 99" in calls[1]


def test_model_failure_keeps_titles(hub, tmp_path, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("cli")
    monkeypatch.setattr(brief_cards, "ask", broken)
    items = H.build(None, "team_agent", {}, NOW, tmp_path)["items"]
    assert len(items) == 2 and all(p["line"] == "" for p in items)


@pytest.mark.parametrize("source, text, ok", [
    ("drops by -3.5%", "정확도 +3.5%", False), ("drops by -3.5%", "지연 3.5ms", False), ("drops by -3.5%", "정확도 3.5% 감소", True), ("1,000 samples", "표본 10,00개", False),
    ("1,000 samples", "표본 1000개", True), ("runs [10,20]", "실험 10회와 20회", True), ("up to 30times", "최대 30배", True), ("takes 9.77 ms", "지연 9.77 ms", True),
    ("takes 9.77 ms", "지연 9.77초", False), ("from 7.3% to 26.1%", "통과율 7.3%~26.1%", True), ("from 7.3 to 26.1%", "통과율 7.3%~26.1%", True), ("by 8.9 points", "점수 8.9%p 차이", True),
    ("16 hours", "16시간 탐색", True), ("GR00T N1.7 and a 4B VLM", "GR00T N1.7과 4B 모델", True), ("71.2\\\\% of tests", "시험의 71.2%", True),
    ("drops by -5%", "정확도+5%", False), ("score=-3.5%", "점수 -3.5%", True), ("improves by 5%", "5%p 개선", False), ("by 5 percentage points", "5% 개선", False),
    ("10 seconds", "지연 10ms로 감소", False), ("in 10 ms", "지연 10ms로 감소", True), ("5-class classification", "5분류 문제", True), ("5 minutes", "5분 소요", True),
    ("5, 10, and 20 ms", "5ms, 10ms, 20ms", True), ("latency -5 ms, score +5%", "점수 -5%", False), ("latency -5 ms, score +5%", "점수 +5%", True), ("GPT-4 at 4%", "GPT-4의 4%", True)])
def test_numbers_keep_sign_and_unit(source, text, ok):
    assert (H._number_errors(text, source) == []) is ok


# ── 그리기·주간 점검 ──
@pytest.fixture
def hot(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(H, "write_lines", lambda papers, deadline: {"2612.00001": "설명 <b>하나"})
    return H.build(None, "team_agent", {}, NOW, tmp_path, weekly=True)


def test_box_and_teaser(hot):
    box, top = H.section(hot), H.teaser(hot)
    assert 'id="hot"' in box and 'href="#hot"' in top and "GameBench <b>upvote 241</b>" in top
    assert "설명 &lt;b&gt;하나" in box and "https://github.com/a/b" in box and "border-radius" not in box
    assert all(link_policy.safe_link(u) for u in __import__("re").findall(r'href="(https[^"]+)"', box))
    assert H.section(None) == H.teaser({"items": []}) == H.plain(None) == ""


def test_weekly_counts_add_up(hot):
    c = hot["check"]
    assert (c["total"], c["retrieved"], c["core_hit"], c["delivered"]) == (3, 3, 2, 1) and len(c["missed"]) + c["delivered"] == c["total"]
    page = mail_weekly.sections({"hot_papers": hot}, "2026-12-28")
    assert "인기 논문 점검" in page and "핵심 키워드 불일치 1편" in page and "선정 순위 미달 1편" in page
    assert "인기 논문 점검" not in mail_weekly.sections({"hot_papers": {**hot, "check": None}}, "2026-12-28")


def test_unjudged_papers_are_not_counted_as_missed():
    row = {"arxiv_id": "1", "title": "t", "upvotes": 30}
    c = H.summary([{**row, "stage": "not_yet_evaluable"}, {**row, "stage": "not_retrieved"}])
    assert (c["total"], c["skipped"], len(c["missed"])) == (1, 1, 1)
    assert H.summary([{**row, "stage": "before_monitoring"}]) is None


def test_draw_failure_leaves_the_mail(hot, monkeypatch):
    monkeypatch.setattr(H, "section", lambda hot: 1 / 0)
    assert mail_brief._hot({"hot_papers": hot}) == ("", "")


# ── 연결 ──
def test_only_missed_and_still_unmatched_go_to_weekly_management(hub):
    assert ids(H.for_brief(None, "team_agent", NOW)) == ["2612.00002"]      # 00001 은 키워드에 걸리고 순위에서만 밀림
    assert ids(H.for_brief(None, "team_robot", NOW)) == ["2612.00004"]      # 00003 은 지금 키워드에 걸림
    assert H.for_brief(None, "team_vision", NOW) == []


def test_fetch_failure_gives_weekly_management_nothing(monkeypatch):
    monkeypatch.setattr(research_profile, "get_profile", lambda db, pid: {"core_topics": {}})
    assert H.for_brief(None, "team_agent", NOW) == []


@pytest.mark.parametrize("smtp_ok, new_format, recorded", [(True, True, True), (False, True, False), (True, False, False)])
def test_shown_is_recorded_only_when_the_box_was_delivered(hot, tmp_path, monkeypatch, smtp_ok, new_format, recorded):
    import email_delivery
    import mail_ledger
    sent = []

    def send(text, subject, to, html, **kw):
        if not smtp_ok:
            raise OSError("smtp")
        sent.append(text)
    monkeypatch.setattr(email_delivery, "send_digest_email", send)
    monkeypatch.setattr(mail_ledger, "already_sent_today", lambda *a: False)
    monkeypatch.setattr(mail_ledger, "record_issue", lambda *a: None)
    monkeypatch.setattr(research_profile, "get_recipients", lambda *a: ["a@example.org"])
    monkeypatch.setattr(mail_brief, "default_base", lambda: tmp_path)
    monkeypatch.setattr(scan_deliver, "mail_html", lambda view, name: (H.section(hot) if new_format else "<p>old</p>", {}))
    scan_deliver._deliver(tmp_path / "x.db", "team_agent", {"papers": [], "hot_papers": hot}, "")
    assert (set(H.shown(tmp_path, "team_agent")) == {"2612.00001", "2612.00002"}) is recorded
    assert not sent or (H.NAME in sent[0]) is new_format


def test_brief_receives_hot_papers_as_external_evidence(tmp_path, monkeypatch):
    db = tmp_path / "p.db"
    research_profile.init_db(db)
    research_profile.create_profile(db, "team_agent", "에이전트", {"coding agent": 1.0})
    paper = {"arxiv_id": "2612.00002", "title": "Can AI Agents Rebuild Websites?", "abstract": "Website reconstruction.", "upvotes": 237, "published": "2026-12-23", "stage": "no_core_hit"}
    monkeypatch.setattr(H, "for_brief", lambda db, pid, now: [paper])
    brief = am.build_brief(db, "team_agent")
    item = brief.data["external"]["items"][0]
    assert (item["id"], item["source_type"], item["upvotes"]) == ("E1", "hf_papers", 237)
    assert brief.external["E1"] == {"gap_stage": "no_core_hit"} and "Website reconstruction" in brief.full_texts["E1"]
    assert json.dumps(brief.data, ensure_ascii=False)


def test_scout_and_hot_versions_of_one_paper_count_once(tmp_path, monkeypatch):
    """개정판은 제목이 다르다. 번호가 같으면 외부 근거 한 편이다."""
    db = tmp_path / "p.db"
    research_profile.init_db(db)
    research_profile.create_profile(db, "team_agent", "에이전트", {"coding agent": 1.0})
    scout = {"paper_key": "2612.12345", "title": "Agent Benchmark Extended", "abstract": "a", "venue": "", "source_type": "arxiv", "published": "2026-12-20", "gap_stage": "no_core_hit",
             "manufacturing_relation": None, "candidate_terms": [], "performance_verified": None, "from_scout": True, "axes": [], "axis_summaries": {},
             "_aliases": ["2612.12345", "title:agent benchmark extended"]}
    hot = {"arxiv_id": "2612.12345", "title": "Agent Benchmark", "abstract": "a", "upvotes": 50, "published": "2026-12-20", "stage": "no_core_hit"}
    monkeypatch.setattr(external_scout, "evidence_for_brief", lambda *a, **k: [scout])
    monkeypatch.setattr(H, "for_brief", lambda *a: [hot, {**hot, "arxiv_id": "2612.99999", "title": "Other Agent Paper"}])
    assert [i["title"] for i in am.build_brief(db, "team_agent").data["external"]["items"]] == ["Agent Benchmark Extended", "Other Agent Paper"]
