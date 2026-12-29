"""run_profile_scan.py — 일일 진입점(①~⑨ 조정). 프로필 하나(또는 전체) → 반응 가중치 갱신 → 검색(arXiv·S2) → 선별 →
본문·요약·검증(batch_summarize, ⑦ 재현은 백그라운드) → 동향·근거·코드 사다리·철회 → 다이제스트 저장 → **메일 발송·발송 대장** → 주간 후속.

2026-09-16 정정(Codex 구조 검토): 이 docstring 은 "메일은 아직 안 보낸다, 네 모듈만 엮는다"(2026-08-24)고 적혀 있었지만 실제 cron 은
`run_daily_scan.sh` 가 `--all --send` 로 부르고 여기서 발송까지 한다. 지금 이 파일이 조정하는 모듈은 find_new_papers·s2_delta·profile_scoring·
research_profile·batch_summarize·trend_report·evidence_state·code_ladder·retraction·digest·email_delivery·mail_ledger·feedback_weights 다 —
1,300줄이 넘고 책임이 섞여 있어 단계별 서비스 분할이 "나중 과제"로 기록돼 있다(PROGRESS §8-150).

2026-08-24: cron 으로 무인 실행하기 시작하면서 다이제스트를 st.session_state 가 아니라 research_profile.save_digest() 로 DB 에 남긴다 —
cron 이 새벽에 혼자 돌려도 화면에서 볼 수 있어야 한다.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import httpx

import api_usage

import batch_summarize
import digest
import research_profile
import scan_search
import trend_report
import server


# 2026-09-17 분할(§8-155): 검색·선별은 scan_search, 발송은 scan_deliver. 아래 이름들은 옛 import 경로 호환과 테스트의 monkeypatch
# (`rps._deliver`·`rps._summary_exists`·`rps.scan_profile`)를 위해 이 모듈 이름공간에 그대로 둔다 — 조정기 함수는 이 전역을 통해 부른다.
from scan_search import (                                                   # noqa: F401
    ARXIV_TERMS_PER_QUERY, TITLE_ONLY_MAX_ITEMS, _already_summarized, _arxiv_queries_from_core_topics,
    _arxiv_query_from_core_topics, _search_arxiv_chunked, _summary_exists, scan_profile,
)
from scan_deliver import (                                                  # noqa: F401
    DELIVERY_FAILED_PREFIX, DELIVERY_NO_RECIPIENT, DELIVERY_SENT_PREFIX, _deliver, delivery_failed,
    delivery_reached_someone, field_label, mail_subject,
)



# Deep Layer(④⑤⑦)에 쓸 수 있는 벽시계 예산(초). 넘으면 남은 논문을 내일로
# 미룬다 — §8-14 의 처리다.
#
# 왜 "편수"가 아니라 "시간"인가: 실제 제약은 "새벽 배치가 아침 전에 끝나야
# 한다"이지 "몇 편을 처리한다"가 아니다. 그리고 편당 비용이 엔진에 따라
# 24배까지 벌어진다(§8-15 실측: Gemini 호출 1회·1분 내외 vs Groq 중앙값
# 24회·약 25분). 편수로 자르면 좋은 날엔 놀고 나쁜 날엔 여전히 밤을 샌다.
#
# 미뤄도 잃지 않는다는 게 전제다 — §8-26 수정으로 델타 커서가 최근 5일을
# 무조건 다시 보므로, 오늘 못 한 논문은 내일 후보에 그대로 다시 올라온다.
# 그 수정 전이었다면 이 방식은 논문을 영구히 버리는 것이었다.
#
# 2400초(40분)로 둔 이유: 05:00 시작 기준 아침까지 여유가 있고, Gemini 가
# 정상이면 편당 1분 내외라 40편도 소화한다(max_items 는 6이다). Groq 로
# 떨어진 날에만 실제로 걸리는 상한이다. 환경변수로 덮을 수 있다.
DEEP_LAYER_BUDGET_SECONDS = float(os.environ.get("DEEP_LAYER_BUDGET_SECONDS", 2400))

# 주간 동향 리뷰를 붙이는 요일(0=월). 매일 붙이면 어제와 거의 같은 표가
# 반복돼 읽히지 않고, 인용망 조회 비용도 매일 낼 이유가 없다.
WEEKLY_REVIEW_WEEKDAY = 0
# 읽는 사람의 시간대. §8-71 은 "읽는 사람의 요일"이 맞았지만 구현이 `astimezone()`
# (= 이 컴퓨터의 시간대)여서 UTC 컨테이너에서는 같은 순간이 일요일이 됐다
# (§8-93 ①, 2026-09-11 외부 검증). 컴퓨터가 어디 있든 답이 같아야 한다.
from time_policy import KST as READER_TZ   # 2026-09-17: 시각 정책 통합


def is_weekly_review_day(now: datetime | None = None) -> bool:
    """오늘이 주간 보고(검색 기준 변화·주간 진단)를 붙이는 날인가.

    **판정은 `work_calendar.is_weekly_day` 하나다**(2026-09-20 Codex 재검토 A). 그전에는 여기서 KST
    월요일을 직접 셌는데, 셸은 이미 "그 주 첫 근무일"로 옮겨 가 있었다 — 월요일이 공휴일인 주
    (2026-10-05 개천절 대체)에는 **주간 관리는 화요일에 돌고 그 변경이 메일에는 안 실린다.**
    실측으로 10/6 화요일에 `day_kind=weekly` 인데 이 함수는 False 였다.

    요일은 **읽는 사람의 요일로 센다**(2026-09-08, §8-93 ①). 배달은 05:00 KST = 전날 20:00 UTC 라
    UTC 로 세면 하루가 밀린다. naive 값이 오면 이 컴퓨터 시각으로 본다.

    함수로 남겨 둔 이유는 테스트가 이것만 갈아끼울 수 있게 하기 위해서다 — `datetime.now` 전체를
    바꾸면 `record_run` 등 다른 시각 사용까지 깨진다(실제로 한 번 깨뜨렸다).
    """
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.astimezone()
    try:
        import work_calendar
        return work_calendar.is_weekly_day(moment.astimezone(READER_TZ).date())
    except Exception:      # noqa: BLE001 — 달력을 못 읽으면 예전 규칙(월요일)으로 물러난다
        return moment.astimezone(READER_TZ).weekday() == WEEKLY_REVIEW_WEEKDAY


def _primary_keyword(paper: dict) -> str:
    """이 논문을 대표하는 핵심 키워드 — 가장 무거운 적중.

    판정은 `profile_scoring.score_paper` 가 한다(가중치를 아는 곳이 거기뿐이다).
    여기서는 읽기만 한다.

    **처음엔 여기서 `hits[0]` 로 때웠고 그건 틀렸다**(2026-09-06 지적).
    `core_hits` 는 가중치 순이 아니라 `core_topics` 순이라, 표적어를 맞힌
    논문이 동향어 이름으로 세어졌다 — `["embodied AI", "defect detection"]`
    이면 embodied AI 로 잡혀 `defect detection` 의 자리 상한이 안 깎인다.
    자리 상한의 목적이 "수확량 큰 키워드가 독식하지 못하게"인데, 그 키워드가
    안 세어지면 목적이 빈다. **문서가 코드보다 강한 주장을 하고 있었다.**

    `primary_hit` 이 없는 구형·수기 `_score` 는 `core_hits` 첫 번째로 떨어진다
    (하위 호환 — 그 경우 정확히 옛 동작이다).
    """
    score = paper.get("_score") or {}
    primary = score.get("primary_hit")
    if primary is not None:
        return primary
    hits = score.get("core_hits") or []
    return hits[0] if hits else ""


async def scan_and_digest(
    db_path: Path, profile_id: str, client: httpx.AsyncClient,
    page_size: int | None = None, max_pages: int = 10,
) -> tuple[dict, str]:
    """scan_profile() + Deep Layer(④⑤⑦) + digest 생성 + DB 저장까지 한 번에.
    review_app.py의 "지금 스캔 실행" 버튼과 cron 둘 다 이 함수 하나만
    부른다 — 다이제스트를 "만드는 곳"과 "저장하는 곳"이 갈라져 있으면
    한쪽 경로에서만 저장을 까먹는 사고가 나기 쉽다(⑥→⑦ 트리거를
    docker_runner.py 한 곳에 모은 것과 같은 이유).

    M1(2026-08-28): 스코어링 상위 논문 각각에 batch_summarize._process_paper
    를 **직렬로** 적용해 ④요약→⑤검증→⑦재현 트리거까지 잇는다. 직렬인
    이유: 무료 API 분당 한도(RPM/TPM)에 병렬은 자살행위고, S2 1req/s
    스로틀과 같은 철학이다. ⑦ 트리거는 _process_paper 내부가 소유하므로
    여기서 launch_background를 직접 부르지 않는다(CLAUDE.md 5). 한 편의
    실패가 나머지를 막지 않는다 — scan_all_profiles의 프로필 간 실패
    격리와 동일한 원칙. 결과는 논문 항목의 deep_status에 남는다:
    "ok" | "skipped: ..." | "failed: <사유 1줄>".
    2026-09-10: 오늘 보낼 논문은 ⑦ 종료까지 기다린다. 기존 요약은 재사용하고
    재현 결과를 같은 메일에 붙인다. 대기 상한을 넘으면 이유를 표시하고 발송한다.
    """
    # §8-15: 실행 전체와 논문 한 편의 외부 API 호출 수를 실제로 센다.
    # 역산이 아니라 호출 지점에서 세는 값이다(api_usage 모듈 docstring 참고).
    run_scope = api_usage.Scope()
    run_scope.__enter__()

    # 0. 어제까지 눌린 반응을 먼저 가져오고, 오늘 스캔 전에 가중치에 반영한다(2026-09-15, 계획 v2 §3).
    # 반영이 스캔보다 먼저여야 오늘 순위가 어제 반응을 따른다. KST 하루 한 번(feedback_weight_runs)이라 하루 두 번 스캔해도
    # 두 번 오르지 않는다. 둘 다 실패해도 오늘 스캔·메일은 그대로 간다(CLAUDE.md 규칙 6).
    try:
        import feedback_links
        counts = await feedback_links.sync(db_path, client)
        if counts:
            print("  [반응] 수집: " + " · ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    except Exception as e:  # noqa: BLE001
        print(f"  [반응] 수집 실패(무시): {type(e).__name__}")
    moved: dict = {}
    try:
        import feedback_weights
        moved = feedback_weights.update_profile(db_path, profile_id)
        if moved.get("changes"):
            print("  [반응] 가중치: " + ", ".join(f"{c['keyword']} {c['before']:g}→{c['after']:g}" for c in moved["changes"]))
    except Exception as e:  # noqa: BLE001
        print(f"  [반응] 가중치 반영 실패(무시): {type(e).__name__}")

    result = await scan_profile(db_path, profile_id, client, page_size, max_pages)
    # 반응으로 가중치가 바뀐 날은 그 사실을 메일 맨 아래 한 줄로 남긴다(2026-10-01 사용자 결정) — 프로필이 말없이 바뀌면
    # "왜 오늘 결과가 달라졌나"에 메일 안에서 답할 수 없다. 주간 관리일에는 이번 주 브리프의 검색 기준 변화가 이것까지 담는다.
    if not is_weekly_review_day():
        # 주간 관리 따라잡기(`agent_maintenance --catch-up`, 같은 새벽 스캔 직전)가 오늘 적용한 조치도 같은 줄에 싣는다 —
        # 주간 관리일이 아니라 이번 주 브리프가 없는 날이라, 안 그러면 키워드가 말없이 바뀐다.
        try:
            import agent_maintenance
            caught_up = agent_maintenance.applied_since(
                db_path, profile_id, datetime.now(READER_TZ).replace(hour=0, minute=0, second=0, microsecond=0))
        except Exception as e:  # noqa: BLE001 — 조회가 실패해도 메일은 나간다
            caught_up = []
            print(f"  [주간 따라잡기] 적용 내역 조회 실패(무시): {type(e).__name__}")
        if moved.get("changes") or caught_up:
            result["profile_update"] = {"changes": list(moved.get("changes") or []),
                                        "reactions_used": moved.get("reactions_used") or 0, "agent": caught_up}
    search_calls = run_scope.total()
    print(f"  [계측] ③ 검색 단계: {run_scope.format_summary()}")

    # Deep Layer — result["papers"]는 score_and_rank가 이미 top_k=max_items로
    # 잘라놓은 목록이라 별도 상한을 두지 않는다.
    deep_started = time.monotonic()
    deferred: list[dict] = []

    # **수집에 실패한 논문은 내용 자리를 내놓는다**(2026-09-06).
    #
    # 문지기(_full_text_slots)는 `open_access_pdf` **링크 유무**로 판정하는데
    # 그 링크는 실측 30% 만 실제 PDF 를 준다(대형 출판사 0/12). 링크만 믿으면
    # 09-04·09-06 메일처럼 "처리 실패" 가 번호 붙은 자리를 차지한다.
    # 그래서 받아본 뒤 한 번 더 거른다 — 실패하면 그 자리를 다음 후보에게
    # 넘기고, 실패한 논문은 각주(제목만)로 내려간다.
    #
    # `abstract_only` 는 실패가 아니다(§8-33 과 같은 구분) — 초록 정리라는
    # 읽을 내용이 실제로 있으므로 자리를 지킨다. 다만 본문 요약보다 얕다는
    # 것은 다이제스트 라벨이 이미 말한다.
    #
    # **새 지휘자 계층이 아니다**(규칙 6). 같은 루프에 후보 목록을 조금 더
    # 길게 줄 뿐이고, ⑦ 트리거는 여전히 _process_paper 가 소유한다(규칙 5).
    max_items = len(result["papers"])
    queue = list(result["papers"]) + list(result.get("reserve") or [])
    content: list[dict] = []
    demoted: list[dict] = []
    # **arXiv 장애 차단기**(2026-09-14, 외부 검토 A). 본문 수집의 arXiv 재시도(429 대기 최대 7.5분)가
    # 이 예산과 따로 돌아, 막힌 날에는 상위 몇 편이 40분을 다 먹고 나머지 127편을 내일로 밀었다(이틀
    # 연속). 검색 단계에서 이미 arXiv 가 장애로 실패했거나, 본문 수집이 장애로 한 번 실패하면
    # 이번 실행의 남은 arXiv 논문은 본문 수집을 건너뛰고 초록 정리로 간다. 순위 순서는 그대로다.
    arxiv_blocked = bool(result.get("arxiv_error")) and batch_summarize.arxiv_outage(result.get("arxiv_error"))
    if arxiv_blocked:
        print("  [arXiv] 검색 단계에서 장애 확인 — 이번 실행은 arXiv 본문 수집을 건너뛰고 초록으로 정리한다")
    for paper in queue:
        if len(content) >= max_items:
            demoted.append(paper)
            continue
        arxiv_id = paper.get("arxiv_id")
        # arXiv 밖 논문(S2 경유 저널)은 arxiv_id 가 없다 — 오픈액세스 PDF
        # 링크가 있으면 _process_paper 가 그 경로로 본문을 받는다(2026-09-02).
        #
        # **여기서 미리 막지 않는다**(2026-09-04). 예전엔 링크가 없으면
        # `failed: 식별자도 오픈액세스 링크도 없음` 으로 잘라냈는데, 그러면
        # 초록이 있는 논문도 정리 한 줄 없이 나간다. `_process_paper` 가
        # 이제 그 갈래를 받아 초록 정리(§8-41)와 OpenAlex 보강(§8-49)까지
        # 간다 — **판단을 두 곳에 두지 않는다.**
        #
        # §8-50 에서 batch_summarize 안의 조기 반환 두 곳을 한 곳으로 모았는데,
        # **여기 세 번째가 남아 있었다.** 같은 결말로 가는 길이 여럿이면
        # 모이는 지점을 먼저 만들라는 교훈이 또 걸렸다.
        cached_summary = bool(arxiv_id and _summary_exists(arxiv_id))
        # 예산은 **논문을 시작하기 전에** 본다. 처리 중간에 끊으면 요약을
        # 반쯤 만들고 버리게 되고, 그 호출은 이미 무료 한도를 쓴 뒤다.
        elapsed = time.monotonic() - deep_started
        if not cached_summary and elapsed > DEEP_LAYER_BUDGET_SECONDS:
            paper["deep_status"] = "deferred: 시간 예산 초과"
            deferred.append(paper)
            print(f"  [예산] {arxiv_id} 이후를 내일로 미룸 "
                  f"({elapsed / 60:.0f}분 경과 > {DEEP_LAYER_BUDGET_SECONDS / 60:.0f}분)")
            continue
        paper_scope = api_usage.Scope()
        try:
            with paper_scope:
                # 차단기가 켜졌을 때만 인자를 넘긴다 — 평소 호출 모양은 그대로 둔다.
                outcome = await batch_summarize._process_paper(
                    client, arxiv_id or "", paper=paper, wait_for_repro=True,
                    **({"skip_arxiv_fetch": True} if arxiv_blocked else {}))
        except Exception as e:  # noqa: BLE001 — 한 편의 실패가 나머지를 막으면 안 됨
            paper["deep_status"] = f"failed: {str(e).splitlines()[0][:200]}"
            paper["api_calls"] = paper_scope.snapshot()
            print(f"  [계측] {arxiv_id} (실패): {paper_scope.format_summary()}")
            demoted.append(paper)
            continue
        if outcome.get("arxiv_outage") and not arxiv_blocked:
            arxiv_blocked = True
            result["arxiv_fetch_blocked"] = True
            print("  [arXiv] 본문 수집이 장애로 실패 — 남은 arXiv 논문은 초록으로 정리한다")
        # ⑦ 대기를 요약 API 예산으로 세면 뒤 논문이 불필요하게 내일로 밀린다.
        deep_started += outcome.get("repro_wait_seconds", 0.0)
        if outcome.get("reproduction") is not None:
            paper["repro_outcome"] = outcome["reproduction"]
            # ⑦ 사다리(2026-09-16): 재현이 끝난 뒤 코드 단계를 정한다 — 공식이 없으면 같은 과제의 참고 구현이라도 찾는다.
            # GitHub 검색 상한(분당 30)이 있어 논문당 최대 2회, 한 달 캐시. 실패해도 메일은 나간다.
            try:
                import code_ladder
                hits = [_primary_keyword(paper)] + [h for h in (paper.get("_score") or {}).get("core_hits") or []
                                                   if h != _primary_keyword(paper)]
                code_ladder.resolve(outcome.get("arxiv_id") or arxiv_id or "", [h for h in hits if h], db=db_path)
            except Exception as error:  # noqa: BLE001
                print(f"  [코드 사다리] {arxiv_id} 실패(무시): {type(error).__name__}")
        # fetch 실패는 예외가 아니라 status="fetch_failed" dict로 온다(재확인함)
        if outcome.get("status") == "done":
            paper["deep_status"] = "skipped: 이미 요약 저장됨" if cached_summary or outcome.get("skipped") else "ok"
            # 합성 ID 를 돌려받았으면(오픈액세스 경로) 이후 라벨 조회가
            # 그 ID 를 써야 한다 — 안 그러면 다이제스트가 검증·재현 결과를
            # 못 찾아 "데이터 없음"으로 나간다.
            if not paper.get("arxiv_id") and outcome.get("arxiv_id"):
                paper["arxiv_id"] = outcome["arxiv_id"]
        elif outcome.get("status") == "abstract_only":
            # 본문을 못 받았지만 초록으로 정리는 했다. **"실패"가 아니다** —
            # 페이월 뒤 논문을 우리 실패로 부르지 않는다(§8-33 과 같은 구분).
            # summaries 테이블에 안 들어가므로 eval 기준선과 무관하고,
            # ⑦ 재현도 안 탄다(초록에는 재현할 코드가 없다).
            paper["deep_status"] = "abstract_only"
            paper["repro_outcome"] = {"status": "not_attempted", "reason": "초록만 확보 — 코드 재현 미실행"}
            paper["abstract_brief"] = outcome.get("brief") or ""
        else:
            paper["deep_status"] = f"failed: {str(outcome.get('detail'))[:200]}"
        paper["api_calls"] = paper_scope.snapshot()
        print(f"  [계측] {arxiv_id}: {paper_scope.format_summary()}")
        (demoted if paper["deep_status"].startswith("failed") else content).append(paper)

    # 자리를 못 채웠거나 내놓은 논문을 정리한다.
    dropped = len(result["papers"]) - len([p for p in content if p in result["papers"]])
    # `demoted` 에는 실패와 **자리가 차서 시도하지 않은 후보**가 함께 든다. 2026-10-01 Codex 조사: 이 로그가 둘을 합쳐
    # "본문 수집에 실패한 976편"이라 찍고 있었다(실제 실패는 0편). 실패만 따로 센다.
    failed_count = sum(1 for p in demoted if str(p.get("deep_status", "")).startswith("failed"))
    if demoted:
        print(f"  [자리] 처리 실패 {failed_count}편 · 자리가 차서 시도 안 한 후보 {len(demoted) - failed_count}편 — "
              f"내용 자리는 {len(content)}/{max_items}편")
    result["papers"] = content
    result["title_only_papers"] = (
        demoted + [p for p in (result.get("title_only_papers") or [])
                   if p not in demoted and p not in content])[:TITLE_ONLY_MAX_ITEMS]
    result["title_only_count"] = len(result["title_only_papers"])

    # S2 tldr(M6) — Deep 처리가 실패한 논문은 우리 요약이 없어 초록 발췌만
    # 남는데, S2 의 한 줄 요약이 그보다 읽기 낫다. 배치 1회라 호출 비용이
    # 사실상 없다. 네트워크는 여기서만 타고 digest.py 는 순수하게 유지한다
    # (다이제스트 생성이 메일 발송 직전에 네트워크를 기다리면 안 된다).
    failed = [p for p in result["papers"] if str(p.get("deep_status", "")).startswith("failed")]
    if failed:
        tldrs = await server.fetch_s2_tldrs(client, [p.get("arxiv_id") for p in failed])
        for paper in failed:
            text = tldrs.get(paper.get("arxiv_id"))
            if text:
                paper["s2_tldr"] = text

    # 미룬 논문은 다이제스트 목록에서 뺀다. 요약이 없어 보여줄 내용이 없고,
    # 내일 다시 후보로 올라와 그때 제대로 실린다 — 오늘 제목만 내보내면
    # 같은 논문이 이틀 연속 나가게 된다. 대신 건수는 정직하게 보고한다.
    if deferred:
        result["papers"] = [p for p in result["papers"] if p not in deferred]
        result["deferred_count"] = len(deferred)

    # 철회 조회가 밀린 논문을 하루 몫만큼 따라잡는다(§8 철회 미조회 83%).
    # 요약 저장 시점에만 조회하던 구조라 NULL 큐를 비우는 주체가 없었다.
    # 실패해도 다이제스트를 막지 않는다 — 부가 정보다.
    try:
        sweep_scope = api_usage.Scope()
        with sweep_scope:
            sweep = await server.sweep_retraction_status()
        print(f"  [철회] {sweep['checked']}편 조회 · {sweep['resolved']}편 확정 "
              f"· 철회 {sweep['retracted']}편 · 남은 미조회 {sweep['remaining']}편 "
              f"— {sweep_scope.format_summary()}")
    except Exception as e:  # noqa: BLE001
        print(f"  [철회] 따라잡기 실패(무시): {type(e).__name__}")

    profile = research_profile.get_profile(db_path, profile_id)

    # **매일 동향 서술**(2026-09-04). 그전까지 다이제스트의 "동향" 절은
    # `quantization 22 · vision-language-action 16 · …` 이라는 빈도표 한 줄이
    # 전부였다. 사용자 지적이 정확했다 — "동향을 알려줘야지 논문 제목에
    # 별표만 친 게 왜 동향이야?". 빈도표는 무엇이 몇 편인지만 말하고
    # **무엇이 어디로 가는지**는 말하지 않는다.
    #
    # 서술은 주간 리뷰(월요일)에만 있었는데, 이 시스템의 목적이 "매일 아침
    # 메일 하나로 이 분야가 어디로 가는지 아는 것"이다(CLAUDE.md 목적 절).
    # 주 1회로는 그 목적을 6일 동안 못 채운다. 하루 LLM 호출 1회면 된다.
    #
    # 인용망 조회(주간 리뷰의 비싼 부분)는 여기 안 붙인다 — 그건 주 1회 그대로다.
    research_profile.attach_observation_dates(db_path, profile_id,
        list(result.get("papers") or []) + list(result.get("title_only_papers") or []))
    # 월요일이면 주간 리뷰 수치를 **서술보다 먼저** 뽑는다(2026-09-19 사용자 결정).
    # 서술 블록 **밖**에 두는 이유: 그날 내용 자리 논문이 0편이면 서술을 안 쓰는데, 그렇다고 한 주 집계까지
    # 사라지면 그 주의 기록이 통째로 빈다. 계산·보관은 논문 유무와 무관하게 하고, 서술이 돌면 입력으로 넘긴다.
    # `with_narrative=False` 라 리뷰 자체의 LLM 호출은 안 한다 — 월요일 글은 하나로 모은다(호출도 하나 준다).
    # 지난 한 주 **검색 기준 변화**(2026-09-19). 주간 관리가 같은 새벽 스캔 직전에 돌았으므로
    # 여기서 잡히는 것은 방금 바뀐 것이고, 아래 실릴 논문은 그 기준으로 고른 것이다.
    if profile and is_weekly_review_day():
        # **이번 주 브리프**(2026-10-01 사용자 결정): 7일 창 셈·자리 밖 후보 용어는 매일 싣지 않고 주간 관리일 메일에만 싣는다 —
        # 일일 메일은 "오늘 무엇을 읽고 오늘 논문들이 무슨 이야기를 하나", 주간은 "한 주 동안 분야와 관심이 어디로 움직였나"다.
        # 시스템의 두 시간 단위(매일 반응 가중치 · 주 1회 구조 개정)와 메일 구조를 맞춘 것이다. 논문이 0편인 날에도 센다.
        try:
            movement = trend_report.window_movement(db_path, profile)
            if movement:
                result["trend_window"] = movement
                cmp_label = "직전 7일 대비" if movement["comparable"] else "검색 방식 변경 — 비교 안 함" if movement.get("collection_changed") else "직전 구간 관측 없음 — 비교 안 함"
                print(f"  [주간] 최근 {movement['days']}일 {movement['papers'][0]}편 ({cmp_label})")
        except Exception as e:  # noqa: BLE001 — 창 집계가 실패해도 메일은 나간다
            print(f"  [주간] 최근 창 집계 실패(무시): {type(e).__name__}")
        try:
            import observation_signals
            # 관측은 이미 `scan_search` 가 저장했으므로 이 프로필의 최신 실행이 곧 이번 실행이다.
            reserve = observation_signals.reserve_terms(db_path, profile_id)
            if reserve:
                result["reserve_terms"] = reserve
                print(f"  [주간] 자리 밖 후보 {reserve['count']}편에서 용어 {len(reserve['terms'])}개")
        except Exception as e:  # noqa: BLE001 — 집계가 실패해도 메일은 나간다
            print(f"  [주간] 자리 밖 후보 집계 실패(무시): {type(e).__name__}")
        try:
            import weekly_profile_changes
            # `scan_id` 를 준다 — 끝 스냅숏이 **이번 회차가 실제로 검색에 쓴 프로필**이어야
            # 다음 주 보고의 시작점(같은 스냅숏)과 정확히 이어붙는다.
            changes = weekly_profile_changes.collect(db_path, profile_id,
                                                     scan_id=result.get("scan_id"))
            if changes:
                result["profile_changes"] = changes
                n = len(changes["weights"]) + len(changes["added"]) + len(changes["removed"])
                print(f"  [주간] 검색 기준 변화 {n}건을 메일에 싣는다")
        except Exception as e:  # noqa: BLE001 — 변화 보고가 실패해도 메일은 나간다
            print(f"  [주간] 검색 기준 변화 집계 실패(무시): {type(e).__name__}")
        # 외부 정찰(2026-09-30) — 주간 관리 직전에 돈 정찰에서 **검증된** 외부 연구와, 그중 에이전트가 놓친 것. 없으면 절이 없다.
        try:
            import external_scout
            scout = external_scout.mail_summary(db_path, profile_id, datetime.now(timezone.utc))
            if scout:
                result["external_scout"] = scout
        except Exception as e:  # noqa: BLE001
            print(f"  [주간] 외부 정찰 요약 실패(무시): {type(e).__name__}")


    # 이번 주 검색 기준 변화·정찰 추적과 오늘 논문의 **실제 겹침**(2026-10-10 — 결정적 집계, 동향 서술 모델에는 넣지 않는다).
    if profile and result.get("papers"):
        try:
            import daily_links
            import external_scout
            watched = external_scout.watched_terms(db_path, profile_id, datetime.now(timezone.utc)) \
                if hasattr(external_scout, "watched_terms") else []
            links = daily_links.collect(db_path, profile_id, result.get("scan_id"), list(result["papers"]),
                                        datetime.now(timezone.utc), watched)
            if links:
                result["daily_links"] = links
        except Exception as e:  # noqa: BLE001 — 부가 절이다
            print(f"  [연결] 검색 기준·정찰 겹침 집계 실패(무시): {type(e).__name__}")

    if profile and result.get("papers"):
        try:
            shown = list(result["papers"]) + list(result.get("title_only_papers") or [])
            # **내용 자리 논문에 한해 원문 요약의 결과 절까지 보고 쓴다**
            # (2026-09-08). 초록은 저자가 쓴 홍보문이고 ④ 요약은 우리가 원문을
            # 읽고 뽑은 것이라 "그래서 무엇이 나왔나"가 거기 있다.
            #
            # 각주 논문에는 안 붙인다. 요약이 있는 논문만 깊어지면 그 논문들이
            # 서술을 독식하는데, 그건 §8-44 에서 한 번 데인 패턴이다("수집
            # 사정이 관련도를 뒤집는다"). 내용 자리 6편은 전부 요약이 있으므로
            # 그 안에서는 기울지 않는다.
            content_ids = [p.get("arxiv_id") for p in result["papers"] if p.get("arxiv_id")]
            excerpts = trend_report.result_excerpts(db_path, content_ids)
            evidence = trend_report.source_evidence(db_path, excerpts)
            import sota_claims
            for paper in shown:
                paper["_evidence"] = evidence.get(paper.get("arxiv_id"), [])
                # SOTA 주장(2026-09-16): 논문이 스스로 말한 문장만, "논문 자체 주장·미검증" 으로. 서술 근거(S번호)로도 넘겨
                # 서술이 자연스럽게 언급할 수 있게 한다 — 억지로 넣게 하지는 않는다(프롬프트 규칙).
                try:
                    claims, _src = sota_claims.claims_for(db_path, paper.get("arxiv_id"), paper.get("abstract"))
                except Exception:  # noqa: BLE001
                    claims = []
                if claims:
                    paper["_sota_claims"] = claims
                    known = {e["id"] for e in paper["_evidence"]}
                    paper["_evidence"] = paper["_evidence"] + [e for e in sota_claims.evidence_packets(claims) if e["id"] not in known]
            # 성능 동향(2026-09-30): SOTA 라는 말이 없어도 **내용 자리 논문 전부**의 표 결과를 관측 DB 에 쌓고, 다른 논문 관측값·외부 근거와
            # 견준다(`research_frontier`). 외부 조사는 프로필·날짜마다 한 호출(최대 5편·180초, §228·232)이고, 무엇이 실패해도 메일은 나간다.
            try:
                import research_frontier
                research_frontier.analyze(db_path, list(result["papers"]), profile_id=profile_id)
            except Exception as e:  # noqa: BLE001
                print(f"  [성능 동향] 생략: {type(e).__name__}")
            # 지난 5일치 **동향 서술**을 맥락으로 준다(2026-09-18 사용자 결정 — 논문을 다시 읽히지 않는다).
            try:
                import narrative_store
                # 6일 + 오늘 = 7일. `window_movement` 의 7일 창과 **같은 기간**을 보게 맞췄다
                # (2026-09-19: 그전엔 산문 5일 / 수치 7일로 어긋나 있었다).
                past = narrative_store.recent(db_path, profile_id, narrative_store.DAILY,
                                              days=6, before=narrative_store.reader_date())
            except Exception as e:  # noqa: BLE001 — 지난 글을 못 읽어도 오늘 글은 쓴다
                past = []
                print(f"  [동향] 지난 서술 조회 실패(무시): {type(e).__name__}")
            if past:
                result["narrative_past_days"] = len(past)      # 메일 라벨이 실제 입력을 말하려면 이 수가 필요하다
                print(f"  [동향] 지난 서술 {len(past)}일치를 맥락으로 넣는다 ({past[-1]['reader_date']}~{past[0]['reader_date']})")
            # 7일 창 증감은 서술에 주지 않는다(2026-10-01) — 일일 서술은 "오늘 표본의 공통축"이고, 기간 비교는 주간 브리프의 몫이다.
            story = await trend_report.narrative(client, shown, profile, summaries=excerpts, past=past,
                                                 anchors=len(result["papers"]))
            if story:
                text, ungrounded, enriched, engine = story
                result["narrative_engine"] = engine
                result["narrative"] = (text, ungrounded)
                # 라벨이 "무엇을 보고 썼는지"를 말하려면 이 수가 필요하다(규칙 8).
                result["narrative_summaries"] = enriched
                corpus, _, _ = trend_report._narrative_corpus(shown, excerpts)
                result["citation_audit"] = trend_report.citation_audit(text, corpus)
                if getattr(story, "structured", None):
                    result["citation_audit"]["story"] = story.structured
                result["evidence_catalog"] = trend_report.evidence_catalog(shown, excerpts)
                print(f"  [동향] 오늘의 서술을 붙였다 (원문 요약 {enriched}편 반영)")
                # 쌓아 둔다 — 내일 서술의 맥락이 되고, 나중에 "그때 뭐라고 했나"를 다시 읽을 수 있다(§8-162).
                try:
                    narrative_store.save(db_path, profile_id, narrative_store.DAILY, text,
                                         scan_id=result.get("scan_id"), engine=result.get("narrative_engine"),
                                         audit=result.get("citation_audit"),
                                         papers_seen=len(shown), window_days=1)
                except Exception as e:  # noqa: BLE001 — 보관 실패가 메일을 막지 않는다
                    print(f"  [동향] 서술 보관 실패(무시): {type(e).__name__}")
                # 연구 동향(2026-10-22 사용자 결정): 오늘 서술까지 저장한 뒤, 최근 3주 동안 연결로 이어진 흐름 묶음을 Python 이 세고
                # 모델이 그 변화를 서술한다(trend_chains). 실패하면 이 절만 빠진다(규칙 6).
                try:
                    import trend_chains
                    found = trend_chains.load(db_path, profile_id, narrative_store.reader_date())
                    if found:
                        topics = trend_report.narrative_topics(profile or {}, shown)
                        if _brief_on(profile_id):                # 새 양식(2026-12-23): 지난 메일의 글을 이어받아 달라진 문장만 고친다
                            result["research_trends"] = await asyncio.wait_for(
                                continue_trends(client, db_path, profile_id, found, topics), 900)
                            result["_trend_day"] = narrative_store.reader_date()
                        else:
                            result["research_trends"] = await asyncio.wait_for(trend_chains.narrate(client, found, topics), 900)
                        print(f"  [연구 동향] 이어진 주제 {len(found)}개")
                except Exception as e:  # noqa: BLE001
                    print(f"  [연구 동향] 실패(무시): {type(e).__name__}")
        except Exception as e:  # noqa: BLE001 — 서술이 실패해도 셈은 그대로 나간다
            print(f"  [동향] 서술 실패(무시): {type(e).__name__}")

    # 주간 리뷰는 위 서술 블록에서 **서술의 입력으로** 먼저 뽑는다(2026-09-19). 여기서 따로 만들어
    # 메일에 별도 절로 붙이던 것을 없앴다 — 같은 주 자료를 두 글이 따로 읽던 구조였다.

    # 2026-09-10: 과거 논문 재통지는 중단한다. 오늘 보낼 논문의 현재
    # 철회 상태만 점검하고 ⑦ 종료 결과는 위 처리 단계에서 이미 확보한다.
    try:
        import evidence_state
        import summarize_engine
        await evidence_state.prepare(db_path, profile_id, result, client,
            summarize_engine.ENV.get("OPENALEX_API_KEY"),
            summarize_engine.ENV.get("CROSSREF_MAILTO"))
    except Exception as error:
        result.pop("_evidence_states", None)
        for paper in result.get("papers") or []:
            paper.pop("_delivered_state", None)
        print(f"  [근거 상태] 관측 실패: {type(error).__name__}")

    # 제목 한국어 병기(2026-09-20 사용자 요청) — 원제 옆 괄호에 붙인다. 먼저 한 묶음으로 부르고
    # 일부 번호가 빠졌을 때만 누락 묶음을 한 번 재요청한다. 실패하면 원제만 나간다(규칙 6).
    # 서술 안 갈래 목록도 같은 번역을 쓴다.
    try:
        import title_ko
        shown_papers = list(result.get("papers") or []) + list(result.get("title_only_papers") or [])
        korean = await title_ko.translate(client, [p.get("title") or "" for p in shown_papers])
        for paper in shown_papers:
            hit = korean.get(" ".join(str(paper.get("title") or "").split()))
            if hit:
                paper["title_ko"] = hit
        if korean:
            print(f"  [제목] 한국어 병기 {len(korean)}건")
    except Exception as e:  # noqa: BLE001 — 번역이 없어도 메일은 원제로 나간다
        print(f"  [제목] 한국어 병기 실패(무시): {type(e).__name__}")

    # 카드에 인용한 원문 문장(저자 성능 보고·SOTA 주장)의 한국어 병기(2026-10-20 사용자 요청) — 한 묶음 호출, 숫자가 원문과
    # 다른 번역은 버린다(quote_ko). 실패하면 원문만 나간다(규칙 6).
    try:
        import quote_ko
        cards = list(result.get("papers") or [])
        korean_quotes = await quote_ko.translate(client, quote_ko.quotes_of(cards))
        attached = quote_ko.attach(cards, korean_quotes)
        if attached:
            print(f"  [인용문] 한국어 병기 {attached}건")
    except Exception as e:  # noqa: BLE001 — 번역이 없어도 메일은 원문으로 나간다
        print(f"  [인용문] 한국어 병기 실패(무시): {type(e).__name__}")

    # 카드마다 비전문가용 "쉽게 말하면"(2026-10-22, 처음 받은 팀장 "무슨 말인지 모르겠다") — 제목·초록만 보고 한 묶음 호출,
    # 입력에 없는 숫자가 든 설명은 버린다(plain_ko). 실패하면 설명 없이 나간다(규칙 6).
    try:
        import plain_ko
        cards = list(result.get("papers") or [])
        attached = plain_ko.attach(cards, await asyncio.wait_for(plain_ko.explain(client, cards), plain_ko.DEADLINE_S))
        if attached:
            print(f"  [쉬운 설명] {attached}건")
    except Exception as e:  # noqa: BLE001 — 설명이 없어도 메일은 나간다
        print(f"  [쉬운 설명] 실패(무시): {type(e).__name__}")

    # 카드마다 "우리 연구에 쓸 수 있는가"(2026-10-23 팀장 "너무 모델 개발 쪽이다", research_value) — 핵심 아이디어·공개 구현(사실)·
    # 활용 가능성(제안)·세미나에서 볼 점. 활용 관점이 없는 프로필(또는 migrate 전 표 없음)은 부르지 않는다. 마감은 단계 전체에 건다 —
    # 자료 조회·생성·폴백·검사·부착·기록까지. 실패하면 세 항목 없이 나간다(규칙 6).
    try:
        import narrative_store
        import research_value
        view = research_value.perspective(db_path, profile_id)
        cards = list(result.get("papers") or [])
        if view and cards:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + research_value.DEADLINE_S

            async def _value_stage():
                kept, dropped, engine = await research_value.generate(client, db_path, cards, view)
                try:
                    research_value.record(db_path, profile_id, narrative_store.reader_date(), view, engine, kept, dropped)
                except Exception as e:  # noqa: BLE001 — 기록 실패가 메일을 막지 않는다
                    print(f"  [활용 분석] 기록 실패(무시): {type(e).__name__}")
                # 자료 조회·기록은 동기라 wait_for 가 그 사이를 끊지 못한다 — 기록까지 끝낸 뒤, 카드에 붙이기 직전에 절대 마감을 다시 본다.
                # 붙이기가 마지막 단계라 마감을 넘긴 결과가 메일에 실리지 않는다(Codex 구현 검토 1·2차: 기록 지연 뒤에도 항목이 남았다).
                if loop.time() > deadline:
                    raise asyncio.TimeoutError
                return research_value.attach(db_path, cards, kept), len(dropped), engine
            attached, n_dropped, engine = await asyncio.wait_for(_value_stage(), research_value.DEADLINE_S)
            print(f"  [활용 분석] {attached}편 · 버린 항목 {n_dropped} · 엔진 {engine or '없음'}")
    except Exception as e:  # noqa: BLE001
        for paper in result.get("papers") or []:
            paper.pop("research_value", None)          # 마감에 걸려 일부만 붙은 상태로 나가지 않게
        print(f"  [활용 분석] 실패(무시): {type(e).__name__}")

    # 새 메일 양식의 자료(표·평가·그림·요점, 2026-12-23) — 켜진 프로필만. 모델을 부르는 동안 이벤트 루프를 막지 않게 스레드에서 돌고, 스스로 마감을
    # 지킨다(`mail_brief.BUILD_BUDGET_S`). 못 만들면 옛 양식으로 나간다(규칙 6).
    try:
        if result.get("papers") and _brief_on(profile_id):
            import mail_brief
            result["_brief"] = await asyncio.to_thread(mail_brief.build, db_path, profile_id, list(result["papers"]), digest.reader_date())
    except Exception as e:  # noqa: BLE001
        print(f"  [새 양식] 실패(옛 양식으로): {type(e).__name__}")
    # 이번 주 인기 논문(2026-12-29) — 새 양식에만 있는 칸이다. 핵심 논문의 선정·순위에는 관여하지 않는다.
    try:
        if result.get("_brief"):
            import hot_papers
            import mail_brief
            hot = await asyncio.to_thread(hot_papers.build, db_path, profile_id, result, datetime.now(timezone.utc), mail_brief.default_base(), is_weekly_review_day())
            if hot:
                result["hot_papers"] = hot
    except Exception as e:  # noqa: BLE001 — 부가 칸이다
        print(f"  [인기 논문] 실패(칸 없이): {type(e).__name__}")

    _attach_research_assets(result, profile_id)
    digest_text = digest.generate_digest(result, profile["name"] if profile else profile_id)
    import mail_ledger
    # 재수집 결과가 실제 발송한 개요를 덮지 않게 한다(2026-10-06).
    if not mail_ledger.already_sent_today(db_path, profile_id):
        research_profile.save_digest(db_path, profile_id, digest_text)

    # **소비 처리는 여기서 하지 않는다**(2026-09-08, §8-77).
    #
    # 예전에는 여기서 `mark_shown` 을 불렀다. 주석은 "다이제스트를 저장한 뒤에
    # 한다 — 앞 단계에서 예외가 나면 메일이 안 나가는데 그때 소비 처리까지
    # 해버리면 그 논문은 영영 안 나간다"고 적혀 있었다. **의도는 맞는데 막는
    # 범위가 스캔 실패까지였다** — 발송은 `scan_all_profiles` 가 이 함수를
    # 끝낸 뒤에 하므로, SMTP 가 죽은 날에도 논문은 이미 소비돼 있었다.
    #
    # 이제 **배달에 성공한 뒤에만** 소비 처리한다(scan_all_profiles·main 참고).
    # 발송하지 않는 경로(review_app 의 수동 스캔)는 소비하지 않는다 — 화면에서
    # 본 것과 메일로 받은 것은 다르고, 이 기록의 이름은 "내보냈다"이다.

    run_scope.__exit__(None, None, None)
    result["api_calls"] = run_scope.snapshot()
    result["api_calls_total"] = run_scope.total()
    deep_calls = run_scope.total() - search_calls
    print(f"  [계측] 실행 합계: {run_scope.format_summary()}")
    print(f"  [계측]   └ ③ 검색 {search_calls}회 + Deep Layer {deep_calls}회 "
          f"(⑦ 재현은 별도 프로세스라 여기 안 잡힌다 — 재현 로그를 따로 볼 것)")
    return result, digest_text


def _attach_research_assets(result: dict, profile_id: str) -> None:
    """두 실행 경로의 저장 전에 붙여 화면 기록과 수신자별 메일의 자료가 같게 한다."""
    try:
        from datetime import date
        import research_assets
        base = research_assets.default_base()
        # 메일 머리말도 KST 달력 날짜다. 05:00 경계의 발송 회차 날짜와 혼용하지 않는다.
        day = date.fromisoformat(digest.reader_date())
        result["_research_assets_day"] = day.isoformat()
        config = research_assets.load_config(base)
        result["research_assets"] = research_assets.pick_for_mail(profile_id, day, base)
        result["_research_assets_audience"] = config['audience'] if config else None
    except Exception:
        result.pop("research_assets", None)
        result.pop("_research_assets_audience", None)
        print("  [참고 자료] 선정 실패(절 없이 진행)")


async def record_weekly_diagnostics(db_path: Path, profile_id: str, result: dict,
                                    now: datetime | None = None) -> str | None:
    """월요일 운영 진단(`trend_report.build`)을 계산해 남긴다. **발송 뒤에 부른다.**

    이 글은 메일에 안 실린다(2026-09-19 — 기간 비교는 `window_movement` 와 겹치고 나머지는 운영 지표다).
    그런데 스캔 한가운데 있는 동안은 **메일이 이걸 기다렸다**: 2026-09-20 실측으로 `client=None`(네트워크 없음)
    으로도 프로필당 175초였고, 네 프로필이면 12분이 아침 메일 앞에 붙는다. client 를 주면 그 위에
    S2 인용망 조회까지 붙는데 그 경로가 예전에 300초를 넘겨 timeout 났던 자리다.
    **안 실리는 자료가 나가는 메일을 늦추면 안 된다**(규칙 6).

    실패해도 조용히 넘어간다 — 이미 메일은 나갔고 이건 개발·운영용 기록이다.
    """
    if not is_weekly_review_day(now):
        return None
    try:
        profile = research_profile.get_profile(db_path, profile_id)
        if not profile:
            return None
        text = await trend_report.build(db_path, profile, client=None, with_narrative=False)
        result["weekly_diagnostics"] = text
        import narrative_store as _ns
        _ns.save(db_path, profile_id, _ns.WEEKLY, text,
                 scan_id=result.get("scan_id"), window_days=7)
        print(f"  [동향] 주간 진단 {len(text):,}자 보관(메일 아님, 발송 뒤)")
        return text
    except Exception as e:  # noqa: BLE001 — 진단이 없어도 오늘 메일은 이미 나갔다
        print(f"  [동향] 주간 진단 실패(무시): {type(e).__name__}")
        return None


# 아침 순차 실행의 프로필 순서(2026-11-06 사용자 결정 — 우리팀 → 에이전트 → 로봇 → 비전). 그전엔 profile_id 가나다순이라 team_agent 가 맨 앞에서
# 그날 첫 arXiv 요청의 429 를 맞았다. 목록에 없는 새 프로필은 뒤에 가나다순으로 붙는다.
DAILY_ORDER = ("team_ai_advance", "team_agent", "team_robot", "team_vision")
RETRY_GAP_S = 120


def daily_order(profile_ids: list[str]) -> list[str]:
    return [p for p in DAILY_ORDER if p in profile_ids] + sorted(p for p in profile_ids if p not in DAILY_ORDER)


def _brief_on(profile_id: str) -> bool:
    """새 양식을 켠 프로필인가. 새 모듈을 불러오지 못해도 옛 양식의 동향과 메일은 그대로 간다."""
    try:
        import brief_trends  # noqa: F401 — 이어 쓰기까지 되는지 함께 본다
        import mail_brief
        return mail_brief.enabled(profile_id)
    except Exception as e:  # noqa: BLE001
        print(f"  [새 양식] 불러오기 실패(옛 양식으로): {type(e).__name__}")
        return False


def _delivered_digest(db_path: Path, profile_id: str) -> tuple[str, str] | None:
    """(평문, 날짜) — 저장된 평문이 **실제로 나간 메일**의 것일 때만. 평문은 발송 전에 저장되므로 시험 실행이나 발송 실패의 글일 수 있다."""
    last = research_profile.get_latest_digest(db_path, profile_id)
    if not last or not last[1]:
        return None
    saved = datetime.fromisoformat(last[1].replace("Z", "+00:00"))
    day = saved.astimezone(READER_TZ).date()
    with closing(sqlite3.connect(db_path)) as con, con:
        rows = con.execute("SELECT sent_at FROM mail_issues WHERE profile_id=? AND recipients_sent>0 ORDER BY sent_at DESC LIMIT 20", (profile_id,)).fetchall()
    for (at,) in rows:
        sent = datetime.fromisoformat(at.replace("Z", "+00:00"))
        if sent >= saved and sent.astimezone(READER_TZ).date() == day:
            return last[0], day.isoformat()
    return None


async def continue_trends(client, db_path: Path, profile_id: str, chains: list[dict], topics: str) -> list[dict]:
    """새 양식의 연구 동향. 기준은 마지막으로 **보낸** 글이고, 양식을 바꾼 첫날에는 저장해 둔 지난 메일 평문에서 되살린다."""
    import brief_trends
    import mail_brief
    import trend_chains
    state = brief_trends.previous(mail_brief.default_base(), profile_id)
    if state is None:
        try:
            last = _delivered_digest(db_path, profile_id)
            state = brief_trends.from_digest(last[0], trend_chains.load(db_path, profile_id, last[1]), last[1]) if last else None
        except Exception as e:  # noqa: BLE001 — 기준을 못 찾으면 기준 없이 새로 쓴다
            print(f"  [연구 동향] 지난 글 복원 실패(새로 씀): {type(e).__name__}")
    return await brief_trends.update(client, chains, state, topics, time.monotonic() + 600)


async def scan_all_profiles(
    db_path: Path, client: httpx.AsyncClient, max_pages: int = 10,
    send: bool = False,
) -> dict[str, dict]:
    """활성 프로필 전체를 순서대로 스캔한다 — cron이 부르는 진입점(설계
    문서 §2 "Scheduler"). 프로필 하나가 실패해도(예: 그 프로필만 core_topics
    없음, 혹은 그 시점 arXiv 장애) 나머지 프로필은 계속 처리한다 — 프로필
    간에 실패가 전파되면 안 된다는 게 이 함수의 핵심 설계 결정.

    send=True 면 프로필마다 그 프로필의 수신자에게 다이제스트를 보낸다
    (M8). 발송 결과도 summary 에 남는다 — cron 로그만 보고 "메일이 나갔나"를
    알 수 있어야 한다.

    returns {profile_id: {"status": "ok"|"error", ...}} — cron 로그에서
    무슨 일이 있었는지 한눈에 보이는 형태."""
    summary: dict[str, dict] = {}
    pending_diagnostics: list[tuple[str, dict]] = []

    async def one(profile_id: str) -> None:
        result, digest_text = await scan_and_digest(db_path, profile_id, client, max_pages=max_pages)
        entry = {
            "status": "ok", "run_status": result["run_status"],
            "s2_status": result.get("s2_status"),
            "candidates_found": result["candidates_found"],
            "scored_count": result["scored_count"],
        }
        if send:
            message = _deliver(db_path, profile_id, result, digest_text)
            entry["delivery"] = message
            # **실제로 사람에게 간 날만 소비 처리한다**(§8-77).
            # 실패한 날도, 수신자가 없어 안 보낸 날도 그 논문은 내일 후보로
            # 남아 다시 나갈 기회를 갖는다.
            if delivery_reached_someone(message):
                research_profile.mark_shown(
                    db_path, profile_id, result.get("papers") or [])
        summary[profile_id] = entry
        pending_diagnostics.append((profile_id, result))

    # 매일 도는 프로필만(2026-09-15) — schedule_frequency='manual' 프로필은 cron 이 건드리지 않는다. 순서는 고정(`daily_order`).
    deferred: list[tuple[str, float]] = []
    for profile_id in daily_order(research_profile.list_profiles(db_path, schedule="daily")):
        token = scan_search.ARXIV_DEFER.set(True)       # 첫 바퀴: arXiv 가 통째로 실패하면 S2·요약 전에 멈추고 뒤로 미룬다
        try:
            await one(profile_id)
        except scan_search.ArxivDeferred as e:
            deferred.append((profile_id, time.monotonic()))
            summary[profile_id] = {"status": "deferred", "detail": str(e)}
        except Exception as e:  # noqa: BLE001 — 한 프로필의 실패가 나머지를 막으면 안 됨
            summary[profile_id] = {"status": "error", "detail": str(e)}
        finally:
            scan_search.ARXIV_DEFER.reset(token)
    # 미룬 프로필은 한 번만 다시 돈다 — 이번엔 미루지 않으므로 arXiv 가 또 실패해도 S2 만으로 메일은 나간다(규칙 6). 실패 직후 바로 다시 부르면
    # 같은 429 를 맞으니 실패 시점에서 RETRY_GAP_S 는 띄운다(앞 프로필이 많으면 이미 지나 있다).
    for profile_id, failed_at in deferred:
        wait = RETRY_GAP_S - (time.monotonic() - failed_at)
        if wait > 0:
            await asyncio.sleep(wait)
        print(f"  [순서] {profile_id}: arXiv 실패로 미뤘던 프로필을 다시 돈다")
        try:
            await one(profile_id)
        except Exception as e:  # noqa: BLE001
            summary[profile_id] = {"status": "error", "detail": str(e)}

    # **모든 메일이 나간 뒤에 한 번**(2026-09-20 2차 지적). 프로필 루프 안에 두면 첫 메일만 안 기다리고
    # 둘째부터는 앞 프로필 진단을 기다린다 — 프로필당 175초라 네 번째 메일은 8분 45초를 더 기다렸다.
    # 메일 업무를 다 끝낸 다음에 진단을 몰아서 남긴다.
    for profile_id, result in pending_diagnostics:
        await record_weekly_diagnostics(db_path, profile_id, result)

    # 옛 주간 프로필 개선기(`profile_advisor.run_weekly`, 월요일·proposal_only)는 2026-09-17 에 지웠다 — 금요일 17:00 의
    # `agent_maintenance`(Claude 제안 → Codex 판정 → Python 검증·적용)가 같은 역할을 맡는다(운영 이력 1회, 제안 0건이었다).
    return summary


def _exit_message(summary: dict, code: int) -> str:
    """종료코드와 함께 stderr 에 남기는 한 줄. 2(저하)는 어느 프로필의 어느 소스가 죽었는지를 적는다 — 그전엔 1 의 문구를 그대로 타서
    "등록된 프로필 없음 — 종료코드 2" 로 찍혔다(2026-09-16 실측, 실제로는 arXiv 하나만 죽은 날). 로그만 보는 사람이 엉뚱한 원인을 쫓는다."""
    if code == 2:
        degraded = [f"{pid}(arXiv {e.get('run_status')} · S2 {e.get('s2_status')})" for pid, e in summary.items()
                    if e.get("run_status") == "failed" or e.get("s2_status") == "failed"]
        return f"[저하] 발송은 됐지만 검색 소스가 실패한 프로필: {', '.join(degraded) or '(불명)'} — 종료코드 2"
    failed = [pid for pid, e in summary.items() if e.get("status") != "ok" or delivery_failed(e.get("delivery"))]
    return f"[실패] {', '.join(failed) or '등록된 프로필 없음'} — 종료코드 {code}"


def _exit_code(summary: dict) -> int:
    """cron 이 읽을 종료코드. 0 = 그날 할 일을 다 했다.

    **왜 필요한가**(2026-09-07, ⑨): run_daily_scan.sh 가 status 를 로그에만
    찍고 항상 0 으로 끝나서 **실패한 날과 성공한 날을 바깥에서 구분할 수
    없었다.** 이 시스템은 "매일 오는 메일 자체가 파이프라인이 살아 있다는
    증거"라는 전제 위에 서 있는데(M8), 그 전제는 메일이 안 나간 날을 누군가
    알아챌 때만 성립한다. cron 종료코드가 그 신호다.

    실패로 치는 것: 프로필 스캔 예외(status=='error'), 발송 실패,
    그리고 **--all 인데 프로필이 하나도 없는 것** — cron 이 매일 도는데
    아무 일도 안 했다면 그건 조용한 날이 아니라 설정이 비어 있는 것이다.
    수신자가 없는 프로필은 실패가 아니다(의도된 설정 상태).

    **2 = 발송은 했지만 검색 소스 하나가 실패했다**(2026-09-14, 외부 검토 A). arXiv 가 11시간 넘게
    429 였던 날도 S2 만으로 메일이 나가 종료코드 0 이었다 — 바깥에서는 장애가 성공으로 보였다.
    한 소스 장애로 메일을 멈추지 않는 설계는 그대로 두고, 신호만 0 과 가른다(1 보다 약한 실패).
    """
    if not summary:
        return 1
    degraded = False
    for entry in summary.values():
        if entry.get("status") != "ok":
            return 1
        if delivery_failed(entry.get("delivery")):
            return 1
        if entry.get("run_status") == "failed" or entry.get("s2_status") == "failed":
            degraded = True
    return 2 if degraded else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="프로필(들)로 delta 검색 + 스코어링 + 다이제스트를 돌린다")
    parser.add_argument("profile_id", nargs="?", help="생략하고 --all을 주면 전체 프로필 순회")
    parser.add_argument("--all", action="store_true", help="등록된 프로필 전체를 순회(cron이 쓰는 모드)")
    parser.add_argument("--db", default=None, help="대상 SQLite DB 경로 (기본: server.DB_PATH)")
    parser.add_argument("--max-pages", type=int, default=10)
    parser.add_argument("--json", action="store_true", help="다이제스트 대신 원본 결과를 JSON으로 출력")
    parser.add_argument("--send", action="store_true",
                         help="다이제스트를 프로필 수신자에게 이메일로 발송(--all 과도 함께 쓸 수 있다)")
    args = parser.parse_args()
    if not args.all and not args.profile_id:
        parser.error("profile_id를 주거나 --all을 지정할 것")

    db_path = Path(args.db) if args.db else server.DB_PATH

    if args.all:
        async def _run_all() -> dict:
            async with httpx.AsyncClient() as client:
                return await scan_all_profiles(
                    db_path, client, max_pages=args.max_pages, send=args.send,
                )

        summary = asyncio.run(_run_all())
        # cron 로그(crontab 리다이렉트)에 그대로 남는 출력 — 사람이 나중에
        # 로그 파일만 보고도 그날 무슨 일이 있었는지 알 수 있어야 한다.
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        code = _exit_code(summary)
        if code:
            print(_exit_message(summary, code), file=sys.stderr)
        return code

    async def _run() -> tuple[dict, str]:
        async with httpx.AsyncClient() as client:
            return await scan_and_digest(db_path, args.profile_id, client, max_pages=args.max_pages)

    result, digest_text = asyncio.run(_run())

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    else:
        print(digest_text)

    if args.send:
        # --all 경로와 **같은 함수**를 쓴다(M8) — 발송 로직이 두 벌이면 한쪽만
        # 고치고 다른 쪽을 놓치는 사고가 난다(⑦ 트리거를 docker_runner.py 한
        # 곳에 모은 것과 같은 이유).
        message = _deliver(db_path, args.profile_id, result, digest_text)
        print(message)
        # --all 경로와 같은 규칙 — 실제로 간 뒤에만 소비 처리한다(§8-77).
        if delivery_reached_someone(message):
            research_profile.mark_shown(db_path, args.profile_id, result.get("papers") or [])
        if delivery_failed(message):
            # 발송 실패도 그날 기록은 남긴다 — `--all` 이 그렇게 한다(그쪽은 실패를 summary 에 담고 계속 간다).
            asyncio.run(record_weekly_diagnostics(db_path, args.profile_id, result))
            return 1
    # --all 경로와 같은 자리 — 메일 업무가 끝난 뒤 진단(main 은 동기라 여기서 다시 루프를 연다).
    asyncio.run(record_weekly_diagnostics(db_path, args.profile_id, result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
