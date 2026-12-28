"""batch_summarize.py — ④ 온디맨드 배치 요약 스크립트.

사람이 실행은 시키지만, 그 다음은 검색→선별→파싱→요약→검증→저장→재현까지 무인으로 돈다.
채팅으로 한 단계씩 승인받지 않는다 (docs/PROGRESS.md §8-2 방향).

요약 엔진 호출부는 summarize_engine.py (review_app.py 와 공유).
④⑤ 구간은 단일 패스 + 검증 1회만 한다 — 검증 실패해도 자동 재시도하지 않는다.
이건 이 하네스의 핵심 설계 원칙(검증기를 루프 판정자로 쓰지 않는다)을 그대로 지킨다.

2026-08-24: ⑥ 사람 승인 게이트를 하네스 전체에서 없앴다 — "코드 재현까지
다 끝난 상태로 자동 이메일을 보내야 하는데 승인 버튼을 언제 누르냐"는
지적을 받아들인 것. 그래서 ④⑤가 끝나면(요약 저장) 곧바로 ⑦(코드 재현)이
자동으로 시작된다(docker_runner.launch_background) — 사람이 따로 승인할
필요가 없다. review_status 컬럼 자체는 DB에 남아있지만(값은 항상
'pending') 더 이상 어떤 흐름도 이 값으로 무언가를 막지 않는다.

사용법:
    python batch_summarize.py --ids 2505.13033 2405.15793
    python batch_summarize.py --title "TSPulse"
    python batch_summarize.py --keyword "LoRA fine-tuning summarization" --top-n 3

필요 파일: .env (GOOGLE_API_KEY, GROQ_API_KEY 중 최소 하나) — 저장소 루트, gitignore 대상.
"""

from __future__ import annotations

from contextlib import closing

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

import httpx

import docker_runner
import storage
import server
import summarize_engine as engine


def _write_progress(path: str | None, **fields) -> None:
    """review_app.py가 이 스크립트를 별도 프로세스로 띄우고("취소"가 실제로
    눌리게 하려면 Streamlit의 한 스크립트 실행 안에 갇혀 있으면 안 된다,
    2026-08-19) 진행률을 알아야 할 때만 쓰는 선택적 훅이다 — --progress-file
    없이 터미널에서 직접 돌리는 기존 사용법은 전혀 안 바뀐다. 매번 전체
    상태를 새로 써서(부분 갱신 아님) review_app.py가 읽는 도중에 절반만
    쓰인 파일을 보는 일이 없게 한다(JSON 파싱 중간에 파일이 안 바뀜)."""
    if not path:
        return
    Path(path).write_text(json.dumps(fields), encoding="utf-8")


async def _abstract_only_outcome(client, paper: dict | None, title: str,
                                 doi: str, why: str) -> dict:
    """본문을 못 받았을 때의 마지막 갈래 — 초록이라도 정리해서 돌려준다.

    **함수로 뺀 이유**(2026-09-04). 처음엔 "PDF 링크는 있는데 받기 실패" 갈래에만
    넣었는데, 실측에서 상위 6편 중 4편이 그 앞의 **조기 반환**에 걸렸다:

        if not pdf_url:
            return {... "detail": "arXiv ID 도 오픈액세스 PDF 링크도 없음"}

    링크 자체가 없으면 초록을 볼 기회도 없이 튕겼다. 4번 논문은 초록이
    있는데도 거기서 나가 영어 원문이 그대로 메일에 실렸다.
    본문을 못 받는 갈래가 셋(링크 없음 / 수집 실패 / Unpaywall 도 실패)인데
    처리가 한 곳에만 있었다 — **모이는 곳을 하나로 만든다.**

    초록이 비어 있으면 OpenAlex 로 보강한다(§8-49). 그래도 없으면
    정리를 못 만들고, 그때는 원래 실패로 돌려보낸다 — 없는 걸 지어내지 않는다.
    """
    abstract = ((paper or {}).get("abstract") or "").strip()
    if not abstract and doi:
        abstract = await server.resolve_openalex_abstract(doi)
        if abstract:
            print(f"  [초록] OpenAlex 에서 보강 ({len(abstract):,}자) — {title[:40]}")
    brief = await engine.summarize_abstract(client, title, abstract) if abstract else ""
    if brief:
        # **왜 초록만인지를 남긴다**(2026-09-21). 예전엔 `why` 를 여기서 버리고 detail 을
        # "본문 비공개" 로 덮었다. 그래서 로그만 봐서는 링크가 없었는지 · 받다 실패했는지 ·
        # Unpaywall 이 조용히 꺼져 있었는지 **구분할 수 없었다** — 원인을 찾으려고 운영 밖에서
        # 논문을 손으로 다시 받아 봐야 했다(§8-184). 한 줄이면 다음엔 로그로 끝난다.
        print(f"  [초록만] {title[:44]} — {why}")
        return {"arxiv_id": "", "status": "abstract_only", "brief": brief,
                "detail": f"본문 비공개 — 초록만 확인 ({why})"}
    print(f"  [본문 실패] {title[:44]} — {why}")
    return {"arxiv_id": "", "status": "fetch_failed", "detail": why}


