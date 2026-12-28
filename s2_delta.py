"""s2_delta.py — Semantic Scholar 를 두 번째 델타 검색 소스로 (2026-09-02).

왜 필요한가(실측): 팀 표적 분야는 arXiv 가 아니라 저널에 실린다.
최근 5일 창을 S2 로 조회한 결과 —

    'surface inspection'   표본 100건 중 arXiv 있음 3건 · **없음 97건**
    'on-device inference'  표본  46건 중 arXiv 있음 2건 · **없음 44건**

즉 arXiv 단일 소스로는 그 분야 문헌의 3~4% 만 보고 있었다. 키워드를 아무리
다듬어도 못 보는 96% 는 그대로다. 그리고 그 97건이 **전부 openAccessPdf 와
DOI 를 갖고 있어서**(실측) 기존 fetch_pdf_from_url 경로로 본문까지 받을 수 있다.

`search_runs.source` 컬럼 주석에 "S2 는 day-level delta 불가(2026-08-24
리뷰)"라고 적혀 있었는데 **틀린 기록이다.** 그 리뷰는 `year` 파라미터만 보고
판단한 것으로 보인다 — S2 Graph API 는 `publicationDateOrYear` 로
`2026-08-28:2026-09-02` 형식의 날짜 범위를 지원한다(실측 확인).

**delta_search.collect_since 를 안 쓴다.** 그 함수는 "최신순 정렬 + 경계
감지"를 전제하는데, S2 `/paper/search` 는 관련도 순이라 경계 감지가 성립하지
않는다. 대신 `publicationDateOrYear` 가 **서버에서 하드 필터**로 걸리므로
(실측: 응답이 전부 창 안이었다) 페이지를 끝까지 받으면 그게 곧 답이다.

S2 검색은 arXiv 처럼 정확 필드 매칭이 아니라 관련도 매칭이라 결과가 헐겁다.
정밀도는 profile_scoring 의 단어 경계 정규식이 뒤에서 회수한다 — 이 모듈은
후보를 넓게 가져오는 역할만 한다.

**2026-12-25 부터 주 경로는 대량 검색(`/paper/search/bulk`)이다**(`find_new_papers`, §305). 위의 관련도 검색은 키워드마다 100편씩 3번을 불러,
12월 429 가 절반이었고 키워드 214회 중 94회가 한 편도 못 받았다. 대량 검색은 핵심 키워드 전부를 구(phrase)로 묶어 한 번에 1,000편을 준다.
관련도 검색은 하루 한 번만 남긴다 — 우리 키워드에 **안 걸리는** 논문은 거기서만 오고, 새 키워드 후보(term_discovery)가 그걸 먹고 산다.
"""

from __future__ import annotations

import http_client
import profile_scoring
import re
import research_profile
import time
from datetime import datetime

import httpx

from dataclasses import dataclass


# 한 번에 받아올 건수(= S2 의 페이지 크기). S2 는 limit 상한이 100 이다.
PER_KEYWORD_LIMIT = 100

# 키워드당 최대 페이지 수(2026-09-07, §8-70). 그전에는 페이지 개념이 아예 없어
# **101번째가 있는지 확인하지도 않고 "done" 으로 기록**했다 — 못 본 것을
# 봤다고 말하는 것이라 그 자체로 규칙 8 위반이다.
#
# status 는 검색 창을 움직이지 않는다 — S2 는 지난 실행을 이어받지 않고 늘 최근 21일을 본다(`research_profile.S2_WINDOW_DAYS`, 2026-12-23 §298.
# 09-08~12-22 에는 창을 붙잡았고, 그래서 arXiv 까지 옛 날짜에 묶였다). status 를 정직하게 남기는 이유는 **기록이 사실과 맞아야 하기 때문**이다.
#
# 그렇다고 끝까지 넘기지는 않는다. 페이지 하나가 호출 하나이고 S2 는 429 를
# 잘 낸다(§8-34). 3페이지 = 키워드당 최대 300편이면, 실측(09-03: 6키워드
# 266편)의 창 전체보다 크다 — 정상적인 날에는 첫 페이지에서 끝난다. 상한에
# 걸려 못 본 게 남으면 truncated 로 표시한다. **다만 상한(page_cap)은 partial 로
# 세지 않는다**(2026-09-08, §8-78 ②) — 그건 사고가 아니라 우리가 고른 범위다.
# 예산 소진·페이지 실패·offset 상한만 partial 이다. 상한에 걸린 사실은
# keywords_capped 와 query 의 capped×N 으로 남는다 — 기록에서 사라지지 않는다.
MAX_PAGES_PER_KEYWORD = 3

