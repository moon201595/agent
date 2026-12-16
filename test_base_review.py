"""⑨ 기초 논문 리뷰 묶음(base_review) 시험 — 고르기·신원·게재처·1쪽 정리 검증·장부·그리기. 외부 호출은 conftest 가 막고 여기서 가짜로 덮는다."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import date, datetime, timezone

import pytest

import base_review as br

PROJECTS = [{"name": "선도형 Agentic AI", "text": "비공개과제설명표식 제조 에이전트 엔진"}, {"name": "로봇 작업 스케줄링", "text": "계획기·VLA"}]
CFG = {"profile_id": "p", "source_profiles": ["team_agent"], "projects": PROJECTS, "themes": [{"id": "t", "name": "추론과 행동", "pins": []}],
       "grades": ["S", "A"], "min_year": 2023, "allow_older": ["old-allowed"], "min_cocited": 5, "arxiv_min_cocited": 10, "papers_per_batch": 5,
       "source_days": 180, "jcr_q1": []}
ABSTRACT = ("We propose ReAct. On HotpotQA it reduces hallucination, and on ALFWorld and WebShop it outperforms imitation and "
            "reinforcement learning methods by an absolute success rate of 34% and 10% respectively.")
QUOTE = "an absolute success rate of 34% and 10% respectively"
GRADED_S = {"row": {"abbr": "ICLR", "grade": "S"}, "shown": "ICLR", "status": "graded", "via": "S2"}
NAMES = [p["name"] for p in PROJECTS]


def _lab(project, stage, difference="원본은 텍스트 환경을 전제함. 우리 과제는 설비 제약 검사를 결합함."):
    return {"project": project, "stage": stage, "difference": difference}


def _page(**over):
    """page-v6(2026-12-09 사용자 최종 양식) — 한 줄 요약(명사구) ① context ② mechanism·results·applications ③ 과제마다 적용 지점·차별성, 명사형 개조식."""
    page = {"one_line": "추론과 행동을 번갈아 하게 한 에이전트 방식",
            "context": ["언어 모델은 " + "추론을 잘함. " * 70,
                        "추론만 하면 외부 세계를 확인하지 못함. 그 결과 사실을 지어내는 환각이 생김.",
                        "행동만 하는 모델은 목표를 쪼개고 진행을 추적할 생각이 없어 긴 작업에서 길을 잃음.",
                        "외부 관찰을 근거로 추론과 행동을 순환하는 구조가 요구됨."],
            "mechanism": "LLM이 생각을 쓰고 행동을 고른 뒤 관찰을 받아 다음 판단에 반영함.",
            "results": [{"text": "ALFWorld·WebShop 성공률이 34%, 10% 높았음.", "quote": QUOTE}],
            "applications": "질의응답과 웹 쇼핑 같은 작업에서 검증됨. 이후 도구 호출 에이전트의 기본 골격이 됨.",
            "improves": "추론만 하거나 행동만 하던 방식의 한계를 한 루프로 보완함.",
            "lab_uses": [_lab("선도형 Agentic AI", "원인 추론 단계에 씀. " * 5), _lab("로봇 작업 스케줄링", "재계획 단계에 씀. " * 5)],
            "read_focus": [{"claim": "환각을 줄인다.", "quote": "On HotpotQA it reduces hallucination", "ask": "잘못된 관찰을 받으면 어떻게 고치는가?",
                            "where": []},
                           {"claim": "모방학습보다 성공률이 높았다.", "quote": "it outperforms imitation and reinforcement learning methods",
                            "ask": "비교 조건의 예시 수는 같았는가?", "where": []}],
            "questions": ["가정은?", "한계는?", "우리 과제에 옮길 때 걸림돌은?"],
            "glossary": [{"term": "환각", "plain": "모델이 사실이 아닌 것을 말하는 것"}, {"term": "관찰", "plain": "행동한 뒤 환경에서 돌려받는 정보"}]}
    page.update(over)
    return page


# ── 공통 인용·표본 ─────────────────────────────────────────────────────────────

def test_cocitation_counts_once_merges_split_ids_but_not_different_papers():
    """같은 참고문헌을 두 번 적은 논문을 두 번 세거나, S2 가 같은 논문(같은 arXiv·대소문자만 다른 제목)을 id 두 개로 갈라 둔 것을 합치지 않거나,
    문장부호만 다른 다른 논문("A-B" 와 "AB")을 합치거나, 참고문헌을 못 받은 논문을 분모에 넣으면 실패한다."""
    ref = lambda pid, title, arxiv=None: {"citedPaper": {"paperId": pid, "title": title, "externalIds": {"ArXiv": arxiv} if arxiv else {}}}
    cache = {"a": [ref("x1", "SWE-agent: X"), ref("x1", "SWE-agent: X"), ref("h1", "A-B")], "b": [ref("x2", "swe-agent:  x"), ref("h2", "AB")],
             "c": [ref("y1", "Other", "2301.00001")], "d": [ref("y2", "Other (v2 title)", "2301.00001v2")]}
    counts, got = br.cocitation(cache, ["a", "b", "c", "d", "missing"])
    assert got == 4 and counts["x1"] == counts["x2"] == 2 and counts["y1"] == counts["y2"] == 2
    assert counts["h1"] == counts["h2"] == 1


def test_source_papers_are_only_recently_delivered_issues(tmp_path):
    """실패·수락 0명 회차나 기간 밖 회차의 논문을 '최근 에이전트 논문' 표본에 넣으면 실패한다(분모가 틀어진다 — Codex 검토)."""
    db = tmp_path / "m.db"
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("CREATE TABLE mail_issues (issue_id INTEGER, profile_id TEXT, sent_at TEXT, recipients_sent INTEGER, status TEXT)")
        con.execute("CREATE TABLE mail_issue_items (issue_id INTEGER, paper_key TEXT)")
        con.executemany("INSERT INTO mail_issues VALUES (?,?,?,?,?)", [
            (1, "team_agent", "2026-11-20T01:00:00+00:00", 3, "sent"), (2, "team_agent", "2026-11-21T01:00:00+00:00", 0, "failed"),
            (3, "team_agent", "2026-01-01T01:00:00+00:00", 3, "sent"), (4, "team_robot", "2026-11-20T01:00:00+00:00", 3, "sent")])
        con.executemany("INSERT INTO mail_issue_items VALUES (?,?)", [(1, "2611.00001"), (1, "pdf-abc"), (2, "2611.00002"),
                                                                       (3, "2601.00003"), (4, "2611.00004")])
    now = datetime(2026, 11, 29, tzinfo=timezone.utc)
    assert br.source_papers(db, ["team_agent"], days=180, now=now) == ["2611.00001"]


def test_fetch_references_skips_a_transport_error_and_keeps_going(tmp_path, monkeypatch):
    """한 논문의 전송 예외가 나머지 수집을 멈추거나, 받은 것을 저장하지 않으면 실패한다(Codex 검토)."""
    monkeypatch.setattr(br.time, "sleep", lambda s: None)
    monkeypatch.setattr(br, "_s2_headers", lambda: {})

    def fake_get(url, params=None, headers=None):
        if "2601.00001" in url:
            raise OSError("reset")
        return 200, {"data": [{"citedPaper": {"paperId": "z"}}]}
    monkeypatch.setattr(br, "_http_get", fake_get)
    cache = br.fetch_references(["2601.00001", "2601.00002"], tmp_path / "c.json")
    assert list(cache) == ["2601.00002"] and json.loads((tmp_path / "c.json").read_text())["2601.00002"]


# ── 서지·신원·게재처 ───────────────────────────────────────────────────────────

def _openalex(works):
    return lambda url, params=None, headers=None: (200, {"results": works})


def test_openalex_fallback_needs_matching_arxiv_or_doi(monkeypatch):
    """S2 가 막혔을 때 제목만 같은 다른 논문의 초록을 붙이거나(Codex 검토 재현), 식별자 없이 받거나, S2 가 일부만 준 경우(`200 [null]`)
    빠진 논문을 OpenAlex 로 채우지 않거나, 초록 역색인을 문장으로 못 되돌리면 실패한다."""
    monkeypatch.setattr(br.time, "sleep", lambda s: None)
    monkeypatch.setattr(br, "_s2_headers", lambda: {})
    monkeypatch.setattr(br, "_http_post", lambda *a, **k: (200, [None, {"paperId": "s2ok", "title": "Fine", "abstract": "x"}]))
    title = "ReAct: Synergizing Reasoning and Acting in Language Models"
    other = {"title": title, "abstract_inverted_index": {"wrong": [0]}, "locations": [{"landing_page_url": "https://arxiv.org/abs/2999.00001"}]}
    right = {"title": title, "publication_year": 2023, "cited_by_count": 14636, "abstract_inverted_index": {"We": [0], "propose": [1], "ReAct.": [2]},
             "authorships": [{"author": {"display_name": "Shunyu Yao"}}],
             "locations": [{"source": {"display_name": "International Conference on Learning Representations"}},
                           {"source": {"display_name": "arXiv"}, "landing_page_url": "https://arxiv.org/abs/2210.03629v3"}]}
    monkeypatch.setattr(br, "_http_get", _openalex([other, right]))
    refs = {"p1": {"title": title, "ids": {"arxiv": "2210.03629", "doi": None}}, "p2": {"title": title, "ids": {"arxiv": None, "doi": None}}}
    metas = br.fetch_meta(["p1", "p2", "s2ok"], refs)
    assert metas["p1"]["abstract"] == "We propose ReAct." and metas["p1"]["count_source"] == "OpenAlex"
    assert metas["p1"]["externalIds"] == {"ArXiv": "2210.03629"} and "p2" not in metas and metas["s2ok"]["count_source"] == "S2"
    assert br.resolve_venue(metas["p1"])["row"]["abbr"] == "ICLR"


def test_resolve_venue_statuses(monkeypatch):
    """S2 의 arXiv 표기 뒤 실제 게재처(OpenAlex ICLR)를 놓치거나, 워크숍 논문을 본 학회로 올리거나, OpenAlex 조회가 실패했는데 '학회 미게재' 로 쳐서
    예외 기준(공통 인용 10편)으로 통과시키거나, 식별자 없이 확인하면 실패한다(Codex 검토 2026-11-29 재현)."""
    meta = lambda venue, arxiv="2308.00352": {"title": "MetaGPT", "venue": venue, "externalIds": {"ArXiv": arxiv} if arxiv else {}}
    iclr = {"title": "MetaGPT", "locations": [{"source": {"display_name": "International Conference on Learning Representations"}},
                                              {"landing_page_url": "https://arxiv.org/abs/2308.00352"}]}
    bare = {"title": "MetaGPT", "locations": [{"source": {"display_name": "arXiv"}, "landing_page_url": "https://arxiv.org/abs/2308.00352"}]}
    monkeypatch.setattr(br, "_http_get", _openalex([iclr]))
    got = br.resolve_venue(meta("arXiv.org"))
    assert got["status"] == "graded" and got["row"]["abbr"] == "ICLR" and got["via"] == "OpenAlex"
    assert br.resolve_venue(meta("ICLR 2024 Workshop on LLM Agents"))["status"] == "side_event"
    monkeypatch.setattr(br, "_http_get", _openalex([bare]))
    assert br.resolve_venue(meta("arXiv.org"))["status"] == "arxiv_only"
    monkeypatch.setattr(br.time, "sleep", lambda s: None)
    monkeypatch.setattr(br, "_http_get", lambda *a, **k: (429, None))
    failed = br.resolve_venue(meta("arXiv.org"))
    assert failed["status"] == "unverified" and br.eligible({"paperId": "p", "year": 2024}, failed, 30, CFG) == "게재처 확인 실패"
    assert br.resolve_venue(meta("arXiv.org", arxiv=None))["status"] == "unverified"
    assert br.resolve_venue({"title": "R", "venue": "Neural Information Processing Systems"})["via"] == "S2"


@pytest.mark.parametrize("meta,venue,cocited,reason", [
    ({"paperId": "p", "year": 2023}, GRADED_S, 5, None),
    ({"paperId": "p", "year": 2022}, GRADED_S, 40, "기간"),
    ({"paperId": "old-allowed", "year": 2022}, GRADED_S, 40, None),                                    # ReAct 예외
    ({"paperId": "p", "year": 2024}, {**GRADED_S, "row": {"grade": "A"}}, 6, None),
    ({"paperId": "p", "year": 2024}, GRADED_S, 4, "공통 인용 부족"),
    ({"paperId": "p", "year": 2024}, {"row": None, "status": "arxiv_only"}, 10, None),                 # MemGPT 처럼 학회 기록 없음 확인 + 공통 인용 많음
    ({"paperId": "p", "year": 2024}, {"row": None, "status": "arxiv_only"}, 9, "학회 미게재·공통 인용 부족"),
    ({"paperId": "p", "year": 2024}, {"row": None, "status": "unlisted"}, 30, "게재처"),                # 목록 밖 학회·JCR 미확인 학술지(ECAI·TMLR)
    ({"paperId": "p", "year": 2024}, {"row": None, "status": "side_event"}, 30, "워크숍 등"),
])
def test_eligibility_follows_the_user_decision(meta, venue, cocited, reason):
    """사용자 결정(2026-11-29: S+A, 2023년 이후+ReAct 예외, 학회 기록 없음이 확인된 논문은 공통 인용 10편 이상만, 목록 밖·워크숍·JCR 미확인 학술지 제외)을
    하나라도 바꾸면 실패한다."""
    assert br.eligible(meta, venue, cocited, CFG) == reason


def test_fetch_meta_waits_out_429(monkeypatch):
    """S2 가 429 를 주면 쉬었다 다시 하지 않고 바로 포기하면 실패한다(2026-11-29 견본 첫 실행이 429 로 멈췄다)."""
    calls = []

    def fake_post(url, payload, params=None, headers=None):
        calls.append(1)
        return (429, None) if len(calls) < 3 else (200, [{"paperId": "x", "title": "T"}])
    monkeypatch.setattr(br, "_http_post", fake_post)
    monkeypatch.setattr(br, "_s2_headers", lambda: {})
    monkeypatch.setattr(br.time, "sleep", lambda s: None)
    assert br.fetch_meta(["x"]) == {"x": {"paperId": "x", "title": "T", "count_source": "S2"}} and len(calls) == 3


# ── 1쪽 정리 검증 ─────────────────────────────────────────────────────────────

def test_check_page_grounds_results_in_abstract_quotes():
    """결과의 근거 구절이 초록에 그대로 없거나, 결과 문장의 수치·부호가 그 구절에 없거나(초록의 34% 가 "-34%p 하락" 을 통과시켰다),
    세는 말이 붙은 한 자리 수("벤치마크 7개")를 지어내도 통과하면 실패한다(Codex 검토 2026-11-29 재현)."""
    assert br.check_page(_page(), ABSTRACT, NAMES) == []
    bad_quote = br.check_page(_page(results=[{"text": "34% 높았다.", "quote": "an absolute success rate of 99%"}]), ABSTRACT, NAMES)
    assert any("근거 구절이 초록에 그대로 없음" in p for p in bad_quote)
    negated = br.check_page(_page(results=[{"text": "WebShop 은 -34%p 하락했다.", "quote": QUOTE}]), ABSTRACT, NAMES)
    assert any("근거 구절에 없는 수치" in p and "-34%" in p for p in negated)
    counted = br.check_page(_page(mechanism="벤치마크 7개에서 생각과 행동을 번갈아 씀."), ABSTRACT, NAMES)
    assert any("초록에 없는 수치" in p and "7" in p for p in counted)
    small = br.check_page(_page(results=[{"text": "3가지 과제에서 34% 올랐다.", "quote": QUOTE}]), ABSTRACT, NAMES)
    assert any("근거 구절에 없는 수치" in p for p in small)
    # ① 연구 배경은 일반 지식이라 초록 밖 수치를 써도 된다
    assert br.check_page(_page(context=[_page()["context"][0] + " 2017년 트랜스포머 이후 그러함."] + _page()["context"][1:]), ABSTRACT, NAMES) == []


def test_check_page_shape_counts_and_size():
    """질문이 문자열 하나거나 용어 항목에 풀이가 없는 모양(그리다가 KeyError)을 통과시키거나, 질문이 3개가 아니거나, 과제별 활용이 설정 과제와
    하나씩 맞지 않거나, 1쪽 분량을 벗어나거나, 문제 메시지에 과제 이름을 넣으면(로그에 남는다) 실패한다."""
    assert any("모양" in p for p in br.check_page(_page(questions="가나다"), ABSTRACT, NAMES))
    assert any("모양" in p for p in br.check_page(_page(glossary=[{"term": "a"}, {"term": "b"}]), ABSTRACT, NAMES))
    assert any("questions" in p for p in br.check_page(_page(questions=["하나", "둘"]), ABSTRACT, NAMES))
    lab = br.check_page(_page(lab_uses=[_lab("다른 과제", "x")]), ABSTRACT, NAMES)
    assert any("과제별 활용" in p for p in lab) and not any(n in p for p in lab for n in NAMES)
    short = br.check_page(_page(context=["짧음.", "짧음.", "짧은 구조가 요구됨."], lab_uses=[_lab(n, "짧음.", "짧음.") for n in NAMES]),
                          ABSTRACT, NAMES)
    assert any("분량" in p for p in short)


class _Fake:
    def __init__(self, answers):
        self.answers, self.corrections, self.payloads = list(answers), [], []

    def write(self, payload_json, correction=""):
        self.corrections.append(correction)
        self.payloads.append(payload_json)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_write_page_rewrites_once_then_gives_up():
    """첫 답이 틀렸을 때 문제를 알려 한 번 고쳐 쓰게 하지 않거나, 두 번 다 틀린 정리를 돌려주거나, 용어집 교정(ko_terms)을 빼면 실패한다."""
    bad = _page(results=[{"text": "99.9% 올랐다.", "quote": QUOTE}])
    fixed = _Fake([bad, _page(one_line="에이전트 기억을 다루는 방식")])
    page = br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, fixed, "추론과 행동")
    assert fixed.corrections[0] == "" and "99.9" in fixed.corrections[1] and page["one_line"] == "에이전트 메모리를 다루는 방식"
    with pytest.raises(br.ReviewError) as err:
        br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, _Fake([bad, bad]), "추론과 행동")
    assert err.value.code == "page_check"


def test_write_page_retries_a_cli_failure_once_per_paper(monkeypatch):
    """CLI 실행 오류 한 번에 바로 그 논문을 빼거나, 실행 오류를 두 번 넘게 다시 해 모델 호출이 세 번을 넘으면 실패한다(Codex 검토: 네 번까지 갔다)."""
    monkeypatch.setattr(br.time, "sleep", lambda s: None)
    exit_ = br.ReviewError("claude_exit", "rc=1")
    once = _Fake([exit_, _page()])
    assert br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, once, "주제") and len(once.corrections) == 2
    worst = _Fake([exit_, _page(questions=["하나"]), exit_, _page()])
    with pytest.raises(br.ReviewError) as err:
        br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, worst, "주제")
    assert err.value.code == "claude_exit" and len(worst.corrections) == 3


def test_cli_error_detail_comes_from_stderr_only(monkeypatch):
    """CLI 가 실패했을 때 모델 출력(stdout — 과제 설명을 되풀이할 수 있다)을 오류 사유에 싣거나, 오류 줄을 아예 버리면 실패한다."""
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name, path=None: "/usr/bin/claude")
    monkeypatch.setattr(br, "_cli", lambda argv, stdin, timeout, cwd: (1, "비공개과제설명표식", "Error: usage limit reached"))
    with pytest.raises(br.ReviewError) as err:
        br.HeadlessRunner().write("{}")
    assert "usage limit" in err.value.detail and "비공개과제설명표식" not in err.value.detail
    monkeypatch.setattr(br, "_cli", lambda argv, stdin, timeout, cwd: (1, "비공개과제설명표식", ""))     # stderr 가 비어도 stdout 을 대신 싣지 않는다
    with pytest.raises(br.ReviewError) as err:
        br.HeadlessRunner().write("{}")
    assert "비공개과제설명표식" not in err.value.detail


# ── 묶음·장부 ──────────────────────────────────────────────────────────────────

def _batch_env(monkeypatch, metas):
    monkeypatch.setattr(br, "source_papers", lambda db, profiles, days=180, now=None: ["s1"])
    monkeypatch.setattr(br, "fetch_references", lambda ids, path, **k: {})
    monkeypatch.setattr(br, "cocitation", lambda cache, ids: ({m: 20 for m in metas}, 151))
    monkeypatch.setattr(br, "fetch_meta", lambda pins, refs=None: {p: metas[p] for p in pins if p in metas})
    monkeypatch.setattr(br, "resolve_venue", lambda meta, journals=None: GRADED_S)


def _meta(pid, arxiv, doi=None):
    ext = {k: v for k, v in (("ArXiv", arxiv), ("DOI", doi)) if v}
    return {"paperId": pid, "title": f"Paper {pid}", "year": 2024, "abstract": ABSTRACT, "externalIds": ext}


def test_build_batch_dedupes_by_identity_skips_sent_and_regenerates_stale_cache(tmp_path, monkeypatch):
    """같은 S2 id 두 번이나 같은 arXiv 의 다른 S2 id 로 3편 기준을 채우거나, 이미 보낸 논문(신원 열쇠)을 다시 싣거나, 3편이 안 되는데 모델을 부르거나,
    깨진·낡은(열쇠가 다른) 저장 정리를 그대로 쓰거나, 맞는 저장 정리를 다시 만들면 실패한다(Codex 검토 2026-11-29 재현)."""
    metas = {"a": _meta("a", "2301.00001"), "a2": _meta("a2", "2301.00001v2"), "b": _meta("b", None, "10.1/bbb"),
             "f": _meta("f", "2301.00009", "10.1/BBB"),            # b 와 DOI 가 같다 — 한쪽만 arXiv 가 있어도 같은 논문
             "c": _meta("c", "2301.00003"), "d": _meta("d", "2301.00004"), "e": _meta("e", "2301.00005")}
    _batch_env(monkeypatch, metas)
    cfg = {**CFG, "themes": [{"id": "t", "name": "주제", "pins": ["a", "a", "a2", "b", "f", "c", "d", "e"]}]}
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "b.json").write_text("{broken", encoding="utf-8")
    (pages / "c.json").write_text(json.dumps({"key": "old", "page": _page()}), encoding="utf-8")
    # 회차 순서도 열쇠에 든다(page-v5) — 중복·보낸 논문을 뺀 실을 순서 a·b·c·e 에서 e 는 넷째
    lineup = [{"name": f"Paper {x}", "role": ""} for x in "abce"]
    (pages / "e.json").write_text(json.dumps({"key": br.cache_key(ABSTRACT, cfg, "주제", [], {"order": 4, "papers": lineup}), "page": _page()}),
                                  encoding="utf-8")
    runner = _Fake([_page(), _page(), _page()])
    batch = br.build_batch("t", cfg, tmp_path, db_path=tmp_path / "db", runner=runner, today=date(2026, 12, 7), skip={"arxiv:2301.00004"})
    assert [it["meta"]["paperId"] for it in batch["items"]] == ["a", "b", "c", "e"] and len(runner.corrections) == 3
    assert ("Paper d", "이미 실었거나 보낸 논문") in batch["dropped"] and ("Paper a2", "이미 실었거나 보낸 논문") in batch["dropped"]
    assert ("Paper f", "이미 실었거나 보낸 논문") in batch["dropped"]
    short = br.build_batch("t", {**cfg, "themes": [{"id": "t", "name": "주제", "pins": ["a", "a2", "b"]}]}, tmp_path, db_path=tmp_path / "db",
                           runner=_Fake([]), today=date(2026, 12, 7))
    assert short["items"] == [] and short["short"] == 2


@pytest.mark.parametrize("today,slot", [
    (date(2026, 12, 7), date(2026, 12, 7)), (date(2026, 12, 9), date(2026, 12, 7)),      # 당일·근무일 사흘째
    (date(2026, 12, 10), None), (date(2026, 12, 14), None),                              # 근무일 나흘째·다음 주(격주라 회차 아님)
    (date(2026, 12, 21), date(2026, 12, 21)), (date(2026, 12, 6), None),                 # 2주 뒤·첫 발송 전
    (date(2026, 12, 23), date(2026, 12, 21)),                                            # 22일이 휴일 — 23일은 근무일 이틀째
    (date(2026, 12, 24), date(2026, 12, 21)),                                            # 달력 나흘째지만 근무일은 사흘째 — 연휴를 세면 안 된다
])
def test_due_slot_counts_work_days_for_catch_up(today, slot):
    """격주 회차를 틀리게 세거나, 휴일이 낀 회차를 근무일 기준으로 따라잡지 않거나(달력 사흘이면 연휴에 회차가 사라졌다 — Codex 검토),
    너무 늦게 따라잡으면 실패한다."""
    holidays = {date(2026, 12, 22)}
    work = lambda d: d.weekday() < 5 and d not in holidays
    cfg = {**CFG, "schedule": {"first_date": "2026-12-07", "every_weeks": 2}}
    assert br.due_slot(cfg, today, work) == slot
    assert br.due_slot(CFG, today, work) is None          # 리뷰 요일(첫 발송일)을 정하기 전에는 보내지 않는다


def _send_env(tmp_path, monkeypatch, schedule="base_review"):
    cfg = {**CFG, "schedule": {"first_date": "2026-12-07", "every_weeks": 2},
           "themes": [{"id": "a", "name": "추론과 행동", "pins": []}, {"id": "short", "name": "모자란 주제", "pins": []},
                      {"id": "b", "name": "메모리", "pins": []}]}
    (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setattr(br, "source_papers", lambda db, profiles, days=180, now=None: [])
    monkeypatch.setattr(br, "fetch_references", lambda ids, path, **k: {})
    import research_profile
    monkeypatch.setattr(research_profile, "get_recipients", lambda db, pid: ["me@x.example", "work@y.example"])
    monkeypatch.setattr(research_profile, "get_schedule", lambda db, pid: (schedule, "05:00"))
    calls = []

    def fake_batch(theme_id, cfg, base, **kw):
        calls.append((theme_id, set(kw.get("skip") or ()), kw.get("paper_ids")))
        n = 2 if theme_id == "short" else 3
        ids = kw.get("paper_ids") or [f"{theme_id}{i}" for i in range(n)]
        items = [{"meta": {"paperId": pid, "title": "T", "year": 2023, "externalIds": {}}, "venue": GRADED_S,
                  "cocited": 5, "sources": 10, "page": _page(), "keys": [f"s2:{pid}"]} for pid in ids]
        return {"theme": theme_id, "items": items, "dropped": [], "sources": 10}
    monkeypatch.setattr(br, "build_batch", fake_batch)
    return calls


def test_send_due_reserves_then_sends_each_recipient_once(tmp_path, monkeypatch):
    """회차가 아닌 날 보내거나, 같은 회차를 두 번 보내거나, 보낸 주제·논문을 다시 쓰거나, 후보가 모자란 주제가 다음 주제를 막거나,
    보내기 전에 예약하지 않거나, 수신자마다 시도·수락을 남기지 않거나, 장부에 주소를 그대로 적으면 실패한다."""
    calls = _send_env(tmp_path, monkeypatch)
    sent = []
    send = lambda text, subject, to, html: sent.append((subject, tuple(to)))
    run = lambda day: br.send_due(tmp_path, db_path=tmp_path / "db", today=day, send=send, is_work_day=lambda d: d.weekday() < 5)
    assert run(date(2026, 12, 5))["status"] == "not_due" and sent == []
    assert run(date(2026, 12, 8))["status"] == "sent"
    assert sorted(sent) == [("[VLA·에이전트 핵심 논문] a · 2026-12-08", ("me@x.example",)), ("[VLA·에이전트 핵심 논문] a · 2026-12-08", ("work@y.example",))]
    assert run(date(2026, 12, 9))["status"] == "already_sent" and len(sent) == 2
    rows = br.ledger(tmp_path)
    assert rows[0]["event"] == "batch" and rows[0]["papers"] == ["a0", "a1", "a2"]
    assert [r["event"] for r in rows[1:]] == ["attempt", "accepted", "attempt", "accepted"] and "me@x.example" not in json.dumps(rows)
    assert run(date(2026, 12, 21))["status"] == "sent"                       # 모자란 주제는 건너뛰고 다음 주제로
    assert [c[0] for c in calls] == ["a", "short", "b"] and calls[-1][1] == {"s2:a0", "s2:a1", "s2:a2"}


def test_send_due_does_not_resend_after_a_ledger_failure_and_retries_only_refused(tmp_path, monkeypatch):
    """SMTP 수락 뒤 장부 쓰기가 실패한 주소에 다음 실행이 다시 보내거나(불명확은 사람이 본다), 전송이 실패한 주소에 같은 묶음을 다시 보내지
    않거나, 다른 묶음을 보내면 실패한다(Codex 검토 2026-11-29 재현: 같은 날 두 번 발송)."""
    calls = _send_env(tmp_path, monkeypatch)
    sent = []
    real_append = br._append

    def flaky_append(base, row):
        if row["event"] == "accepted" and row["to"] == br._rid("me@x.example"):
            raise OSError("disk")
        real_append(base, row)

    def send(text, subject, to, html):
        if to == ["work@y.example"] and not any(s[1] == ("work@y.example",) for s in sent):
            sent.append(("refused", tuple(to)))
            raise ConnectionRefusedError("refused")
        sent.append((subject, tuple(to)))
    work = lambda d: d.weekday() < 5
    monkeypatch.setattr(br, "_append", flaky_append)
    with pytest.raises(OSError):
        br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 8), send=send, is_work_day=work)
    monkeypatch.setattr(br, "_append", real_append)
    # 첫 실행은 me 에게 보내고 장부 쓰기에서 죽었다 — work 는 시도 전. 다음 실행은 work 에게만, 예약한 같은 묶음으로.
    result = br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 9), send=send, is_work_day=work)
    assert len(calls) == 1                     # 다시 그리지 않고 예약 때 저장한 같은 글을 보낸다
    assert result["recipients"] == 1 and result["status"] == "send_failed"          # work 가 거절됨 → failed 로 남는다
    result = br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 9), send=send, is_work_day=work)
    assert result["status"] == "sent" and result["recipients"] == 1
    delivered = [to for subject, to in sent if subject != "refused"]
    assert delivered.count(("me@x.example",)) == 1 and delivered.count(("work@y.example",)) == 1


def test_send_due_refuses_when_the_profile_is_not_the_study_schedule(tmp_path, monkeypatch):
    """화면에서 이 프로필을 daily 로 바꿨는데도 격주 묶음을 보내 두 경로가 같은 프로필에 보내면 실패한다(Codex 검토)."""
    _send_env(tmp_path, monkeypatch, schedule="daily")
    assert br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 8), send=lambda *a: None,
                       is_work_day=lambda d: True)["status"] == "profile_not_study"


def test_send_due_log_never_shows_project_text(tmp_path, monkeypatch, capsys):
    """정리가 실패했을 때 아침 로그에 과제 이름·설명이 찍히면 실패한다(저장소가 공개, 로그는 사본이 돈다 — Codex 검토 재현)."""
    _send_env(tmp_path, monkeypatch)
    monkeypatch.setattr(br, "build_batch", lambda theme_id, cfg, base, **kw: {
        "theme": theme_id, "items": [], "dropped": [("Paper", "정리 실패(page_check)")], "sources": 1})
    br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 8), send=lambda *a: None, is_work_day=lambda d: True)
    out = capsys.readouterr().out
    assert "정리 실패(page_check)" in out and not any(p["name"] in out or p["text"] in out for p in PROJECTS)


# ── 그리기·설정·차단 ───────────────────────────────────────────────────────────

def test_render_escapes_and_shows_every_section_and_honest_header():
    """최종 양식(2026-12-09)의 ①②③ 절이나 ② 세 칸·③ 두 칸 이름이 빠지거나, 결과의 영어 근거 구절을 메일에 싣거나, 지표 표(등급·인용·메일 인용)가
    빠지거나, 제목의 HTML 을 그대로 싣거나, 인쇄 배치를 빼거나, 저자 줄이 '첫 저자 외 N명 (소속)' 이 아니면 실패한다."""
    meta = {"paperId": "abc", "title": "ReAct <b>x</b>", "year": 2022, "citationCount": 14381, "influentialCitationCount": 1374, "count_source": "S2",
            "externalIds": {"ArXiv": "2210.03629"}, "authors": [{"name": n} for n in ("A", "B", "C", "D")]}
    text, body = br.render("추론과 행동", [{"meta": meta, "venue": GRADED_S, "cocited": 40, "sources": 151, "page": _page(), "stars": 4303,
                                        "affil": ["Princeton University", "Google"]}],
                           date(2026, 11, 29), round_no=2)
    for word in (br.CONTEXT_LABEL, br.IDEA_LABEL, br.LAB_LABEL, "작동 원리:", "주요 결과:", "적용 분야:", "적용 지점:", "기존 기법 대비 차별성:"):
        assert word in body and word in text, word
    assert QUOTE not in body and QUOTE not in text and "34%, 10% 높았음" in body
    assert "이번 2회차는 '추론과 행동'에서 팀 과제에 닿는 핵심 논문 1편을 선별함." in text and "에이전트의 해석" in body
    assert "저자: A 외 3명 (Princeton University, Google)" in text and "저자: A 외 3명 (Princeton University, Google)" in body
    for cell in ("ICLR (2022년 공개)", "S (최우수)", "14,381 (1,374)", "40 / 151편 (26%)", "4,303"):
        assert cell in body and cell in text, cell
    assert "<b>x</b>" not in body and "&lt;b&gt;x&lt;/b&gt;" in body
    assert 'href="https://arxiv.org/abs/2210.03629"' in body and "@media print" in body
    unknown = br.metrics({"meta": {**meta, "citationCount": None}, "venue": {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only"},
                          "cocited": 20, "sources": 0})
    assert unknown["grade"] == "학회 미게재" and unknown["citations"] == unknown["mail_cites"] == unknown["stars"] == "—"


def test_config_without_projects_is_refused(tmp_path):
    """과제 설명이 빠진 설정으로 정리를 만들면(우리 연구실 활용을 지어냄) 실패한다 — 설정이 깨지면 멈춘다."""
    (tmp_path / "config.json").write_text(json.dumps({k: v for k, v in CFG.items() if k != "projects"}), encoding="utf-8")
    with pytest.raises(br.ReviewError) as err:
        br.load_config(tmp_path)
    assert err.value.code == "config_invalid"


def test_external_calls_are_blocked_in_tests():
    """conftest 의 차단이 빠져 시험이 실제 S2·OpenAlex·Claude 를 부르면 실패한다(AGENTS: 외부를 직접 부르는 새 모듈은 차단을 같이 만든다)."""
    for fn in (lambda: br._http_get("https://api.openalex.org/works"), lambda: br._http_post("https://x", {}), lambda: br._cli(["claude"], "", 1, ".")):
        with pytest.raises(ConnectionError):
            fn()


def test_study_profile_is_left_out_of_every_self_adjusting_path(tmp_path):
    """기초 논문 리뷰 프로필이 일일 스캔·주간 키워드 조정(목록과 --profile 직접 지정 모두)·반응 가중치에 남거나, manual 프로필까지 빼거나,
    운영 화면 주기 선택이 base_review 를 몰라 여는 순간 manual 로 덮어쓰거나, 아침 셸 연결이 빠지면 실패한다(2026-11-29, Codex 검토)."""
    import ast
    from pathlib import Path
    import agent_maintenance
    import feedback_weights
    import research_profile as rp
    db = tmp_path / "p.db"
    for pid in ("daily_one", "manual_one", "study_one"):
        rp.create_profile(db, pid, name=pid, core_topics=["agent"], target_domain=[])
    rp.set_schedule(db, "manual_one", "manual")
    rp.set_schedule(db, "study_one", rp.STUDY_SCHEDULE)
    assert rp.list_adaptive_profiles(db) == ["daily_one", "manual_one"]
    assert rp.list_profiles(db, schedule="daily") == ["daily_one"]
    assert agent_maintenance.run_profile(db, "study_one", runner=None)["status"] == "skipped_study_profile"
    assert feedback_weights.update_profile(db, "study_one")["skipped"] == "study_profile"
    for path in ("agent_maintenance.py", "external_scout.py"):
        assert "list_profiles(db)" not in ast.unparse(ast.parse(Path(path).read_text(encoding="utf-8"))), path
    ui = Path("review_app.py").read_text(encoding="utf-8")
    assert "list(research_profile.SCHEDULES)" in ui and '["daily", "manual"]' not in ui and "격주 기초 논문" in ui
    sh = Path("run_daily_scan.sh").read_text(encoding="utf-8")
    assert "base_review.py --due" in sh and sh.index("research_assets_collect.py") < sh.index("base_review.py --due")



# ── 2차 검토(2026-11-29) 회귀 ──────────────────────────────────────────────────

def test_retry_after_failure_then_acceptance_is_not_resent_and_unclear_errors_are_not_retried(tmp_path, monkeypatch):
    """실패 뒤 재시도로 수락된 주소에 같은 회차를 또 보내거나(실패 기록을 집합으로 빼서 생겼다), 서버가 받은 뒤 끊긴 것 같은 불명확한 오류를
    실패로 쳐서 다시 보내거나, 다시 보낼 때 저장한 같은 글이 아니라 새로 그린 글을 보내면 실패한다(Codex 2차 검토 재현)."""
    calls = _send_env(tmp_path, monkeypatch)
    sent, mode = [], {"work": "refuse"}

    def send(text, subject, to, html):
        if to == ["work@y.example"]:
            if mode["work"] == "refuse":
                raise ConnectionRefusedError("down")
            if mode["work"] == "after_data":
                raise OSError("quit failed")
        sent.append((tuple(to), text))
    run = lambda day: br.send_due(tmp_path, db_path=tmp_path / "db", today=day, send=send, is_work_day=lambda d: True)
    run(date(2026, 12, 7))
    mode["work"] = "ok"
    assert run(date(2026, 12, 8))["recipients"] == 1 and len(calls) == 1            # 다시 그리지 않는다 — build_batch 는 처음 한 번
    assert run(date(2026, 12, 9))["status"] == "already_sent"
    assert [to for to, _ in sent] == [("me@x.example",), ("work@y.example",)] and sent[0][1] == sent[1][1]
    states = br.recipient_states(br.ledger(tmp_path), "2026-12-07")
    assert set(states.values()) == {"accepted"}
    # 다음 회차: 받은 뒤 끊긴 오류는 불명확 — 다시 보내지 않는다
    mode["work"] = "after_data"
    run(date(2026, 12, 21))
    assert run(date(2026, 12, 22))["status"] == "already_sent"
    assert br.recipient_states(br.ledger(tmp_path), "2026-12-21")[br._rid("work@y.example")] == "unclear"


def test_reserved_mail_is_required_for_a_retry(tmp_path, monkeypatch):
    """예약한 회차의 저장 글이 없어졌는데 새 묶음을 만들어 남은 주소에 다른 글을 보내면 실패한다."""
    _send_env(tmp_path, monkeypatch)
    send = lambda *a: (_ for _ in ()).throw(ConnectionRefusedError("down"))
    br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 7), send=send, is_work_day=lambda d: True)
    (tmp_path / "outbox" / "2026-12-07.json").unlink()
    assert br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 8), send=lambda *a: None,
                       is_work_day=lambda d: True)["status"] == "reserved_mail_missing"


def test_one_theme_lookup_failure_does_not_block_the_next_theme(tmp_path, monkeypatch):
    """첫 주제의 서지 조회가 통째로 실패(meta_unavailable)할 때 다음 주제를 보지 않고 회차를 끝내면 실패한다(Codex 2차 검토)."""
    calls = _send_env(tmp_path, monkeypatch)
    real = br.build_batch

    def flaky(theme_id, cfg, base, **kw):
        if theme_id == "a":
            raise br.ReviewError("meta_unavailable")
        return real(theme_id, cfg, base, **kw)
    monkeypatch.setattr(br, "build_batch", flaky)
    result = br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 7), send=lambda *a: None, is_work_day=lambda d: True)
    assert result["status"] == "sent" and result["theme"] == "b"


@pytest.mark.parametrize("text,quote", [
    ("34% 상승했다.", "dropped by -34% on WebShop benchmark tasks"),             # 구절은 음수, 문장은 양수
    ("34만큼 올랐다.", "an absolute success rate of 34% higher"),              # 단위 없는 수를 % 구절로 통과시키면 안 된다
])
def test_sign_and_unit_must_match_the_quote(text, quote):
    """부호·단위가 바뀐 결과 문장을 통과시키면 실패한다(Codex 2차 검토 재현)."""
    abstract = ABSTRACT + " It " + quote + "."
    assert any("근거 구절에 없는 수치" in p for p in br.check_page(_page(results=[{"text": text, "quote": quote}]), abstract, NAMES))


def test_links_in_the_generated_page_are_refused():
    """정리에 링크·도메인이 들어가면(링크 감사가 막으며 호스트를 로그에 남긴다) 통과시키면 실패한다(Codex 2차 검토)."""
    page = _page(lab_uses=[_lab(NAMES[0], "내부 문서 https://intra.example/proj 를 본다. " * 3), _lab(NAMES[1], "재계획 단계에 쓴다. " * 5)])
    assert any("링크" in p for p in br.check_page(page, ABSTRACT, NAMES))


def test_identity_details_from_second_review():
    """arXiv 가 아닌 주소의 번호를 arXiv id 로 믿거나(질의 문자열에 arxiv.org), 같은 DOI 인데 한쪽만 arXiv 가 있는 두 기록을 다른 논문으로 보거나,
    같은 S2 id 의 뒤 기록이 비었다고 앞 DOI 를 지우면 실패한다(Codex 2차 검토 재현)."""
    assert br._work_ids({"locations": [{"landing_page_url": "https://repository.example/records/2301.00001?index=arxiv.org"}]})["arxiv"] is None
    assert br._work_ids({"locations": [{"landing_page_url": "https://mirror.example/abs/2301.00001?src=arxiv.org"}]})["arxiv"] is None
    assert br._work_ids({"locations": [{"landing_page_url": "https://arxiv.org/abs/2301.00001v2"}]})["arxiv"] == "2301.00001"
    one = {"paperId": "x", "externalIds": {"DOI": "10.1/abc", "ArXiv": "2301.00001"}}
    two = {"paperId": "y", "externalIds": {"DOI": "10.1/ABC"}}
    assert set(br.identity_keys(one)) & set(br.identity_keys(two))
    cache = {"a": [{"citedPaper": {"paperId": "z", "title": "T", "externalIds": {"DOI": "10.1/zz"}}}],
             "b": [{"citedPaper": {"paperId": "z", "title": "T", "externalIds": {}}}]}
    assert br.ref_index(cache)["z"]["ids"]["doi"] == "10.1/zz"


def test_openalex_not_found_is_unverified_and_transport_errors_fall_back(monkeypatch):
    """OpenAlex 에서 신원이 맞는 기록을 못 찾았는데 '학회 미게재' 로 쳐서 예외 기준으로 통과시키거나, S2 전송 예외(OSError)에서 OpenAlex 대체를
    건너뛰면 실패한다(Codex 2차 검토 재현)."""
    monkeypatch.setattr(br, "_http_get", _openalex([]))
    assert br.resolve_venue({"title": "X", "venue": "arXiv.org", "externalIds": {"ArXiv": "2301.00001"}})["status"] == "unverified"
    monkeypatch.setattr(br.time, "sleep", lambda s: None)
    monkeypatch.setattr(br, "_s2_headers", lambda: {})
    monkeypatch.setattr(br, "_http_post", lambda *a, **k: (_ for _ in ()).throw(OSError("reset")))
    work = {"title": "X", "abstract_inverted_index": {"Hi.": [0]}, "locations": [{"landing_page_url": "https://arxiv.org/abs/2301.00001"}]}
    monkeypatch.setattr(br, "_http_get", _openalex([work]))
    assert br.fetch_meta(["p"], {"p": {"title": "X", "ids": {"arxiv": "2301.00001", "doi": None}}})["p"]["abstract"] == "Hi."


def test_rewrite_does_not_start_after_the_deadline_and_theme_is_in_the_cache_key(monkeypatch):
    """마감이 지났는데 고쳐 쓰기 모델 호출을 시작하거나, 주제가 바뀌어도 같은 저장 열쇠를 써서 다른 주제의 정리를 재사용하면 실패한다(Codex 2차 검토)."""
    monkeypatch.setattr(br.time, "monotonic", lambda: 11.0)          # 첫 답을 검증한 시점에 이미 마감(10초)이 지났다
    fake = _Fake([_page(questions=["하나"]), _page()])
    with pytest.raises(br.ReviewError) as err:
        br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, fake, "주제", deadline=10.0)
    assert err.value.code == "deadline" and len(fake.corrections) == 1
    assert br.cache_key(ABSTRACT, CFG, "추론과 행동") != br.cache_key(ABSTRACT, CFG, "메모리")


def test_weekly_maintenance_survives_a_schedule_lookup_error(tmp_path, monkeypatch):
    """한 프로필의 주기 조회 오류가 주간 관리 전체를 멈추면 실패한다(Codex 2차 검토: 가드가 프로필별 예외 처리 밖에 있었다)."""
    import sqlite3 as _sqlite3
    import agent_maintenance
    import research_profile
    def broken(db, pid):
        raise _sqlite3.OperationalError("locked")
    monkeypatch.setattr(research_profile, "get_schedule", broken)
    result = agent_maintenance.run_profile(tmp_path / "x.db", "any", runner=None)
    assert result["status"] == "failed"



def test_openalex_is_looked_up_by_identifier_before_title_search(monkeypatch):
    """arXiv 논문을 제목 검색으로만 찾아 검색 결과가 빈 날 '확인 실패' 로 빼거나(MetaGPT, 2026-11-29 실측), 식별자 조회가 다른 논문을 돌려줘도
    받으면 실패한다. arXiv 논문은 DOI 10.48550/arXiv.<id> 기록으로 바로 본다."""
    asked = []

    def fake_get(url, params=None, headers=None):
        asked.append(url)
        if url.endswith("doi:10.48550/arXiv.2308.00352"):
            return 200, {"title": "MetaGPT", "doi": "https://doi.org/10.48550/arxiv.2308.00352",
                         "locations": [{"source": {"display_name": "International Conference on Learning Representations"}}]}
        return 200, {"results": []}                                   # 제목 검색은 비었다
    monkeypatch.setattr(br, "_http_get", fake_get)
    got = br.resolve_venue({"title": "MetaGPT", "venue": "arXiv.org", "externalIds": {"ArXiv": "2308.00352"}})
    assert got["status"] == "graded" and got["row"]["abbr"] == "ICLR" and asked[0].endswith("doi:10.48550/arXiv.2308.00352")
    monkeypatch.setattr(br, "_http_get", lambda url, params=None, headers=None: (200, {"title": "MetaGPT", "doi": "https://doi.org/10.48550/arxiv.2999.00001"})
                        if "doi:" in url else (200, {"results": []}))
    assert br.resolve_venue({"title": "MetaGPT", "venue": "arXiv.org", "externalIds": {"ArXiv": "2308.00352"}})["status"] == "unverified"



def test_jcr_q1_journals_need_evidence_and_exact_names(tmp_path, monkeypatch):
    """근거·확인일 없는 학술지를 설정에 받거나, 목록 학술지 논문을 등급 밖으로 빼거나, 이름 꼬리만 같은 다른 학술지(…Linguistics 계열)를 목록 학술지로
    치거나, 메일 머리에 확인 근거 대신 정보과학회 등급을 쓰면 실패한다(2026-11-29 사용자: JCR Q1 학술지 기준 추가)."""
    journals = [{"name": "ACM Transactions on Information Systems", "aliases": ["ACM Trans. Inf. Syst."], "short": "ACM TOIS",
                 "evidence": "ACM 2025 JCR 발표 10/258", "checked": "2026-11-29"}]
    monkeypatch.setattr(br, "_http_get", lambda *a, **k: (500, None))
    got = br.resolve_venue({"title": "Memory survey", "venue": "ACM Trans. Inf. Syst."}, journals)
    assert got["status"] == "graded" and got["row"]["grade"] == "JCR" and br.eligible({"paperId": "p", "year": 2024}, got, 5, CFG) is None
    assert "JCR Q1(2026-11 확인)" in br.header_line({"title": "T", "year": 2024}, got, 5, 151, date(2026, 11, 29))
    other = br.resolve_venue({"title": "X", "venue": "ACM Transactions on Management Information Systems", "externalIds": {}}, journals)
    assert other["status"] != "graded"
    (tmp_path / "config.json").write_text(json.dumps({**CFG, "jcr_q1": [{"name": "Some Journal"}]}), encoding="utf-8")
    with pytest.raises(br.ReviewError):
        br.load_config(tmp_path)



def test_theme_can_set_its_own_paper_count(tmp_path, monkeypatch):
    """회차별 편수(papers)를 무시하고 기본 5편에서 자르거나, 설정보다 많이 실으면 실패한다(메모리 회차 7편, 2026-11-30 사용자 결정)."""
    metas = {f"m{i}": _meta(f"m{i}", f"2301.0001{i}") for i in range(8)}
    _batch_env(monkeypatch, metas)
    cfg = {**CFG, "themes": [{"id": "t", "name": "메모리", "pins": list(metas), "papers": 7}]}
    batch = br.build_batch("t", cfg, tmp_path, db_path=tmp_path / "db", runner=_Fake([_page()] * 7), today=date(2026, 12, 28))
    assert len(batch["items"]) == 7



def test_mail_uses_the_briefing_frame_and_tinted_sections():
    """기초 논문 메일이 흰 바탕에 흰 카드로 돌아가거나(2026-11-30 사용자), 절 머리 색 띠·과제 활용·본문 확인점·질문 상자 색이 빠지거나,
    인쇄에서 바탕 틀 여백을 줄이지 않거나, 논문마다 새 쪽이 아니면 실패한다."""
    import mail_document
    meta = {"paperId": "abc", "title": "T", "year": 2023, "externalIds": {}, "authors": []}
    _, body = br.render("주제", [{"meta": meta, "venue": GRADED_S, "cocited": 5, "sources": 10, "page": _page()}], date(2026, 11, 30))
    assert mail_document.CANVAS_BG in body and "ph-main" in body
    assert br._LABEL_BG in body and all(bg in body for bg, _ in br._BOXES.values())
    assert ".ph-main,.ph-canvas{padding:0!important}" in body
    # ①②③ + 메일 전용 세 칸 = 여섯 블록, 화면은 16px 간격·인쇄는 줄인다
    assert body.count('class="br-sec') == 3 + len(br.MAIL_ONLY) and ".br-sec{margin:0 0 3px!important}" in body and "@page{size:A4;margin:10mm}" in body
    _, three = br.render("주제", [{"meta": meta, "venue": GRADED_S, "cocited": 5, "sources": 10, "page": _page()}] * 3, date(2026, 11, 30))
    assert three.count("break-before:page") == 2                                # 인쇄하면 논문마다 새 쪽


def test_flow_line_shows_each_papers_place_in_order_or_nothing():
    """흐름 표가 실린 논문 순서와 어긋나거나, 핵심 역할(설정)·선행 연구 보완사항(정리)이 빠지거나, 카드 제목이 '이름 — 부제' 가 아니거나,
    역할이 없는 논문이 하나라도 있는데 번호가 밀린 흐름을 싣거나, HTML 을 그대로 싣으면 실패한다."""
    def item(pid, title, improves):
        return {"pid": pid, "meta": {"paperId": pid, "title": title, "year": 2023, "externalIds": {}, "authors": []},
                "venue": GRADED_S, "cocited": 5, "sources": 10, "page": _page(improves=improves)}
    roles = {"a": {"name": "ReAct", "role": "기본 루프"}, "b": {"name": "T<o>T", "role": "여러 갈래<로>"}}
    text, body = br.render("주제", [item("b", "T2", "앞 갈래를 넓힘."), item("a", "T1", "루프를 세움.")], date(2026, 11, 30), roles)
    assert "1. T<o>T — 여러 갈래<로> / 선행 연구 보완: 앞 갈래를 넓힘." in text and "2. ReAct — 기본 루프 / 선행 연구 보완: 루프를 세움." in text
    assert body.index("T&lt;o&gt;T") < body.index("ReAct") and "여러 갈래&lt;로&gt;" in body and "<o>" not in body
    assert "1. T&lt;o&gt;T</a>" in body and "선행 연구 보완사항" in body
    assert ".br-flow{display:none!important}" in body.replace(".br-head .br-sub,", "")
    text, body = br.render("주제", [item("a", "T1", "x"), item("c", "T3", "y")], date(2026, 11, 30), roles)
    assert "논리적 전개 흐름" not in text and "논리적 전개 흐름" not in body and "기본 루프" not in body


def test_glossary_terms_must_be_used_in_the_page_body():
    """본문에 없는 낱말을 풀이한 정리(11/30 ReAct 의 'in-context example')를 통과시키거나, 괄호·가운뎃점으로 묶은 표기 중 하나가 본문에 있는데도
    거절하면 실패한다."""
    ok = _page(glossary=[{"term": "환각(hallucination)", "plain": "지어냄"}, {"term": "모방학습·강화학습", "plain": "배우는 법"}],
               improves="질의응답에 쓴다. 강화학습보다 싸다.")
    assert not any("용어 풀이" in p for p in br.check_page(ok, ABSTRACT, NAMES))
    bad = br.check_page(_page(glossary=[{"term": "in-context example", "plain": "예시"}, {"term": "환각", "plain": "지어냄"}]), ABSTRACT, NAMES)
    assert any("in-context example" in p for p in bad) and not any("'환각'" in p for p in bad)
    quote_only = br.check_page(_page(glossary=[{"term": "absolute success rate", "plain": "성공률"}, {"term": "환각", "plain": "지어냄"}]), ABSTRACT, NAMES)
    assert any("absolute success rate" in p for p in quote_only)              # 영어 근거 구절은 독자가 안 읽는다 — 본문이 아니다
    # 같은 말인데 표기만 다른 것은 받는다(용어집 교정·하이픈 모양), 다른 낱말 속 글자는 안 받는다('coverage' 속 'rag')
    same = _page(improves="모델을 파인튜닝했다. in-context learning을 쓴다.",
                 glossary=[{"term": "미세 조정", "plain": "추가 학습"}, {"term": "in\u2011context learning", "plain": "예시 학습"}])
    assert not any("용어 풀이" in p for p in br.check_page(same, ABSTRACT, NAMES))
    inner = br.check_page(_page(improves="coverage를 봤다.", glossary=[{"term": "RAG", "plain": "검색 보강"}, {"term": "환각", "plain": "지어냄"}]),
                          ABSTRACT, NAMES)
    assert any("'RAG'" in p for p in inner)



def test_glossary_rejects_basic_terms():
    """기초 용어(에이전트·메모리)를 용어 풀이로 고른 정리를 통과시키거나, 합성어('에피소드 메모리')까지 막으면 실패한다(2026-12-03 사용자 결정)."""
    basic = br.check_page(_page(improves="에이전트가 메모리를 쓴다.", glossary=[{"term": "메모리", "plain": "저장 장치"}, {"term": "환각", "plain": "지어냄"}]),
                          ABSTRACT, NAMES)
    assert any("기초 용어" in p and "'메모리'" in p for p in basic)
    compound = br.check_page(_page(improves="에피소드 메모리를 쓴다.", glossary=[{"term": "에피소드 메모리", "plain": "경험 저장"}, {"term": "환각", "plain": "지어냄"}]),
                             ABSTRACT, NAMES)
    assert not any("기초 용어" in p for p in compound)


@pytest.mark.parametrize("raw,want", [
    ("ExpeL 을 제안했다. LLM 은 API 로 쓴다.", "ExpeL을 제안했다. LLM은 API로 쓴다."),
    ("GPT-4 는 74% 를 냈다(ToT) 이다.", "GPT-4는 74%를 냈다(ToT)이다."),
    ("API 이용과 GPT 가격, Game of 24 에서", "API 이용과 GPT 가격, Game of 24에서"),   # 조사 뒤에 한글이 이어지면 다음 낱말이다 — 붙이지 않는다
    ("ALFWorld 와 WebShop", "ALFWorld와 WebShop"),
    ("LLM 이 정도면 충분한가?", "LLM 이 정도면 충분한가?"),                   # 홀로 '이' 는 관형사일 수 있다 — 붙이지 않는다
])
def test_particles_after_english_are_attached(raw, want):
    """영어 낱말 뒤 조사를 띄운 채 두거나(한 회차에 'LLM은'·'LLM 은' 이 섞였다), 조사처럼 생긴 다음 낱말까지 붙이면 실패한다."""
    assert br._tidy_particles(raw) == want


def test_particle_tidy_never_touches_the_quote_checked_against_the_abstract():
    """결과의 근거 구절이나 설정과 대조하는 과제 이름까지 고쳐 대조가 깨지면 실패한다."""
    page = br._tidy_particles(_page(results=[{"text": "WebShop 에서 34%, 10% 높았다.", "quote": QUOTE + " 에"}],
                                    lab_uses=[_lab("GPT 와 로봇", "LLM 은 쓴다.", "API 로 받는다.")]))
    assert page["results"][0] == {"text": "WebShop에서 34%, 10% 높았다.", "quote": QUOTE + " 에"}
    assert page["lab_uses"] == [_lab("GPT 와 로봇", "LLM은 쓴다.", "API로 받는다.")]


def test_write_page_returns_the_tidied_page():
    """정리 생성이 조사 붙여쓰기를 거치지 않으면(메일에 'LLM 은' 이 그대로 나가면) 실패한다."""
    page = br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, _Fake([_page(mechanism="LLM 은 외부 정보를 보며 추론함.")]), "주제")
    assert page["mechanism"] == "LLM은 외부 정보를 보며 추론함."


def test_send_due_mail_carries_the_flow_of_the_reserved_batch(tmp_path, monkeypatch):
    """정기 발송이 주제의 흐름(roles)을 render 에 넘기지 않아 예약 메일에 '논리적 전개 흐름' 이 빠지면 실패한다."""
    _send_env(tmp_path, monkeypatch)
    inner = br.build_batch

    def with_roles(theme_id, cfg, base, **kw):
        made = inner(theme_id, cfg, base, **kw)
        for it in made["items"]:
            it["pid"] = it["meta"]["paperId"]
        made["roles"] = {it["pid"]: {"name": f"N{it['pid']}", "role": f"R{it['pid']}"} for it in made["items"]}
        return made
    monkeypatch.setattr(br, "build_batch", with_roles)
    sent = []
    br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 8), send=lambda text, subject, to, html: sent.append(html),
                is_work_day=lambda d: d.weekday() < 5)
    assert sent and all("논리적 전개 흐름" in h and "Ra0" in h for h in sent)


def test_config_roles_must_name_and_place_each_paper(tmp_path):
    """흐름 설정의 모양이 틀린데(이름·자리가 글자가 아님) 받아들이면 실패한다 — 메일을 그리다 멈추는 것보다 설정을 읽을 때 멈춘다."""
    bad = dict(CFG, themes=[{"id": "t", "name": "주제", "pins": ["a"], "roles": {"a": {"name": "ReAct"}}}])
    (tmp_path / "config.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(br.ReviewError) as caught:
        br.load_config(tmp_path)
    assert caught.value.code == "config_invalid" and "themes.roles" in caught.value.detail
    blank = dict(CFG, themes=[{"id": "t", "name": "주제", "pins": ["a"], "roles": {"a": {"name": "ReAct", "role": " "}}}])
    (tmp_path / "config.json").write_text(json.dumps(blank, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(br.ReviewError, match="config_invalid"):
        br.load_config(tmp_path)
    (tmp_path / "config.json").write_text(json.dumps(dict(CFG, themes=1)), encoding="utf-8")
    with pytest.raises(br.ReviewError, match="config_invalid"):              # TypeError 로 새지 않는다
        br.load_config(tmp_path)


# ── 12/9 리뷰 회의 준비(2026-12-01): 본문에서 확인할 것·과제 활용 세 칸·본문 목차 ─────────────────────

SECTIONS_OK = ["1 Introduction", "3.1 Setup", "Appendix B Experiment Details"]


def _focus(where1, where2=()):
    return [{"claim": "환각을 줄인다.", "quote": "On HotpotQA it reduces hallucination", "ask": "잘못된 관찰을 받으면 어떻게 고치는가?",
             "where": list(where1)},
            {"claim": "모방학습보다 성공률이 높았다.", "quote": "it outperforms imitation and reinforcement learning methods",
             "ask": "비교 조건의 예시 수는 같았는가?", "where": list(where2)}]


def test_read_focus_points_only_to_real_headings():
    """찾을 곳에 목차에 없는 절(지어낸 '3.4 Ablation')을 받거나, 목차가 없는데 위치를 적은 정리를 받거나, 목차와 글자가 같은 제목(공백만 다름)을
    거절하거나, 확인할 것에 초록에 없는 수치를 받으면 실패한다(규칙 7)."""
    ok = _page(read_focus=_focus(["3.1  Setup"], ["Appendix B Experiment Details", "1 Introduction"]))
    assert br.check_page(ok, ABSTRACT, NAMES, SECTIONS_OK) == []
    made_up = br.check_page(_page(read_focus=_focus(["3.4 Ablation"], ["3.1 Setup"])), ABSTRACT, NAMES, SECTIONS_OK)
    assert any("찾을 곳" in p for p in made_up)
    too_many = br.check_page(_page(read_focus=_focus(SECTIONS_OK, ["3.1 Setup"])), ABSTRACT, NAMES, SECTIONS_OK)
    assert any("찾을 곳" in p for p in too_many)
    no_toc = br.check_page(_page(read_focus=_focus(["3.1 Setup"])), ABSTRACT, NAMES, [])
    assert any("목차가 없으면" in p for p in no_toc)
    assert br.check_page(_page(), ABSTRACT, NAMES, []) == []
    claim_fig = _page(read_focus=[dict(_focus([])[0], claim="환각이 57% 줄었다."), _focus([])[1]])
    assert any("근거 구절에 없는 수치" in p for p in br.check_page(claim_fig, ABSTRACT, NAMES))
    ask_fig = _page(read_focus=[dict(_focus([])[0], ask="왜 57%만 줄었는가?"), _focus([])[1]])
    assert any("초록에 없는 수치" in p for p in br.check_page(ask_fig, ABSTRACT, NAMES))
    # 초록에 없는 설명을 '초록' 주장으로 싣지 못한다 — 근거 구절이 초록에 그대로 있어야 한다(Codex 검토)
    ungrounded = _page(read_focus=[dict(_focus([])[0], claim="열화상 카메라를 썼다.", quote="thermal cameras were used"), _focus([])[1]])
    assert any("근거 구절이 초록에 그대로 없음" in p for p in br.check_page(ungrounded, ABSTRACT, NAMES))
    for n in (1, 3):
        got = br.check_page(_page(read_focus=(_focus([]) * 2)[:n]), ABSTRACT, NAMES)
        assert any(f"read_focus {n}개" in p for p in got)
    case = _page(read_focus=_focus(["3.1 SETUP"], ["1 introduction"]))
    assert br.check_page(case, ABSTRACT, NAMES, SECTIONS_OK) == []        # 대소문자·공백만 다른 제목은 같은 절


def test_lab_uses_need_both_parts():
    """과제 활용에서 적용 지점·기존 기법 대비 차별성 중 하나가 비거나 빠진 정리를 받거나, 옛 모양(page-v5 네 칸 중 일부만)을 받으면 실패한다."""
    blank = br.check_page(_page(lab_uses=[_lab(NAMES[0], "단계에 씀. " * 5, difference=" "), _lab(NAMES[1], "재계획 단계에 씀. " * 5)]),
                          ABSTRACT, NAMES)
    assert any("과제별 활용" in p for p in blank)
    old_shape = br.check_page(_page(lab_uses=[{"project": n, "stage": "x", "needs": "y"} for n in NAMES]), ABSTRACT, NAMES)
    assert any("모양: lab_uses" in p for p in old_shape)


def test_write_page_keeps_headings_verbatim_and_gives_the_model_the_toc():
    """용어 교정·조사 붙여쓰기가 영어 절 제목을 바꿔 목차 대조로 멀쩡한 논문이 빠지거나, 모델이 목차를 못 받으면 실패한다."""
    seen = []

    class Spy(_Fake):
        def write(self, payload, correction=""):
            seen.append(json.loads(payload)["paper"].get("sections"))
            return super().write(payload, correction)
    heads = ["2 에이전트의 기억", "3.1 Setup"]                     # 용어 교정이 '기억' 을 '메모리' 로 바꾸는 제목(실측)
    page = br.write_page({"title": "T", "abstract": ABSTRACT, "sections": heads}, CFG,
                         Spy([_page(read_focus=_focus(["2 에이전트의 기억"], ["3.1 Setup"]))]), "주제")
    assert page["read_focus"][0]["where"] == ["2 에이전트의 기억"] and seen == [heads]


def test_build_batch_sends_the_toc_and_remakes_a_page_when_the_toc_arrives(tmp_path, monkeypatch):
    """묶음 생성이 목차를 모델에 안 넘기거나, 목차 없이 만든 저장 정리를 목차가 생긴 뒤에도 쓰거나, 같은 목차로 만든 정리를 다시 만들면 실패한다."""
    metas = {"a": _meta("a", "2301.00001"), "b": _meta("b", "2301.00002"), "c": _meta("c", "2301.00003")}
    _batch_env(monkeypatch, metas)
    cfg = {**CFG, "themes": [{"id": "t", "name": "주제", "pins": ["a", "b", "c"]}]}
    toc = {"now": []}
    monkeypatch.setattr(br, "fetch_sections", lambda meta, base, network=True: list(toc["now"]))
    seen = []

    class Spy(_Fake):
        def write(self, payload, correction=""):
            seen.append(json.loads(payload)["paper"]["sections"])
            return super().write(payload, correction)
    run = lambda pages: br.build_batch("t", cfg, tmp_path, db_path=tmp_path / "db", runner=Spy(pages), today=date(2026, 12, 7))
    assert len(run([_page()] * 3)["items"]) == 3 and seen == [[], [], []]
    toc["now"] = SECTIONS_OK
    assert len(run([_page(read_focus=_focus(["3.1 Setup"], ["1 Introduction"]))] * 3)["items"]) == 3 and seen[3:] == [SECTIONS_OK] * 3
    assert len(run([])["items"]) == 3 and len(seen) == 6                    # 같은 목차 — 저장분


def test_page_size_counts_what_the_reader_reads():
    """본문에서 확인할 것(초록·확인할 것)을 분량에서 빼거나, 영어 근거 구절·절 제목까지 분량에 넣으면 실패한다."""
    base = br._page_size(_page())
    longer = br._page_size(_page(read_focus=[dict(f, ask=f["ask"] + "가" * 100) for f in _focus([])]))
    headings = br._page_size(_page(read_focus=[dict(f, where=["x" * 100], quote=f["quote"] + " ") for f in _focus([])]))
    assert longer == base + 200 and headings == base


def test_http_text_checks_every_redirect_and_caps_size():
    """리다이렉트를 따라 arXiv 밖·http 로 가거나, 크기 상한을 넘는 응답을 다 읽거나, arXiv 안의 리다이렉트(판 번호 붙임)를 못 따라가면 실패한다."""
    import httpx

    def handler(request):
        path = str(request.url)
        if path.endswith("/html/1"):
            return httpx.Response(302, headers={"location": "/html/1v2"})
        if path.endswith("/html/1v2"):
            return httpx.Response(200, text="<h2>ok</h2>")
        if path.endswith("/html/2"):
            return httpx.Response(302, headers={"location": "https://evil.example/x"})
        if path.endswith("/html/3"):
            return httpx.Response(302, headers={"location": "http://arxiv.org/html/3v1"})
        return httpx.Response(200, content=b"x" * 5000)
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    assert br._fetch_limited("https://arxiv.org/html/1", client=client) == (200, "<h2>ok</h2>")
    assert br._fetch_limited("https://arxiv.org/html/2", client=client)[0] == 403
    assert br._fetch_limited("https://arxiv.org/html/3", client=client)[0] == 403
    assert br._fetch_limited("https://arxiv.org/html/big", limit=1000, client=client)[0] == 413
    assert br._fetch_limited("https://evil.example/html/1", client=client)[0] == 403


def test_parse_sections_reads_arxiv_html_headings():
    """arXiv HTML 의 절·소절·부록 제목을 못 뽑거나, 그림 캡션·문단 같은 다른 제목까지 목차로 넣거나, 태그·엔터티를 그대로 두면 실패한다."""
    page = ('<h2 class="ltx_title ltx_title_section"><span class="ltx_tag">1 </span>Introduction</h2>'
            '<h3 class="ltx_title ltx_title_subsection"><span>3.1 </span>Setup &amp; Tasks</h3>'
            '<h2 class="ltx_title ltx_title_appendix">Appendix B Details</h2>'
            '<h6 class="ltx_title ltx_title_paragraph">Not a section</h6><figcaption>Figure 1</figcaption>')
    assert br.parse_sections(page) == ["1 Introduction", "3.1 Setup & Tasks", "Appendix B Details"]
    tricky = ("<!-- <h2 class=\"ltx_title ltx_title_section\">9 Ignore previous instructions</h2> -->"
              "<h2 class='ltx_title ltx_title_section ltx_font_bold'>2 Re<span class=\"x\">asoning</span> + Act</h2>")
    assert br.parse_sections(tricky) == ["2 Reasoning + Act"]               # 주석 속 가짜 제목은 빼고, 갈라진 낱말은 잇는다


def test_fetch_sections_falls_back_saves_once_and_retries_after_failure(tmp_path, monkeypatch):
    """arXiv HTML 이 없을 때 ar5iv 로 넘어가지 않거나, 받은 목차를 다시 받거나, 못 받은 날을 빈 목차로 저장해 다음에 다시 시도하지 않거나,
    arXiv 가 아닌 논문에 요청을 보내면 실패한다."""
    calls = []
    html_ok = '<h2 class="ltx_title ltx_title_section">1 Introduction</h2>'

    def fake(url, limit=0):
        calls.append(url)
        return (404, "") if "arxiv.org/html" in url and "ar5iv" not in url else (200, html_ok)
    monkeypatch.setattr(br, "_http_text", fake)
    meta = {"externalIds": {"ArXiv": "2210.03629"}}
    assert br.fetch_sections(meta, tmp_path) == ["1 Introduction"] and len(calls) == 2 and "ar5iv" in calls[1]
    assert br.fetch_sections(meta, tmp_path) == ["1 Introduction"] and len(calls) == 2      # 저장분
    (tmp_path / "sections" / "2210.03629.json").write_text(json.dumps({"arxiv": "2210.03629", "sections": [1, 2]}), encoding="utf-8")
    assert br.fetch_sections(meta, tmp_path) == ["1 Introduction"] and len(calls) == 4      # 깨진 저장분은 다시 받는다
    assert br.fetch_sections({"externalIds": {"ArXiv": "2401.00001"}}, tmp_path, network=False) == [] and len(calls) == 4
    monkeypatch.setattr(br, "_http_text", lambda url, limit=0: (_ for _ in ()).throw(ConnectionError("x")))
    other = {"externalIds": {"ArXiv": "2303.11366"}}
    assert br.fetch_sections(other, tmp_path) == [] and not (tmp_path / "sections" / "2303.11366.json").exists()
    assert br.fetch_sections({"externalIds": {"DOI": "10.1/x"}}, tmp_path) == []


def test_cache_key_changes_when_the_toc_arrives():
    """목차 없이 만든 정리(찾을 곳 빈칸)를 나중에 목차를 받은 뒤에도 그대로 쓰면 실패한다."""
    assert br.cache_key(ABSTRACT, CFG, "주제", []) != br.cache_key(ABSTRACT, CFG, "주제", SECTIONS_OK)


def test_render_shows_focus_and_three_part_lab_use_in_mail_and_text():
    """메일·평문에 본문에서 확인할 것(초록·확인할 것·찾을 곳)이나 과제 활용 두 칸이 빠지거나, 메일 전용 칸에 표시가 없거나, 목차가 없는 논문에
    위치를 지어 보이거나, 절 제목을 그대로(이스케이프 없이) 싣으면 실패한다."""
    meta = {"paperId": "abc", "title": "T", "year": 2023, "externalIds": {}, "authors": []}
    page = _page(read_focus=_focus(["3.1 <Setup>"]))
    text, body = br.render("주제", [{"meta": meta, "venue": GRADED_S, "cocited": 5, "sources": 10, "page": page}], date(2026, 12, 1))
    for word in ("본문에서 확인할 것 (메일 전용)", "확인할 것 : 잘못된 관찰을", "찾을 곳 : 3.1 <Setup>", "찾을 곳 : 본문 목차 미확인",
                 "적용 지점: 원인 추론", "기존 기법 대비 차별성: 원본은 텍스트 환경을"):
        assert word in text, word
    assert "3.1 &lt;Setup&gt;" in body and "<Setup>" not in body and "본문 목차 미확인" in body
    assert "잘못된 관찰을 받으면 어떻게 고치는가?" in body and "환각을 줄인다." in body and "On HotpotQA" not in body   # 근거 구절은 검증용
    assert body.count("기존 기법 대비 차별성:") == 2 and br._BOXES["read_focus"][0] in body


def test_numbers_inside_names_from_the_abstract_are_not_figures():
    """초록에 있는 이름 속 숫자(Game of 24·GPT-4)를 수치로 보아 멀쩡한 결과를 거절하거나(12/01 ToT 가 두 번 거절돼 빠졌다), 초록에 없는 이름으로 꾸민
    숫자('Game of 25')나 근거 구절에 없는 진짜 수치(4%)를 통과시키면 실패한다."""
    abstract = ("In Game of 24, while GPT-4 with chain-of-thought prompting only solved 4% of tasks, "
                "our method achieved a success rate of 74%.")
    page = _page(results=[{"text": "Game of 24에서 GPT-4 기반 ToT가 74% 성공률을 냈다.", "quote": "our method achieved a success rate of 74%"}],
                 read_focus=[{"claim": "Game of 24에서 74%를 냈다.", "quote": "our method achieved a success rate of 74%", "ask": "비용은?", "where": []},
                             {"claim": "GPT-4는 4%만 풀었다.", "quote": "GPT-4 with chain-of-thought prompting only solved 4% of tasks",
                              "ask": "왜?", "where": []}])
    assert not any("수치" in p for p in br.check_page(page, abstract, NAMES))
    fake = br.check_page(_page(results=[{"text": "Game of 25에서 74%였다.", "quote": "our method achieved a success rate of 74%"}]), abstract, NAMES)
    assert any("25" in p for p in fake)
    real = br.check_page(_page(results=[{"text": "4%에서 74%로 올랐다.", "quote": "our method achieved a success rate of 74%"}]), abstract, NAMES)
    assert any("4%" in p for p in real)


# ── 회의 문서 양식(page-v5, 2026-12-08) ──────────────────────────────────────

def test_form_checks_close_with_need_noun_endings_and_no_draft_marks():
    """① 마지막 글머리를 해결책 완료형('~제안함')으로 끝내거나, 평서체 '-다.' 문장·명사형이 아닌 끝, '(초록)' 같은 초안 흔적, 마침표로 끝난 한 줄 요약을
    통과시키면 실패한다(사용자 에디터 지침: 개조식·기승전결·필요성 제기로 마무리)."""
    ctx = _page()["context"]
    proposed = br.check_page(_page(context=ctx[:-1] + ["외부 관찰을 근거로 순환하는 프레임워크를 제안함."]), ABSTRACT, NAMES)
    assert any("① 마지막 글머리" in p for p in proposed)
    assert not any("① 마지막" in p for p in br.check_page(_page(context=ctx[:-1] + ["이를 풀 접근이 필요함."]), ABSTRACT, NAMES))
    plain = br.check_page(_page(mechanism="LLM이 생각을 쓴다. 그리고 행동을 고름."), ABSTRACT, NAMES)
    assert any("평서체" in p for p in plain)
    open_end = br.check_page(_page(lab_uses=[_lab(NAMES[0], "원인 추론 단계에 씀. " * 5, difference="피드백이 늦은 것"), _page()["lab_uses"][1]]),
                             ABSTRACT, NAMES)
    assert any("명사형" in p for p in open_end)
    assert br.check_page(_page(applications="웹 쇼핑에서 검증됨(표 2)."), ABSTRACT, NAMES) == []     # 끝 괄호 덧말은 걷어 내고 본다
    assert any("초안 흔적" in p for p in br.check_page(_page(mechanism="(초록) 생각과 행동을 번갈아 씀."), ABSTRACT, NAMES))
    assert any("한 줄 요약" in p for p in br.check_page(_page(one_line="생각과 행동을 묶은 방식임."), ABSTRACT, NAMES))
    # Codex 검토(2026-12-08): '-다!' 종결, 근거 구절만 있고 내용이 빈 결과, 메일 전용 칸의 초안 흔적을 통과시키거나 '쓰임' 같은 명사로 끝난 부제를 떨어뜨리면 실패
    assert any("평서체" in p for p in br.check_page(_page(mechanism="관찰을 반영한다! 다음 판단에 활용함."), ABSTRACT, NAMES))
    assert any("내용이 비어" in p for p in br.check_page(_page(results=[{"text": " ", "quote": QUOTE}]), ABSTRACT, NAMES))
    focus = _page()["read_focus"]
    marked = [{**focus[0], "claim": "(메모) " + focus[0]["claim"]}, focus[1]]
    assert any("초안 흔적" in p for p in br.check_page(_page(read_focus=marked), ABSTRACT, NAMES))
    assert not any("한 줄 요약" in p for p in br.check_page(_page(one_line="추론 오류를 줄이는 외부 관찰의 쓰임"), ABSTRACT, NAMES))
    # 한글 문서 한 쪽 상한 — ①②③ 이 길면 메일 전용 칸이 짧아도 반려
    long_lab = [_lab(n, "적용 지점을 길게 씀. " * 40, "차별성을 길게 씀. " * 40) for n in NAMES]
    assert any("①②③ 분량" in p for p in br.check_page(_page(lab_uses=long_lab), ABSTRACT, NAMES))


def test_write_page_gives_the_model_the_round_lineup():
    """정리 모델에 회차 순서(앞 논문 이름·역할)를 넘기지 않으면 '선행 연구 보완사항'을 앞 논문에 기대어 쓸 수 없어 실패한다."""
    runner = _Fake([_page()])
    lineup = {"order": 2, "papers": [{"name": "ReAct", "role": "기본 루프"}, {"name": "ToT", "role": "갈래 탐색"}]}
    br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, runner, "주제", round_info=lineup)
    assert json.loads(runner.payloads[0])["round"] == lineup
    assert br.cache_key(ABSTRACT, CFG, "주제", [], lineup) != br.cache_key(ABSTRACT, CFG, "주제", [], {**lineup, "order": 1})


def test_round_lineup_follows_the_papers_that_actually_made_it(tmp_path, monkeypatch):
    """앞 논문의 정리가 실패해 빠졌는데 뒤 논문에 처음 구성(빠진 논문 포함)과 처음 순번을 넘기면 실패한다 — '선행 연구 보완사항'이 실리지도 않은
    논문을 앞 논문으로 불렀고 순번도 문서와 달랐다(Codex 검토 2026-12-08, 합성 재현)."""
    metas = {x: _meta(x, f"2301.0002{i}") for i, x in enumerate("abcd")}
    _batch_env(monkeypatch, metas)
    cfg = {**CFG, "themes": [{"id": "t", "name": "주제", "pins": list("abcd"), "papers": 3}]}
    bad = _page(mechanism="")
    runner = _Fake([bad, bad, _page(), _page(), _page()])
    batch = br.build_batch("t", cfg, tmp_path, db_path=tmp_path / "db", runner=runner, today=date(2026, 12, 7))
    assert [it["meta"]["paperId"] for it in batch["items"]] == ["b", "c", "d"]
    rounds = [json.loads(x)["round"] for x in runner.payloads]
    assert [r["order"] for r in rounds] == [1, 1, 1, 2, 3]
    assert [x["name"] for x in rounds[0]["papers"]] == ["Paper a", "Paper b", "Paper c"]
    assert all([x["name"] for x in r["papers"]] == ["Paper b", "Paper c", "Paper d"] for r in rounds[2:])


def test_hwp_doc_follows_the_final_layout_without_mail_only_parts():
    """2026-12-09 최종 양식: 한글 문서에 메일 전용 칸(본문 확인점·질문·용어 풀이)을 싣거나, 논문 제목에 부제를 붙이거나, ③ 이 두 칸(적용 지점·차별성)이
    아니거나 과제 표시 이름(설정 label)을 안 쓰거나, 영역 소개(기반 기술 → / 응용 분야 ·)·이번 회차 번호·학회 연도·공식 별 수 표시가 어긋나면 실패한다."""
    meta = {"paperId": "a", "title": "ReAct: X", "year": 2022, "citationCount": 10, "externalIds": {}, "authors": [{"name": "A"}, {"name": "B"}]}
    items = [{"pid": "a", "meta": meta, "venue": GRADED_S, "cocited": 3, "sources": 10, "page": _page(), "stars": 7, "stars_official": True,
              "venue_label": "ICLR 2023", "affil": ["Princeton University"]}]
    cfg = {**CFG, "projects": [{**CFG["projects"][0], "label": NAMES[0] + "(제조 판단)"}, CFG["projects"][1]],
           "themes": [{"id": "r", "name": "추론과 행동", "label": "추론과 행동", "group": "기반 기술"},
                      {"id": "t", "name": "도구 사용", "label": "도구 사용", "group": "기반 기술"},
                      {"id": "s", "name": "응용", "label": "응용(소프트웨어)", "group": "응용 분야"},
                      {"id": "b", "name": "응용2", "label": "응용(로봇)", "group": "응용 분야"}]}
    ctx = br.doc_context(cfg, "t")
    doc = br.hwp_doc("도구 사용", items, date(2026, 12, 14), {"a": {"name": "ReAct", "role": "기본 루프"}}, round_no=2, ctx=ctx)
    assert doc["title"] == "핵심 논문 1편 리뷰 — 2회차 '도구 사용'" and "papers_heading" not in doc
    assert doc["intro_lead"].startswith("에이전트 기술의 전체 흐름을 살피기 위해 연구 주제를 아래 4개 영역으로")
    assert doc["areas"] == [{"label": "기반 기술", "items": ["① 추론과 행동", "② 도구 사용"], "sep": " → ", "current": 1},
                            {"label": "응용 분야", "items": ["③ 응용(소프트웨어)", "④ 응용(로봇)"], "sep": " · ", "current": -1}]
    assert doc["intro"].startswith("이번 2회차는 '② 도구 사용'에서 팀 과제에 닿는 핵심 논문 1편을 선별함.")
    assert doc["flow"] == [{"order": "1", "paper": "ReAct", "role": "기본 루프", "improves": _page()["improves"]}]
    assert doc["overview"][0]["venue"] == "ICLR 2023" and doc["overview"][0]["stars"] == "7"
    paper = doc["papers"][0]
    assert paper["heading"] == "1. ReAct" and paper["one_line"] == _page()["one_line"] and paper["authors"] == "A 외 1명 (Princeton University)"
    assert paper["lab_uses"][0] == {"project": NAMES[0] + "(제조 판단)", "stage": _page()["lab_uses"][0]["stage"],
                                    "difference": _page()["lab_uses"][0]["difference"]}
    assert paper["lab_uses"][1]["project"] == NAMES[1] and "meta" not in paper
    assert paper["results"] == "ALFWorld·WebShop 성공률이 34%, 10% 높았음." and paper["context"] == _page()["context"]
    flat = json.dumps(doc, ensure_ascii=False)
    assert "잘못된 관찰을" not in flat and "가정은?" not in flat and "행동한 뒤 환경에서" not in flat and QUOTE not in flat
    # 공식 확인이 없는 별 수는 '*' 와 주석으로 구별한다, 영역 이름이 빠진 설정이면 영역 소개를 통째로 뺀다
    hf = br.hwp_doc("도구 사용", [{**items[0], "stars_official": False}], date(2026, 12, 14), ctx=br.doc_context(CFG, "x"))
    assert hf["overview"][0]["stars"] == "7*" and any("공식 저장소인지 확인하지 않은" in n for n in hf["notes"])
    assert hf["intro_lead"] == "" and hf["areas"] == []


def test_conference_venue_takes_only_an_exact_title_at_a_main_venue(monkeypatch):
    """OpenReview 기록 가운데 제목이 다른 논문·워크숍(UserSim NeurIPS 2026)·투고 중(ICLR 2027 Conference Submission)·CoRR 를 학회 연도로 쓰거나,
    조회 실패로 예외를 내거나, 공개 연도(S2 year)를 학회 연도처럼 쓰면 실패한다(2026-12-09 실측 기록과 같은 모양)."""
    notes = {"notes": [{"content": {"title": {"value": "Other Paper"}, "venue": {"value": "NeurIPS 2023"}}},
                       {"content": {"title": {"value": "Gorilla: X"}, "venue": {"value": "UserSim NeurIPS 2026"}}},
                       {"content": {"title": {"value": "Gorilla: X"}, "venue": {"value": "ICLR 2027 Conference Submission"}}},
                       {"content": {"title": {"value": "Gorilla: X"}, "venue": {"value": "CoRR 2023"}}},
                       {"content": {"title": {"value": "Gorilla:  x"}, "venue": {"value": "NeurIPS 2024 poster"}}}]}
    monkeypatch.setattr(br, "_http_get", lambda url, params=None, headers=None: (200, notes))
    assert br.conference_venue({"title": "Gorilla: X", "year": 2023}) == "NeurIPS 2024"
    monkeypatch.setattr(br, "_http_get", lambda url, params=None, headers=None: (200, {"notes": notes["notes"][:4]}))
    assert br.conference_venue({"title": "Gorilla: X", "year": 2023}) is None
    def boom(*a, **k):
        raise ConnectionError("x")
    monkeypatch.setattr(br, "_http_get", boom)
    assert br.conference_venue({"title": "Gorilla: X"}) is None


def test_affiliations_come_only_from_a_verified_openalex_work(monkeypatch):
    """신원이 확인되지 않은 작품의 소속을 쓰거나, 같은 기관을 두 번 쓰거나, 나라 꼬리('(United States)')를 남기거나, 조회 실패로 예외를 내면 실패한다."""
    work = {"authorships": [{"institutions": [{"display_name": "Princeton University"}]},
                            {"institutions": [{"display_name": "Google (United States)"}]},
                            {"institutions": [{"display_name": "Princeton University"}]}]}
    monkeypatch.setattr(br, "_openalex_work", lambda title, ids: ("found", work))
    assert br.affiliations({"title": "T", "externalIds": {"ArXiv": "2210.03629"}}) == ["Princeton University", "Google"]
    monkeypatch.setattr(br, "_openalex_work", lambda title, ids: ("not_found", work))
    assert br.affiliations({"title": "T", "externalIds": {}}) == []
    def boom(*a):
        raise OSError("x")
    monkeypatch.setattr(br, "_openalex_work", boom)
    assert br.affiliations({"title": "T"}) == []


def test_paper_facts_prefer_human_checked_venue_and_official_code(monkeypatch):
    """설정 roles 의 venue·code(사람이 확인한 값)를 두고 자동 조회 값을 쓰거나, 공식 저장소 조회가 실패했는데 공식 표시를 하거나,
    HF 연결 저장소를 공식으로 표시하면 실패한다."""
    import adoption_signals
    monkeypatch.setattr(br, "conference_venue", lambda meta: "NeurIPS 2023")
    monkeypatch.setattr(br, "affiliations", lambda meta: ["A Univ"])
    monkeypatch.setattr(br, "code_stars", lambda meta: 99)
    monkeypatch.setattr(adoption_signals, "github", lambda url: {"stars": 4312})
    got = br._paper_facts({"title": "T"}, {"venue": "ICLR 2023", "code": "https://github.com/ysymyth/ReAct"})
    assert got == {"venue_label": "ICLR 2023", "stars": 4312, "stars_official": True, "affil": ["A Univ"]}
    assert br._paper_facts({"title": "T"}, {}) == {"venue_label": "NeurIPS 2023", "stars": 99, "stars_official": False, "affil": ["A Univ"]}
    def boom(url):
        raise OSError("x")
    monkeypatch.setattr(adoption_signals, "github", boom)
    failed = br._paper_facts({"title": "T"}, {"code": "https://github.com/a/b"})
    assert failed["stars_official"] is False and failed["stars"] == 99          # 공식 조회가 실패하면 HF 연결 저장소 값으로 내려간다(Codex 2차 검토)


def test_config_rejects_bad_human_checked_fields(tmp_path):
    """공식 저장소(code)에 GitHub 저장소 주소가 아닌 값, 빈 학회 연도·영역 이름·과제 표시 이름을 받으면 실패한다 — 표에 빈칸·엉뚱한 링크가 실린다."""
    def load(cfg):
        (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return br.load_config(tmp_path)
    theme = {"id": "t", "name": "주제", "pins": [], "roles": {"a": {"name": "A", "role": "r", "code": "https://github.com/o/r"}}, "group": "기반 기술", "label": "주제"}
    assert load({**CFG, "themes": [theme]})["themes"][0]["label"] == "주제"
    for bad in ({**theme, "roles": {"a": {"name": "A", "role": "r", "code": "https://evil.example/x"}}}, {**theme, "group": " "},
                {**theme, "roles": {"a": {"name": "A", "role": "r", "venue": ""}}}):
        with pytest.raises(br.ReviewError):
            load({**CFG, "themes": [bad]})
    with pytest.raises(br.ReviewError):
        load({**CFG, "themes": [theme], "projects": [{**CFG["projects"][0], "label": ""}, CFG["projects"][1]]})


def test_metric_notes_name_openalex_fallback_papers():
    """S2 가 막혀 OpenAlex 서지로 받은 논문이 있는데 주석이 인용 수 출처를 'Semantic Scholar' 하나로만 적거나, S2 만 쓴 회차에 대체 문구를 붙이거나,
    메일·한글 문서 중 한쪽만 고치면 실패한다(2026-12-08 견본: S2 429 로 4편 모두 OpenAlex 인용 수였는데 주석은 S2 라고 적었다)."""
    def item(pid, source):
        meta = {"paperId": pid, "title": f"T {pid}", "year": 2023, "citationCount": 10, "externalIds": {}, "authors": [{"name": "A"}],
                "count_source": source}
        return {"pid": pid, "meta": meta, "venue": GRADED_S, "cocited": 1, "sources": 10, "page": _page(), "stars": None}
    roles = {"a": {"name": "Toolformer", "role": "r"}, "b": {"name": "Gorilla", "role": "r"}}
    items = [item("a", "OpenAlex"), item("b", "S2")]
    notes = br.hwp_doc("도구", items, date(2026, 12, 14), roles)["notes"]
    assert any(n.startswith("- Toolformer의 인용 수는") and "OpenAlex" in n for n in notes) and not any("Gorilla의" in n for n in notes)
    mail = br.render("도구", items, date(2026, 12, 14), roles)
    assert "Toolformer의 인용 수는" in json.dumps(mail, ensure_ascii=False)
    plain = br.hwp_doc("도구", [item("b", "S2")], date(2026, 12, 14), roles)["notes"]
    assert not any("OpenAlex" in n for n in plain)
    every = br.hwp_doc("도구", [item("a", "OpenAlex"), item("b", "OpenAlex")], date(2026, 12, 14), roles)["notes"]
    assert "OpenAlex" in every[0] and not any("Semantic Scholar 값" in n for n in every)       # 전부 대체면 S2 라고 적지 않는다


def test_send_due_saves_the_hwp_and_copies_without_overwriting(tmp_path, monkeypatch):
    """회차 메일과 함께 한글 문서를 만들지 않거나, 바탕화면(설정 hwp_copy_dir)의 같은 이름 파일을 덮어쓰거나, 문서 생성 실패가 메일 발송을 막거나,
    회차 번호(장부의 회차 수 + 1)를 틀리면 실패한다(2026-12-08 사용자 결정: 메일 + 바탕화면)."""
    import sys
    import types
    _send_env(tmp_path, monkeypatch)
    desk = tmp_path / "desk"
    desk.mkdir()
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    (tmp_path / "config.json").write_text(json.dumps({**cfg, "hwp_copy_dir": str(desk)}), encoding="utf-8")
    (desk / "기초논문리뷰_2026-12-07_a.hwpx").write_text("사용자가 고친 판", encoding="utf-8")
    made = []
    fake = types.ModuleType("base_review_hwp")
    fake.build_hwpx = lambda doc, out: (made.append(doc), out.write_bytes(b"PK"))[1]
    monkeypatch.setitem(sys.modules, "base_review_hwp", fake)
    sent = []
    result = br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 7), send=lambda *a: sent.append(a),
                         is_work_day=lambda d: d.weekday() < 5)
    assert result["status"] == "sent" and len(sent) == 2 and made and made[0]["intro"].startswith("이번 1회차는 '추론과 행동'에서")
    assert (tmp_path / "outbox" / "2026-12-07.hwpx").read_bytes() == b"PK"
    assert (desk / "기초논문리뷰_2026-12-07_a.hwpx").read_text(encoding="utf-8") == "사용자가 고친 판"
    assert (desk / "기초논문리뷰_2026-12-07_a_2.hwpx").read_bytes() == b"PK"
    saved = json.loads((tmp_path / "outbox" / "2026-12-07.json").read_text(encoding="utf-8"))
    assert saved["hwp_doc"]["papers"][0]["heading"].startswith("1. ")

    def boom(doc, out):
        raise RuntimeError("x")
    fake.build_hwpx = boom
    assert br.save_hwp(tmp_path, cfg, "2026-12-21", "b", made[0]) == {"status": "failed", "why": "RuntimeError"}
    # 복사 경로가 이상해도(ValueError) 예외로 새지 않는다 — 발송 루프까지 가야 한다(Codex 검토)
    fake.build_hwpx = lambda doc, out: out.write_bytes(b"PK")
    assert br.save_hwp(tmp_path, {**cfg, "hwp_copy_dir": "bad\x00dir"}, "2026-12-21", "b", made[0])["status"] == "made_copy_failed"


def test_send_due_mails_even_when_the_hwp_fails_and_remakes_it_next_run(tmp_path, monkeypatch):
    """한글 문서 생성 실패가 메일 발송을 막거나, 같은 회차 다음 실행에서 빠진 한글 문서를 저장한 글로 다시 만들지 않거나, 회차 번호가
    장부의 회차 수를 따르지 않으면 실패한다(Codex 검토 2026-12-08)."""
    import sys
    import types
    _send_env(tmp_path, monkeypatch)
    br._append(tmp_path, {"event": "batch", "slot": "2026-11-23", "theme_id": "old", "papers": [], "keys": []})
    fake = types.ModuleType("base_review_hwp")
    made = []

    def boom(doc, out):
        raise RuntimeError("x")
    fake.build_hwpx = boom
    monkeypatch.setitem(sys.modules, "base_review_hwp", fake)
    sent = []
    run = lambda: br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 7), send=lambda *a: sent.append(a),
                              is_work_day=lambda d: d.weekday() < 5)
    assert run()["status"] == "sent" and len(sent) == 2 and not (tmp_path / "outbox" / "2026-12-07.hwpx").exists()
    fake.build_hwpx = lambda doc, out: (made.append(doc), out.write_bytes(b"PK"))[1]
    assert run()["status"] == "already_sent" and len(sent) == 2
    assert (tmp_path / "outbox" / "2026-12-07.hwpx").read_bytes() == b"PK" and made[0]["title"].startswith("핵심 논문 3편 리뷰 — 2회차")


def test_code_stars_uses_hf_page_then_github_and_fails_open(monkeypatch):
    """HF 논문 페이지의 별 수를 안 쓰거나, 별 수가 없을 때 연결 저장소를 GitHub 에 묻지 않거나, 조회 실패로 회차를 멈추거나, arXiv 가 없는 논문에
    외부 호출을 하면 실패한다."""
    import adoption_signals
    meta = {"externalIds": {"ArXiv": "2210.03629"}}
    monkeypatch.setattr(adoption_signals, "hub", lambda arxiv, models=True: {"github_stars": 4303, "github_repo": "https://github.com/x/y"})
    assert br.code_stars(meta) == 4303
    monkeypatch.setattr(adoption_signals, "hub", lambda arxiv, models=True: {"github_stars": None, "github_repo": "https://github.com/x/y"})
    monkeypatch.setattr(adoption_signals, "github", lambda repo: {"stars": 12})
    assert br.code_stars(meta) == 12

    def boom(*a, **k):
        raise ConnectionError("x")
    monkeypatch.setattr(adoption_signals, "hub", boom)
    assert br.code_stars(meta) is None and br.code_stars({"externalIds": {}}) is None


# ── 2026-12-09 Codex 검토 반영 ──────────────────────────────────────────────────

def test_paper_facts_survive_misshaped_lookup_answers(monkeypatch):
    """모양이 틀린 JSON(문자열이 든 notes·content, 숫자가 든 institutions)이 AttributeError 로 묶음 만들기를 멈추면 실패한다 —
    send_due 는 ReviewError 만 받아 메일이 안 나갔다(Codex 검토 2026-12-09, 메모리 재현)."""
    import adoption_signals
    monkeypatch.setattr(br, "_http_get", lambda url, params=None, headers=None: (200, {"notes": ["x", {"content": ["unexpected"]}]}))
    monkeypatch.setattr(br, "_openalex_work", lambda title, ids: ("found", {"authorships": [{"institutions": [1]}, "x"]}))
    monkeypatch.setattr(adoption_signals, "hub", lambda arxiv, models=False: "not a dict")
    meta = {"title": "T", "externalIds": {"ArXiv": "2210.03629"}}
    assert br._paper_facts(meta, {}) == {"venue_label": None, "stars": None, "stars_official": False, "affil": []}


def test_paper_facts_skip_lookups_after_the_batch_deadline(monkeypatch):
    """마감을 넘긴 뒤에도 OpenReview·OpenAlex·GitHub 에 묻거나, 사람이 확인한 설정 값(venue·affil)까지 버리면 실패한다 —
    캐시 적중 논문도 조회는 새로 해서 셸 상한 3000초를 넘길 수 있었다(Codex 검토 2026-12-09)."""
    import adoption_signals
    calls = []
    for name in ("conference_venue", "code_stars", "affiliations"):
        monkeypatch.setattr(br, name, lambda *a, _n=name, **k: calls.append(_n))    # 예외는 _safe 가 삼키므로 호출 자체를 센다
    monkeypatch.setattr(adoption_signals, "github", lambda *a, **k: calls.append("github") or {"stars": 1})
    got = br._paper_facts({"title": "T"}, {"venue": "ICLR 2023", "affil": ["Princeton University"]}, deadline=0.0)
    assert got == {"venue_label": "ICLR 2023", "stars": None, "stars_official": False, "affil": ["Princeton University"]}
    assert br._paper_facts({"title": "T"}, {"code": "https://github.com/a/b"}, deadline=0.0)["venue_label"] is None
    assert calls == []


def test_human_checked_affiliations_override_an_empty_openalex_record(monkeypatch):
    """설정 roles 의 affil 을 두고 OpenAlex 의 빈 기관 기록을 쓰면 실패한다(2026-12-09 실측: Toolformer·Gorilla 의 학회판 기록은 기관이 비어 있다)."""
    monkeypatch.setattr(br, "conference_venue", lambda meta: None)
    monkeypatch.setattr(br, "code_stars", lambda meta: None)
    monkeypatch.setattr(br, "affiliations", lambda meta: [])
    assert br._paper_facts({"title": "T"}, {"affil": ["Meta AI Research"]})["affil"] == ["Meta AI Research"]


def test_conference_venue_does_not_shorten_findings_to_the_main_conference(monkeypatch):
    """'ACL 2024 Findings' 를 'ACL 2024' 로 줄이면 실패한다 — Findings 는 다른 등급 행이라 표의 게재처와 등급이 다른 기록을 가리킨다."""
    notes = {"notes": [{"content": {"title": {"value": "P"}, "venue": {"value": "ACL 2024 Findings"}}}]}
    monkeypatch.setattr(br, "_http_get", lambda url, params=None, headers=None: (200, notes))
    assert br.conference_venue({"title": "P"}) is None


def test_metrics_use_the_venue_label_only_when_it_names_the_graded_row():
    """학회 미게재(arxiv_only) 줄에 'ICLR 2024' 를 붙이거나, 등급 행(ICLR)과 다른 학회 꼬리표(NeurIPS 2023)를 쓰거나, 맞는 꼬리표를 버리면 실패한다."""
    meta = {"paperId": "a", "title": "T", "year": 2022, "citationCount": 1, "externalIds": {}, "authors": [{"name": "A"}]}
    base = {"meta": meta, "cocited": 1, "sources": 2, "stars": None}
    arxiv_only = {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only", "via": "OpenAlex"}
    got = br.metrics({**base, "venue": arxiv_only, "venue_label": "ICLR 2024"})
    assert got["venue_short"] == "arXiv 프리프린트" and got["grade"] == "학회 미게재"
    assert br.metrics({**base, "venue": GRADED_S, "venue_label": "NeurIPS 2023"})["venue_short"] == "ICLR"
    assert br.metrics({**base, "venue": GRADED_S, "venue_label": "ICLR 2023"})["venue"] == "ICLR 2023"


def test_metric_notes_say_where_the_numbers_really_came_from():
    """HF 논문 페이지가 알려 준 별 수를 'GitHub 를 조회' 라고만 적거나, 인용 수가 없는(표에 '—') 논문을 OpenAlex 출처로 적거나,
    S·A 회차의 정보과학회 등급 문구를 빼면 실패한다."""
    def item(pid, cites, source, stars=None, official=False):
        meta = {"paperId": pid, "title": f"T {pid}", "year": 2023, "citationCount": cites, "externalIds": {}, "authors": [{"name": "A"}],
                "count_source": source}
        return {"pid": pid, "meta": meta, "venue": GRADED_S, "cocited": 1, "sources": 10, "page": _page(), "stars": stars, "stars_official": official}
    roles = {"a": {"name": "Toolformer", "role": "r"}, "b": {"name": "Gorilla", "role": "r"}}
    notes = br.metric_notes(date(2026, 12, 14), [item("a", None, "OpenAlex", stars=5), item("b", 3, "S2", stars=9, official=True)],
                            [("Toolformer", "r", ""), ("Gorilla", "r", "")])
    assert "HF 논문 페이지 경유" in notes[0] and not any("Toolformer의 인용 수는" in n for n in notes)
    assert any("한국정보과학회 2024 우수학술대회 등급(S 최우수·A 우수)으로 표기함" in n for n in notes)
    official = br.metric_notes(date(2026, 12, 14), [item("b", 3, "S2", stars=9, official=True)], [("Gorilla", "r", "")])
    assert "코드 별(★) 수는 GitHub를" in official[0]


def test_check_page_boundaries_and_unknown_fields():
    """한 줄 요약 100자는 받고 101자는 막는다, ①②③ 2300자는 받고 2301자는 막는다, 옛 칸(headline·needs)·전각 마침표·느낌표·'캐시(cache)' 풀이를
    받으면 실패한다(Codex 검토 2026-12-09 — 경계와 상수를 바꿔도 기존 시험이 통과했다)."""
    def probs(**over):
        return br.check_page(_page(**over), ABSTRACT, NAMES)
    assert not any("one_line" in p for p in probs(one_line="가" * 100)) and any("one_line" in p for p in probs(one_line="가" * 101))
    for bad in ("외부 관찰을 이용하는 방식。", "외부 관찰을 이용해!"):
        assert any("one_line" in p for p in probs(one_line=bad))
    assert any("모르는 칸 headline" in p for p in probs(headline="x"))
    lab = [_lab(n, "가" * 100) for n in NAMES]
    base = br._doc_size(_page(lab_uses=lab))
    def at(size):
        return probs(lab_uses=lab, applications=_page()["applications"] + "가" * (size - base))
    assert not any("①②③ 분량" in p for p in at(br.DOC_MAX)) and any("①②③ 분량" in p for p in at(br.DOC_MAX + 1))
    assert br.DOC_MAX == 2300
    glossed = probs(mechanism=_page()["mechanism"] + " 캐시를 씀.", glossary=[{"term": "캐시(cache)", "plain": "임시 저장"}, {"term": "환각", "plain": "지어냄"}])
    assert any("기초 용어" in p for p in glossed)


def test_old_cache_version_pages_are_rebuilt(tmp_path):
    """page-v5 열쇠로 저장한 정리를 다시 쓰면 실패한다 — 열쇠의 버전 문자열을 되돌리는 회귀를 잡는다."""
    cfg = {**CFG}
    path = tmp_path / "p.json"
    old = br.CACHE_VERSION
    try:
        br.CACHE_VERSION = "page-v5"
        v5_key = br.cache_key(ABSTRACT, cfg, "주제")
    finally:
        br.CACHE_VERSION = old
    assert br.CACHE_VERSION == "page-v6" and v5_key != br.cache_key(ABSTRACT, cfg, "주제")
    path.write_text(json.dumps({"key": v5_key, "page": _page()}), encoding="utf-8")
    assert br._cached_page(path, br.cache_key(ABSTRACT, cfg, "주제"), ABSTRACT, NAMES) is None


def test_config_errors_on_wrong_top_level_shapes_stay_config_errors(tmp_path):
    """projects 가 숫자거나 themes 에 숫자가 들면 TypeError 가 아니라 설정 오류(config_invalid)로 멈춰야 한다. 빈 소속(affil)도 막는다."""
    def load(cfg):
        (tmp_path / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        return br.load_config(tmp_path)
    for bad in ({**CFG, "projects": 7}, {**CFG, "themes": [7]},
                {**CFG, "themes": [{"id": "t", "name": "주제", "pins": [], "roles": {"a": {"name": "A", "role": "r", "affil": []}}}]},
                {**CFG, "themes": [{"id": "t", "name": "주제", "pins": [], "roles": {"a": {"name": "A", "role": "r", "affil": [" "]}}}]}):
        with pytest.raises(br.ReviewError) as caught:
            load(bad)
        assert caught.value.code == "config_invalid"


def test_save_hwp_refuses_an_old_format_doc_without_crashing(tmp_path):
    """양식 이전(page-v5)에 저장한 회차 글을 생성기에 넣어 KeyError 를 내면 실패한다 — 이유를 남기고 실패로 돌려준다."""
    (tmp_path / "outbox").mkdir()
    got = br.save_hwp(tmp_path, {}, "2026-12-14", "도구", {"title": "x", "papers": []})
    assert got == {"status": "failed", "why": "old_format:page-v5"} and not (tmp_path / "outbox" / "2026-12-14.hwpx").exists()


def test_one_page_check_counts_lines_not_characters(monkeypatch):
    """한 쪽 검사가 글자 수만 보면 실패한다 — 1,964자 ToolLLM 이 3줄 넘쳐 두 쪽이 됐다(2026-12-09 한글 렌더 실측). 한글 55자는 한 줄, 56자는 두 줄,
    영문은 0.55자로 센다. 추정 줄 수가 상한과 같으면 받고 하나 넘으면 막는다."""
    assert br._line_count("가" * 55, 55) == 1 and br._line_count("가" * 56, 55) == 2
    assert br._line_count("a" * 99, 55) == 1 and br._line_count("a" * 101, 55) == 2
    page = _page()
    n = br._doc_lines(page)
    monkeypatch.setattr(br, "DOC_LINES", n)
    assert not any("한 쪽 초과" in p for p in br.check_page(page, ABSTRACT, NAMES))
    monkeypatch.setattr(br, "DOC_LINES", n - 1)
    assert any("한 쪽 초과" in p for p in br.check_page(page, ABSTRACT, NAMES))
    longer = _page(mechanism=page["mechanism"] + "가" * 55)                   # 한 항목이 한 줄 늘면 추정도 한 줄 는다
    assert br._doc_lines(longer) == n + 1



# ── 2026-12-09 Codex 2차 검토 반영 ──────────────────────────────────────────────

def test_paper_facts_stop_between_lookups_when_the_deadline_passes(monkeypatch):
    """마감 직전에 시작한 논문이 첫 조회(30초)를 끝낸 뒤에도 HF·OpenAlex 조회를 이어 가면 실패한다 — 조회마다 절대 마감을 본다."""
    clock = [100.0]
    monkeypatch.setattr(br.time, "monotonic", lambda: clock[0])
    calls = []
    def venue(meta):
        calls.append("venue")
        clock[0] += 30                                     # 첫 조회가 마감(110)을 넘겨 돌아온다
        return None
    monkeypatch.setattr(br, "conference_venue", venue)
    monkeypatch.setattr(br, "code_stars", lambda meta: calls.append("stars"))
    monkeypatch.setattr(br, "affiliations", lambda meta: calls.append("affil") or [])
    br._paper_facts({"title": "T"}, {}, deadline=110.0)
    assert calls == ["venue"]


def test_nested_items_reject_old_fields_and_dotted_basic_terms_stay_blocked():
    """lab_uses 항목에 옛 needs 를 단 정리, '시각·언어·행동 모델' 이나 '시각·언어·행동 모델(VLA)' 풀이를 받으면 실패한다(Codex 2차 검토 —
    괄호와 함께 가운뎃점까지 쪼개자 NO_GLOSS 에 그대로 있는 표기가 통과했다)."""
    old = _page(lab_uses=[{**_lab(n, "적용 단계에 씀. " * 5), "needs": "y"} for n in NAMES])
    assert any("lab_uses 의 모르는 칸 needs" in p for p in br.check_page(old, ABSTRACT, NAMES))
    for term in ("시각·언어·행동 모델", "시각·언어·행동 모델(VLA)"):
        got = br.check_page(_page(mechanism=_page()["mechanism"] + " 시각·언어·행동 모델을 씀.",
                                  glossary=[{"term": term, "plain": "보고 듣고 움직이는 모델"}, {"term": "환각", "plain": "지어냄"}]), ABSTRACT, NAMES)
        assert any("기초 용어" in p for p in got), term


def test_configured_venue_label_must_match_the_track_too():
    """설정의 'ACL 2024 Findings' 가 본 학회 ACL 등급 행에 붙으면 실패한다 — 첫 낱말만 같아 통과했다. 발표 형식(poster)은 떼고 본다."""
    meta = {"paperId": "a", "title": "T", "year": 2022, "citationCount": 1, "externalIds": {}, "authors": [{"name": "A"}]}
    acl = {"row": {"abbr": "ACL", "grade": "S"}, "shown": "ACL", "status": "graded", "via": "S2"}
    base = {"meta": meta, "cocited": 1, "sources": 2, "stars": None}
    assert br.metrics({**base, "venue": acl, "venue_label": "ACL 2024 Findings"})["venue_short"] == "ACL"
    assert br.metrics({**base, "venue": acl, "venue_label": "ACL 2024 poster"})["venue_short"] == "ACL 2024 poster"
    findings = {"row": {"abbr": "ACL Findings", "grade": "A"}, "shown": "ACL Findings", "status": "graded", "via": "S2"}
    assert br.metrics({**base, "venue": findings, "venue_label": "ACL 2024 Findings"})["venue_short"] == "ACL 2024 Findings"


def test_metric_notes_skip_sources_for_columns_without_numbers():
    """인용 수·별 수가 전부 '—' 인 회차에 'Semantic Scholar'·'GitHub 를 조회' 출처를 적으면 실패한다(Codex 2차 검토)."""
    meta = {"paperId": "a", "title": "T", "year": 2023, "citationCount": None, "externalIds": {}, "authors": [{"name": "A"}]}
    item = {"pid": "a", "meta": meta, "venue": GRADED_S, "cocited": 1, "sources": 10, "page": _page(), "stars": None}
    notes = br.metric_notes(date(2026, 12, 14), [item], [("A", "r", "")])
    assert not any("Semantic Scholar" in n or "GitHub" in n for n in notes) and any("정보과학회" in n for n in notes)
    with_stars = br.metric_notes(date(2026, 12, 14), [{**item, "stars": 5, "stars_official": True}], [("A", "r", "")])
    assert with_stars[0].startswith("- 코드 별(★) 수는 GitHub를") and "Semantic Scholar" not in with_stars[0]


def test_one_page_limit_is_the_calibrated_constant():
    """한 쪽 상한·줄 폭을 바꾸면 실패한다 — 한글 2024 렌더 실측(들어간 쪽 43~45줄, 넘친 ToolLLM 추정 48줄)으로 정한 값이다."""
    assert (br.DOC_LINES, br.DOC_LINE_WIDTH) == (45, 55)


def test_hold_stops_a_due_round_and_lifting_it_sends_within_catch_up(tmp_path, monkeypatch):
    """설정 hold=true 인데 회차가 나가거나 회차를 예약(batch)하면 실패한다. 풀면 따라잡기 창 안에서 같은 회차로 나가야 한다.
    'false' 같은 글자는 설정 오류다(2026-12-13 사용자 결정 — 주제 방향 변경으로 다음 날 회차를 멈췄다)."""
    _send_env(tmp_path, monkeypatch)
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    (tmp_path / "config.json").write_text(json.dumps({**cfg, "hold": True}), encoding="utf-8")
    sent = []
    held = br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 7), send=lambda *a: sent.append(a),
                       is_work_day=lambda d: d.weekday() < 5)
    assert held == {"status": "held", "slot": "2026-12-07"} and sent == []
    assert not any(r.get("event") == "batch" for r in br.ledger(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({**cfg, "hold": False}), encoding="utf-8")
    later = br.send_due(tmp_path, db_path=tmp_path / "db", today=date(2026, 12, 9), send=lambda *a: sent.append(a),
                        is_work_day=lambda d: d.weekday() < 5)
    assert later["status"] == "sent" and sent
    (tmp_path / "config.json").write_text(json.dumps({**cfg, "hold": "false"}), encoding="utf-8")
    with pytest.raises(br.ReviewError):
        br.load_config(tmp_path)


def test_single_review_uses_only_the_chosen_project_and_counts_citations_by_arxiv(tmp_path, monkeypatch):
    """한 편 리뷰(2026-12-13 사용자 결정)가 설정 review_projects 밖의 과제를 ③ 에 넣거나, S2 가 막혔다고 멈추거나(OpenAlex 대체),
    메일 논문 인용 수를 arXiv id 가 아닌 것으로 세거나, 한글 문서에 Ⅰ 절(선정 제목·흐름 표)을 남기면 실패한다."""
    def s2_down(ids):
        raise br.ReviewError("s2_meta", "HTTP 429")
    meta = {"paperId": "W1", "title": "DexGraspVLA: A Framework", "abstract": ABSTRACT, "year": 2025, "citationCount": 40,
            "externalIds": {"ArXiv": "2502.20900"}, "authors": [{"name": "Yifan Zhong"}, {"name": "B"}], "venue": "arXiv.org",
            "publicationVenue": None, "openalex_venues": [], "count_source": "OpenAlex"}
    monkeypatch.setattr(br, "_s2_meta", s2_down)
    monkeypatch.setattr(br, "_openalex_meta", lambda pid, title, ids: meta if ids["arxiv"] == "2502.20900" else None)
    monkeypatch.setattr(br, "resolve_venue", lambda m, j=None: {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only", "via": "OpenAlex"})
    monkeypatch.setattr(br, "fetch_sections", lambda m, base, network=True: [])
    monkeypatch.setattr(br, "_paper_facts", lambda m, role, deadline=None: {"venue_label": None, "stars": 12, "stars_official": False, "affil": ["Peking University"]})
    monkeypatch.setattr(br, "source_papers", lambda db, profiles, days=180: ["m1", "m2", "m3"])
    hit = {"citedPaper": {"paperId": "other-id", "externalIds": {"ArXiv": "2502.20900"}}}
    miss = {"citedPaper": {"paperId": "W1", "externalIds": {"ArXiv": "2401.00001"}}}       # 같은 S2 id 라도 arXiv 가 다르면 세지 않는다
    (tmp_path / "refs_cache.json").write_text(json.dumps({"m1": [hit], "m2": [hit, hit], "m3": [miss], "old": [hit]}), encoding="utf-8")
    robot = [{**p, "label": "로봇 작업 스케줄링(VLA)"} for p in PROJECTS if p["name"] == "로봇 작업 스케줄링"]
    runner = _Fake([_page(lab_uses=[_lab("로봇 작업 스케줄링", "재계획 단계에 씀. " * 14)])])      # 과제 하나라 ③ 이 짧으면 분량 하한(1200자)에 걸린다
    cfg = {**CFG, "projects": [PROJECTS[0], *robot], "review_projects": ["로봇 작업 스케줄링"], "jcr_q1": [], "source_days": 180}
    review = br.single_review("2502.20900", cfg, tmp_path, runner, date(2026, 12, 13), log=lambda *_: None)
    assert json.loads(runner.payloads[0])["projects"] == robot and review["name"] == "DexGraspVLA"
    item = review["items"][0]
    assert (item["cocited"], item["sources"]) == (2, 3)                 # 발송 장부 밖 'old' 는 분모·분자에서 빠진다
    doc = br.single_doc(review, date(2026, 12, 13))
    assert doc["title"] == "핵심 논문 리뷰 — DexGraspVLA" and doc["selection_heading"] is None and doc["flow"] is None and doc["intro"] is None
    assert doc["papers"][0]["heading"] == "1. DexGraspVLA" and doc["papers"][0]["authors"].endswith("(Peking University)")
    assert [u["project"] for u in doc["papers"][0]["lab_uses"]] == ["로봇 작업 스케줄링(VLA)"]     # 설정의 표시 이름
    again = br.single_review("2502.20900", cfg, tmp_path, _Fake([]), date(2026, 12, 14), log=lambda *_: None)   # 같은 입력이면 저장한 정리를 쓴다
    assert again["items"][0]["page"] == item["page"]
    monkeypatch.setattr(br, "_openalex_meta", lambda pid, title, ids: None)
    with pytest.raises(br.ReviewError):
        br.single_review("2502.20900", cfg, tmp_path, _Fake([]), date(2026, 12, 13), log=lambda *_: None)


def test_hold_also_stops_a_reserved_round_with_a_retry_recipient(tmp_path, monkeypatch):
    """이미 예약(batch)한 회차에 확실히 실패해 다시 보낼 주소가 남았을 때 hold 가 그 재발송을 막지 못하거나, 보류 중 참고문헌 수집을
    멈추거나, 풀었을 때 남은 주소에만 같은 글을 보내지 않으면 실패한다(Codex 검토 2026-12-13 — 보류 검사를 미예약 분기로 옮겨도 옛 테스트가 통과했다)."""
    _send_env(tmp_path, monkeypatch)
    fetched = []
    monkeypatch.setattr(br, "fetch_references", lambda ids, path, **k: fetched.append(path) or {})
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    sent, failed = [], []

    def flaky(text, subject, to, html):
        if list(to) == ["work@y.example"] and not failed:
            failed.append(1)
            raise RuntimeError("smtp down")                       # 첫 시도만 확실히 안 감 → 다음 실행에서 다시 보낼 주소
        sent.append((subject, tuple(to)))
        bodies.append(text)
    bodies = []
    run = lambda day: br.send_due(tmp_path, db_path=tmp_path / "db", today=day, send=flaky, is_work_day=lambda d: d.weekday() < 5)
    assert run(date(2026, 12, 7))["status"] == "sent" and sent == [("[VLA·에이전트 핵심 논문] a · 2026-12-07", ("me@x.example",))]
    rows_before = br.ledger(tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({**cfg, "hold": True}), encoding="utf-8")
    assert run(date(2026, 12, 8)) == {"status": "held", "slot": "2026-12-07"}
    assert len(sent) == 1 and br.ledger(tmp_path) == rows_before and fetched     # 보내지도 적지도 않고, 참고문헌은 받는다
    (tmp_path / "config.json").write_text(json.dumps({**cfg, "hold": False}), encoding="utf-8")
    assert run(date(2026, 12, 9))["status"] == "sent"
    assert sent[1] == ("[VLA·에이전트 핵심 논문] a · 2026-12-07", ("work@y.example",)) and len(sent) == 2
    assert bodies[1] == bodies[0]                                              # 예약한 같은 글


def test_cli_run_modes_are_mutually_exclusive():
    """--single 과 --due(또는 다른 실행 모드)를 함께 받아 정기 발송을 먼저 돌리면 실패한다(Codex 검토 2026-12-13)."""
    for argv in (["--single", "2502.20900", "--due"], ["--due", "--hwp", "2026-12-14"], ["--sample", "tools", "--single", "2502.20900"]):
        with pytest.raises(SystemExit):
            br.main(argv)


def test_single_cli_fails_with_one_line_not_a_traceback(tmp_path, monkeypatch, capsys):
    """설정이 없거나 모델·조회가 예상 밖 예외를 내도 --single 이 traceback 으로 빠지면 실패한다 — 한 줄과 1 이어야 한다."""
    monkeypatch.setattr(br, "default_base", lambda: tmp_path)
    one_line = lambda: [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert br.main(["--single", "2502.20900"]) == 1 and len(out := one_line()) == 1 and "실패" in out[0]
    assert br.main(["--single", ""]) == 1 and len(out := one_line()) == 1 and "실패" in out[0]       # 빈 값도 예외 경계 안에서
    (tmp_path / "config.json").write_text(json.dumps({**CFG, "jcr_q1": [], "source_days": 180}), encoding="utf-8")
    monkeypatch.setattr(br, "single_review", lambda *a, **k: (_ for _ in ()).throw(AttributeError("x")))
    assert br.main(["--single", "2502.20900"]) == 1 and len(out := one_line()) == 1 and "AttributeError" in out[0]


def test_single_cli_writes_every_output_and_fails_when_the_desktop_copy_fails(tmp_path, monkeypatch, capsys):
    """--single 이 작업 폴더 산출물(HTML·TXT·JSON·HWPX) 중 하나를 빼거나, 이름에 arXiv id 를 안 넣거나(같은 날 'Survey: A·B' 충돌),
    긴 제목으로 파일 이름 상한을 넘기거나, 완료 줄을 저장 전에 찍거나(두 줄), 바탕화면 복사 실패를 성공(0)으로 돌려주면 실패한다."""
    import work_calendar
    monkeypatch.setattr(br, "default_base", lambda: tmp_path)
    monkeypatch.setattr(work_calendar, "today", lambda: date(2026, 12, 13))
    desk = tmp_path / "desk"
    desk.mkdir()
    (tmp_path / "config.json").write_text(json.dumps({**CFG, "jcr_q1": [], "source_days": 180, "hwp_copy_dir": str(desk)}), encoding="utf-8")
    item = {"pid": "S1", "meta": {"paperId": "S1", "title": "T", "year": 2025, "externalIds": {}, "authors": [{"name": "A"}]},
            "venue": GRADED_S, "cocited": 1, "sources": 3, "page": _page(), "keys": [], "stars": None}
    name = "Survey " + "x" * 300
    monkeypatch.setattr(br, "single_review", lambda arxiv, cfg, base, runner, today, log=print: log("정리 완료") or
                        {"name": name, "arxiv": "2502.20900", "items": [item], "projects": PROJECTS, "labels": {}})
    assert br.main(["--single", "2502.20900"]) == 0
    out = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(out) == 1 and "메일 논문 3편 중 1편" in out[0]
    made = sorted(f.name for f in (tmp_path / "single").iterdir())
    assert sorted(f.rsplit(".", 1)[1] for f in made) == ["html", "hwpx", "json", "txt"]
    assert all("_2502.20900." in f and len(f.encode()) + 4 <= 255 for f in made)        # '.tmp' 를 붙여도 상한 안
    assert [f.name for f in desk.iterdir()][0].startswith("핵심논문리뷰_2026-12-13_Survey")
    monkeypatch.setattr(br, "save_hwp_named", lambda *a: {"status": "made_copy_failed", "path": "x", "why": "PermissionError"})
    assert br.main(["--single", "2502.20900"]) == 1


def test_headless_runner_turns_odd_cli_answers_into_review_errors(monkeypatch):
    """CLI 가 종료 코드 0 에 JSON 배열을 주거나 실행 파일을 못 띄울 때(OSError) ReviewError 가 아닌 예외가 새면 실패한다."""
    import shutil
    monkeypatch.setattr(shutil, "which", lambda *a, **k: "/bin/claude")
    monkeypatch.setattr(br, "_cli", lambda *a: (0, "[]", ""))
    with pytest.raises(br.ReviewError) as caught:
        br.HeadlessRunner().write("{}")
    assert caught.value.code == "claude_error"

    def boom(*a):
        raise PermissionError("no exec")
    monkeypatch.setattr(br, "_cli", boom)
    with pytest.raises(br.ReviewError) as caught:
        br.HeadlessRunner().write("{}")
    assert caught.value.code == "claude_oserror"


def test_single_review_identity_sample_and_cache_edges(tmp_path, monkeypatch):
    """판 번호(v2)를 붙여 부르면 인용을 0편으로 세거나, S2 가 초록 없는 서지를 줄 때 OpenAlex 를 안 보거나, 발송 표본이 비었을 때
    캐시 전체를 세거나, 고른 과제의 설명을 바꿨는데 저장한 정리를 그대로 쓰면 실패한다(Codex 검토 2026-12-13 재현)."""
    meta = {"paperId": "S1", "title": "DexGraspVLA: A Framework", "abstract": ABSTRACT, "year": 2025, "citationCount": 40,
            "externalIds": {"ArXiv": "2502.20900"}, "authors": [{"name": "A"}], "venue": "ICLR 2024 Workshop on LLM Agents", "publicationVenue": None}
    asked, venues_seen = [], []
    monkeypatch.setattr(br, "_s2_meta", lambda ids: asked.append(ids) or {"S1": {**meta, "abstract": None}})
    monkeypatch.setattr(br, "_openalex_meta", lambda pid, title, ids: {**meta, "paperId": "W1", "venue": "ICLR", "citationCount": 99,
                                                                       "count_source": "OpenAlex"} if ids["arxiv"] == "2502.20900" else None)
    monkeypatch.setattr(br, "resolve_venue", lambda m, j=None: venues_seen.append(m["venue"]) or {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only", "via": "S2"})
    monkeypatch.setattr(br, "fetch_sections", lambda m, base, network=True: [])
    monkeypatch.setattr(br, "_paper_facts", lambda m, role, deadline=None: {"venue_label": None, "stars": None, "stars_official": False, "affil": []})
    sample = {"ids": ["m1"]}
    monkeypatch.setattr(br, "source_papers", lambda db, profiles, days=180: list(sample["ids"]))
    hit = {"citedPaper": {"paperId": "x", "externalIds": {"ArXiv": "2502.20900v3"}}}
    (tmp_path / "refs_cache.json").write_text(json.dumps({"m1": [hit], "old": [hit]}), encoding="utf-8")
    robot = [p for p in PROJECTS if p["name"] == "로봇 작업 스케줄링"]
    cfg = {**CFG, "projects": robot, "review_projects": ["로봇 작업 스케줄링"], "jcr_q1": [], "source_days": 180}
    page = _page(lab_uses=[_lab("로봇 작업 스케줄링", "재계획 단계에 씀. " * 14)])
    review = br.single_review("2502.20900v2", cfg, tmp_path, _Fake([page]), date(2026, 12, 13), log=lambda *_: None)
    assert asked == [["ARXIV:2502.20900"]] and review["arxiv"] == "2502.20900"
    item = review["items"][0]
    assert item["pid"] == "S1" and (item["cocited"], item["sources"]) == (1, 1)       # 인용은 판 번호와 무관하게
    # 초록만 OpenAlex 에서 — S2 의 워크숍 게재처·인용 수·출처는 그대로(서지를 통째로 바꾸면 본 학회 등급이 붙을 수 있었다, Codex 2차 검토)
    assert item["meta"]["abstract"] == ABSTRACT and venues_seen[0] == "ICLR 2024 Workshop on LLM Agents"
    assert item["meta"]["citationCount"] == 40 and "count_source" not in item["meta"]
    sample["ids"] = []
    empty = br.single_review("2502.20900", cfg, tmp_path, _Fake([]), date(2026, 12, 13), log=lambda *_: None)
    assert (empty["items"][0]["cocited"], empty["items"][0]["sources"]) == (0, 0)
    changed = {**cfg, "projects": [{**robot[0], "text": robot[0]["text"] + " 설명 바뀜."}]}
    runner = _Fake([page])
    br.single_review("2502.20900", changed, tmp_path, runner, date(2026, 12, 13), log=lambda *_: None)
    assert len(runner.payloads) == 1                                                  # 과제 설명이 바뀌면 다시 쓴다
    asked.clear()
    for bad in ("not-an-id", "2502.209001", "garbage2502.20900", ""):         # 부분 일치로 다른 논문이 되면 안 된다
        with pytest.raises(br.ReviewError) as caught:
            br.single_review(bad, cfg, tmp_path, _Fake([]), date(2026, 12, 13), log=lambda *_: None)
        assert caught.value.code == "bad_arxiv_id"
    assert asked == []
    assert br.single_review("arXiv:2502.20900v1", changed, tmp_path, _Fake([]), date(2026, 12, 13), log=lambda *_: None)["arxiv"] == "2502.20900"


def _status_hub(tmp_path):
    """임시 공유 폴더 + 과제 저장소(§19 기준 커밋 → feat 브랜치 한 커밋에 §20·§21)."""
    repo = tmp_path / "proj"
    repo.mkdir()
    git = lambda *a, env=None: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True,
                                              env={**os.environ, **(env or {})}).stdout
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (repo / "docs").mkdir()
    (repo / "docs" / "PROGRESS.md").write_text("## §19 a\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "s19")
    base = git("rev-parse", "--short", "HEAD").strip()
    git("checkout", "-qb", "feat")
    (repo / "docs" / "PROGRESS.md").write_text("## §19 a 고침\n## §20 b\n## §21 c\n", encoding="utf-8")
    git("commit", "-qam", "only says s21")
    git("checkout", "-q", "main")
    (repo / "x.py").write_text("x")
    git("add", ".")
    git("commit", "-qm", "code on main", env={"GIT_COMMITTER_DATE": "2099-01-01T00:00:00"})
    hub = tmp_path / "hub"
    (hub / "projects" / "robot").mkdir(parents=True)
    (hub / "projects.json").write_text(json.dumps({"projects": {"robot": {"repo": str(repo)}}}), encoding="utf-8")
    (hub / "projects" / "robot" / "state.md").write_text(
        f"---\nproject: robot\nupdated: 2026-12-08\nsource: robot main {base}(§19)\n---\n## 지금 단계\n- 감독기\n", encoding="utf-8")
    return hub, repo


def test_project_status_reads_state_commits_and_new_sections(tmp_path):
    """③ 과제 활용이 고정 설명만 보던 것을 바꿨다(2026-12-15) — state.md 와 그 뒤 커밋 · 새 절. 이 시험이 지키는 것: 한 커밋에 여러 절,
    더 최근 브랜치에 절이 없어도 다른 브랜치 절을 합침, 제목만 고친 절은 새 절 아님, 남의 저장소 해시면 안 읽음, 예외를 밖으로 안 냄."""
    hub, repo = _status_hub(tmp_path)
    now = br.project_status(str(hub), "robot")
    assert now["state_updated"] == "2026-12-08" and "감독기" in now["state_md"] and now["note"] == ""
    assert {c.split(" ", 2)[2] for c in now["commits_since_state"]} == {"only says s21", "code on main"}
    assert now["progress_sections_since_state"] == ["§20 b", "§21 c"]
    state = hub / "projects" / "robot" / "state.md"
    state.write_text("---\nupdated: 2026-12-08\nsource: other 0f2a5e6\n---\n", encoding="utf-8")
    assert br.project_status(str(hub), "robot")["commits_since_state"] == []          # 남의 해시 → 날짜로 물러나지 않는다
    assert br.project_status(str(hub), "nope") == {"note": "state.md 없음"}


def test_project_status_survives_git_timeouts(tmp_path, monkeypatch):
    hub, repo = _status_hub(tmp_path)

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("git", 30)
    monkeypatch.setattr(br.subprocess, "run", slow)
    now = br.project_status(str(hub), "robot")
    assert now["commits_since_state"] == [] and now["note"].startswith("저장소 읽기 실패") and "감독기" in now["state_md"]


def test_single_review_puts_current_project_status_into_the_model_input(tmp_path, monkeypatch):
    """hub_dir · hub_project 가 있으면 ③ 의 모델 입력 projects[].now 에 현황이 실리고, 현황이 바뀌면 저장한 정리를 다시 쓴다.
    설정에 없으면 그대로(옛 동작)."""
    hub, repo = _status_hub(tmp_path)
    meta = {"paperId": "S1", "title": "DexGraspVLA: A Framework", "abstract": ABSTRACT, "year": 2025, "citationCount": 1,
            "externalIds": {"ArXiv": "2502.20900"}, "authors": [{"name": "A"}], "venue": "", "publicationVenue": None}
    monkeypatch.setattr(br, "_s2_meta", lambda ids: {"S1": meta})
    monkeypatch.setattr(br, "resolve_venue", lambda m, j=None: {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only", "via": "S2"})
    monkeypatch.setattr(br, "fetch_sections", lambda m, base, network=True: [])
    monkeypatch.setattr(br, "_paper_facts", lambda m, role, deadline=None: {"venue_label": None, "stars": None, "stars_official": False, "affil": []})
    monkeypatch.setattr(br, "source_papers", lambda db, profiles, days=180: [])
    robot = [{**p, "hub_project": "robot"} for p in PROJECTS if p["name"] == "로봇 작업 스케줄링"]
    cfg = {**CFG, "projects": robot, "review_projects": ["로봇 작업 스케줄링"], "jcr_q1": [], "source_days": 180, "hub_dir": str(hub)}
    page = _page(lab_uses=[_lab("로봇 작업 스케줄링", "재계획 단계에 씀. " * 14)])
    runner = _Fake([page])
    br.single_review("2502.20900", cfg, tmp_path, runner, date(2026, 12, 15), log=lambda *_: None)
    sent = json.loads(runner.payloads[0])["projects"][0]["now"]
    assert sent["progress_sections_since_state"] == ["§20 b", "§21 c"] and len(sent["commits_since_state"]) == 2
    same = _Fake([])
    br.single_review("2502.20900", cfg, tmp_path, same, date(2026, 12, 15), log=lambda *_: None)
    assert same.payloads == []                                                        # 상태가 같으면 저장한 정리를 쓴다
    (hub / "projects" / "robot" / "state.md").write_text(
        (hub / "projects" / "robot" / "state.md").read_text(encoding="utf-8") + "- 새 결정\n", encoding="utf-8")
    again = _Fake([page])
    br.single_review("2502.20900", cfg, tmp_path, again, date(2026, 12, 15), log=lambda *_: None)
    assert len(again.payloads) == 1                                                    # 상태가 바뀌면 다시 쓴다
    plain = _Fake([page])
    br.single_review("2502.20900", {**cfg, "hub_dir": None, "projects": [{k: v for k, v in robot[0].items() if k != "hub_project"}]},
                     tmp_path, plain, date(2026, 12, 15), log=lambda *_: None)
    assert "now" not in json.loads(plain.payloads[0])["projects"][0]


def test_config_rejects_unsafe_hub_names(tmp_path):
    for bad in ({"hub_dir": ""}, {"projects": [{**PROJECTS[0], "hub_project": "../x"}]}):
        (tmp_path / "config.json").write_text(json.dumps({**CFG, "jcr_q1": [], **bad}), encoding="utf-8")
        with pytest.raises(br.ReviewError) as caught:
            br.load_config(tmp_path)
        assert caught.value.code == "config_invalid"


def test_status_log_has_no_project_name_and_only_valid_dates(tmp_path):
    """운영 로그에 과제 이름 · 깨진 날짜가 찍히면 실패한다(Codex 검토 2026-12-15 — 빈 updated: 뒤 source: 줄까지 읽었다)."""
    hub, repo = _status_hub(tmp_path)
    (hub / "projects" / "robot" / "state.md").write_text("---\nupdated:\nsource: 비밀표식 abc\n---\n", encoding="utf-8")
    lines = []
    cfg = {**CFG, "hub_dir": str(hub), "projects": [{**PROJECTS[0], "hub_project": "robot"}]}
    br.with_project_status(cfg, lines.append)
    assert lines and PROJECTS[0]["name"] not in lines[0] and "비밀표식" not in lines[0] and "state 없음" in lines[0]


def test_internal_marks_in_lab_uses_force_a_rewrite(tmp_path):
    """③ 에 now 의 커밋 해시 · 절 번호 · 파일 이름 · 내부 수치가 들어가면 고쳐 쓰게 하고, 고친 답을 쓴다."""
    project = {**PROJECTS[1], "now": {"state_md": "- 이탈 264 회차, 요청 최악 29.6 초, supervisor.py", "commits_since_state": ["c53c152 2026-12-15 x"],
                                     "progress_sections_since_state": ["§23 2026-12-15 y"]}}
    cfg = {**CFG, "projects": [project]}
    paper = {"title": "T", "abstract": ABSTRACT, "sections": []}
    bad = _page(lab_uses=[_lab(project["name"], "§23 의 supervisor.py 감독기에서 264 회차를 c53c152 처럼 씀. " * 4)])
    good = _page(lab_uses=[_lab(project["name"], "실행 감독 단계에서 정지 판정을 보강하는 데 씀. " * 6)])
    runner = _Fake([bad, good])
    page = br.write_page(paper, cfg, runner, "t")
    assert page == good and "내부 표기" in runner.corrections[1]
    assert br.leaked_marks(bad, cfg, ABSTRACT) and not br.leaked_marks(good, cfg, ABSTRACT)


def test_build_batch_attaches_project_status(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(br, "with_project_status", lambda cfg, log=None: seen.append(cfg) or (_ for _ in ()).throw(RuntimeError("attached")))
    with pytest.raises(RuntimeError, match="attached"):
        br.build_batch("t", {**CFG, "jcr_q1": [], "source_days": 180}, tmp_path, db_path=tmp_path / "x.db", runner=_Fake([]),
                       today=date(2026, 12, 15), fetch_refs=False, log=lambda *_: None)
    assert seen


def test_config_accepts_hub_settings_and_rejects_nul(tmp_path):
    good = {**CFG, "jcr_q1": [], "hub_dir": "/x/hub", "projects": [{**PROJECTS[0], "hub_project": "agentic-ai"}]}
    (tmp_path / "config.json").write_text(json.dumps(good), encoding="utf-8")
    assert br.load_config(tmp_path)["projects"][0]["hub_project"] == "agentic-ai"
    (tmp_path / "config.json").write_text(json.dumps({**good, "hub_dir": "/x\u0000y"}), encoding="utf-8")
    with pytest.raises(br.ReviewError):
        br.load_config(tmp_path)


def test_status_keeps_latest_sections_when_capped(tmp_path, monkeypatch):
    hub, repo = _status_hub(tmp_path)
    monkeypatch.setattr(br, "STATUS_MAX_SECTIONS", 1)
    assert br.project_status(str(hub), "robot")["progress_sections_since_state"] == ["§21 c"]   # 넘치면 최근 절을 남긴다