def arxiv_outage(detail: object) -> bool:
    """arXiv 쪽 장애(한도 초과·서버 오류·시간 초과)로 실패했나. 논문 문제(404·추출 실패)와 가른다.

    2026-09-14 실측: export API 가 11시간 넘게 429 를 돌려 검색도 본문 수집도 전부 막혔다.
    이 경우 같은 실행의 다음 논문도 똑같이 막히므로(한 편당 재시도 대기 최대 7.5분) 더 시도할
    이유가 없다 — 호출부가 이 신호로 남은 논문을 초록 경로로 돌린다. 판정은 오류 문구 대조다
    (http_client.http_error_to_message 와 httpx 예외 문구)."""
    text = str(detail or "")
    return any(k in text for k in ("(429)", "429 ", "HTTP 5", "503", "502", "504", "응답 시간 초과", "Timeout"))


def _summary_already_saved(arxiv_id: str) -> bool:
    """이 id 로 저장된 요약이 있는가. 오픈액세스 경로의 재요약을 막는다.

    `run_profile_scan._summary_exists` 와 같은 판단이지만 여기서 한 번 더
    본다 — 그쪽은 검색 결과의 `arxiv_id` 로 거르는데 저널 논문은 그 시점에
    `arxiv_id` 가 없고 합성 ID 는 PDF 를 받은 뒤에야 생긴다.
    """
    if not arxiv_id:
        return False
    with closing(storage.db()) as con, con:
        return con.execute(
            "SELECT 1 FROM summaries WHERE arxiv_id=?", (arxiv_id,)
        ).fetchone() is not None


# 2026-09-10: 후보 3개의 설치(각 15분)·실행·clone 시간을 허용한다.
# 1시간은 운영 대기 정책이며 처리시간 실측치가 아니다. 넘으면 이유를 메일에 싣는다.
REPRO_WAIT_SECONDS = 3600.0
REPRO_POLL_SECONDS = 1.0