# S2 는 offset+limit 이 1000 을 못 넘는다. 넘기면 400 이 온다.
S2_OFFSET_CEILING = 1000

# ③ 검색에 쓸 벽시계 예산(초). Deep Layer 에는 예산이 있는데
# (DEEP_LAYER_BUDGET_SECONDS) **검색에는 없었다** — 그래서 S2 가 나쁜 날엔
# 검색만 45분을 먹었다(§8-34).
#
# 실측(2026-09-04): S2 가 사흘째 거의 모든 요청에 429 를 냈고, 키워드마다
# 재시도 사슬(30+60+120+240 = 450초)이 붙어 6키워드면 최악 45분이다.
# 실제로 그날 스캔이 16분 넘게 ③ 를 못 빠져나갔고, 09-03 00:44 실행은
# 종료 기록조차 없다.
#
# **이 교환이 애초에 나쁘다.** arXiv 델타는 30초에 182편을 준다. 같은 창에서
# S2 를 위해 45분을 더 쓰는 건, 얻는 것(수백 편 후보 중 최종 6편에 들지
# 안 들지 모를 몇 편)에 비해 값이 안 맞는다. 사용자 지적이 정확했다 —
# "거의 최근 논문 몇 개 뽑는 건데 뭐 이리 오래 걸려".
#
# 300초로 잡는다: S2 가 정상인 날 6키워드는 1분이면 끝나므로(실측 09-03:
# 266편을 1분) 전혀 안 걸리고, 나쁜 날에만 잘린다. 잘려도 arXiv 결과는
# 그대로라 다이제스트가 빈손이 되지 않는다.
SEARCH_BUDGET_SECONDS = 300.0

# S2 는 **표적 계층 키워드에만** 쓴다(기본값). 근거:
#
# - 커버리지 격차가 거기서 난다. 실측에서 'surface inspection'·'defect
#   detection' 같은 검사 도메인은 arXiv 커버리지가 3~4% 인 반면, physical AI·
#   vision-language-action 같은 동향어는 원래 arXiv 중심 분야다. S2 를 쓸
#   값어치가 계층마다 다르다.
# - 비용이 든다. 실측(2026-09-02): 키워드 3개에 166초 걸렸다(S2 429 재시도
#   포함). 27개 전부면 25분이라 Deep Layer 예산(40분)을 잠식한다.
#
# 필요하면 호출부가 keywords 를 직접 넘겨 이 기본값을 무시할 수 있다.
S2_MIN_KEYWORD_WEIGHT = 1.0
_FIELDS = "title,abstract,publicationDate,externalIds,openAccessPdf,venue,citationCount"


def _window(since: datetime, until: datetime) -> str:
    """S2 publicationDateOrYear 형식. 날짜 단위라 시각은 버린다 — 그만큼
    창이 넓어지지만, 좁히려다 경계의 논문을 놓치는 것보다 낫다."""
    return f"{since.date().isoformat()}:{until.date().isoformat()}"


def _to_paper(item: dict) -> dict | None:
    """S2 응답 한 건을 파이프라인이 쓰는 모양으로. 제목이 없으면 버린다 —
    스코어링도 다이제스트도 제목 없이는 아무것도 못 한다."""
    title = (item.get("title") or "").strip()
    if not title:
        return None
    external = item.get("externalIds") or {}
    date = item.get("publicationDate")
    oa = item.get("openAccessPdf") or {}
    return {
        # arXiv 에도 있는 논문이면 그 ID 를 쓴다 — selection.dedupe 가 이걸로
        # arXiv 결과와 같은 논문을 합친다(중복 요약 방지).
        "arxiv_id": external.get("ArXiv"),
        "doi": external.get("DOI"),
        "title": title,
        "abstract": item.get("abstract") or "",
        "published": f"{date}T00:00:00Z" if date else None,
        "venue": item.get("venue") or "",
        "citation_count": item.get("citationCount"),
        "open_access_pdf": oa.get("url") or "",
        "source": "s2",
    }


