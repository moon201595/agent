"""2026-12-26 Codex 검토 08(검색·수집) 지적 9건의 회귀 테스트(§306). 각 docstring 에 무엇을 망가뜨리면 실패하는지 적었다."""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

import agent_maintenance as am
import batch_summarize as bs
import feedback_links as fl
import hub_proposals as hp
import profile_scoring as ps
import research_assets as ra
import research_profile as rp
import s2_delta
import scan_search


def _brief(core: dict[str, str], texts: dict[str, str] = {}, liked=()) -> am.Brief:
    rows = [{"id": f"K{i}", "term": t, "weight": 1.0, "origin": o, "hits_28d": 0} for i, (t, o) in enumerate(core.items(), 1)]
    return am.Brief(data={"profile": {"core": rows, "seeds": [], "exclude": [], "target_domain": [], "scans_28d": 0}, "reactions": []},
                    texts=dict(texts), reactions={r: Counter({"more": 1}) for r in liked},
                    keyword_ids={r["id"]: r["term"] for r in rows}, base_revision=1)


def _act(op, term, evidence, weight=None):
    return {"op": op, "term": term, "weight": weight, "evidence": evidence, "reason": "근거"}


def _reasons(actions, brief):
    ok, bad = am.validate(actions, brief)
    return [a["term"] for a in ok], [x["reason"] for x in bad]


def test_last_searchable_keyword_survives(tmp_path):
    """① 남은 개수만 세서 묶음만 남기는 것 — 다음 스캔이 '검색어 없음'으로 멈춘다. 일반 키워드가 하나 더 있으면 지워져야 한다."""
    core = {"robot policy + pruning": "user", "robot policy": "agent"}
    assert _reasons([_act("remove_keyword", "robot policy", ["K2"])], _brief(core)) == ([], ["last_keyword"])
    more = {**core, "tactile sensing": "agent"}
    got = _reasons([_act("remove_keyword", "robot policy", ["K2"]), _act("remove_keyword", "tactile sensing", ["K3"])], _brief(more))
    assert got == (["robot policy"], ["last_keyword"]), "한 제안 안에서 차례로 지워도 마지막 하나는 남는다"
    db = tmp_path / "p.db"
    rp.create_profile(db, "p", "P", list(core))
    with pytest.raises(ValueError, match="no_searchable_keyword"):
        am.apply(db, "p", [_act("remove_keyword", "robot policy", ["K2"])], rp.current_revision(db, "p"), "t")
    assert scan_search.searchable(rp.get_profile(db, "p")["core_topics"]) == ["robot policy"]


ASTRO, ROBOT = "VLA radio survey of a galaxy", "A VLA for robot manipulation"


def test_weight_evidence_uses_the_scoring_guard():
    """⑤ 채점은 거르는 전파 망원경 VLA 논문을 상향·추가 근거로 받는 것. 로봇 VLA 논문은 그대로 근거가 된다."""
    kw = "vision-language-action"
    up = [_act("set_weight", kw, ["R1"], 1.5)]
    assert _reasons(up, _brief({kw: "user"}, {"R1": ASTRO}, ["R1"])) == ([], ["no_liked_evidence"])
    assert _reasons(up, _brief({kw: "user"}, {"R1": ROBOT}, ["R1"])) == ([kw], [])
    add = [_act("add_keyword", kw, ["R1"], 0.6)]
    assert _reasons(add, _brief({"tactile sensing": "user"}, {"R1": ASTRO}, ["R1"])) == ([], ["term_not_in_evidence"])
    assert _reasons(add, _brief({"tactile sensing": "user"}, {"R1": ROBOT}, ["R1"])) == ([kw], [])
    assert not ps.mentions("world-model", "a world model of galaxies") and ps.mentions("world-model", "a robot world model"), "구분자가 달라도 같은 가드"


@pytest.mark.parametrize("axis, term, stopped", [
    ("VLA", "vision-language-action", True), ("vision-language-action", "VLA", True), ("VLA", "vision language action pruning", True),
    ("efficient VLA", "vision-language-action", True), ("VLA", "tactile sensing", False), ("VLA", "vision language model", False)])