async def _wait_reproduction(arxiv_id: str) -> dict:
    """기존 worker의 종료 신호와 결과를 읽는다. 여기서 재현을 시작하지 않는다."""
    stem = arxiv_id.replace("/", "_")
    marker = server.REPRO_DIR / f"{stem}.running"
    deadline = time.monotonic() + REPRO_WAIT_SECONDS
    while marker.exists():
        if time.monotonic() >= deadline:
            return {"status": "timeout", "success": None,
                    "reason": f"대기 상한({REPRO_WAIT_SECONDS / 60:g}분) 초과 — 작업 완료 미확인"}
        await asyncio.sleep(REPRO_POLL_SECONDS)
    # launch_background가 이미 성공한 논문은 실행하지 않는다. 이 갈래는
    # 기존 DB의 성공 기록을 사용하며 새 실행을 했다고 표시하지 않는다.
    with closing(storage.db()) as con, con:
        row = con.execute("SELECT success, exit_code, stage FROM repro_results "
                          "WHERE arxiv_id=? AND success=1 LIMIT 1", (arxiv_id,)).fetchone()
    if row:
        return {"status": "cached", "success": True, "exit_code": row["exit_code"]}
    # 마커가 없다는 사실만으로 성공을 만들지 않는다. 최종 JSON이 있어야
    # 저장소 없음·실행 실패도 그 작업의 실제 결과로 표시할 수 있다.
    log_path = server.REPRO_DIR / f"{stem}.log"
    if log_path.exists():
        raw = log_path.read_text(encoding="utf-8", errors="replace")
        for start in reversed([i for i, c in enumerate(raw) if c == "{" and (i == 0 or raw[i - 1] == "\n")]):
            try:
                result = json.loads(raw[start:])
            except json.JSONDecodeError:
                continue
            if result.get("arxiv_id") == arxiv_id and isinstance(result.get("success"), bool):
                return {"status": "completed", **result}
    return {"status": "unconfirmed", "success": False,
            "reason": "작업 종료 후 결과 기록을 확인하지 못함"}


async def _fetch_open_access(client, pdf_url: str, title: str, doi: str) -> tuple[dict | None, str]:
    """arXiv 밖 논문의 본문을 받아 본다. 못 받으면 `(None, 왜)` 를 돌려준다.

    **S2 의 openAccessPdf 는 못 믿는다.** 2026-09-04 실측: 그 링크를 가진 5편 중 1편은 403,
    4편은 PDF 가 아니라 초록·로그인 HTML 이 왔다. 링크가 있다는 것과 받을 수 있다는 건 다르다.
    2026-09-21 실측도 같다 — MDPI 는 403(브라우저 UA 로도 동일), nature.com 은 3KB 봇월을 200 으로 준다.

    **Unpaywall 을 링크가 없을 때도 묻는다**(2026-09-21). 예전엔 이 폴백이 `except` 안에만
    배선돼 있어서 **"링크가 처음부터 없음" 갈래는 DOI 를 쥐고도 바로 초록으로 갔다.** 본문을 못 받는
    갈래가 셋(링크 없음 / 수집 실패 / Unpaywall 도 실패)인데 회수 시도는 한 곳에만 있었다 —
    `_abstract_only_outcome` 과 같은 교훈이고, 이번엔 **시도하는 쪽**을 모은다.

    **회수율을 과장하지 않는다.** 2026-09-04 정정: Unpaywall 이 URL 을 돌려준다는 것만 보고 20% 라고
    썼는데 그 URL 이 실제로 PDF 를 주는지는 안 봤다 — 끝까지 받아보니 5편 중 0편이었다.
    2026-09-21 실측도 낮다: 그날 저널 13편 중 OpenAlex 기준 PDF 직링크가 있는 건 2편이고 그 2편도
    실제로 받으면 실패했다. 그래도 남겨 둔다 — 저장소(PMC·기관 리포지터리)에 사본이 있는 논문에는
    실제로 듣는다. 다만 "이걸 넣었으니 해결됐다"고 세지 않는다.
    """
    tried: set[str] = set()
    why = "본문을 받을 링크가 없음"
    if pdf_url:
        tried.add(pdf_url)
        try:
            return await server.fetch_pdf_from_url(
                pdf_url, title, source_note=f"open-access: {doi or pdf_url}"), ""
        except Exception as e:  # noqa: BLE001 — 링크가 초록·로그인 페이지인 경우가 흔하다
            why = f"오픈액세스 PDF 수집 실패: {type(e).__name__} {str(e)[:120]}"
    if not doi:
        return None, why
    # **주소가 없으면 Unpaywall 은 조용히 꺼진다**(server.py 의 UNPAYWALL_EMAIL 가드).
    # 그 침묵 때문에 이 폴백이 한 번도 안 돈 것을 몇 주 동안 못 봤다(2026-09-21, §8-184).
    # 그래서 꺼져 있다는 것을 **이유 문자열에 남긴다** — server 의 계약은 그대로 둔다.
    if not getattr(server, "UNPAYWALL_EMAIL", ""):
        return None, f"{why} · Unpaywall 미설정(UNPAYWALL_EMAIL)"
    try:
        alt = await server.resolve_unpaywall_pdf(doi)
    except Exception as alt_err:  # noqa: BLE001 — 원래 실패로 되돌린다
        # 왜 실패했는지는 남긴다. 조용히 삼키니 "폴백이 왜 안 걸렸나"를 로그만으로는 알 수 없었다.
        return None, f"{why} · Unpaywall 조회 실패({type(alt_err).__name__})"
    url = (alt or {}).get("url") or ""
    if url and url in tried:
        # **"이미 실패한 그 URL" 과 "사본이 없음" 은 다르다**(2026-09-21 Codex 검토 B3).
        # 둘을 한 문구로 합치면 로그를 근거로 "이 논문은 OA 가 아니다" 라고 잘못 읽는다.
        return None, f"{why} · Unpaywall 도 같은 URL 만 알고 있음"
    if not url:
        # resolver 는 best_oa_location 하나만 본다 — 모든 사본의 부재를 증명하지 않는다.
        return None, f"{why} · Unpaywall 의 대표 사본 없음"
    try:
        got = await server.fetch_pdf_from_url(
            url, title or (alt or {}).get("title") or "",
            source_note=f"open-access(unpaywall): {doi}")
    except Exception as e:  # noqa: BLE001
        return None, f"{why} · Unpaywall 사본도 수집 실패({type(e).__name__})"
    print(f"  [본문] Unpaywall 로 복구 — {title[:40]}")
    return got, ""