@dataclass
class KeywordSearch:
    """키워드 하나 조회의 결과 전부.

    리스트만 돌려주면 "다 봤다"와 "상한에 걸려 여기까지"를 구분할 수 없다 —
    그 구분이 없어서 §8-70 의 거짓 done 이 생겼다. 값이 셋이 되면 이름을
    붙인다(trend_report.ReferenceScan 과 같은 이유).
    """
    papers: list[dict]
    total: int | None       # S2 가 알려준 창 안 전체 건수 (모르면 None)
    truncated: bool         # 더 있는데 못 가져왔다
    # **왜** 못 가져왔나. 2026-09-07 라이브 실행에서 잡았다 — 로그가
    # "상한까지 받고도 남았다"라고 말했는데 실제로는 429 재시도(30+60+120초)로
    # 시간 예산이 끝난 것이었다. 원인이 다르면 처방도 다르다(페이지 상한은
    # 우리가 정한 값이고, 예산 소진은 S2 가 나쁜 날이다). 안 가른 채로 두면
    # 로그를 읽고 엉뚱한 걸 고치게 된다.
    reason: str | None = None   # 'page_cap' | 'budget' | 'offset_ceiling' | 'page_failure' | 'rate_limited'


async def search_keyword_since(
    client: httpx.AsyncClient, keyword: str, since: datetime, until: datetime,
    limit: int = PER_KEYWORD_LIMIT, max_wait: float | None = None,
    max_pages: int = MAX_PAGES_PER_KEYWORD,
) -> KeywordSearch | None:
    """키워드 하나로 창 안의 논문을 받는다.

    **None(실패)과 빈 리스트(결과 없음)를 구분해서 돌려준다.** 둘을 같게
    다루면 "S2 가 죽었다"와 "정말 새 논문이 없다"를 구분할 수 없고, 그건
    이 프로젝트가 여러 번 지켜온 구분이다(검증 데이터 없음 vs 통과,
    재현 기록없음 vs 실패). 처음 짤 때 `if not found` 로 뭉갰다가
    테스트가 잡았다.

    실패해도 예외를 올리지 않는다 — 한 키워드가 죽어도 나머지는 살아야
    한다(scan_all_profiles 의 프로필 간 실패 격리와 같은 원칙)."""
    page_size = min(limit, 100)
    papers: list[dict] = []
    fetched = 0                # **원시** 건수. total 과 비교할 대상은 이쪽이다.
    total: int | None = None
    truncated = False
    # max_wait 는 이 키워드에 남은 전체 대기 예산이다. 페이지마다 그대로 넘기면
    # 3페이지가 각자 전체 예산을 쓸 수 있어 SEARCH_BUDGET_SECONDS 가 전체 검색
    # 시간을 못 막는다 — 호출 수를 늘리면서 생긴 문제라, 기한 하나를 잡고
    # 페이지마다 남은 만큼만 준다.
    deadline = None if max_wait is None else time.monotonic() + max_wait
    for page in range(max_pages):
        offset = page * page_size
        if offset + page_size > S2_OFFSET_CEILING:
            # S2 가 offset+limit 1000 을 넘기면 400 을 준다. 우리 상한이 아니다.
            return KeywordSearch(papers, total, True, "offset_ceiling")
        remaining = None if deadline is None else max(deadline - time.monotonic(), 0.0)
        if page and remaining is not None and remaining <= 0:
            # 예산이 끝났다. 남은 게 있는지 모르므로 "다 봤다"고 하지 않는다.
            return KeywordSearch(papers, total, True, "budget")
        params = {
            "query": keyword,
            "publicationDateOrYear": _window(since, until),
            "fields": _FIELDS,
            "limit": page_size,
        }
        if offset:
            params["offset"] = offset
        try:
            resp = await http_client.throttled_s2_get(client, params, http_client.s2_headers(),
                                                  max_wait=remaining if page else max_wait)
            payload = resp.json()
        except Exception as e:  # noqa: BLE001
            if papers:
                # 첫 페이지는 받았고 뒤에서 죽었다 — 받은 것은 살리되 "다 봤다"고
                # 하지 않는다. 전부 버리면 성한 결과까지 잃는다.
                print(f"  [경고] S2 검색 실패({keyword}, {page + 1}쪽): {type(e).__name__} "
                      f"— 앞 {len(papers)}편은 살린다")
                return KeywordSearch(papers, total, True, "page_failure")
            print(f"  [경고] S2 검색 실패({keyword}): {type(e).__name__}")
            return None
        items = payload.get("data") or []
        fetched += len(items)
        if total is None and isinstance(payload.get("total"), int):
            total = payload["total"]
        # 제목 없는 항목은 버린다(스코어링도 다이제스트도 못 한다). **버린 것까지
        # 세서** total 과 비교해야 한다 — 필터 후 건수로 비교하면 제목 없는 항목
        # 하나 때문에 다 훑은 창이 "잘렸다"가 되고, 래칫이 헛돌아 같은 창을
        # 계속 다시 본다.
        papers += [p for p in (_to_paper(i) for i in items) if p]
        if total is not None and offset + len(items) >= total:
            break                  # 전체 건수를 다 받았다 — 빈 페이지를 또 부르지 않는다
        if len(items) < page_size:
            break                  # 창을 다 훑었다
    else:
        # 페이지 상한을 다 쓰고도 끝을 못 봤다 = 더 남았을 수 있다.
        # (total 로 끝을 확인했으면 위에서 break 로 빠져나가 여기 안 온다.)
        return KeywordSearch(papers, total, True, "page_cap")
    return KeywordSearch(papers, total, truncated)


