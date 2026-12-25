"""② 주간 관리 에이전트(2026-09-15) — 브리프 · 검증 · Codex 판정 우선 · 적용 · 실패 건너뛰기 · 메일 보고 · 헤드리스 보안 플래그.

각 테스트의 docstring 에 "무엇을 망가뜨리면 실패하는가"를 적었다. 실제 CLI 는 부르지 않는다 — 가짜 runner 가 같은 두 메서드를 흉내 낸다.
"""
import asyncio
import json
import sqlite3
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

import agent_maintenance as am
import digest
import feedback_links as fl
import http_client
import research_profile as rp
import run_profile_scan as rps
import scan_search          # 2026-09-17 분할: 검색 소스 모듈은 여기서 patch 한다


def _day(n):
    return (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


HITS = [
    {"arxiv_id": "h1", "title": "robot manipulation with tactile skin", "abstract": "tactile skin sensing helps robot manipulation.", "published": _day(1)},
    {"arxiv_id": "h2", "title": "robot manipulation for grasping", "abstract": "a tactile skin glove for robot manipulation.", "published": _day(1)},
    {"arxiv_id": "h3", "title": "robot manipulation in medical imaging", "abstract": "medical imaging segmentation with robot manipulation.", "published": _day(1)},
]
DROPPED = [{"arxiv_id": f"d{i}", "title": f"spiking sensor study {i}", "abstract": "We build a spiking sensor for edge devices.",
            "published": _day(1)} for i in range(4)]


def _profile(db, freq="manual"):
    import storage
    storage.init_storage(db)
    rp.create_profile(db, "p", "로봇", core_topics=["robot manipulation"], core_weights={"robot manipulation": 1.0},
                      target_domain=["factory"], exclude=["banned"], max_items=5, s2_seeds=["robot manipulation"],
                      schedule_frequency=freq)


def _scan(db, monkeypatch, papers):
    async def fake_get(client, params, **kw):
        class R: text = "<x/>"
        return R()

    async def fake_s2(client, keywords, since, until, limit=100):
        return {"papers": [], "status": "done", "query": "S2", "keywords_failed": 0}
    monkeypatch.setattr(http_client, "throttled_arxiv_get", fake_get)
    monkeypatch.setattr(http_client, "parse_arxiv_feed", lambda _: papers)
    monkeypatch.setattr(scan_search.s2_delta, "find_new_papers_since", fake_s2)
    asyncio.run(rps.scan_profile(db, "p", None))


def _react(db, paper_key, action, recipient="r1", minutes_ago=60, issue="i1"):
    fl.init_db(db)
    now = datetime.now(timezone.utc)
    tid = f"{issue}-{recipient}-{paper_key}-{action}-{minutes_ago}"
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO feedback_tokens (tid, issue_id, profile_id, item_no, paper_key, recipient_hash, position, "
                    "created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (tid, issue, "p", "P1", paper_key, recipient, 1, now.isoformat(), 2_000_000_000))
        con.execute("INSERT INTO feedback_events (event_id, tid, action, received_at, status, imported_at) VALUES (?,?,?,?,?,?)",
                    (tid, tid, action, (now - timedelta(minutes=minutes_ago)).isoformat(), fl.STATUS_VALID, now.isoformat()))


@pytest.fixture
def world(tmp_path, monkeypatch):
    db = tmp_path / "a.db"
    _profile(db)
    _scan(db, monkeypatch, HITS + DROPPED)
    _react(db, "h1", "more")
    _react(db, "h2", "useful")
    _react(db, "h3", "out")
    return db


def _rid(brief, title_word):
    return next(r["id"] for r in brief.data["reactions"] if title_word in r["title"])


class FakeRunner:
    def __init__(self, propose=None, judge=None):
        self._propose, self._judge = propose, judge
        self.calls = []

    def propose(self, brief_json):
        self.calls.append(("propose", json.loads(brief_json)))
        return self._propose(json.loads(brief_json)) if callable(self._propose) else (self._propose or {"actions": []})

    def judge(self, payload_json):
        payload = json.loads(payload_json)
        self.calls.append(("judge", payload))
        return self._judge(payload) if callable(self._judge) else self._judge


# ---------------------------------------------------------------- 브리프
def test_brief_carries_reactions_hits_and_missed_terms(world):
    """이 테스트가 잡는 것: 반응 논문 텍스트·반응 수가 브리프에 안 실리는 것, 핵심 키워드 적중 편수를 안 세는 것,
    탈락 논문 반복 용어(missed_terms)의 증거 id 가 브리프 논문과 이어지지 않는 것, 사용자 키워드 origin 을 잃는 것."""
    b = am.build_brief(world, "p")
    prof = b.data["profile"]
    assert prof["core"] == [{"id": "K1", "term": "robot manipulation", "weight": 1.0, "origin": "user", "hits_28d": 3}]
    assert prof["seeds"] == [{"term": "robot manipulation", "origin": "user"}]
    # 방금 더한 키워드는 저장된 적중이 없다 — 0 을 "안 쓰이는 키워드"로 읽지 않게 센 날을 붙인다(2026-12-23)
    cur = rp.get_profile(world, "p")
    rp.create_profile(world, "p", cur["name"], [*cur["core_topics"], "tactile sensing"], s2_seeds=cur["s2_seeds"], origin="user")
    new = {k["term"]: k.get("counted_from") for k in am.build_brief(world, "p").data["profile"]["core"]}
    assert new["robot manipulation"] is None and new["tactile sensing"]
    by_title = {r["title"]: (r["more"], r["useful"], r["out"]) for r in b.data["reactions"]}
    assert by_title == {HITS[0]["title"]: (1, 0, 0), HITS[1]["title"]: (0, 1, 0), HITS[2]["title"]: (0, 0, 1)}
    missed = {t["term"]: t for t in b.data["missed_terms"]}
    assert "spiking sensor" in missed
    assert all(e in b.texts and "spiking sensor" in b.texts[e] for e in missed["spiking sensor"]["evidence"])
    assert {t["term"] for t in b.data["liked_terms"]} == {"tactile skin"}
    assert b.has_signal()


def test_latest_reaction_per_recipient_wins(tmp_path):
    """이 테스트가 잡는 것: 같은 수신자가 마음을 바꾼 경우(out → more) 옛 반응까지 세는 것, 창 밖 반응을 세는 것."""
    rows = [{"issue_id": "i", "recipient_hash": "r", "paper_key": "k", "action": "out", "received_at": "2026-09-10T00:00:00+00:00"},
            {"issue_id": "i", "recipient_hash": "r", "paper_key": "k", "action": "more", "received_at": "2026-09-11T00:00:00+00:00"},
            {"issue_id": "i", "recipient_hash": "r2", "paper_key": "old", "action": "more", "received_at": "2026-07-01T00:00:00+00:00"}]
    assert am._latest_reactions(rows, "2026-09-01T00:00:00+00:00") == {"k": Counter({"more": 1})}


# ---------------------------------------------------------------- 검증
def _act(op, term, evidence, weight=None, reason="근거"):
    return {"op": op, "term": term, "weight": weight, "evidence": evidence, "reason": reason}


def test_validate_requires_real_evidence_containing_the_term(world):
    """이 테스트가 잡는 것: 증거 논문에 없는 용어를 키워드로 넣는 것, 지어낸 증거 id 를 받는 것, 가중치 범위·bool 을 안 보는 것,
    기존 키워드의 표기 변형·우산어를 새 키워드로 받는 것."""
    b = am.build_brief(world, "p")
    r1 = _rid(b, "tactile")
    ok, bad = am.validate([
        _act("add_keyword", "tactile skin", [r1], 0.8),
        _act("add_keyword", "quantum gravity", [r1], 0.8),
        _act("add_keyword", "made up", ["R99"], 0.8),
        _act("set_weight", "robot manipulation", ["K1"], 2.5),
        _act("set_weight", "robot manipulation", ["K1"], True),
        _act("add_keyword", "robot-manipulation", [r1], 0.8),
        _act("add_keyword", "deep learning", [r1], 0.8),
    ], b)
    assert [a["term"] for a in ok] == ["tactile skin"]
    # 2.5 는 2026-10-20 부터 거절이 아니라 2.0 으로 잘린 뒤 다음 규칙(상향엔 좋아요 근거)에서 걸린다. bool 은 여전히 bad_weight.
    assert [x["reason"] for x in bad] == ["term_not_in_evidence", "unknown_evidence", "no_liked_evidence", "bad_weight",
                                          "already_known", "umbrella_term"]


def test_keywords_grow_and_rise_only_on_liked_reactions(world):
    """규칙 1(2026-09-15 실측 반영). 이 테스트가 잡는 것: 반응 없이 탈락 논문 반복어만으로 키워드를 늘리는 것(운영 DB 복사본에서
    'communication overhead' 가 그렇게 들어갔다), 좋다고 한 논문 없이 가중치를 올리는 것, 관심 밖 논문만 근거로 올리는 것."""
    b = am.build_brief(world, "p")
    x = b.data["missed_terms"][0]["evidence"]
    r3 = _rid(b, "medical")
    ok, bad = am.validate([_act("add_keyword", "spiking sensor", x, 0.5),
                           _act("set_weight", "robot manipulation", ["K1"], 1.3),
                           _act("set_weight", "robot manipulation", [r3], 1.3),
                           _act("set_weight", "robot manipulation", [_rid(b, "tactile")], 1.2)], b)
    assert [x["reason"] for x in bad] == ["no_liked_evidence", "no_liked_evidence", "no_liked_evidence"]
    assert [(a["op"], a["weight"]) for a in ok] == [("set_weight", 1.2)]


def test_mail_reason_drops_internal_evidence_ids():
    """이 테스트가 잡는 것: 'X3·X4의 제목·초록에…' 처럼 받는 사람에게 뜻 없는 브리프 id 가 메일에 실리는 것, 반대로 R2D2·X-ray 같은
    진짜 낱말을 지우는 것."""
    assert am.reader_reason("X3·X4의 제목·초록에 실제로 등장") == "제목·초록에 실제로 등장"
    assert am.reader_reason("관심 밖 논문(R12)과 K2 적중 0편") == "관심 밖 논문과 적중 0편"
    assert am.reader_reason("RGB-D 와 X-ray, R2D2") == "RGB-D 와 X-ray, R2D2"


def test_user_keywords_and_seeds_are_never_removed(world):
    """규칙 1. 이 테스트가 잡는 것: 사용자가 정한 키워드·검색어를 에이전트가 지우는 것. 하향은 되어야 한다."""
    b = am.build_brief(world, "p")
    ok, bad = am.validate([_act("remove_keyword", "robot manipulation", ["K1"]),
                           _act("remove_seed", "robot manipulation", ["K1"]),
                           _act("set_weight", "robot manipulation", ["K1"], 0.6)], b)
    assert [x["reason"] for x in bad] == ["user_keyword_protected", "user_seed_protected"]
    assert [(a["op"], a["weight"]) for a in ok] == [("set_weight", 0.6)]


def test_agent_keywords_can_be_removed_and_seeds_follow_order(world):
    """이 테스트가 잡는 것: 에이전트가 넣은 키워드를 못 지우는 것, 같은 목록 앞에서 추가한 키워드를 뒤의 add_seed 가 못 보는 것,
    핵심 키워드가 아닌 말을 검색어로 받는 것."""
    b = am.build_brief(world, "p")
    b.data["profile"]["core"].append({"id": "K2", "term": "old auto", "weight": 0.5, "origin": "agent", "hits_28d": 0})
    b.keyword_ids["K2"] = "old auto"
    r1 = _rid(b, "tactile")
    ok, bad = am.validate([_act("add_seed", "tactile skin", [r1]),
                           _act("add_keyword", "tactile skin", [r1], 0.7),
                           _act("add_seed", "tactile skin", [r1]),
                           _act("remove_keyword", "old auto", ["K2"])], b)
    assert [x["reason"] for x in bad] == ["seed_not_core"]
    assert [(a["op"], a["term"]) for a in ok] == [("add_keyword", "tactile skin"), ("add_seed", "tactile skin"),
                                                  ("remove_keyword", "old auto")]


def test_exclude_needs_out_evidence_and_must_not_kill_liked_or_core(world):
    """이 테스트가 잡는 것: 관심 밖 반응 없이 제외어를 넣는 것, 관심 밖 논문 한 편만으로 제외어를 넣는 것(제외된 논문은 다시 안
    보여 되돌릴 반응이 안 생긴다), 좋다고 한 논문에도 있는 말을 제외하는 것, 핵심 키워드와 겹치는 제외어를 받는 것."""
    b = am.build_brief(world, "p")
    r1, r3 = _rid(b, "tactile"), _rid(b, "medical")
    assert [x["reason"] for x in am.validate([_act("add_exclude", "medical imaging", [r3])], b)[1]] == ["single_out_evidence"]
    b.reactions["R9"], b.texts["R9"] = Counter({"out": 1}), "another medical imaging paper"   # 관심 밖 두 번째 논문
    ok, bad = am.validate([_act("add_exclude", "medical imaging", [r3]),
                           _act("add_exclude", "tactile skin", [r1]),
                           _act("add_exclude", "robot", [r3]),
                           _act("add_exclude", "segmentation", [r1])], b)
    assert [a["term"] for a in ok] == ["medical imaging"]
    assert [x["reason"] for x in bad] == ["no_out_evidence", "overlaps_core", "no_out_evidence"]
    b.reactions[r1] = Counter({"out": 1})          # tactile skin: out 근거는 생겼지만 h2(useful)에도 있다
    b.reactions["R8"], b.texts["R8"] = Counter({"out": 1}), "tactile skin again"
    assert [x["reason"] for x in am.validate([_act("add_exclude", "tactile skin", [r1])], b)[1]] == ["hits_liked_paper"]


# ---------------------------------------------------------------- 한 주 실행
def test_codex_final_list_wins_and_change_is_an_agent_revision(world):
    """사용자 결정: 의견이 갈리면 Codex. 이 테스트가 잡는 것: Claude 제안을 그대로 적용하는 것(Codex 가 뺀 것까지),
    revision origin 이 agent 가 아닌 것, 추가 키워드 provenance 가 user 로 기록되는 것, manual 프로필이 daily 로 바뀌는 것."""
    b = am.build_brief(world, "p")
    r1, r3 = _rid(b, "tactile"), _rid(b, "medical")
    claude = {"actions": [_act("add_keyword", "tactile skin", [r1], 1.2), _act("add_exclude", "medical imaging", [r3])]}
    codex = {"reviews": [{"index": 0, "verdict": "modify", "reason": "한 반응으로 1.2 는 크다"},
                         {"index": 1, "verdict": "reject", "reason": "한 편뿐"}],
             "actions": [_act("add_keyword", "tactile skin", [r1], 0.7, "좋다고 한 두 편에 반복")]}
    runner = FakeRunner(claude, codex)
    res = am.run_profile(world, "p", runner)
    assert res["status"] == "applied"
    prof = rp.get_profile(world, "p")
    assert prof["core_weights"] == {"robot manipulation": 1.0, "tactile skin": 0.7}
    assert prof["exclude"] == ["banned"]
    assert [c[0] for c in runner.calls] == ["propose", "judge"]
    assert runner.calls[1][1]["proposal"] == claude          # Codex 는 Claude 제안을 보고 판정한다
    with sqlite3.connect(world) as con:
        origin, note = con.execute("SELECT origin, note FROM profile_revisions WHERE profile_id='p' ORDER BY revision DESC").fetchone()
        freq = con.execute("SELECT schedule_frequency FROM profiles WHERE profile_id='p'").fetchone()[0]
    assert origin == "agent" and note.startswith("weekly-agent ") and freq == "manual"
    assert rp.keyword_provenance(world, "p")["tactile skin"]["origin"] == "agent"


def test_report_is_shown_once_after_delivery(world):
    """이 테스트가 잡는 것: 바뀐 내용이 메일에 안 실리는 것, 같은 보고가 매일 반복되는 것."""
    b = am.build_brief(world, "p")
    r1 = _rid(b, "tactile")
    am.run_profile(world, "p", FakeRunner(None, {"reviews": [], "actions": [_act("add_keyword", "tactile skin", [r1], 0.7, "반복 용어")]}))
    lines, keys = am.pending_report(world, "p")
    assert any("키워드 추가: tactile skin 0.7 — 반복 용어" in ln for ln in lines)
    am.mark_reported(world, keys)
    assert am.pending_report(world, "p") == ([], [])


def test_failure_skips_the_week_and_leaves_profile_untouched(world):
    """규칙 6. 이 테스트가 잡는 것: Codex 실패 때 Claude 제안만으로 적용하는 것, 실패를 예외로 올려 다른 프로필을 막는 것,
    실패 사유가 메일에 안 실리는 것."""
    before = rp.current_revision(world, "p")

    def boom(_payload):
        raise am.StepError("timeout", "codex 600s")
    b = am.build_brief(world, "p")
    claude = {"actions": [_act("add_keyword", "tactile skin", [_rid(b, "tactile")], 0.7)]}
    res = am.run_profile(world, "p", FakeRunner(claude, boom))
    assert res == {"profile_id": "p", "week": am.week_of(datetime.now(timezone.utc)), "status": "failed", "error": "timeout"}
    assert rp.current_revision(world, "p") == before
    lines, _ = am.pending_report(world, "p")
    assert lines and "건너뛰었습니다 — 시간 초과" in lines[0]


def test_secret_like_output_discards_the_run(world):
    """규칙 5. 이 테스트가 잡는 것: 시크릿처럼 생긴 모델 출력을 DB 에 저장하거나 적용하는 것."""
    b = am.build_brief(world, "p")
    leak = {"actions": [_act("add_keyword", "tactile skin", [_rid(b, "tactile")], 0.7, "GOOGLE_API_KEY=AIzaSyA1234567890abcdefghijk")]}
    res = am.run_profile(world, "p", FakeRunner(leak, {"reviews": [], "actions": []}))
    assert res["error"] == "secret_like_output"
    with sqlite3.connect(world) as con:
        assert con.execute("SELECT proposal_json FROM agent_runs").fetchone()[0] is None
    assert not am.secret_like("vision-language-action model for robot manipulation")


def test_no_signal_skips_models_and_week_runs_once(tmp_path, monkeypatch):
    """이 테스트가 잡는 것: 근거가 없는 주에도 구독 한도를 쓰는 것, 같은 주에 두 번 도는 것, --force 가 안 먹는 것."""
    db = tmp_path / "e.db"
    _profile(db)
    runner = FakeRunner({"actions": []}, {"reviews": [], "actions": []})
    assert am.run_profile(db, "p", runner)["status"] == "skipped_no_signal"
    assert runner.calls == []
    assert am.run_profile(db, "p", runner)["status"] == "already_ran"
    assert am.run_profile(db, "p", runner, force=True)["status"] == "skipped_no_signal"


def test_revision_change_during_the_run_is_not_overwritten(world):
    """이 테스트가 잡는 것: 모델이 도는 사이 사람이 프로필을 고쳤는데 옛 상태 기준 변경으로 덮어쓰는 것."""
    b = am.build_brief(world, "p")
    r1 = _rid(b, "tactile")

    def judge(_payload):
        rp.create_profile(world, "p", "로봇", core_topics=["robot manipulation", "human edit"], schedule_frequency="manual")
        return {"reviews": [], "actions": [_act("add_keyword", "tactile skin", [r1], 0.7)]}
    res = am.run_profile(world, "p", FakeRunner(None, judge))
    assert res["error"] == "revision_changed"
    assert sorted(rp.get_profile(world, "p")["core_topics"]) == ["human edit", "robot manipulation"]


# ---------------------------------------------------------------- 헤드리스 보안
def test_cli_children_get_no_secrets_and_no_tools(monkeypatch):
    """규칙 4·5. 이 테스트가 잡는 것: CLI 자식 프로세스에 시크릿 환경변수가 넘어가는 것, Claude 의 도구 차단(--tools "")이나
    Codex 의 셸 도구 차단(--disable shell_tool)이 빠지는 것, 브리프를 stdin 이 아닌 곳으로 넘기는 것."""
    monkeypatch.setenv("GOOGLE_API_KEY", "x")
    monkeypatch.setenv("FEEDBACK_HMAC_SECRET", "y")
    env = am._cli_env()
    assert "GOOGLE_API_KEY" not in env and "FEEDBACK_HMAC_SECRET" not in env and "HOME" in env
    seen = []

    def fake_run(argv, stdin_text, timeout, cwd):
        seen.append((argv, stdin_text))
        if "exec" in argv:
            from pathlib import Path
            Path(argv[argv.index("-o") + 1]).write_text('{"reviews": [], "actions": []}')
            return 0, "", ""
        return 0, json.dumps({"is_error": False, "structured_output": {"actions": []}}), ""
    monkeypatch.setattr(am, "_run", fake_run)
    monkeypatch.setattr(am.shutil, "which", lambda name, path=None: f"/bin/{name}")
    runner = am.HeadlessRunner()
    assert runner.propose('{"brief": 1}') == {"actions": []}
    assert runner.judge('{"payload": 1}') == {"reviews": [], "actions": []}
    claude_argv, claude_in = seen[0]
    i = claude_argv.index("--tools")
    assert claude_argv[i + 1] == "" and "--strict-mcp-config" in claude_argv and claude_in == '{"brief": 1}'
    codex_argv, codex_in = seen[1]
    pairs = list(zip(codex_argv, codex_argv[1:]))
    assert ("--disable", "shell_tool") in pairs and ("-s", "read-only") in pairs and codex_in == '{"payload": 1}'
    assert "--ignore-user-config" in codex_argv and "--ignore-rules" in codex_argv


def test_timeout_kills_the_whole_process_group(tmp_path):
    """이 테스트가 잡는 것: 시간 상한이 없거나, 상한 뒤에도 CLI 가 띄운 자식이 남아 cron 이 끝나지 않는 것."""
    marker = tmp_path / "child_alive"
    start = time.monotonic()
    with pytest.raises(am.StepError) as e:
        am._run(["bash", "-c", f"(sleep 3; touch {marker}) & sleep 30"], "", 1, str(tmp_path))
    assert e.value.code == "timeout" and time.monotonic() - start < 10
    time.sleep(3.5)
    assert not marker.exists()


# ---------------------------------------------------------------- 메일
def test_the_old_agent_report_never_renders_again(tmp_path, monkeypatch):
    """이 테스트가 잡는 것: 옛 `agent_report` 절을 메일에 다시 붙이는 것(2026-09-20).

    주간 관리가 월요일 체인으로 옮겨 오면서(§8-163) 같은 변경이 `지난 7일 검색 기준 변화` 절과
    **한 메일에 두 번** 실리게 됐다. 게다가 옛 경로는 `reported_at` 기준이라 월요일 발송이 한 명에게라도
    실패하면 화요일 메일에 다시 붙었다. 에이전트 변경을 메일에 싣는 곳은 이제 한 곳뿐이다."""
    import server, storage
    store = tmp_path / "s.db"
    storage.init_storage(store)
    for mod in (server, storage):
        monkeypatch.setattr(mod, "DB_PATH", store)
    result = {"papers": [], "candidates_found": 0,
              "agent_report": ["· 2026-W38 변경 (revision 4 → 5, 되돌릴 수 있음)"]}
    text = digest.generate_digest(result, "P")
    html = digest.generate_digest_html(result, "P")
    assert digest.AGENT_REPORT_TITLE not in text
    assert digest.AGENT_REPORT_TITLE not in html
    assert "2026-W38" not in text and "2026-W38" not in html


def test_agent_reason_is_escaped_in_the_change_section(tmp_path, monkeypatch):
    """이 테스트가 잡는 것: 모델이 쓴 사유를 HTML 이스케이프 없이 싣는 것. 사유는 LLM 출력이라
    비신뢰 문자열로 다룬다 — 옛 `agent_report` 절이 지키던 계약을 새 절이 이어받는다."""
    import server, storage
    store = tmp_path / "s.db"
    storage.init_storage(store)
    for mod in (server, storage):
        monkeypatch.setattr(mod, "DB_PATH", store)
    changes = {"window": ("2026-09-14T00:00:00+00:00", "2026-09-21T00:00:00+00:00"), "days": 7,
               "weights": [], "added": [], "removed": [], "by_actor": {}, "reactions_used": 0,
               "agent": {"applied": [{"op": "add_keyword", "term": "tactile skin", "weight": 0.7,
                                      "basis": "feedback", "reason": "<b>반복</b>"}],
                         "impact": None, "shadow": None, "failed": None}}
    result = {"papers": [], "candidates_found": 0, "profile_changes": changes}
    html = digest.generate_digest_html(result, "P")
    assert "&lt;b&gt;반복&lt;/b&gt;" in html and "<b>반복</b>" not in html
    assert "[반응 근거]" in digest.generate_digest(result, "P")   # 근거 표시도 새 절이 이어받는다


def test_deliver_no_longer_attaches_the_old_report(world, monkeypatch, tmp_path):
    """이 테스트가 잡는 것: 발송 루프가 `pending_report` 를 다시 읽어 view 에 붙이는 것.
    `pending_report` 자체는 남아 있지만(agent_runs 상태 해석의 기준 구현) **메일 경로에는 없다**."""
    import email_delivery, server, storage
    store = tmp_path / "s.db"
    storage.init_storage(store)
    for mod in (server, storage):
        monkeypatch.setattr(mod, "DB_PATH", store)
    b = am.build_brief(world, "p")
    am.run_profile(world, "p", FakeRunner(None, {"reviews": [], "actions": [
        _act("add_keyword", "tactile skin", [_rid(b, "tactile")], 0.7, "반복")]}))
    rp.add_recipient(world, "p", "alice@x.com")
    sent = []
    monkeypatch.setattr(email_delivery, "send_digest_email", lambda text, subject, to, html: sent.append(text))
    rps._deliver(world, "p", {"papers": [], "candidates_found": 0}, "")
    assert sent and "tactile skin" not in sent[0]
    assert am.pending_report(world, "p")[1]      # 표시도 안 한다 — 메일이 읽지 않으니 전진시킬 이유가 없다


def test_agent_actor_keeps_agent_provenance(tmp_path):
    """이 테스트가 잡는 것: PROVENANCE_ORIGINS 에 agent 가 빠져 자동 키워드가 user 로 기록되는 것(삭제 보호·anchor 오염)."""
    db = tmp_path / "v.db"
    rp.create_profile(db, "p", "P", ["alpha"])
    rp.create_profile(db, "p", "P", ["alpha", "beta"], origin="agent")
    prov = rp.keyword_provenance(db, "p")
    assert prov["alpha"]["origin"] == "user" and prov["beta"]["origin"] == "agent"


# ---------------------------------------------------------------- 외부 검토(2026-09-15) 반영분
def test_underscore_and_hyphen_variants_are_the_same_keyword(world):
    """이 테스트가 잡는 것: 채점기는 `_`·`/`·하이픈을 같은 구분자로 보는데 검증은 하이픈만 풀어, `robot_manipulation` 을 새 키워드로
    넣거나 핵심 키워드와 같은 말을 제외어로 받는 것."""
    assert am._same("robot_manipulation", "Robot-Manipulations") and am._same("vision/language model", "vision language models")
    b = am.build_brief(world, "p")
    b.texts[_rid(b, "medical")] += " robot_manipulation"
    ok, bad = am.validate([_act("add_keyword", "robot_manipulation", [_rid(b, "tactile")], 0.8),
                           _act("add_exclude", "robot_manipulation", [_rid(b, "medical")]),
                           _act("add_exclude", "manipulation", [_rid(b, "medical")])], b)
    assert ok == [] and [x["reason"] for x in bad] == ["already_known", "already_known", "overlaps_core"]


def test_exclude_protects_liked_papers_outside_the_brief_cap(world, monkeypatch):
    """이 테스트가 잡는 것: 모델에 보낸 반응 목록(상한 40편)만 보고 제외어를 검사해, 목록 밖의 좋아요 논문을 제외어로 죽이는 것."""
    _react(world, "h3", "out", recipient="r2")                 # h3 반응 2개 → 상한 1 이면 h3 만 브리프에 들어간다
    monkeypatch.setattr(am, "MAX_REACTED_PAPERS", 1)
    b = am.build_brief(world, "p")
    assert [r["title"] for r in b.data["reactions"]] == [HITS[2]["title"]] and len(b.liked_texts) == 2
    r3 = b.data["reactions"][0]["id"]
    b.texts[r3] += " tactile skin"
    b.reactions["R8"], b.texts["R8"] = Counter({"out": 1}), "tactile skin again"
    ok, bad = am.validate([_act("add_exclude", "tactile skin", [r3])], b)
    assert ok == [] and [x["reason"] for x in bad] == ["hits_liked_paper"]


def test_unknown_or_missing_provenance_is_protected(world, monkeypatch):
    """규칙 1 fail-closed. 이 테스트가 잡는 것: provenance 가 NULL·대문자·이벤트 없음일 때 사용자 키워드를 자동 키워드로 보고 지우는 것.
    (이벤트 표는 append-only 트리거라 값을 바꿀 수 없어 active_generations 를 대신 흉내 낸다.)"""
    assert am._origin(None) == am._origin("USER") == am._origin("weird") == "user" and am._origin("agent") == "agent"
    for odd in (None, "USER"):
        monkeypatch.setattr(rp, "active_generations", lambda db, pid, odd=odd: {
            ("robot manipulation", "core"): {"provenance_origin": odd}, ("robot manipulation", "s2_seed"): {"provenance_origin": odd}})
        b = am.build_brief(world, "p")
        assert b.data["profile"]["core"][0]["origin"] == "user"
        bad = am.validate([_act("remove_keyword", "robot manipulation", ["K1"]), _act("remove_seed", "robot manipulation", ["K1"])], b)[1]
        assert [x["reason"] for x in bad] == ["user_keyword_protected", "user_seed_protected"]
    monkeypatch.setattr(rp, "active_generations", lambda db, pid: {})
    monkeypatch.setattr(rp, "keyword_provenance", lambda db, pid: {"robot manipulation": {"origin": "agent"}})
    assert am.build_brief(world, "p").data["profile"]["core"][0]["origin"] == "user"   # 이벤트 없는 옛 프로필은 추정하지 않는다


def test_no_reactions_with_trend_calls_both_models(tmp_path, monkeypatch):
    """동향 자료가 있는 반응 없는 프로필에서 모델 호출을 막으면 실패한다."""
    db = tmp_path / "m.db"
    _profile(db)
    _scan(db, monkeypatch, HITS + DROPPED)
    b = am.build_brief(db, "p")
    assert b.data["missed_terms"] and not b.data["reactions"] and b.has_signal()
    runner = FakeRunner({"actions": []}, {"reviews": [], "actions": []})
    assert am.run_profile(db, "p", runner)["status"] == "no_change"
    assert [c[0] for c in runner.calls] == ["propose", "judge"]


def test_record_failure_after_apply_is_still_reported_as_a_change(world, monkeypatch):
    """이 테스트가 잡는 것: revision 을 쓴 뒤 실행 기록이 실패하면 run 이 failed 로 남아 메일에 "키워드는 그대로"라고 거짓 보고하는 것."""
    b = am.build_brief(world, "p")
    real_finish, boom = am._finish, {"left": 1}

    def flaky(db, pid, week, **cols):
        if cols.get("status") == "applied" and "error" not in cols and boom["left"]:
            boom["left"] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real_finish(db, pid, week, **cols)
    monkeypatch.setattr(am, "_finish", flaky)
    res = am.run_profile(world, "p", FakeRunner(None, {"reviews": [], "actions": [_act("add_keyword", "tactile skin", [_rid(b, "tactile")], 0.7, "반복")]}))
    assert res["status"] == "applied" and res["revision"] == rp.current_revision(world, "p")
    lines, _ = am.pending_report(world, "p")
    assert any("키워드 추가: tactile skin" in ln for ln in lines) and not any("그대로" in ln for ln in lines)


def test_interrupted_applying_row_is_resolved_by_run_tag(world):
    """이 테스트가 잡는 것: 적용 도중 프로세스가 죽어 'applying' 으로 남은 행을 보고에서 빠뜨리거나, 적용되지 않았는데 변경으로 싣는 것."""
    week = am.week_of(datetime.now(timezone.utc))
    am.init_db(world)
    applied = json.dumps([{"op": "add_keyword", "term": "x", "weight": 0.5, "evidence": [], "reason": ""}])
    with sqlite3.connect(world) as con:
        con.execute("INSERT INTO agent_runs (profile_id, week, started_at, status, run_tag, base_revision, applied_json) "
                    "VALUES ('p', ?, ?, 'applying', 'never-written', 1, ?)", (week, datetime.now(timezone.utc).isoformat(), applied))
    lines, keys = am.pending_report(world, "p")
    assert keys == [("p", week)] and "적용 중 중단" in lines[0]


def test_stale_running_row_is_retaken_but_fresh_one_is_not(tmp_path):
    """이 테스트가 잡는 것: 크래시로 남은 'running' 이 그 주 재시도를 영영 막는 것, 반대로 지금 돌고 있는 실행을 겹쳐 시작하는 것."""
    db = tmp_path / "s.db"
    _profile(db)
    am.init_db(db)
    now = datetime.now(timezone.utc)
    week = am.week_of(now)
    runner = FakeRunner()
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO agent_runs (profile_id, week, started_at, status) VALUES ('p', ?, ?, 'running')",
                    (week, (now - timedelta(hours=1)).isoformat()))
    assert am.run_profile(db, "p", runner, now=now)["status"] == "already_ran"
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agent_runs SET started_at=?", ((now - timedelta(hours=4)).isoformat(),))
    assert am.run_profile(db, "p", runner, now=now)["status"] == "skipped_no_signal"


def test_old_unreported_runs_expire(world):
    """이 테스트가 잡는 것: 계속 거절되는 수신자 때문에 한 번도 '실림' 표시가 안 된 보고가 몇 주씩 매일 반복되는 것."""
    b = am.build_brief(world, "p")
    am.run_profile(world, "p", FakeRunner(None, {"reviews": [], "actions": [_act("add_keyword", "tactile skin", [_rid(b, "tactile")], 0.7)]}))
    assert am.pending_report(world, "p")[1]
    assert am.pending_report(world, "p", now=datetime.now(timezone.utc) + timedelta(days=15)) == ([], [])


def test_secret_detector_catches_env_style_names_but_not_long_terms():
    """이 테스트가 잡는 것: AWS 키 이름·키 값 형식을 놓치는 것, 하이픈으로 이은 긴 연구 용어나 한국어 사유를 시크릿으로 오탐해 그 주를 버리는 것."""
    for leak in ("AWS_SECRET_ACCESS_KEY=abc123", "AKIAIOSFODNN7EXAMPLE", "token: abc", "ghp_" + "a" * 36,
                 "d41d8cd98f00b204e9800998ecf8427e", "Zx9Qm2Lp7Rt4Vw8Ys1Nb6Kc3Hd5Jf0Ge"):
        assert am.secret_like(leak), leak
    for fine in ("vision-language-action-v2-for-robot-manipulation", "MVTec-AD 결함 검출 논문 두 편에 반복",
                 "key point detection", "RT-2 와 OpenVLA-7B 비교"):
        assert not am.secret_like(fine), fine


# ── 적용 직전 반사실 재채점 기록(2026-09-17, 옛 profile_advisor 에서 옮겨 연결) ─────────────────────────────────
def test_apply_records_a_counterfactual_impact_but_never_blocks(world, monkeypatch):
    """이 테스트가 잡는 것: 적용 전에 profile_impact 를 부르지 않는 것(특허 A 실시예·논문 섀도 평가 근거가 사라진다), 재채점 요약이
    agent_runs.impact_json·impact_analyses 에 안 남는 것, 재채점이 죽었을 때 적용까지 막는 것(기록 단계가 적용을 막으면 규칙 6 위반),
    보고서에 재채점 줄이 안 붙는 것."""
    import profile_impact
    b = am.build_brief(world, "p")
    r1 = _rid(b, "tactile")
    claude = {"actions": [_act("add_keyword", "tactile skin", [r1], 0.7)]}
    codex = {"reviews": [], "actions": [_act("add_keyword", "tactile skin", [r1], 0.7, "좋다고 한 두 편에 반복")]}
    res = am.run_profile(world, "p", FakeRunner(claude, codex))
    assert res["status"] == "applied"
    with sqlite3.connect(world) as con:
        raw = con.execute("SELECT impact_json FROM agent_runs WHERE profile_id='p' ORDER BY started_at DESC").fetchone()[0]
        n_analyses = con.execute("SELECT count(*) FROM impact_analyses WHERE profile_id='p'").fetchone()[0]
    imp = json.loads(raw)
    assert imp["status"] == "ok" and n_analyses == 1 and imp["snapshot_papers"] > 0
    assert set(imp) >= {"analysis_id", "gained", "lost", "topk_changed", "exclude_risk", "gate_status"}
    lines, _keys = am.pending_report(world, "p")
    assert any("지난 4주 관측" in l and "재채점 기록, 차단 없음" in l for l in lines)
    # 재채점이 죽어도 적용은 된다
    monkeypatch.setattr(profile_impact, "snapshot", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    res2 = am.run_profile(world, "p", FakeRunner(claude, {"reviews": [], "actions": [_act("set_weight", "tactile skin", [r1], 0.9, "더")]}),
                          now=am._now() + timedelta(days=7), force=True)
    assert res2["status"] == "applied" and rp.get_profile(world, "p")["core_weights"]["tactile skin"] == 0.9
    with sqlite3.connect(world) as con:
        raw2 = con.execute("SELECT impact_json FROM agent_runs WHERE profile_id='p' ORDER BY started_at DESC").fetchone()[0]
    assert json.loads(raw2)["status"].startswith("error:")


def test_projected_profile_matches_what_apply_writes(world):
    """이 테스트가 잡는 것: 재채점이 보는 '뒤' 프로필과 실제로 쓰는 프로필이 달라지는 것(둘이 다른 코드를 타면 재채점이 거짓말을 한다)."""
    before = rp.get_profile(world, "p")
    actions = [_act("add_keyword", "tactile skin", ["x"], 0.7), _act("add_exclude", "medical imaging", ["y"]), _act("add_seed", "tactile skin", ["x"])]
    after = am.projected_profile(before, actions)
    rev = am.apply(world, "p", actions, rp.current_revision(world, "p"), "t")
    written = rp.get_profile(world, "p")
    assert rev and written["core_topics"] == after["core_topics"] and written["core_weights"] == after["core_weights"]
    assert written["exclude"] == after["exclude"] and sorted(written["s2_seeds"]) == sorted(after["s2_seeds"])


def test_shadow_search_runs_only_for_search_term_changes_and_is_recorded(world, monkeypatch):
    """2026-09-17 연결. 이 테스트가 잡는 것: 검색어(시드·arXiv 질의)가 바뀌는 변경에서 격리 검색을 안 부르는 것, 결과가 agent_runs.impact_json 의
    shadow 와 shadow_runs 에 안 남는 것, 검색 실패가 적용을 막는 것, 보고서에 격리 검색 줄이 안 붙는 것. conftest 는 shadow_of 를 끄므로 여기서 되살린다."""
    import shadow_search, s2_delta, find_new_papers
    monkeypatch.setattr(am, "shadow_of", am._real_shadow_of)      # conftest 스텁 해제 — 원 함수는 conftest 가 보관해 둔다
    calls = []

    async def fake_bundle(client, keywords, since, until, max_wait=None, max_pages=5):
        return s2_delta.KeywordSearch([], 0, False)
    monkeypatch.setattr(s2_delta, "search_bundle_since", fake_bundle)

    async def fake_s2(client, keywords, since, until, limit=100, budget_s=300.0, max_pages=3):
        calls.append(("s2", tuple(keywords)))
        return {"papers": [{"arxiv_id": "s1", "title": "tactile skin robot manipulation", "abstract": "", "published": "2026-09-10T00:00:00Z",
                            "source": "s2", "s2_seeds": list(keywords)}], "status": "done"}

    async def fake_arxiv(client, query, since, **kw):
        calls.append(("arxiv", query))
        return {"papers": [], "status": "done", "until": datetime.now(timezone.utc).isoformat(), "query": query}
    monkeypatch.setattr(s2_delta, "find_new_papers_since", fake_s2)
    monkeypatch.setattr(find_new_papers, "find_new_papers_since", fake_arxiv)
    b = am.build_brief(world, "p")
    r1 = _rid(b, "tactile")
    # 시드는 핵심 키워드여야 받는다(seed_not_core) — 키워드 추가와 시드 추가를 한 주에 같이 낸다
    claude = {"actions": [_act("add_keyword", "tactile skin", [r1], 0.7), _act("add_seed", "tactile skin", [r1])]}
    codex = {"reviews": [], "actions": [_act("add_keyword", "tactile skin", [r1], 0.7, "좋다고 한 두 편에 반복"),
                                         _act("add_seed", "tactile skin", [r1], None, "같은 근거")]}
    res = am.run_profile(world, "p", FakeRunner(claude, codex))
    assert res["status"] == "applied" and any(c[0] == "s2" for c in calls), "시드 추가는 격리 검색을 탄다"
    with sqlite3.connect(world) as con:
        imp = json.loads(con.execute("SELECT impact_json FROM agent_runs WHERE profile_id='p' ORDER BY started_at DESC").fetchone()[0])
        n_shadow = con.execute("SELECT count(*) FROM shadow_runs WHERE profile_id='p'").fetchone()[0]
    assert imp["shadow"]["status"] == "done" and imp["shadow"]["seeds_added"] == ["tactile skin"] and n_shadow == 1
    lines, _ = am.pending_report(world, "p")
    assert any("격리 검색으로 재 보면" in l for l in lines)
    # 검색이 죽어도 적용은 된다
    async def boom(*a, **k):
        raise RuntimeError("S2 down")
    monkeypatch.setattr(s2_delta, "find_new_papers_since", boom)
    res2 = am.run_profile(world, "p", FakeRunner(claude, {"reviews": [], "actions": [_act("add_exclude", "medical imaging", [_rid(b, "medical"), _rid(b, "medical")])]}),
                          now=am._now() + timedelta(days=7), force=True)
    assert res2["status"] in ("applied", "no_change")


def test_trend_only_change_revision_rollback_and_mail(tmp_path, monkeypatch):
    """반응 없는 동향 제안·판정·revision 적용·되돌리기·메일 근거 표시 중 하나라도 끊으면 실패한다."""
    db = tmp_path / 'trend.db'
    _profile(db)
    _scan(db, monkeypatch, HITS + DROPPED)
    base = rp.current_revision(db, 'p')

    def propose(data):
        assert not data['reactions']
        ev = next(r['id'] for r in data['trend']['records'] if 'tactile skin' in r['text'])
        return {'actions': [_act('add_keyword', 'tactile skin', [ev], 0.7, 'related_direction')]}

    runner = FakeRunner(propose, lambda p: {'reviews': [], 'actions': p['proposal']['actions']})
    result = am.run_profile(db, 'p', runner)
    assert result['status'] == 'applied' and result['revision'] > base
    assert rp.get_profile(db, 'p')['core_weights']['tactile skin'] == 0.7
    with sqlite3.connect(db) as con:
        action = json.loads(con.execute('SELECT applied_json FROM agent_runs').fetchone()[0])[0]
        assert con.execute('SELECT origin FROM profile_revisions ORDER BY revision DESC LIMIT 1').fetchone()[0] == 'agent'
    assert action['basis'] == 'trend' and action['source_evidence']
    assert action['reason_code'] == 'related_direction'
    lines, _ = am.pending_report(db, 'p')
    assert any('동향 근거' in line and '연구 방향' in line for line in lines)
    rp.rollback_to_revision(db, 'p', base, '시험 되돌리기')
    assert rp.get_profile(db, 'p')['core_topics'] == ['robot manipulation']


def test_trend_guards_grounding_user_keyword_and_claims(world):
    """동향 경로의 문자열 대조·사용자 삭제 보호·숫자 주장 차단을 빼면 실패한다."""
    b = am.build_brief(world, 'p')
    tid = next(r['id'] for r in b.data['trend']['records'] if 'tactile skin' in r['text'])
    kid = next(r['id'] for r in b.data['trend']['records'] if 'robot manipulation' in r['text'])
    cases = [(_act('add_keyword', 'invented molecule', [tid], 0.7, 'related_direction'), 'term_not_in_evidence'),
             (_act('remove_keyword', 'robot manipulation', [kid], reason='reduce_noise'), 'user_keyword_protected')]
    for reason in ('999편 증가', '지난주 세 배', '2주 연속', 'nine papers', 'related_direction 3', 'related_direction' + ' ' * 300 + '99편'):
        cases.append((_act('add_keyword', 'tactile skin', [tid], 0.7, reason), 'unverified_trend_claim'))
    a = _act('add_keyword', 'tactile skin', [tid], 0.7, 'related_direction')
    cases.append(({**a, 'count': 123}, 'unverified_trend_claim'))
    for action, error in cases:
        ok, bad = am.validate([action], b)
        assert not ok and bad[0]['reason'] == error
    ok, bad = am.validate([_act('set_weight', 'robot manipulation', [kid], 1.2, 'priority_alignment')], b)
    assert not bad and ok[0]['weight'] == 1.2


def test_trend_sources_match_existing_python_collectors(world):
    """기존 집계 값을 바꾸거나 comparable·저장 서술·입력 텍스트를 누락하면 실패한다."""
    import narrative_store
    import observation_signals
    import trend_report
    now = am._now()
    narrative_store.save(world, 'p', 'daily', 'tactile skin은 센서 연구와 연결된다.', moment=now)
    now = am._now()
    b = am.build_brief(world, 'p', now)
    records = b.data['trend']['records']
    by_kind = {r['kind']: r for r in records}
    prof = rp.get_profile(world, 'p')
    # 메일 비율 판정용 전체 셈(all_keywords)만 빼고 수집기 값 그대로다 — 인용 검사 글과 모델이 보는 목록을 맞춘다(2026-10-22 Codex 2차 검토).
    expected = trend_report.window_movement(world, prof, days=7, end=now)
    assert 'all_keywords' in expected
    assert by_kind['window_movement']['data'] == {k: v for k, v in expected.items() if k != 'all_keywords'}
    assert by_kind['window_movement']['data']['comparable'] is False
    assert '주간 동향 리뷰' in by_kind['weekly_review']['data']['report']
    assert by_kind['narrative']['data']['unverified_interpretation'] is True
    assert all(b.texts[r['id']] == r['text'] for r in records)
    assert by_kind.get('reserve_terms', {}).get('data') == observation_signals.reserve_terms(world, 'p')


def test_prompts_have_no_feedback_only_contract():
    """실제 CLI 프롬프트에 옛 반응 필수 공통 문안을 다시 붙이면 실패한다."""
    for name in ('agent_propose_v1.md', 'agent_judge_v1.md'):
        prompt = am._prompt(name)
        assert '반응이 없어도' in prompt and 'comparable=false' in prompt
        assert '반응이 없는 주에는 키워드를 늘리지 않는다' not in prompt
        assert 'related_direction' in prompt


def test_a_trend_id_does_not_launder_a_term_found_only_in_other_evidence(world):
    """이 테스트가 잡는 것: 무관한 동향 id 하나를 끼워 **좋아요 요건을 면제받는 것**(2026-09-20 Codex 검토 #5).

    동향 예외는 "그 말이 실제로 동향 자료에 있다"는 근거로 주는 것이다. 그전에는 T 근거가 하나라도 있으면
    면제였고 용어 존재는 `ev` **전체**에서 찾았다 — 탈락 후보(X1)에만 있는 말에 무관한 T1 을 끼우면
    좋아요도 없고 그 말을 담은 동향 자료도 없는데 "동향 근거"로 통과했다."""
    b = am.build_brief(world, "p")
    assert "spiking sensor" in b.texts["X1"] and "spiking sensor" not in b.texts["T1"]

    laundered = _act("add_keyword", "spiking sensor", ["X1", "T1"], 0.7, "related_direction")
    ok, bad = am.validate([laundered], b)
    assert not ok and bad[0]["reason"] == "no_liked_evidence"

    # 그 말을 실제로 담은 동향 자료를 인용하면 통과하고, **그 자료만** 근거로 기록된다.
    assert "tactile skin" in b.texts["T3"] and "tactile skin" not in b.texts["T1"]
    ok, bad = am.validate([_act("add_keyword", "tactile skin", ["T1", "T3"], 0.7, "related_direction")], b)
    assert ok and not bad
    assert [r["id"] for r in ok[0]["source_evidence"]] == ["T3"]


# ── 따라잡기 (2026-10-01 사용자 결정: "월요일 실패했으면 화요일에 바로 실행했어야") ─────────────────────────────

def test_a_failed_week_is_retaken_but_finished_ones_are_not(tmp_path):
    """이 테스트가 잡는 것: 실패 행이 그 주 재시도를 막는 것(9/28 codex_missing 세 프로필이 한 주를 비웠다) · 반대로 끝난 상태
    (applied·no_change·skipped_no_signal)나 revision 을 썼을 수 있는 applying 을 다시 잡아 같은 주에 두 번 바꾸는 것."""
    db = tmp_path / "r.db"
    _profile(db)
    am.init_db(db)
    now = datetime.now(timezone.utc)
    week = am.week_of(now)
    for status, expect in (("failed", "skipped_no_signal"), ("applied", "already_ran"), ("no_change", "already_ran"),
                           ("skipped_no_signal", "already_ran"), ("applying", "already_ran")):
        with sqlite3.connect(db) as con:
            con.execute("DELETE FROM agent_runs")
            con.execute("INSERT INTO agent_runs (profile_id, week, started_at, status) VALUES ('p', ?, ?, ?)",
                        (week, (now - timedelta(hours=1)).isoformat(), status))
        assert am.run_profile(db, "p", FakeRunner(), now=now)["status"] == expect, status


def test_catch_up_targets_only_unfinished_profiles_on_the_next_working_day(tmp_path):
    """이 테스트가 잡는 것: 주간 관리일 당일·쉬는 날·**이틀 넘게 지난 날**에 따라잡기가 도는 것(본 실행과 겹치거나, 다음 주간
    관리가 가까워 값어치가 없다 — 사용자: "지금은 너무 늦었어") · 끝난 프로필이나 applying 을 다시 고르는 것 · **그날 아예 못 돈**
    (행이 없는) 프로필을 빠뜨리는 것."""
    db = tmp_path / "c.db"
    import storage
    storage.init_storage(db)
    for pid in ("a", "b", "c", "d", "e"):
        rp.create_profile(db, pid, pid, core_topics=["robot"], core_weights={"robot": 1.0})
    am.init_db(db)
    kst = lambda *a: datetime(*a, 6, 0, tzinfo=am.KST)   # noqa: E731
    week = am.week_of(kst(2026, 9, 29))
    with sqlite3.connect(db) as con:
        for pid, status in (("a", "applied"), ("b", "failed"), ("c", "skipped_no_signal"), ("e", "applying")):  # d 는 행이 없다
            con.execute("INSERT INTO agent_runs (profile_id, week, started_at, status) VALUES (?,?,?,?)",
                        (pid, week, kst(2026, 9, 28).isoformat(), status))
    assert am.catch_up_targets(db, kst(2026, 9, 28)) == []             # 주간 관리일 당일은 본 실행의 몫
    assert am.catch_up_targets(db, kst(2026, 9, 29)) == ["b", "d"]     # 바로 다음 근무일 — 한 번
    assert am.catch_up_targets(db, kst(2026, 9, 30)) == []             # 그 뒤는 다음 주간 관리를 기다린다
    assert am.catch_up_targets(db, kst(2026, 10, 2)) == []             # (W40 을 내일 다시 돌지 않는다)
    assert am.catch_up_targets(db, kst(2026, 10, 3)) == []             # 쉬는 날
    assert am.catch_up_targets(db, kst(2026, 10, 6)) == []             # 월요일(10/5)이 쉬어 화요일이 주간 관리일
    assert am.catch_up_targets(db, kst(2026, 10, 7)) == ["a", "b", "c", "d", "e"]   # 그 주(W41) 행이 없으면 전부 — 다음 근무일


def test_catch_up_is_once_even_if_called_again_the_same_day(tmp_path):
    """Codex 최종 검토 2026-10-01: 날짜만 보면 따라잡기가 또 실패한 뒤 같은 날 두 번째 호출(작업 스케줄러가 cron 뒤에 순차로 깨움)이
    실패 행을 다시 잡았다. 이 테스트가 잡는 것: 오늘 이미 다시 잡았다가 실패한 프로필을 또 고르는 것 · 반대로 **주간 관리일에**
    실패한 행(어제 시작)까지 빼서 따라잡기를 무력화하는 것. started_at 은 운영처럼 UTC 로 쓴다 — 10/7 05:00 KST 는 10/6 20:00 UTC."""
    db = tmp_path / "o.db"
    import storage
    storage.init_storage(db)
    for pid in ("x", "y"):
        rp.create_profile(db, pid, pid, core_topics=["robot"], core_weights={"robot": 1.0})
    am.init_db(db)
    kst = lambda *a: datetime(*a, tzinfo=am.KST)   # noqa: E731
    week = am.week_of(kst(2026, 10, 7, 5))
    with sqlite3.connect(db) as con:
        con.execute("INSERT INTO agent_runs (profile_id, week, started_at, status) VALUES ('x',?,?,'failed')",
                    (week, kst(2026, 10, 6, 5).astimezone(timezone.utc).isoformat()))     # 주간 관리일 실패
        con.execute("INSERT INTO agent_runs (profile_id, week, started_at, status) VALUES ('y',?,?,'failed')",
                    (week, kst(2026, 10, 7, 5).astimezone(timezone.utc).isoformat()))     # 오늘 새벽 따라잡기도 실패
    assert am.catch_up_targets(db, kst(2026, 10, 7, 6)) == ["x"]


def test_catch_up_cli_calls_no_model_when_nothing_is_left(tmp_path, monkeypatch):
    """이 테스트가 잡는 것: 할 일이 없는 평일 아침에도 정찰·주간 관리를 불러 구독 한도를 쓰는 것 · 할 일이 있을 때 미완료
    프로필만이 아니라 전체를 다시 도는 것."""
    import external_scout
    calls = []
    monkeypatch.setattr(am, "catch_up_targets", lambda db, now=None: [])
    monkeypatch.setattr(external_scout, "run_weekly", lambda *a, **k: calls.append("scout") or {})
    monkeypatch.setattr(am, "run_week", lambda db, **k: calls.append(("week", k.get("profile_ids"))) or [])
    assert am.main(["--db", str(tmp_path / "x.db"), "--catch-up"]) == 0 and calls == []
    monkeypatch.setattr(am, "catch_up_targets", lambda db, now=None: ["b", "d"])
    assert am.main(["--db", str(tmp_path / "x.db"), "--catch-up"]) == 0
    assert calls == ["scout", ("week", ["b", "d"])]


def test_applied_since_reads_only_todays_applied_actions(tmp_path):
    """이 테스트가 잡는 것: 따라잡기로 평일에 바뀐 키워드를 그날 메일이 못 싣는 것 · 지난 실행이나 실패한 실행의 조치를 싣는 것."""
    db = tmp_path / "a.db"
    _profile(db)
    am.init_db(db)
    now = datetime.now(timezone.utc)
    rows = (("W1", (now - timedelta(days=2)).isoformat(), "applied", [{"op": "add_keyword", "term": "old"}]),
            ("W2", (now - timedelta(minutes=5)).isoformat(), "applied", [{"op": "add_keyword", "term": "new"}]),
            ("W3", (now - timedelta(minutes=3)).isoformat(), "failed", [{"op": "add_keyword", "term": "no"}]))
    with sqlite3.connect(db) as con:
        for week, finished, status, acts in rows:
            con.execute("INSERT INTO agent_runs (profile_id, week, started_at, finished_at, status, applied_json) "
                        "VALUES ('p',?,?,?,?,?)", (week, finished, finished, status, json.dumps(acts)))
    assert [a["term"] for a in am.applied_since(db, "p", now - timedelta(hours=1))] == ["new"]


def test_applied_since_compares_in_utc_whatever_zone_the_caller_uses(tmp_path):
    """Codex 최종 검토 2026-10-01: `_finish` 는 UTC 로 쓰고 호출자(run_profile_scan)는 KST 자정을 넘기는데 비교가 문자열이라,
    10/7 05:00 KST 따라잡기("2026-10-06T20:00…+00:00")가 "2026-10-07T00:00…+09:00" 보다 작아 그날 메일에서 빠졌다.
    이 테스트가 잡는 것: 기준을 UTC 로 바꾸지 않고 그대로 비교하는 것 · 바꾸면서 전날(10/6 23:59 KST) 적용까지 싣는 것."""
    db = tmp_path / "z.db"
    _profile(db)
    am.init_db(db)
    kst = lambda *a: datetime(*a, tzinfo=am.KST)   # noqa: E731
    with sqlite3.connect(db) as con:
        for week, at, term in (("W1", kst(2026, 10, 7, 5), "today"), ("W0", kst(2026, 10, 6, 23, 59), "yesterday")):
            stamp = at.astimezone(timezone.utc).isoformat()
            con.execute("INSERT INTO agent_runs (profile_id, week, started_at, finished_at, status, applied_json) "
                        "VALUES ('p',?,?,?,'applied',?)", (week, stamp, stamp, json.dumps([{"term": term}])))
    assert [a["term"] for a in am.applied_since(db, "p", kst(2026, 10, 7))] == ["today"]

# ---------------------------------------------------------------- 정밀도
def _precision_world(world):
    b = am.build_brief(world, 'p')
    b.precision = {f'Q{i}': 'robot manipulation' for i in range(1, 5)}
    for q in b.precision:
        b.texts[q] = 'MRI ultrasonic spectroscopy medical imaging robot manipulation'
    b.liked_texts = []
    b.delivered = {}
    b.related_texts = []
    return b


def test_precision_brief_window_dedup_and_delivered(world):
    """단독 표본 중복·7일 창·Q/D 연결·개념 보호를 망가뜨리면 실패한다."""
    import mail_ledger
    now = datetime.now(timezone.utc)
    with sqlite3.connect(world) as con:
        con.execute("INSERT INTO candidate_observations (scan_id, profile_id, paper_key, title, abstract, core_hits, observed_at) VALUES ('duplicate','p','h1','robot manipulation with tactile skin','tactile skin', '[\"robot manipulation\"]', ?)", ((now-timedelta(hours=1)).isoformat(),))
        con.execute('UPDATE candidate_observations SET core_hits=? WHERE paper_key="h3"', (json.dumps(['robot manipulation', 'tactile']),))
        con.execute('UPDATE candidate_observations SET core_hits=?, observed_at=? WHERE paper_key="d0"',
                    (json.dumps(['robot manipulation']), (now-timedelta(days=8)).isoformat()))
        con.execute('UPDATE candidate_observations SET core_hits=? WHERE paper_key="d1"', (json.dumps(['robot manipulation']),))
    mail_ledger.record_issue(world, 'sent', 'p', '테스트', [{**HITS[0], '_score': {'core_hits': ['robot manipulation']}}], 1, 1, when=now-timedelta(days=1))
    _react(world, 'h1', 'more', issue='sent')
    mail_ledger.record_issue(world, 'old', 'p', '테스트', [HITS[1]], 1, 1, when=now-timedelta(days=8))
    mail_ledger.record_issue(world, 'failed', 'p', '테스트', [HITS[2]], 1, 0, when=now-timedelta(days=1))
    b = am.build_brief(world, 'p', now)
    assert b.data['precision']['keywords'] == [{'keyword': 'robot manipulation', 'sole_7d': 3, 'hits_7d': 4, 'samples': ['Q1', 'Q2', 'Q3']}]
    assert len(b.precision) == 3
    assert all(p['id'] in b.evidence_ids and p['keyword'] == b.precision[p['id']] for p in b.data['precision']['papers'])
    assert not any('medical imaging' in p['title'] for p in b.data['precision']['papers'])
    assert [d['id'] for d in b.data['delivered']] == ['D1']
    assert b.delivered['D1'] == {'positive': True, 'core_concepts': 1}
    assert b.data['delivered'][0]['more'] == 1
    assert any('medical imaging' in t for t in b.related_texts)
    assert am.reader_reason('Q1·D1의 근거') == '근거'
    b.data.update(reactions=[], trend={}, external={})
    assert b.has_signal()


@pytest.mark.parametrize('ev,weight,why', [(['Q1','Q2'], .6, None), (['Q1'], .6, 'precision_too_few_papers'),
                                           (['Q1','Q4'], .6, 'precision_evidence_mismatch'),
                                           (['Q1','Q2'], 1.5, 'no_liked_evidence')])
def test_precision_weight_rules(world, ev, weight, why):
    """Q 하향의 키워드 일치·2편·상향 불허를 망가뜨리면 실패한다."""
    b = _precision_world(world)
    b.precision['Q4'] = 'another keyword'
    ok, bad = am.validate([_act('set_weight', 'robot manipulation', ev, weight)], b)
    if why:
        assert not ok and bad[0]['reason'] == why
    else:
        assert not bad and ok[0]['basis'] == 'precision' and ok[0]['evidence_count'] == 2
        assert ok[0]['before_weight'] == 1.0


@pytest.mark.parametrize('guard,why', [('few','precision_too_few_papers'), ('liked','hits_liked_paper'),
    ('positive','hits_good_delivered'), ('concepts','hits_good_delivered'), ('core','overlaps_core'),
    ('target','overlaps_core'), ('seed','overlaps_core'), ('related','hits_related_candidates'),
    ('umbrella','umbrella_term'), ('hygiene','precision_bad_term')])
def test_precision_exclude_guards(world, guard, why):
    """정밀도 제외어의 각 독립 보호 검사를 제거하면 해당 고정 거부 사유가 실패한다."""
    b = _precision_world(world)
    term, ev = 'MRI', ['Q1','Q2','Q3']
    if guard == 'few': ev = ['Q1','Q2']
    if guard == 'liked': b.liked_texts = ['MRI']
    if guard in ('positive','concepts'):
        b.delivered = {'D1': {'positive': guard=='positive', 'core_concepts': 2 if guard=='concepts' else 1}}
        b.texts['D1'] = 'MRI'
    if guard == 'core': b.data['profile']['core'].append({'term': 'MRI imaging', 'weight': 1., 'origin': 'user'})
    if guard == 'target': b.data['profile']['target_domain'].append('MRI imaging')
    if guard == 'seed': b.data['profile']['seeds'].append({'term': 'MRI imaging', 'origin': 'user'})
    if guard == 'related': b.related_texts = ['MRI']
    if guard == 'umbrella': term = 'deep learning'
    if guard == 'hygiene': term = 'proposed method'
    if guard in ('umbrella','hygiene'):
        for q in b.precision: b.texts[q] = term
    ok, bad = am.validate([_act('add_exclude',term,ev)], b)
    assert not ok and bad[0]['reason'] == why


def test_precision_exclude_apply_report_and_cap(world):
    """정밀도 적용 revision·보고 편수·주당 2개 상한을 망가뜨리면 실패한다."""
    b = _precision_world(world)
    actions = [_act('add_exclude', t, ['Q1','Q2','Q3','Q4']) for t in ('MRI','ultrasonic','spectroscopy')]
    ok, bad = am.validate(actions, b)
    assert [a['term'] for a in ok] == ['MRI','ultrasonic']
    assert bad[0]['reason'] == 'precision_weekly_cap'
    assert all(a['basis']=='precision' and a['evidence_count']==4 for a in ok)
    rev = am.apply(world, 'p', ok, b.base_revision, 'precision-test')
    with sqlite3.connect(world) as con:
        assert con.execute('SELECT origin FROM profile_revisions WHERE profile_id=? AND revision=?', ('p',rev)).fetchone() == ('agent',)
    assert 'MRI' in rp.get_profile(world,'p')['exclude']
    assert am.basis_label(ok[0]) == '정밀도 근거(엉뚱한 후보 4편)'
    assert digest._reason_groups(ok)[0][1] == '정밀도 근거(엉뚱한 후보 4편)'
    assert '정밀도 근거(엉뚱한 후보 4편)' in digest._agent_action_line(ok[0], am.OP_LABELS)


@pytest.mark.parametrize('eid', ['Q1','D1'])
def test_precision_cannot_add_keyword(world, eid):
    """Q·D를 끼워 키워드 추가 요건을 우회하면 실패한다."""
    b = _precision_world(world)
    b.delivered['D1'] = {'positive': False, 'core_concepts': 1}
    b.texts['D1'] = 'spectroscopy'
    ok, bad = am.validate([_act('add_keyword','spectroscopy',[eid], .5)], b)
    assert not ok and bad[0]['reason'] == 'precision_not_for_add'


def test_precision_runner_weekly_and_pending_reports(world, monkeypatch):
    """FakeRunner 결과의 정밀도 편수를 저장·주간 메일·운영 보고에서 잃으면 실패한다."""
    import weekly_profile_changes as changes
    b = _precision_world(world)
    monkeypatch.setattr(am, 'build_brief', lambda *args, **kwargs: b)
    actions = [_act('add_exclude', 'MRI', ['Q1','Q2','Q3']),
               _act('set_weight', 'robot manipulation', ['Q1','Q2'], .6)]
    result = am.run_profile(world, 'p', FakeRunner({'actions':actions}, {'reviews':[], 'actions':actions}))
    assert result['status'] == 'applied'
    lines, _ = am.pending_report(world, 'p')
    assert any('제외어 추가: MRI' in ln and '정밀도 근거(엉뚱한 후보 3편)' in ln for ln in lines)
    assert any('robot manipulation 1 → 0.6' in ln and '정밀도 근거(단독 적중 표본 2편)' in ln for ln in lines)
    summary = changes._agent_summary(world, 'p', _day(1), (datetime.now(timezone.utc)+timedelta(seconds=1)).isoformat())
    assert [(a['basis'],a['evidence_count']) for a in summary['applied']] == [('precision',3),('precision',2)]
    assert digest._reason_groups(summary['applied'])[0][1] == '정밀도 근거(엉뚱한 후보 3편)'


@pytest.mark.parametrize("catch_up", [False, True])
@pytest.mark.parametrize("broken", [False, True])
def test_weekly_sync_precedes_scout_and_management(tmp_path, monkeypatch, catch_up, broken):
    """동기화를 정찰·주간 관리 뒤로 옮기거나 수집 예외로 주간 관리를 중단하면 실패한다."""
    import external_scout
    import httpx
    events = []

    async def sync(db, client):
        assert db == tmp_path / "weekly.db" and isinstance(client, httpx.AsyncClient)
        events.append("sync")
        if broken:
            raise RuntimeError("fake sync failure")
        return Counter({"valid": 1})

    monkeypatch.setattr(fl, "sync", sync)
    monkeypatch.setattr(am, "catch_up_targets", lambda db: ["p"])
    monkeypatch.setattr(external_scout, "run_weekly", lambda *a, **k: events.append("scout") or {})
    monkeypatch.setattr(am, "run_week", lambda *a, **k: events.append("week") or [])
    assert am.main(["--db", str(tmp_path / "weekly.db")] + (["--catch-up"] if catch_up else [])) == 0
    assert events == ["sync", "scout", "week"]


def test_brief_only_never_syncs_even_with_catch_up(tmp_path, monkeypatch):
    """브리프만 출력하는 읽기 경로에서 반응 수집·정찰·주간 실행을 호출하면 실패한다."""
    def refuse(*a, **k):
        pytest.fail("brief-only called a mutating path")
    monkeypatch.setattr(fl, "sync", refuse)
    monkeypatch.setattr(am, "catch_up_targets", refuse)
    monkeypatch.setattr(am, "run_week", refuse)
    monkeypatch.setattr(am, "build_brief", lambda *a: None)
    assert am.main(["--db", str(tmp_path / "absent.db"), "--brief-only", "--catch-up", "--profile", "p"]) == 0


@pytest.mark.parametrize('weight,why', [(.3, None), (0, 'bad_weight'), (-0.2, 'bad_weight'), ('0.3', 'bad_weight'),
                                        (float('inf'), 'bad_weight'), (float('nan'), 'bad_weight')])
def test_out_of_range_weight_is_clamped_not_rejected(world, weight, why):
    """2026-10-20 사용자 결정: 10/19 비전 4건·로봇 1건이 정밀도 근거와 검토 승인을 받고도 0.3(하한 0.35)이라 버려졌다.
    이 테스트가 무엇을 망가뜨리면 실패하는가: 범위 밖 양수를 다시 거절로 되돌리거나, 잘라 적용하면서 제안값·조정 사실을 기록과 사유에서
    지우거나, 0 이하·문자열·무한대·NaN(내린다가 아닌 다른 뜻일 수 있는 값)까지 잘라 받아들이거나, 잘린 뒤의 정밀도 근거 검사를 건너뛰면 실패한다."""
    b = _precision_world(world)
    ok, bad = am.validate([_act('set_weight', 'robot manipulation', ['Q1', 'Q2'], weight, reason='분야 밖 단독 적중')], b)
    if why:
        assert not ok and bad[0]['reason'] == why
        return
    assert not bad and ok[0]['weight'] == am.WEIGHT_MIN and ok[0]['weight_proposed'] == 0.3
    assert ok[0]['basis'] == 'precision' and ok[0]['evidence_count'] == 2
    assert "제안값 0.3은 허용 범위 0.35~2.0 밖이라 0.35로 조정" in ok[0]['reason']
    ok, bad = am.validate([_act('set_weight', 'robot manipulation', ['Q1'], .3)], _precision_world(world))
    assert not ok and bad[0]['reason'] == 'precision_too_few_papers'          # 잘라도 근거 규칙은 그대로
    ok, bad = am.validate([_act('set_weight', 'robot manipulation', ['Q1', 'Q2'], .4)], _precision_world(world))
    assert ok and 'weight_proposed' not in ok[0] and '조정' not in ok[0]['reason']   # 범위 안 값은 손대지 않는다


def test_weight_range_is_written_for_both_models():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 제안·검토 프롬프트의 set_weight 항목에서 허용 범위를 다시 빼면 실패한다
    (10/19 두 모델이 같은 지시문을 읽어 0.3 을 서로 못 걸렀다)."""
    from pathlib import Path
    for name in ("agent_propose_v1.md", "agent_judge_v1.md"):
        line = next(l for l in (Path(__file__).parent / "prompts" / name).read_text().splitlines() if l.startswith("- set_weight:"))
        assert f"{am.WEIGHT_MIN}~{am.WEIGHT_MAX}" in line, name