def test_stopped_axis_covers_the_other_notation(axis, term, stopped):
    """⑥ 멈춘 연구축을 약어·전체 이름만 바꿔 다시 올리는 것. 다른 방향까지 막는 것도 잡는다."""
    b = _brief({term: "user"}, {"R1": f"{term} for robot"}, ["R1"])
    b.axis_reactions = {"A1": {"term": axis, "more": 0, "out": 2, "state": fl.AXIS_STOPPED}}
    assert _reasons([_act("set_weight", term, ["R1"], 1.5)], b) == (([], ["conflicts_axis_reaction"]) if stopped else ([term], []))


@pytest.mark.parametrize("keyword", ["vision-language-action", "vision language action", "Vision_Language_Action", "VLA"])
def test_every_separator_finds_the_abbreviation(keyword):
    """⑦ 등록할 때 쓴 구분자에 따라 VLA 를 검색·채점에서 놓치는 것, 밑줄로 쓴 제목이 가드에서 떨어지는 것, 검색 질의가 등록한 말을 잃는 것."""
    def hit(title): return ps.raw_hits({"title": title}, {"core_topics": [keyword]})["core_hits"] == [keyword]
    assert hit("VLA robot policy") and hit("vision_language_action") and hit("Vision-Language-Action models") and not hit(ASTRO)
    names = scan_search._arxiv_names([keyword])
    assert len(names) == 2 and "VLA" in names and keyword in names
    assert '"vla"' in s2_delta.bundle_query([keyword]) and '"vision language action"' in s2_delta.bundle_query([keyword])


def test_wam_needs_a_model_context():
    """⑧ Barrett WAM 팔 이름만으로 '로봇 정책 + 경량화' 묶음이 서는 것. world-action model 을 가리키는 WAM 은 그대로 잡는다."""
    def hit(title): return bool(ps.raw_hits({"title": title}, {"core_topics": ["robot policy + pruning"]})["core_hits"])
    assert not hit("Pruning the Barrett WAM arm trajectory")
    assert hit("Pruning WAM: a compact world-action model") and hit("Token pruning for WAMs, faster than VLAs")
    assert hit("Pruning a robot policy on the Barrett WAM arm")


def test_every_seed_gets_a_turn_beyond_sixty(tmp_path):
    """③ 최근 60회만 봐서 62번째 시드가 영영 차례를 못 받는 것."""
    db = tmp_path / "s.db"
    seeds = [f"k{i:02d}" for i in range(62)]
    rp.create_profile(db, "p", "P", ["world model"])
    base = datetime(2026, 7, 1, tzinfo=timezone.utc)
    called = []
    for n in range(62):
        first = s2_delta.longest_waiting_first(seeds, rp.seeds_last_tried(db, "p"))[0]
        called.append(first)
        sid = rp.begin_scan(db, "p", rp.get_profile(db, "p"))
        with sqlite3.connect(db) as con:
            con.execute("UPDATE scan_runs SET started_at=?, seed_attempts=? WHERE scan_id=?",
                        ((base + timedelta(days=n)).isoformat(), json.dumps([{"keyword": first, "status": "done"}]), sid))
    assert sorted(called) == seeds


@pytest.mark.parametrize("status, back, expected, given_up", [
    ("partial", 12, 12, None), ("failed", 12, 12, None), ("done", 12, 7, None), ("partial", 3, 7, None), ("partial", 30, 14, 30)])
def test_changed_keywords_keep_the_unfinished_window(tmp_path, status, back, expected, given_up):
    """④ 키워드가 바뀌면 못 끝낸 구간을 말없이 버리는 것, 14일 상한을 넘기거나 넘긴 것을 안 알리는 것, 끝난 실행까지 되짚는 것."""
    db = tmp_path / "w.db"; now = datetime.now(timezone.utc)
    rp.create_profile(db, "p", "P", ["agent"])
    rp.record_run(db, "p", "arxiv", "q", now - timedelta(days=back), now - timedelta(hours=1), status, 0, signature=rp.topic_signature(["agent"]))
    start, dropped = rp.search_start(db, "p", "arxiv", rp.topic_signature(["agent", "robot"]))
    assert round((now - start) / timedelta(days=1)) == expected
    assert (dropped and round((now - dropped) / timedelta(days=1))) == given_up