async def find_new_papers_since(
    client: httpx.AsyncClient, keywords: list[str], since: datetime, until: datetime,
    limit: int = PER_KEYWORD_LIMIT, budget_s: float = SEARCH_BUDGET_SECONDS,
    max_pages: int = MAX_PAGES_PER_KEYWORD,
) -> dict:
    """키워드마다 관련도 검색으로 창을 훑어 합친 결과. **시간 예산 안에서만.**

    arXiv 쪽 find_new_papers_since 와 **모양을 맞춘다** — 호출부가 두 소스를
    같은 방식으로 다룰 수 있어야 한다(status/papers/query).

    같은 논문이 여러 키워드에서 나오는 건 흔하다. 여기서 1차로 합치고,
    arXiv 결과와의 병합은 호출부가 selection.dedupe 로 한다 — 소스 간 병합
    로직을 두 곳에 두지 않는다.

    예산에 걸리면 **거기까지 모은 것으로** 끝낸다(status="partial").
    조용히 전체인 척하지 않는다 — 몇 개 키워드까지 봤는지 같이 돌려준다.
    """
    seen: dict[str, dict] = {}   # key → 처음 발견한 논문 dict (시드 귀속 합치기용)
    papers: list[dict] = []
    failed = 0
    truncated = 0      # 잘린 키워드 전체 (기록용)
    capped = 0         # 그중 **우리가 정한 페이지 상한**에 걸린 것
    blocked = 0        # 그중 예산·실패·offset 상한 — 사고로 못 본 것
    started = time.monotonic()
    searched = 0
    # 시드별 시도 기록(2026-09-11, B단계 §6.2). 후보에 붙은 시드 목록은
    # "0편 돌아온 시드"과 "예산이 끝나 시도도 못 한 시드"을 구분 못 한다.
    per_keyword: list[dict] = []
    for keyword in keywords:
        if time.monotonic() - started > budget_s:
            print(f"  [S2] 시간 예산 {budget_s:.0f}초 초과 — 키워드 "
                  f"{searched}/{len(keywords)}개까지 보고 멈춘다", flush=True)
            per_keyword.extend({"keyword": k, "status": "not_attempted", "returned": 0,
                                "reason": "budget"} for k in keywords[len(per_keyword):])
            break
        searched += 1
        # 남은 예산을 그대로 이 호출의 대기 상한으로 준다 — 한 키워드가
        # 예산을 통째로 넘기지 못하게(§8-34).
        remaining = budget_s - (time.monotonic() - started)
        found = await search_keyword_since(client, keyword, since, until, limit,
                                           max_wait=max(remaining, 0.0), max_pages=max_pages)
        if found is None:          # 실패 — 결과 0건과 구분한다
            failed += 1
            per_keyword.append({"keyword": keyword, "status": "failed", "returned": 0, "reason": None})
            continue
        per_keyword.append({"keyword": keyword,
                            "status": "partial" if found.truncated else "done",
                            "returned": len(found.papers), "total": found.total,
                            "reason": found.reason})
        if found.truncated:
            truncated += 1
            # **우리가 정한 상한에 걸린 것과 사고로 못 본 것을 가른다**
            # (2026-09-08, §8-78 ②). 페이지 상한은 우리가 고른 정책이다 —
            # 관련도 순 앞쪽 300편이면 충분하다고 판단해 그렇게 정했고,
            # 실측에서 가장 많은 키워드도 218편으로 그 아래였다.
            #
            # 예산 소진·페이지 실패·offset 상한은 사고이므로 그대로 partial 이다 — 그건 우리가 고른 것이 아니다.
            if found.reason == "page_cap":
                capped += 1
            else:
                blocked += 1
            why = {
                "page_cap": f"페이지 상한({max_pages}쪽)까지 받았다 — 우리가 정한 범위다",
                "budget": "시간 예산이 끝나 남은 쪽을 못 받았다",
                "offset_ceiling": "S2 offset 상한(1000)에 걸렸다",
                "page_failure": "뒤 페이지가 실패해 앞쪽만 살렸다",
            }.get(found.reason, "다 받지 못했다")
            tail = "실행 상태는 그대로 둔다" if found.reason == "page_cap" else "이 실행은 partial 로 기록한다"
            print(f"  [S2] '{keyword}' — {why}"
                  f"{f' (전체 {found.total}편 중 {len(found.papers)}편)' if found.total else ''}"
                  f" — {tail}", flush=True)
        for paper in found.papers:
            key = research_profile.paper_key(paper)     # 2026-09-17: 논문 키는 research_profile.paper_key 하나(그전엔 DOI 대소문자·제목 공백을 안 맞췄다)
            if key in seen:
                # **어느 시드가 데려왔는지 버리지 않는다**(2026-09-11, B단계 §6.2).
                # 그전엔 첫 시드만 남고 뒤 시드의 발견은 지워졌다 — 그러면
                # 시드별 수율(반환·고유·적격)을 셀 수 없다.
                first = seen[key]
                if keyword not in first.setdefault("s2_seeds", []):
                    first["s2_seeds"].append(keyword)
                continue
            paper.setdefault("s2_seeds", [keyword])
            seen[key] = paper
            papers.append(paper)

    # 키워드가 **전부** 실패했으면 "결과 없음"과 구분해야 한다 — 전자는
    # S2 가 죽은 것이고 후자는 정말 새 논문이 없는 것이다.
    #
    # 2026-09-07 §8-70 고침: `failed` 가 partial 조건에 없어서 **6개 중 5개가
    # 실패해도 searched == 6 이면 done** 이었다. 잘린 키워드(truncated)도 마찬가지다.
    #
    # **2026-09-08 §8-78 ②**: 페이지 상한(page_cap)은 partial 로 세지 않는다. 그건 사고가 아니라 우리가 고른 범위다. 대신 `keywords_capped` 로 남겨
    # 기록에서 사라지지 않게 한다 — `done` 은 "우리가 보기로 한 범위를 다 봤다"이지 "세계의 모든 논문을 확인했다"가 아니다.
    # 이 status 는 기록용이고 다음 검색의 시작일에는 안 쓰인다(§298, 위 MAX_PAGES_PER_KEYWORD 주석).
    if keywords and failed == len(keywords):
        status = "failed"
    elif searched < len(keywords) or failed or blocked:
        status = "partial"          # 예산·실패·offset 상한 — 사고로 못 봤다
    else:
        status = "done"
    return {
        "papers": papers,
        "status": status,
        # 상한에 걸린 키워드가 있으면 기록에 남긴다 — status 가 done 이어도
        # "무엇을 안 봤는지"가 search_runs 에서 보여야 한다.
        "query": (f"S2 keywords×{searched}/{len(keywords)} {_window(since, until)}"
                  + (f" capped×{capped}" if capped else "")),
        "keywords_failed": failed,
        "keywords_searched": searched,
        "keywords_truncated": truncated,
        "keywords_capped": capped,
        "keywords_blocked": blocked,
        "per_keyword": per_keyword,
    }


