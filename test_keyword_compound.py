"""② 키워드 매처 match-v4(2026-12-23, §298) — 약어 표기, 묶음 키워드("VLA + pruning"), 서로를 품는 두 표기."""

from __future__ import annotations

import asyncio
import sqlite3
from collections import Counter

import pytest

import agent_maintenance as am
import profile_scoring as ps
import research_profile as rp
import run_profile_scan as rps
import s2_delta
import scan_search
from test_run_profile_scan import _seed_summary, _setup_profile, _spy_searches

VLA = "vision-language-action"


def _paper(title, abstract="", day="2026-12-20", key="2612.00001"):
    return {"title": title, "abstract": abstract, "published": f"{day}T00:00:00Z", "arxiv_id": key}


def _profile(*core, weights=None):
    return {"core_topics": list(core), "core_weights": weights or {}, "target_domain": [], "exclude": []}


def _hits(paper, *core):
    return ps.score_paper(paper, _profile(*core))["core_hits"]


@pytest.mark.parametrize("title, abstract, expected", [
    ("RelVerify", "Detecting VLA execution failures on a real robot.", True),          # 약어만 쓴 논문 — 그전엔 VLA 계층에 못 들었다
    ("Do VLAs listen?", "We probe language grounding in manipulation.", True),          # 약어의 복수
    ("Vision--Language--Action models", "", True),
    ("HI in dwarf galaxies", "Deep VLA observations of neutral hydrogen.", False),     # 전파 망원경
    ("Valance bands", "Robot arms in VLAB rooms", False),                               # 낱말 경계
])
def test_vla_abbreviation_is_the_same_keyword(title, abstract, expected):
    """약어 표기를 빼면 앞 두 줄이, 망원경을 가르는 동반어 검사를 빼면 넷째 줄이 실패한다."""
    assert (_hits(_paper(title, abstract), VLA) == [VLA]) is expected


def test_two_notations_count_as_one_concept():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 같은 말의 두 표기를 키워드로 다 넣었을 때 개념 둘로 세거나, 서로를 품는다고 둘 다 지우면 실패한다.
    비전 프로필의 'MVTec AD'·'MVTec-AD' 가 그렇게 서로를 지워 후보 80편이 적중을 잃었다."""
    text = _paper("Vision-language-action (VLA) policies", "robot manipulation")
    assert _hits(text, VLA, "VLA") == [VLA]
    assert _hits(text, "VLA", VLA) == ["VLA"]                                            # 앞에 적은 표기가 남는다
    assert ps.concept_key("VLA") == ps.concept_key(VLA)
    assert _hits(_paper("Results on MVTec AD"), "MVTec AD", "MVTec-AD") == ["MVTec AD"]
    # 한쪽만 품는 포함 관계는 종전대로 긴 쪽만 남는다.
    assert _hits(_paper("Micro defect detection"), "defect detection", "micro defect detection") == ["micro defect detection"]


@pytest.mark.parametrize("title, abstract, expected", [
    ("Structured pruning of VLA policies", "for robots", True),
    ("Vision-language-action models", "We study layer pruning.", True),                 # 전체 이름도 'VLA' 조각에 걸린다 · 순서 무관
    ("Structured pruning of LLMs", "for servers", False),                                # 맥락 없음
    ("A VLA policy", "for robots", False),                                               # 낱말 없음
])
def test_compound_needs_every_part(title, abstract, expected):
    """조각 하나만 있어도 걸리게 하면(OR) 뒤 두 줄이, 약어·전체 이름을 묶음 안에서 다르게 보면 둘째 줄이 실패한다."""
    assert (_hits(_paper(title, abstract), "VLA + pruning") == ["VLA + pruning"]) is expected


def test_compound_word_keeps_its_polysemy_guard():
    """묶음 안의 낱말이 다의어 검사를 안 타면 실패한다 — 행동 토큰을 벡터 양자화하는 논문이 경량화 논문으로 올라온다."""
    vq = _paper("Action tokenizers for VLA", "Residual vector quantization of robot actions.")
    light = _paper("Quantization for VLA", "Post-training 4-bit quantization runs the robot policy on a laptop.")
    assert _hits(vq, "VLA + quantization") == []
    assert _hits(light, "VLA + quantization") == ["VLA + quantization"]


def test_robot_policy_context_is_wide_only_inside_a_compound():
    """'robot policy' 를 혼자 쓸 때까지 계열 전체로 읽거나, 묶음에서 글자 그대로만 읽으면 실패한다."""
    wam = _paper("SmolWAM: a latent world-action model", "It runs on a Jetson Orin.")
    assert _hits(wam, "robot policy + Jetson") == ["robot policy + Jetson"]
    assert _hits(wam, "robot policy") == []
    assert _hits(_paper("Object detection", "It runs on a Jetson Orin."), "robot policy + Jetson") == []


def test_compound_adds_a_concept_and_lifts_the_paper_within_its_date_band():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 묶음이 걸렸다고 'vision-language-action' 적중을 지우면(개념 하나) 속도 논문이 하루 늦은
    일반 VLA 논문에 밀리고, 반대로 날짜 띠를 넘어 끌어올리면 오래된 논문이 앞선다."""
    prof = _profile(VLA, "VLA + pruning", weights={VLA: 1.84, "VLA + pruning": 1.84})
    fast = _paper("Pruning VLA policies", "robots", day="2026-12-19", key="fast")
    new = _paper("A VLA policy", "robots", day="2026-12-20", key="new")
    old = _paper("Old pruning of VLA policies", "robots", day="2026-12-10", key="old")
    ranked = ps.score_and_rank([new, old, fast], prof)["papers"]
    assert [p["arxiv_id"] for p in ranked] == ["fast", "new", "old"]
    assert ranked[0]["_score"]["core_hits"] == [VLA, "VLA + pruning"]
    # 같은 문구를 두 묶음이 세면 좁은 쪽만 남는다.
    assert _hits(_paper("Token pruning for VLA", "robots"), "VLA + pruning", "VLA + token pruning") == ["VLA + token pruning"]


