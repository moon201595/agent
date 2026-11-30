"""⑨ 기초 논문 리뷰 묶음(base_review) 시험 — 고르기·신원·게재처·1쪽 정리 검증·장부·그리기. 외부 호출은 conftest 가 막고 여기서 가짜로 덮는다."""
from __future__ import annotations

import json
import sqlite3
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


def _page(**over):
    page = {"one_line": "추론과 행동을 번갈아 하게 한 에이전트 방법이다.", "background": "언어 모델은 " + "추론을 잘한다. " * 60,
            "problem": "추론만 하면 사실을 지어낸다.", "need": "외부 정보를 보며 추론해야 한다.",
            "idea": ["생각을 쓴다.", "행동을 고른다.", "관찰을 받는다."],
            "results": [{"text": "ALFWorld·WebShop 성공률이 34%, 10% 높았다.", "quote": QUOTE}],
            "paper_uses": "질의응답과 웹 쇼핑 같은 작업에 쓴다.",
            "lab_uses": [{"project": "선도형 Agentic AI", "how": "원인 추론 단계에 쓴다. " * 5},
                         {"project": "로봇 작업 스케줄링", "how": "재계획 단계에 쓴다. " * 5}],
            "difference": "행동과 추론을 한 흐름으로 묶었다. " * 3, "questions": ["가정은?", "한계는?", "우리 과제에 옮길 때 걸림돌은?"],
            "glossary": [{"term": "환각", "plain": "모델이 사실이 아닌 것을 말하는 것"}, {"term": "에이전트", "plain": "스스로 행동하는 프로그램"}]}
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
    counted = br.check_page(_page(problem="벤치마크 7개에서 추론만 하면 사실을 지어낸다."), ABSTRACT, NAMES)
    assert any("초록에 없는 수치" in p and "7" in p for p in counted)
    small = br.check_page(_page(results=[{"text": "3가지 과제에서 34% 올랐다.", "quote": QUOTE}]), ABSTRACT, NAMES)
    assert any("근거 구절에 없는 수치" in p for p in small)
    assert br.check_page(_page(background=_page()["background"] + " 2017년 트랜스포머 이후 그렇다."), ABSTRACT, NAMES) == []


def test_check_page_shape_counts_and_size():
    """질문이 문자열 하나거나 용어 항목에 풀이가 없는 모양(그리다가 KeyError)을 통과시키거나, 질문이 3개가 아니거나, 과제별 활용이 설정 과제와
    하나씩 맞지 않거나, 1쪽 분량을 벗어나거나, 문제 메시지에 과제 이름을 넣으면(로그에 남는다) 실패한다."""
    assert any("모양" in p for p in br.check_page(_page(questions="가나다"), ABSTRACT, NAMES))
    assert any("모양" in p for p in br.check_page(_page(glossary=[{"term": "a"}, {"term": "b"}]), ABSTRACT, NAMES))
    assert any("questions" in p for p in br.check_page(_page(questions=["하나", "둘"]), ABSTRACT, NAMES))
    lab = br.check_page(_page(lab_uses=[{"project": "다른 과제", "how": "x"}]), ABSTRACT, NAMES)
    assert any("과제별 활용" in p for p in lab) and not any(n in p for p in lab for n in NAMES)
    short = br.check_page(_page(background="짧다.", difference="짧다.", lab_uses=[{"project": n, "how": "짧다."} for n in NAMES]), ABSTRACT, NAMES)
    assert any("분량" in p for p in short)


class _Fake:
    def __init__(self, answers):
        self.answers, self.corrections = list(answers), []

    def write(self, payload_json, correction=""):
        self.corrections.append(correction)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_write_page_rewrites_once_then_gives_up():
    """첫 답이 틀렸을 때 문제를 알려 한 번 고쳐 쓰게 하지 않거나, 두 번 다 틀린 정리를 돌려주거나, 용어집 교정(ko_terms)을 빼면 실패한다."""
    bad = _page(results=[{"text": "99.9% 올랐다.", "quote": QUOTE}])
    fixed = _Fake([bad, _page(one_line="에이전트 기억을 다루는 방법이다.")])
    page = br.write_page({"title": "T", "abstract": ABSTRACT}, CFG, fixed, "추론과 행동")
    assert fixed.corrections[0] == "" and "99.9" in fixed.corrections[1] and page["one_line"] == "에이전트 메모리를 다루는 방법이다."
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
    (pages / "e.json").write_text(json.dumps({"key": br.cache_key(ABSTRACT, cfg, "주제"), "page": _page()}), encoding="utf-8")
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
    assert sorted(sent) == [("[에이전트 기초 논문] a · 2026-12-08", ("me@x.example",)), ("[에이전트 기초 논문] a · 2026-12-08", ("work@y.example",))]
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
    """1쪽의 절이 빠지거나, 결과의 영어 근거 구절을 메일에 싣거나, 과제 활용에 '해석' 표시가 없거나, 게재처 등급·공통 인용 근거가 머리에서 빠지거나,
    제목의 HTML 을 그대로 싣거나, 인쇄용 한 쪽 배치를 빼면 실패한다."""
    meta = {"paperId": "abc", "title": "ReAct <b>x</b>", "year": 2022, "citationCount": 14381, "count_source": "S2",
            "externalIds": {"ArXiv": "2210.03629"}, "authors": [{"name": n} for n in ("A", "B", "C", "D")]}
    text, body = br.render("추론과 행동", [{"meta": meta, "venue": GRADED_S, "cocited": 40, "sources": 151, "page": _page()}], date(2026, 11, 29))
    for label, _ in br.SECTIONS:
        assert label in body and label in text
    assert QUOTE not in body and QUOTE not in text and "34%, 10% 높았다" in body
    assert "활용 — 우리 연구실(해석)" in body and "에이전트의 해석" in body
    assert "ICLR · 2022년 · 정보과학회 2024 최우수(S) · 인용 14,381회(S2, 2026-11-29 기준) · 최근 에이전트 논문 151편 중 40편이 인용" in text
    assert "<b>x</b>" not in body and "&lt;b&gt;x&lt;/b&gt;" in body and "A, B, C 외 1명" in body
    assert 'href="https://arxiv.org/abs/2210.03629"' in body and "@media print" in body
    arxiv_only = br.header_line(meta, {"row": None, "shown": "arXiv 프리프린트", "status": "arxiv_only"}, 20, 151, date(2026, 11, 29))
    assert "학회 미게재" in arxiv_only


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
    page = _page(lab_uses=[{"project": NAMES[0], "how": "내부 문서 https://intra.example/proj 를 본다. " * 3},
                           {"project": NAMES[1], "how": "재계획 단계에 쓴다. " * 5}])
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