# ── 대량 검색 (2026-12-25, §305)
#
# 실측(12/24 회차와 같은 창·같은 프로필): 에이전트 54개 키워드를 묶어 4번 불러 3,765편을 다 받았고, 그날 관련도 검색이 찾은 적격 411편 중
# 410편이 거기 있었다. 관련도 순위는 없지만 순위는 어차피 profile_scoring 이 매긴다.
S2_BULK_API = "https://api.semanticscholar.org/graph/v1/paper/search/bulk"

# 한 번에 1,000편. 21일 창 실측이 가장 큰 프로필에서 3,765편이다. 최신순이라 상한에 걸려도 잘리는 것은 가장 오래된 쪽이다.
MAX_BULK_PAGES = 5

# scan_runs.seed_attempts 에 남기는 이름. 시드가 아니라서 seeds_last_tried 의 차례 계산에는 영향이 없다.
BUNDLE_LABEL = "(핵심 키워드 묶음)"

# search_runs.query 의 머리. `trend_report.collection_changed_at` 이 이걸로 옛 방식(S2 keywords×N)과 가른다 — 시드가 그대로라 지문은 안 바뀐다.
BUNDLE_QUERY_PREFIX = "S2 bulk"

# 대량 검색의 연산자(+ | - " * ( ) ~)와 매처가 공백으로 보는 구분 문자(_ /). 구 안에서도 붙임표는 부정으로 읽힐 수 있어 공백으로 바꾼다 —
# 채점은 "Vision_Language_Action" 을 띄어 쓴 것과 같게 보는데 질의만 밑줄을 남기면 한 편도 안 온다(2026-12-28, §306).
_BULK_OPERATORS = re.compile(r'[-+|"*()~_/‐-―]+')