async def _process_paper(client: httpx.AsyncClient, arxiv_id: str, on_progress=None,
                          paper: dict | None = None, wait_for_repro: bool = False,
                          skip_arxiv_fetch: bool = False) -> dict:
    """paper 를 주면 arXiv 밖 논문(저널 오픈액세스)도 처리한다(2026-09-02).

    왜 여기서 분기하나: ⑦ 재현 트리거를 소유한 지점이 이 함수라(CLAUDE.md 5)
    새 경로를 옆에 만들면 전이 지점이 둘이 된다. 본문을 어디서 받든 그 뒤는
    같은 한 줄기로 흐르게 둔다.

    arXiv 밖 논문은 fetch_pdf_from_url → ingest_local_pdf 경로를 탄다. 그
    함수들은 이미 있고 docstring 에 "S2 검색 결과의 open_access_pdf 필드용"
    이라고 적혀 있다 — 쓰이기를 기다리고 있던 배선이다. 합성 ID(pdf-<해시>)가
    나오면 그 뒤 저장·검증·재현은 arXiv 논문과 완전히 같다.
    """
    cached = bool(wait_for_repro and arxiv_id and _summary_already_saved(arxiv_id))
    if cached:
        fetch_result = {}
    elif not arxiv_id:
        pdf_url = (paper or {}).get("open_access_pdf")
        title = (paper or {}).get("title") or ""
        doi = (paper or {}).get("doi") or ""
        fetched, why = await _fetch_open_access(client, pdf_url, title, doi)
        if fetched is None:
            # 본문을 못 받아도 초록은 볼 수 있다 — 여기서 튕기지 않는다.
            return await _abstract_only_outcome(client, paper, title, doi, why)
        arxiv_id = fetched["arxiv_id"]
        print(f"[{arxiv_id}] 오픈액세스 PDF 수집됨 ({fetched.get('text_chars', 0):,}자) — {title[:40]}")
        fetch_result = fetched

        # **여기서 다시 한 번 기존 요약을 본다**(2026-09-08, 외부 검토가 잡았다).
        #
        # 호출부(run_profile_scan)의 스킵은 `arxiv_id` 가 있을 때만 걸린다.
        # 저널 논문은 검색 결과로 도착할 때 `arxiv_id=None` 이라 그 문을 못
        # 지나고, **합성 ID 는 바로 이 줄에서야 생긴다.** 그래서 이미 요약한
        # 저널 논문이 다시 후보가 되면 요약을 또 만들고 ⑦ 도 다시 띄웠다 —
        # 검토의 재현에서 요약 호출 2회·⑦ 트리거 2회였다. 무료 한도를 그대로
        # 태우는 낭비이고, §8-77 로 후보가 다시 올라올 수 있게 되면서 실제로
        # 일어날 수 있는 경로가 됐다.
        if _summary_already_saved(arxiv_id):
            print(f"[{arxiv_id}] 이미 요약이 있다 — 다시 만들지 않는다")
            if not wait_for_repro:
                return {"arxiv_id": arxiv_id, "status": "done",
                        "detail": "이미 요약 저장됨", "skipped": True}
            cached = True
    else:
        # **arXiv 논문도 본문을 못 받으면 초록으로 간다**(2026-09-14, 외부 검토 A·D). 초록 갈래가
        # `arxiv_id` 없는 논문에만 있어서, S2 가 초록까지 준 arXiv 논문이 arXiv 장애 날 각주로
        # 밀렸다 — 9/14 05:00 메일은 내용 자리 0/6 에 "본문을 받을 수 있는 신규 논문은 없었습니다".
        # 초록 정리는 summaries 에 안 들어가고 ⑦ 도 안 띄운다(아래 launch_background 앞에서 반환).
        title = (paper or {}).get("title") or ""
        doi = (paper or {}).get("doi") or ""
        if skip_arxiv_fetch:
            print(f"[{arxiv_id}] arXiv 장애 중 — 본문 수집을 건너뛰고 초록으로")
            out = await _abstract_only_outcome(
                client, paper, title, doi, "arXiv 장애로 이번 실행은 본문 수집을 건너뜀")
            return {**out, "arxiv_outage": True}
        print(f"[{arxiv_id}] fetch_paper...")
        fetch_result = json.loads(await server.fetch_paper(server.FetchPaperInput(arxiv_id=arxiv_id)))
        if "error" in fetch_result:
            print(f"[{arxiv_id}] fetch 실패: {fetch_result}")
            outage = arxiv_outage(fetch_result.get("error"))
            if paper is not None:
                out = await _abstract_only_outcome(
                    client, paper, title, doi, f"arXiv 본문 수집 실패: {fetch_result.get('error')}")
                if out["status"] == "abstract_only":
                    return {**out, "arxiv_outage": outage}
            return {"arxiv_id": arxiv_id, "status": "fetch_failed", "detail": fetch_result,
                    "arxiv_outage": outage}

    used_engine, verification, retracted = "stored", {}, None
    if not cached:
        # get_paper_text(MCP 도구)는 채팅 컨텍스트 절약용 80,000자 상한이 있다 —
        # 여기서는 원문 전체를 읽는다. 길면 summarize_engine 이 알아서 청크로 나눈다.
        paper_text = server.read_full_text(arxiv_id)

        # 서베이/리뷰 논문은 결정적 키워드 규칙으로 감지해 전용 템플릿을 쓴다
        # (판단은 LLM이 아니라 코드가 한다 — engine.select_template 참고).
        template = engine.select_template(fetch_result.get("title", ""))

        print(f"[{arxiv_id}] 요약 생성 중...")
        summary, used_engine, coverage = await engine.summarize(
            client, paper_text, template, on_progress=on_progress)
        print(f"[{arxiv_id}] {used_engine} 로 생성됨 ({len(summary)}자, 원문 {coverage * 100:.0f}% 실측)")

        # coverage 는 **실제로 들어간 청크** 기준 실측값이다(2026-09-07, §8-70).
        # 저장 시점에 다시 계산하면 어느 청크가 성공했는지를 모른다.
        save_result = json.loads(
            await server.save_summary(server.SaveSummaryInput(
                arxiv_id=arxiv_id, markdown=summary, engine=used_engine, coverage=coverage))
        )
        verification = save_result.get("verification", {})

        # ⑧ 철회 여부 조회(M5, 2026-08-28) — OpenAlex 싱글턴 1회 + 필요 시
        # Crossref 교차확인. 실패해도 None 으로 떨어지고 파이프라인은 계속된다.
        retracted = await server.refresh_retraction_status(arxiv_id)

    # ⑥ 승인 게이트 없이 곧바로 ⑦로 넘어간다(2026-08-24, 모듈 docstring
    # 참고). 메일 경로는 같은 트리거로 시작한 작업의 종료까지 기다린다.
    # UI의 비동기 실행 방식과 Docker 실행·격리 정책은 바꾸지 않는다.
    repro_msg = docker_runner.launch_background(arxiv_id)
    repro_started = time.monotonic()
    reproduction = await _wait_reproduction(arxiv_id) if wait_for_repro else None
    repro_wait_seconds = time.monotonic() - repro_started if wait_for_repro else 0.0

    print(
        f"[{arxiv_id}] 완료 — engine={used_engine} "
        f"pass_ratio={verification.get('pass_ratio')} "
        f"({verification.get('matched')}/{verification.get('total_numbers')}) "
        f"— ⑦ {repro_msg}"
    )
    return {"arxiv_id": arxiv_id, "status": "done", "engine": used_engine,
            "repro": repro_msg, "is_retracted": retracted, "skipped": cached,
            "reproduction": reproduction, "repro_wait_seconds": repro_wait_seconds, **verification}