def _hub_data(tmp_path, items, sent):
    base = tmp_path / "data" / "research_assets"; base.mkdir(parents=True)
    (base / "items.json").write_text(json.dumps(items), encoding="utf-8")
    (base / "sent.jsonl").write_text("".join(json.dumps(r) + "\n" for r in sent), encoding="utf-8")
    return tmp_path / "data"


def _item(profile="team_a", **kw):
    return {"item_id": "gh:a/tool", "profile_id": profile, "task_id": "A-1", "topic": "t", "name": "SENT", "what": "본 설명", "helps": "h", "facts": [],
            "refs": [{"label": "코드", "note": "", "url": "https://github.com/a/tool"}], "status": "ready", "added_at": "2026-12-01T00:00:00+00:00",
            "checked_at": "2026-12-01", "source": "collector", "review": {"reviewed_at": "2026-12-01T01:00:00+00:00"}, **kw}


def _rendered(data, prof="team_a"):
    sent, items, titles = hp._asset_inputs(data)
    return hp.render_assets(prof, sent.get(prof, {}), items.get(prof, {}), titles.get(prof, {}))


def test_hub_shows_what_was_actually_sent(tmp_path):
    """② 장부 번호로 지금 목록을 읽어, 보낸 뒤 바뀐 설명·과업·다른 프로필 내용을 보낸 것으로 공유하는 것. 발송 기록이 내용을 안 남기는 것도 잡는다."""
    data = _hub_data(tmp_path, [_item()], [])
    base = data / "research_assets"
    ra.record_sent("team_a", [_item()], "all", datetime(2026, 12, 3).date(), base)
    changed = _item("team_b", name="UNSENT", what="안 보낸 설명", task_id="B-12", status="pending_review")
    (base / "items.json").write_text(json.dumps([changed]), encoding="utf-8")
    text = _rendered(data)
    assert "SENT" in text and "UNSENT" not in text and "안 보낸" not in text and "12" not in text.split("## ")[1].split("\n")[0]
    row = json.loads((base / "sent.jsonl").read_text())
    assert set(row["sent"]) == set(ra.SENT_FIELDS), "검토 원문 같은 내부 칸은 장부에 안 남긴다"
    sent, items, titles = hp._asset_inputs(data)
    assert any("| A-1 |" in line.replace("\\", "") for line in hp._asset_lines(["team_a"], [], sent, items, titles, lambda s, n: str(s)[:n]))


@pytest.mark.parametrize("change, shown", [
    ({}, True), ({"profile_id": "team_b"}, False), ({"status": "pending_review"}, False), ({"checked_at": "2026-12-09"}, False),
    ({"review": {"reviewed_at": "2026-12-09T00:00:00+00:00"}}, False), ({"review": {"reviewed_at": "2026-12-02T00:00:00+00:00"}}, True),
    ({"review": {}}, False), ({"checked_at": "2026-12-04"}, False), ({"added_at": "2026-12-03T05:00:00+00:00", "checked_at": "2026-12-03"}, False), ({"added_at": "2026-12-03"}, False)])
def test_old_ledger_rows_need_proof(tmp_path, change, shown):
    """② 내용을 안 남긴 옛 발송 줄에서 확인도 없이 지금 목록을 싣는 것, 반대로 확인되는 것까지 지우는 것."""
    data = _hub_data(tmp_path, [_item(**change)], [{"profile_id": "team_a", "item_id": "gh:a/tool", "audience": "all", "day": "2026-12-03",
                                                  "sent_at": "2026-12-03T00:00:00+00:00"}])
    text = _rendered(data)
    assert "a/tool" in text.replace("\\", "") and ("SENT" in text) is shown