def bundle_query(keywords: list[str]) -> str:
    """핵심 키워드 전부를 구로 묶은 OR 질의. 표기 목록은 매처와 같은 표(`profile_scoring.notations`)를 쓴다 — 다르면 채점은 잡는데
    검색이 안 데려오는 논문이 생긴다. 묶음 키워드("VLA + pruning")는 채점 전용이라 뺀다."""
    phrases: dict[str, None] = {}
    for kw in keywords:
        if profile_scoring.is_compound(kw):
            continue
        for name in profile_scoring.notations(kw):
            phrase = " ".join(_BULK_OPERATORS.sub(" ", name).lower().split())
            if phrase:
                phrases.setdefault(phrase)
    return " | ".join(f'"{p}"' for p in phrases)


async def search_bundle_since(
    client: httpx.AsyncClient, keywords: list[str], since: datetime, until: datetime,
    max_wait: float | None = None, max_pages: int = MAX_BULK_PAGES,
) -> KeywordSearch | None:
    """핵심 키워드 묶음으로 창 안의 논문을 최신순으로 받는다. 예외를 올리지 않는다.

    None 은 "이 경로가 고장났다"(400·5xx·모양이 다른 응답)이고 부르는 쪽이 관련도 검색으로 돌아간다. 429 로 첫 쪽도 못 받은 것은 None 이
    아니라 reason="rate_limited" 다 — 한도는 모든 엔드포인트가 함께 쓰므로 돌아가 봐야 같은 벽이고, 기다리는 시간만 두 배가 된다."""
    query = bundle_query(keywords)
    if not query:
        return None
    papers: list[dict] = []
    total: int | None = None
    token: str | None = None
    deadline = None if max_wait is None else time.monotonic() + max_wait
    for page in range(max_pages):
        remaining = None if deadline is None else max(deadline - time.monotonic(), 0.0)
        if page and remaining is not None and remaining <= 0:
            return KeywordSearch(papers, total, True, "budget")
        params = {"query": query, "publicationDateOrYear": _window(since, until), "fields": _FIELDS, "sort": "publicationDate:desc"}
        if token:
            params["token"] = token
        try:
            resp = await http_client.throttled_s2_get(client, params, http_client.s2_headers(), url=S2_BULK_API,
                                                      max_wait=remaining, steady=True)
            payload = resp.json()
            items = payload["data"] or []
            found = [p for p in (_to_paper(i) for i in items) if p]
        except Exception as e:  # noqa: BLE001 — 한 소스의 실패가 스캔을 죽이면 안 된다
            limited = isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 429
            print(f"  [경고] S2 묶음 검색 실패({page + 1}번째 요청): {type(e).__name__}{' 429' if limited else ''}"
                  + (f" — 앞 {len(papers)}편은 살린다" if papers else ""), flush=True)
            if page:
                return KeywordSearch(papers, total, True, "page_failure")
            return KeywordSearch([], None, True, "rate_limited") if limited else None
        papers += found
        if total is None and isinstance(payload.get("total"), int):
            total = payload["total"]
        token = payload.get("token")
        if not token or not items:
            return KeywordSearch(papers, total, False)
    return KeywordSearch(papers, total, True, "page_cap")