class SearchFailed(RuntimeError):
    """검색 자체가 안 됐다 — "결과 0건"과 다르다."""


def _papers_of(raw: str, source: str) -> tuple[list[dict], str | None]:
    """검색 도구의 JSON → (논문, 실패 사유). 실패도 JSON 으로 와서 `papers` 만 읽으면 429 가 "결과 없음"이 된다(2026-12-28 Codex 검토)."""
    result = json.loads(raw)
    return result.get("papers") or [], (f"{source}: {result['error']}" if result.get("error") else None)


async def _resolve_targets(args: argparse.Namespace) -> list[str]:
    if args.ids:
        return args.ids

    if args.title:
        papers, failed = _papers_of(await server.arxiv_search_papers(
            server.ArxivSearchInput(query=args.title, max_results=1)), "arXiv")
        if failed:
            raise SearchFailed(failed)
        if not papers:
            print(f"'{args.title}' 검색 결과 없음")
            return []
        return [papers[0]["arxiv_id"]]

    if args.keyword:
        arxiv_papers, arxiv_failed = _papers_of(await server.arxiv_search_papers(
            server.ArxivSearchInput(query=args.keyword, max_results=args.top_n * 3)), "arXiv")
        s2_papers, s2_failed = _papers_of(await server.s2_search_papers(
            server.S2SearchInput(query=args.keyword, limit=args.top_n * 3)), "Semantic Scholar")
        failures = [f for f in (arxiv_failed, s2_failed) if f]
        combined = arxiv_papers + s2_papers
        if failures and not combined:      # 하나라도 실패했고 받은 것이 없으면 "없다"고 말할 수 없다
            raise SearchFailed(" / ".join(failures))
        if failures:
            print(f"[경고] 일부 검색 실패 — 나머지 결과로만 고른다: {' / '.join(failures)}", file=sys.stderr)
        if not combined:
            print(f"'{args.keyword}' 검색 결과 없음")
            return []
        ranked = json.loads(
            await server.dedupe_and_rank_papers(
                server.SelectPapersInput(papers=combined, top_k=args.top_n)
            )
        )
        return [p["arxiv_id"] for p in ranked.get("papers", []) if p.get("arxiv_id")]

    return []