def test_old_ledger_compares_the_day_in_korean_time():
    """재검토 ⑧ 새벽 발송(UTC 로는 전날)을 UTC 날짜로 견줘, 30초 전에 검토를 마친 자료를 지우는 것."""
    item = _item(added_at="2026-12-02T20:00:00+00:00", checked_at="2026-12-03", review={"reviewed_at": "2026-12-02T20:00:00+00:00"})
    assert hp._untouched_since(item, "2026-12-02T20:00:30+00:00") and not hp._untouched_since(item, "2026-12-02T19:59:00+00:00")


def test_trend_papers_need_the_scoring_guard_too():
    """재검토 ⑥⑫ 동향 근거로 온 전파 망원경 VLA 논문이 상향을 통과하는 것, 거꾸로 이름만 든 근거(연구축·용어 집계)에 로봇 문맥을 요구해 거절하는 것."""
    kw = "vision-language-action"
    def judge(term, op, weight, text, kind, core=kw):
        b = _brief({core: "user"}, {"T1": text})
        b.data["trend"] = {"records": [{"id": "T1", "kind": kind, "text": text, "data": {}}]}
        return _reasons([{**_act(op, term, ["T1"], weight), "reason": "related_direction"}], b)
    assert judge(kw, "set_weight", 1.5, ASTRO, "recent_paper") == ([], ["term_not_in_evidence"])
    assert judge(kw, "set_weight", 1.5, ROBOT, "recent_paper") == ([kw], [])
    assert judge("world model", "add_keyword", 0.6, "world model\ntactile", "emerging_terms", "tactile sensing") == (["world model"], [])
    b = _brief({"tactile sensing": "user"}, {"A1": "메일 연구축 반응: world model"})
    b.axis_reactions = {"A1": {"term": "world model", "more": 2, "out": 0, "state": fl.AXIS_WANTED}}
    assert _reasons([_act("add_keyword", "world model", ["A1"], 0.6)], b) == (["world model"], [])


def test_evidence_uses_the_whole_abstract():
    """망가뜨리면 실패하는 것: 모델에 보여 준 700자 발췌로 판정해, 로봇 문맥이 뒤에 나오는 VLA 논문을 근거로 받지 않는다."""
    b = _brief({"vision-language-action": "user"}, {"R1": "A VLA study. We present VLA."}, liked=("R1",))
    raise_it = [_act("set_weight", "vision-language-action", ["R1"], 1.5)]
    assert _reasons(raise_it, b) == ([], ["no_liked_evidence"])
    b.full_texts = {"R1": "A VLA study. We present VLA. " + "filler " * 120 + "We evaluate on robots."}
    assert _reasons(raise_it, b) == (["vision-language-action"], [])


def _search(monkeypatch, arxiv, s2=None):
    async def a(_): return json.dumps(arxiv)
    async def s(_): return json.dumps(s2 or {"papers": []})
    async def rank(p): return json.dumps({"papers": p.papers})
    monkeypatch.setattr(bs.server, "arxiv_search_papers", a); monkeypatch.setattr(bs.server, "s2_search_papers", s)
    monkeypatch.setattr(bs.server, "dedupe_and_rank_papers", rank)

    def run(**kw): return asyncio.run(bs._resolve_targets(argparse.Namespace(**{"ids": None, "title": None, "keyword": None, "top_n": 3, **kw})))
    return run


def test_batch_search_failure_is_not_an_empty_result(monkeypatch, capsys):
    """⑨ 429·시간 초과를 '결과 없음' 정상 종료로 넘기는 것, 한쪽만 실패한 것을 말없이 넘기는 것, 진짜 0건을 실패로 만드는 것."""
    down, none, one = {"error": "요청 한도 초과 (429)"}, {"papers": []}, {"papers": [{"arxiv_id": "2612.00001", "title": "t"}]}
    for kw, arxiv, s2 in (({"title": "x"}, down, none), ({"keyword": "x"}, down, down), ({"keyword": "x"}, down, none)):
        with pytest.raises(bs.SearchFailed, match="429"):
            _search(monkeypatch, arxiv, s2)(**kw)
    assert _search(monkeypatch, none)(title="x") == [] and _search(monkeypatch, none, none)(keyword="x") == []
    capsys.readouterr()
    assert _search(monkeypatch, one, down)(keyword="x") == ["2612.00001"]
    assert "Semantic Scholar" in capsys.readouterr().err