async def find_new_papers(
    client: httpx.AsyncClient, topics: list[str], seeds: list[str], since: datetime, until: datetime,
    budget_s: float = SEARCH_BUDGET_SECONDS,
) -> dict:
    """일일 스캔의 S2 검색. ① 핵심 키워드 묶음 ② 남은 예산으로 관련도 검색 한 번(`seeds` 맨 앞 하나). 모양은 find_new_papers_since 와 같다.

    ②는 논문을 더 찾으려는 것이 아니라 **우리 키워드 밖**을 보려는 것이다. 묶음은 아는 말이 든 논문만 데려오므로, 이걸 빼면 새 키워드 후보의
    재료가 끊긴다. 그래서 ②의 실패는 status 를 바꾸지 않고 per_keyword 에만 남긴다."""
    started = time.monotonic()
    bundle = await search_bundle_since(client, topics, since, until, max_wait=budget_s)
    if bundle is None:
        print("  [S2] 묶음 검색을 못 써 키워드별 검색으로 돌아간다", flush=True)
        return await find_new_papers_since(client, seeds, since, until)
    status = {None: "done", "page_cap": "done", "rate_limited": "failed"}.get(bundle.reason, "partial")
    capped = int(bundle.reason == "page_cap")
    per_keyword = [{"keyword": BUNDLE_LABEL, "status": "failed" if status == "failed" else "partial" if bundle.truncated else "done",
                    "returned": len(bundle.papers), "total": bundle.total, "reason": bundle.reason}]
    if bundle.truncated and status != "failed":
        print(f"  [S2] 묶음 검색 — 전체 {bundle.total}편 중 최신 {len(bundle.papers)}편({bundle.reason})", flush=True)
    papers: list[dict] = []
    seen: dict[str, dict] = {}
    for paper in bundle.papers:
        if seen.setdefault(research_profile.paper_key(paper), paper) is paper:
            papers.append(paper)

    explore = seeds[:1]
    left = budget_s - (time.monotonic() - started)
    if explore and (left <= 0 or status == "failed"):
        per_keyword.append({"keyword": explore[0], "status": "not_attempted", "returned": 0, "reason": "budget"})
    elif explore:
        extra = await find_new_papers_since(client, explore, since, until, budget_s=left, max_pages=1)
        per_keyword += extra.get("per_keyword") or []
        for paper in extra["papers"]:
            key = research_profile.paper_key(paper)
            if key in seen:
                seen[key]["s2_seeds"] = paper.get("s2_seeds")
            else:
                seen[key] = paper
                papers.append(paper)
    return {
        "papers": papers,
        "status": status,
        "query": f"{BUNDLE_QUERY_PREFIX} 핵심 키워드×{len(topics)} + 탐색×{len(explore)} {_window(since, until)}" + (" capped×1" if capped else ""),
        "keywords_failed": int(status == "failed"),
        "keywords_searched": 1,
        "keywords_truncated": int(bundle.truncated),
        "keywords_capped": capped,
        "keywords_blocked": int(status != "done"),
        "per_keyword": per_keyword,
    }