async def main() -> None:
    parser = argparse.ArgumentParser(description="paper-harness ④ 온디맨드 배치 요약")
    parser.add_argument("--ids", nargs="+", help="arXiv ID 직접 지정 (복수 가능)")
    parser.add_argument("--title", help="논문 제목으로 검색해서 1편 처리")
    parser.add_argument("--keyword", help="키워드로 검색해서 상위 N편 처리")
    parser.add_argument("--top-n", type=int, default=3, help="--keyword 모드에서 선별할 편수")
    parser.add_argument(
        "--progress-file",
        help="review_app.py 전용 — 진행률을 이 경로에 JSON으로 계속 써준다(선택, "
             "터미널 직접 실행 시엔 안 줘도 됨)",
    )
    args = parser.parse_args()

    if not (args.ids or args.title or args.keyword):
        parser.error("--ids, --title, --keyword 중 하나는 지정해야 함")
    if not engine.gemini_key_names() and not engine.ENV.get("GROQ_API_KEY"):
        parser.error(".env 에 GOOGLE_API_KEY 또는 GROQ_API_KEY 가 필요함")

    try:
        async with httpx.AsyncClient() as client:
            targets = await _resolve_targets(args)
            if not targets:
                print("처리할 논문이 없음")
                return
            print(f"대상 {len(targets)}편: {targets}")
            _write_progress(args.progress_file, total=len(targets), done=0, targets=targets)

            results = []
            for i, arxiv_id in enumerate(targets):
                # 청크 하나 시도할 때마다 progress 파일에 "지금 몇 번째
                # 청크"까지 얹어준다 — Groq 폴백은 청크 간격이 60초라 큰
                # 논문은 한 편에 최대 31분까지 걸리는데, 이 콜백 없이는
                # 그 시간 내내 progress 파일이 done 카운트 그대로라
                # review_app.py 화면이 몇십 분씩 안 바뀌어 "멈춘 것처럼
                # 보인다"는 지적을 그대로 반복했다(2026-08-19, "거의 10분째
                # 이 상태야").
                def _on_chunk_progress(engine_label, chunk_num, total_chunks):
                    _write_progress(
                        args.progress_file, total=len(targets), done=i,
                        targets=targets, results=results,
                        stage=f"{arxiv_id} 처리 중 — {engine_label} · 청크 {chunk_num}/{total_chunks}",
                    )
                try:
                    results.append(await _process_paper(client, arxiv_id, on_progress=_on_chunk_progress))
                except Exception as e:  # noqa: BLE001
                    print(f"[{arxiv_id}] 처리 실패: {e}", file=sys.stderr)
                    results.append({"arxiv_id": arxiv_id, "status": "error", "detail": str(e)})
                # results도 매번 같이 써준다 — 예전엔 done 카운트만 넘겨서
                # review_app.py가 "몇 번째 시도까지 끝났나"만 알고 "그 시도가
                # 성공했는지 실패했는지, 실패라면 왜인지"는 로그 파일에만
                # 남고 화면엔 전혀 안 보였다("2개 처리 중인데 1개만 올라오고
                # 왜 실패했는지 모르겠다" 지적, 2026-08-19). 여기선 stage를
                # 안 넘겨서(이 논문은 끝났으니) 화면에서 자연히 사라진다 —
                # _write_progress가 매번 전체를 새로 쓰지 부분 갱신이 아니라서
                # 명시적으로 지울 필요 없이 그냥 안 넣으면 된다.
                _write_progress(
                    args.progress_file, total=len(targets), done=i + 1,
                    targets=targets, results=results,
                )
    finally:
        # 정상 종료·예외 둘 다 여기로 온다 — review_app.py가 이 파일의
        # 존재 여부로 "아직 진행 중"을 판단하므로(_read_search_job 참고)
        # 끝났으면(취소가 아니라 스스로 끝났으면) 반드시 지운다. "취소"로
        # 죽었을 때(SIGTERM)는 이 finally 자체가 못 돌기 때문에, 그 경우의
        # 정리는 review_app.py의 _cancel_search_job이 직접 맡는다.
        if args.progress_file:
            Path(args.progress_file).unlink(missing_ok=True)

    print("\n=== 결과 요약 ===")
    for r in results:
        print(r)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except SearchFailed as e:
        sys.exit(f"검색 실패 — {e}")