def test_compounds_are_never_searched_but_abbreviations_are():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 묶음을 arXiv·S2 질의로 보내거나(그 문구를 쓴 논문은 없다), 약어를 검색에서 빼면(한 달 15편 누락) 실패한다."""
    core = [VLA, "VLA + pruning", "robot policy + Jetson", "world model"]
    assert scan_search._arxiv_query_from_core_topics(core) == f'all:{VLA} OR all:VLA OR all:"world model"'
    many = [f"topic {i}" for i in range(20)] + [f"VLA + word {i}" for i in range(20)]
    assert len(scan_search._arxiv_queries_from_core_topics(many)) == 1                   # 묶음은 질의 상한(20개)에도 안 센다
    weights = {k: 1.84 for k in core}
    assert s2_delta.keywords_for_s2({"core_topics": core, "core_weights": weights, "s2_seeds": []}) == [VLA, "world model"]
    assert s2_delta.keywords_for_s2({"core_topics": core, "core_weights": weights, "s2_seeds": [VLA, "VLA + pruning"]}) == [VLA]


def test_adding_a_compound_does_not_reset_the_arxiv_window(tmp_path, monkeypatch):
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 묶음을 arXiv 지문에 넣어 질의가 그대로인데 '키워드가 바뀌었다'고 과거를 다시 받거나, 관측 행이
    바뀐 채점 기준을 옛 지문으로 적으면 실패한다."""
    db = tmp_path / "t.db"
    _setup_profile(db)
    _seed_summary(monkeypatch, tmp_path, [])
    _spy_searches(monkeypatch)
    prof = rp.get_profile(db, "team_ai")
    asyncio.run(rps.scan_profile(db, "team_ai", None, max_pages=2))
    rp.create_profile(db, "team_ai", prof["name"], [*prof["core_topics"], "VLA + pruning"], target_domain=prof["target_domain"], exclude=prof["exclude"])
    asyncio.run(rps.scan_profile(db, "team_ai", None, max_pages=2))
    with sqlite3.connect(db) as con:
        prints = [r[0] for r in con.execute("SELECT topic_signature FROM search_runs WHERE source='arxiv' ORDER BY rowid")]
    assert prints[0] == prints[1] == rp.topic_signature(prof["core_topics"])


def test_profile_with_only_compounds_cannot_scan(tmp_path):
    """검색어가 하나도 없는 프로필이 빈 질의로 돌면 실패한다."""
    db = tmp_path / "t.db"
    rp.create_profile(db, "only", "묶음만", ["VLA + pruning"])
    with pytest.raises(ValueError, match="검색어를 만들 수 없음"):
        asyncio.run(rps.scan_profile(db, "only", None))