# 서로 거의 같은 결과를 돌려주는 키워드 쌍. **왼쪽만 질의하고 오른쪽은 뺀다.**
#
# 2026-09-03 실측(60일 창, 키워드당 상한 100편)으로 겹침을 직접 쟀다:
#
#   'on-sensor computing' 100편 중 86편(86%)이 'in-sensor computing' 에도 있음
#   'micro defect detection' 100편 중 61편(61%)이 'defect detection' 에도 있음
#   'surface inspection'    100편 중 13편(13%)만 'defect detection' 에도 있음
#   'few-shot defect detection' 100편 중 5편(5%)만 'defect detection' 에도 있음
#
# **처음 세운 가설("키워드 7개인데 개념은 4개")은 틀렸다.** 문구가 포함관계면
# 결과도 포함관계일 거라 봤는데, S2 검색은 부분문자열 매칭이 아니라 관련도
# 검색이라 그렇게 안 움직인다 — 'few-shot defect detection' 은 few-shot 학습
# 문헌을 데려와서 겹침이 5% 다. 합집합 443편 / 단순합 614편으로 **72%가 고유**다.
# 그래서 넓은 키워드로 좁은 것을 대체하지 않는다. 지우면 논문을 잃는다.
#
# 86% 인 한 쌍만 뺀다. 잃는 건 그 개념 합집합 114편 중 14편(12%)이고,
# 얻는 건 S2 호출 하나다 — 429 사슬 하나가 최대 450초였다.
#
# **채점에서는 안 뺀다.** 27개 core_topics 로 점수를 매기는 건 전부 로컬이라
# 공짜다. 줄이는 건 나가는 질의뿐이다.
S2_REDUNDANT_KEYWORDS = {
    "on-sensor computing": "in-sensor computing",
}


def longest_waiting_first(keywords: list[str], last_tried: dict[str, str]) -> list[str]:
    """가장 오래 못 부른 시드부터(한 번도 안 부른 것이 맨 앞, 같으면 원래 순서). 예산(300초)은 앞 두세 개에서 거의 끝난다 — 순서가 늘
    가나다라 뒤쪽 시드가 굶었다(2026-12-23 실측 22회 중 못 부른 횟수: vision-language-action 11, multi-agent system 20). 창이 늘 최근 21일이라
    며칠에 한 번만 차례가 와도 그사이 논문을 잃지 않는다. 호출 수는 그대로다. 날짜로 돌리지 않는 이유: 시드가 7의 배수면 주말 차례의
    시드가 영영 빠진다(Codex 검토)."""
    return sorted(keywords, key=lambda k: last_tried.get(k, ""))


def keywords_for_s2(profile: dict, min_weight: float = S2_MIN_KEYWORD_WEIGHT) -> list[str]:
    """S2 로 **질의할** 키워드 — 프로필의 `s2_seeds`, 없으면 가중치 상위 계층.

    채점 키워드와 다르다. 채점은 core_topics 전부를 쓰고 로컬이라 공짜지만,
    질의는 한 개마다 S2 호출 하나이고 그게 429 의 원인이다.

    **시드를 가중치에서 떼어냈다**(2026-09-09, §8-79). 그전에는 가중치
    1.0 이상이 곧 질의어였는데, 그러면 "이 논문이 얼마나 우리 얘기인가"를
    올리는 순간 S2 호출이 같이 늘었다. 두 질문은 다르고, 실측이 그걸
    보여줬다 — 시드였던 `surface inspection` 은 열흘치 적중 0편인데 시드가
    아니던 `vision-language-action` 은 16편으로 최다였다(§8-73).

    **시드가 비면 종전 그대로 가중치로 고른다** — 구형 프로필 하위 호환이고,
    "S2 를 끈다"는 뜻이 아니다. 끄려면 상위 계층을 비우면 된다.
    """
    # 묶음은 채점 전용이다. **먼저** 뺀다 — 시드가 묶음뿐인 프로필을 "시드 있음"으로 보면 S2 가 통째로 꺼진다(2026-12-23 Codex 검토).
    seeds = [s for s in (profile.get("s2_seeds") or []) if s and s.strip() and not profile_scoring.is_compound(s)]
    if seeds:
        picked = list(dict.fromkeys(seeds))
    else:
        weights = profile.get("core_weights") or {}
        picked = [kw for kw in profile.get("core_topics", [])
                  if float(weights.get(kw, 1.0)) >= min_weight]
    # 대신할 키워드가 실제로 질의 목록에 있을 때만 뺀다 — 없으면 그 개념을
    # 통째로 잃는다. 묶음 키워드("VLA + pruning")는 채점 전용이라 질의하지 않는다(2026-12-23) — 하나당 호출 하나를 헛쓴다.
    return [kw for kw in picked
            if S2_REDUNDANT_KEYWORDS.get(kw) not in picked and not profile_scoring.is_compound(kw)]
