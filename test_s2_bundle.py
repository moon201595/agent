"""S2 묶음 검색(2026-12-25, §305) — 키워드마다 3번 부르던 것을 프로필당 한 번(+이어받기)으로. 네트워크 없이 본다."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timezone

import httpx
import pytest

import profile_scoring
import research_profile as rp
import run_profile_scan as rps
import s2_delta
import scan_search

SINCE, UNTIL = datetime(2026, 12, 2, tzinfo=timezone.utc), datetime(2026, 12, 23, tzinfo=timezone.utc)


def _item(n, title="Robot world model for manipulation"):
    return {"title": f"{title} {n}", "externalIds": {"ArXiv": f"2612.{n:05d}"}, "publicationDate": "2026-12-20", "abstract": "x"}


class _Resp:
    def __init__(self, body): self.body = body
    def json(self): return self.body


def _status_error(code):
    req = httpx.Request("GET", "https://api.semanticscholar.org/x")
    return httpx.HTTPStatusError(str(code), request=req, response=httpx.Response(code, request=req))


@pytest.fixture
def api(monkeypatch):
    """bulk 응답은 차례대로, 관련도 검색 응답은 따로. 부른 것을 (경로, params, max_wait, steady) 로 남긴다."""
    monkeypatch.setattr(s2_delta, "search_bundle_since", s2_delta._real_search_bundle_since)
    state = {"bulk": [], "search": {"data": [], "total": 0}, "calls": []}

    async def get(client, params, headers, url=s2_delta.http_client.S2_API, max_wait=None, steady=False):
        kind = "bulk" if url == s2_delta.S2_BULK_API else "search"
        state["calls"].append((kind, dict(params), max_wait, steady))
        out = state["bulk"].pop(0) if kind == "bulk" else state["search"]
        if isinstance(out, Exception):
            raise out
        return _Resp(out)
    monkeypatch.setattr(s2_delta.http_client, "throttled_s2_get", get)
    return state


def _find(topics=("world model", "robot manipulation"), seeds=("world model", "robot manipulation"), **kw):
    return asyncio.run(s2_delta.find_new_papers(None, list(topics), list(seeds), SINCE, UNTIL, **kw))


def test_query_quotes_every_keyword_and_uses_the_matcher_notations():
    """잡는 것: 구 따옴표가 빠져 낱말만 흩어진 논문이 쏟아지는 것, 붙임표가 부정 연산자로 읽히는 것, 채점 전용 묶음 키워드가 질의로 나가는 것,
    매처가 아는 약어를 검색이 모르는 것, 같은 구가 두 번 들어가는 것."""
    q = s2_delta.bundle_query(["contact-rich manipulation", "MVTec AD", "MVTec-AD", 'a "b" | c*', "VLA + pruning"])
    assert q == '"contact rich manipulation" | "mvtec ad" | "a b c"'
    names = profile_scoring.notations("vision-language-action")
    assert len(names) > 1
    parts = s2_delta.bundle_query(["vision-language-action"]).split(" | ")
    assert len(parts) == len({" ".join(n.lower().replace("-", " ").split()) for n in names})


def test_one_request_covers_all_keywords_plus_one_exploration(api):
    """잡는 것: 키워드 수만큼 부르는 옛 방식으로 돌아가는 것, 최신순이 빠져 상한에서 새 논문이 잘리는 것, 탐색이 여러 쪽·여러 시드로 늘어나는 것."""
    api["bulk"] = [{"total": 2, "data": [_item(1), _item(2)], "token": None}]
    api["search"] = {"total": 900, "data": [_item(2)] + [_item(n, "Random forest") for n in range(100, 199)]}
    out = _find()
    assert [c[0] for c in api["calls"]] == ["bulk", "search"]
    assert [c[3] for c in api["calls"]] == [True, False], "고정 대기는 묶음만"
    bulk, search = api["calls"][0][1], api["calls"][1][1]
    assert bulk["sort"] == "publicationDate:desc" and bulk["publicationDateOrYear"] == "2026-12-02:2026-12-23" and "limit" not in bulk
    assert search["query"] == "world model"
    assert out["status"] == "done" and len(out["papers"]) == 101, "두 길에 다 온 논문은 한 번"
    assert out["query"].startswith(s2_delta.BUNDLE_QUERY_PREFIX), "기간 비교가 이 머리로 검색 방식이 바뀐 날을 찾는다"
    by = {p["arxiv_id"]: p.get("s2_seeds") for p in out["papers"]}
    assert by["2612.00001"] is None and by["2612.00002"] == ["world model"] and by["2612.00100"] == ["world model"]
    assert [(x["keyword"], x["status"]) for x in out["per_keyword"]] == [(s2_delta.BUNDLE_LABEL, "done"), ("world model", "partial")]


def test_follows_the_token_and_reports_the_cap(api):
    """잡는 것: 토큰을 안 넘겨 같은 쪽을 되풀이하는 것, 상한에 걸리고도 다 봤다고 하는 것, 우리가 정한 상한을 사고(partial)로 세는 것."""
    api["bulk"] = [{"total": 3, "data": [_item(1)], "token": "t1"}, {"total": 3, "data": [_item(2)], "token": "t2"}, {"total": 3, "data": [_item(3)]}]
    got = asyncio.run(s2_delta.search_bundle_since(None, ["world model"], SINCE, UNTIL))
    assert [c[1].get("token") for c in api["calls"]] == [None, "t1", "t2"]
    assert len(got.papers) == 3 and not got.truncated and got.total == 3
    api["bulk"] = [{"total": 9000, "data": [_item(n)], "token": f"t{n}"} for n in range(s2_delta.MAX_BULK_PAGES + 2)]
    out = _find()
    assert out["status"] == "done" and out["keywords_capped"] == 1 and "capped" in out["query"]
    assert out["per_keyword"][0]["reason"] == "page_cap" and len(out["papers"]) == s2_delta.MAX_BULK_PAGES


def test_later_page_failure_keeps_the_first_pages(api):
    api["bulk"] = [{"total": 3, "data": [_item(1)], "token": "t1"}, _status_error(429)]
    out = _find()
    assert [p["arxiv_id"] for p in out["papers"]] == ["2612.00001"] and out["status"] == "partial"


def test_rate_limit_does_not_fall_back_but_a_broken_endpoint_does(api):
    """잡는 것: 429 로 예산을 다 쓰고 키워드별 검색에서 또 기다리는 것(하루 최악 두 배), 반대로 대량 검색이 바뀌거나 사라진 날 S2 가 통째로 비는 것."""
    api["bulk"] = [_status_error(429)]
    out = _find()
    assert out["status"] == "failed" and out["papers"] == [] and [c[0] for c in api["calls"]] == ["bulk"]
    assert out["per_keyword"][1] == {"keyword": "world model", "status": "not_attempted", "returned": 0, "reason": "budget"}
    for broken in (_status_error(400), {"message": "moved"}, {"data": ["not a paper"]}):
        api["calls"].clear(); api["bulk"] = [broken]; api["search"] = {"total": 1, "data": [_item(7)]}
        out = _find()
        assert [c[0] for c in api["calls"]] == ["bulk", "search", "search"], "시드 전부를 옛 방식으로"
        assert [p["arxiv_id"] for p in out["papers"]] == ["2612.00007"]


@pytest.mark.parametrize("header, waits", [(None, [30.0] * 10), ("1", [30.0] * 10), ("120", [120.0] * 2)])
def test_bundle_retries_every_30_seconds_within_the_budget(monkeypatch, header, waits):
    """실제 재시도 규칙으로 300초를 다 쓴다. 잡는 것: 대기가 다시 두 배씩 늘어 4번 만에 포기하는 것(그날 S2 가 통째로 빈다), 예산을 넘겨
    두드리는 것, 긴 Retry-After 를 무시하는 것, 짧은 Retry-After 에 수백 번 두드리는 것."""
    hc, slept, hits = s2_delta.http_client, [], []

    async def sleep(s): slept.append(s)

    class Client:
        async def get(self, url, **kw):
            hits.append(url)
            return httpx.Response(429, headers={"Retry-After": header} if header else {}, request=httpx.Request("GET", url))
    monkeypatch.setattr(hc, "_s2_pacer", hc.pacing.AsyncPacer(0.0))
    monkeypatch.setattr(hc.asyncio, "sleep", sleep)
    monkeypatch.setattr(hc.api_usage, "record", lambda *a, **k: None)
    got = asyncio.run(s2_delta._real_search_bundle_since(Client(), ["world model"], SINCE, UNTIL, max_wait=300.0))
    # 첫 대기 상한은 지난 시간만큼 300 보다 조금 작아 마지막 한 번이 빠질 수 있다
    assert got.reason == "rate_limited" and slept in (waits, waits[:-1]) and len(hits) == len(slept) + 1


def test_steady_wait_without_a_budget_still_ends(monkeypatch):
    """잡는 것: 예산 없이 부른 고정 대기가 끝없이 도는 것."""
    slept = []

    async def sleep(s):
        slept.append(s)
        assert len(slept) < 20

    async def limited(): raise _status_error(429)
    monkeypatch.setattr(s2_delta.http_client.asyncio, "sleep", sleep)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(s2_delta.http_client.with_retry(limited, "시험", steady=True))
    assert slept == [30.0, 60.0, 120.0, 240.0]


def test_exploration_failure_or_no_budget_does_not_spoil_the_bundle(api, monkeypatch):
    """잡는 것: 탐색 실패가 받은 논문이나 상태를 깎는 것, 예산이 끝났는데 탐색을 부르는 것, 못 부른 시드가 차례를 잃는 것."""
    api["bulk"] = [{"total": 1, "data": [_item(1)]}]; api["search"] = _status_error(429)
    out = _find()
    assert out["status"] == "done" and len(out["papers"]) == 1 and out["per_keyword"][1]["status"] == "failed"
    api["calls"].clear(); api["bulk"] = [{"total": 1, "data": [_item(1)]}]
    clock = iter([0.0, 0.0] + [400.0] * 9)
    monkeypatch.setattr(s2_delta.time, "monotonic", lambda: next(clock))
    out = _find()
    assert [c[0] for c in api["calls"]] == ["bulk"] and out["per_keyword"][1]["status"] == "not_attempted"
    assert api["calls"][0][2] == s2_delta.SEARCH_BUDGET_SECONDS


def test_scan_uses_the_bundle_and_rotates_the_exploration_seed(tmp_path, monkeypatch):
    """운영 경로로 두 번 돈다. 잡는 것: 스캔이 묶음을 안 부르는 것, 채점 전용 묶음 키워드가 나가는 것, 탐색 시드가 매일 같은 것(다른 시드는 영영
    차례가 안 온다), 묶음 기록이 시드 차례 계산을 흐트러뜨리는 것, 키워드에 안 걸린 탐색 논문이 관측에 안 남는 것(새 키워드 후보의 재료)."""
    db = tmp_path / "t.db"
    rp.create_profile(db, "p", "P", ["world model", "robot manipulation", "VLA + pruning"], s2_seeds=["world model", "robot manipulation"], max_items=5)

    async def arxiv(client, query, since, **kw):
        return {"papers": [], "status": "done", "until": datetime.now(timezone.utc).isoformat(), "query": query}
    monkeypatch.setattr(scan_search.find_new_papers, "find_new_papers_since", arxiv)
    seen = []

    async def bundle(client, keywords, since, until, max_wait=None, max_pages=5):
        seen.append(("bundle", sorted(keywords)))
        return s2_delta.KeywordSearch([s2_delta._to_paper(_item(1))], 1, False)

    async def seeds(client, keywords, since, until, limit=100, budget_s=300.0, max_pages=3):
        seen.append(("seed", keywords, max_pages))
        return {"papers": [{**s2_delta._to_paper(_item(50, "Random forest")), "s2_seeds": keywords}], "status": "done",
                "per_keyword": [{"keyword": keywords[0], "status": "done", "returned": 1, "reason": None}]}
    monkeypatch.setattr(s2_delta, "search_bundle_since", bundle)
    monkeypatch.setattr(s2_delta, "find_new_papers_since", seeds)
    for _ in range(2):
        result = asyncio.run(rps.scan_profile(db, "p", None, max_pages=1))
    assert seen[0] == ("bundle", ["robot manipulation", "world model"])
    explored = [s for s in seen if s[0] == "seed"]
    assert {s[1][0] for s in explored} == {"world model", "robot manipulation"} and all(s[2] == 1 for s in explored)
    assert result["s2_status"] == "done" and [p["arxiv_id"] for p in result["papers"]] == ["2612.00001"]
    with sqlite3.connect(db) as con:
        rows = dict(con.execute("SELECT paper_key, filter_reason FROM candidate_observations"))
        attempts = json.loads(con.execute("SELECT seed_attempts FROM scan_runs ORDER BY started_at DESC LIMIT 1").fetchone()[0])
    assert rows["2612.00050"] == rp.FILTER_NO_CORE_HIT
    assert attempts[0]["keyword"] == s2_delta.BUNDLE_LABEL