def _brief_for_add(*terms):
    text = "Pruning VLA policies: VLA safety for robots"
    data = {"profile": {"core": [{"term": VLA, "weight": 1.84, "origin": "user"}], "seeds": [], "exclude": [], "target_domain": []}}
    brief = am.Brief(data=data, texts={"R1": text}, reactions={"R1": Counter(more=1)}, keyword_ids={}, base_revision=1)
    actions = [{"op": "add_keyword", "term": t, "weight": 1.0, "evidence": ["R1"], "reason": "반응"} for t in terms]
    return am.validate(actions, brief)


def test_weekly_agent_cannot_invent_compounds_or_respell_vla():
    """주간 관리가 묶음을 지어내거나(순위만 올리는 말), 이미 잡는 'VLA …' 를 새 키워드로 더하면 실패한다."""
    ok, bad = _brief_for_add("VLA + safety", "VLA safety")
    assert ok == [] and [b["reason"] for b in bad] == ["compound_is_user_only", "narrower_than_core"]


def test_weekly_agent_cannot_exclude_an_abbreviation_or_seed_a_compound():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 핵심어의 약어(VLA)나 전체 이름을 제외어로 받아 그 분야 논문이 통째로 빠지거나, 순위 전용 묶음을
    검색 시드로 받으면 실패한다(2026-12-23 Codex 검토 — 둘 다 승인되고 있었다)."""
    def run(core, *actions):
        data = {"profile": {"core": [{"term": t, "weight": 1.5, "origin": "user"} for t in core], "seeds": [], "exclude": [], "target_domain": []}}
        texts = {"R1": "VLA policy for robots", "R2": "Vision-language-action robot manipulation with VLA"}
        brief = am.Brief(data=data, texts=texts, reactions={r: Counter(out=1) for r in texts}, keyword_ids={}, base_revision=1)
        ok, bad = am.validate([{"op": op, "term": t, "weight": None, "evidence": ["R1", "R2"], "reason": "반응"} for op, t in actions], brief)
        return [a["term"] for a in ok], [b["reason"] for b in bad]
    assert run([VLA], ("add_exclude", "VLA")) == ([], ["overlaps_core"])
    assert run(["VLA"], ("add_exclude", VLA)) == ([], ["overlaps_core"])
    assert run([VLA, "VLA + pruning"], ("add_seed", "VLA + pruning")) == ([], ["compound_is_user_only"])


def test_rank_policy_version_records_match_v4():
    """적중의 뜻이 바뀌었는데 정책 버전을 안 올리면 실패한다 — 관측·건강 점검이 두 뜻을 한 기준선에 섞는다."""
    assert "+match-v4+" in rp.RANK_POLICY_VERSION


def test_astronomy_vla_is_not_a_robot_policy_context():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 묶음의 넓은 맥락(robot policy → VLA 등)이 다의어 가드를 건너뛰어 전파 망원경 VLA 논문이 로봇 논문으로
    잡히거나(2026-12-23 Codex 검토), 가드를 맥락 전체에 걸어 world action model 처럼 가드가 없는 표현까지 막으면 실패한다."""
    core = ["vision-language-action", "VLA + pruning", "robot policy + pruning"]
    assert _hits(_paper("VLA pruning for radio astronomy"), *core) == []
    assert "robot policy + pruning" in _hits(_paper("Pruning a world action model"), *core)
    assert _hits(_paper("VLA pruning for robot manipulation"), "robot policy + pruning") == ["robot policy + pruning"]


def test_arxiv_term_cap_counts_abbreviations_too():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 키워드 20개로 자른 뒤 약어를 더해 질의 하나가 상한(20항)을 넘거나, 펴면서 키워드를 빠뜨리거나 겹치면 실패한다."""
    core = [VLA, *[f"topic{i}" for i in range(19)]]          # 키워드 20개, 약어를 펴면 21항
    queries = scan_search._arxiv_queries_from_core_topics(core)
    terms = [t for q in queries for t in q.split(" OR ")]
    assert max(len(q.split(" OR ")) for q in queries) <= scan_search.ARXIV_TERMS_PER_QUERY
    assert sorted(terms) == sorted([f"all:{VLA}", "all:VLA", *[f"all:topic{i}" for i in range(19)]])


def test_compound_seed_never_switches_s2_off():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 묶음뿐인 시드 목록을 "시드 있음"으로 보아 S2 질의가 0개가 되면 실패한다."""
    profile = {"core_topics": [VLA, "VLA + pruning"], "core_weights": {VLA: 1.5, "VLA + pruning": 1.5}, "s2_seeds": ["VLA + pruning"]}
    assert s2_delta.keywords_for_s2(profile) == [VLA]
