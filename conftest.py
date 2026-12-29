"""테스트는 임시 DB 를 매번 새로 만든다 — schema_guard(§8-98)의 "빈 DB 가 아니면 DDL 을 안
돌린다" 규칙은 운영 DB 를 지키기 위한 것이지 테스트를 막기 위한 것이 아니다. 여기서 허용
플래그를 켠다. 가드 자체를 검사하는 테스트는 monkeypatch.delenv 로 다시 끈다."""
import os
import tempfile

os.environ.setdefault("PAPER_HARNESS_APPLY_DDL", "1")
# **테스트 세션의 데이터 디렉터리를 운영 `data/` 에서 뗀다**(2026-09-16, Codex 구조 검토 ④-2). 그전엔 DDL 플래그만 켜서,
# `server.py` 가 import 되며 도는 `_init_storage()` 와 `storage.DB_PATH` 기본값으로 가는 코드가 운영 DB 에 표·행을 만들 수 있었다
# (9/16 실측: code_ladder 표 + 행 3개). 사용자가 PAPER_HARNESS_DATA 를 직접 준 경우는 존중한다. 픽스처(`data/fixtures/…`)는 저장소
# 상대 경로 리터럴이라 영향이 없다.
os.environ.setdefault("PAPER_HARNESS_DATA", tempfile.mkdtemp(prefix="paper-harness-test-"))

import pytest


@pytest.fixture(autouse=True)
def _no_real_feedback_config(monkeypatch):
    """운영 `.env` 에 반응 버튼 설정이 들어간 뒤(2026-09-15)로는 테스트가 실제 웹앱 URL·비밀키로 링크를 서명하고 실패 출력에
    그 URL 을 찍었다. 테스트는 기본으로 설정 없음에서 돌고, 필요한 테스트만 가짜 값을 넣는다(test_feedback_links.configured)."""
    import summarize_engine as engine
    for name in ("FEEDBACK_WEBAPP_URL", "FEEDBACK_HMAC_SECRET", "FEEDBACK_PAGE_URL"):
        monkeypatch.setitem(engine.ENV, name, "")


@pytest.fixture(autouse=True)
def _no_real_gemini_retry_wait(monkeypatch):
    """Gemini 재시도 앞의 대기(15·30·60초, 2026-12-08)를 테스트에서는 실제로 잠들지 않게 한다. 실패를 흉내 내는 요약 테스트가
    재시도마다 잠들어 한 파일이 300초를 넘겼다. 대기 **값**은 덮지 않는다 — 값이 0 으로 바뀌는 회귀를 시험이 잡아야 한다
    (Codex 검토). 혼잡 상태 표지도 테스트마다 초기화한다 — 앞 테스트의 실패가 뒤 테스트의 재시도 횟수를 바꾸면 안 된다."""
    import summarize_engine as engine

    async def no_sleep(seconds):
        return None
    monkeypatch.setattr(engine, "_retry_sleep", no_sleep)
    monkeypatch.setattr(engine, "_gemini_degraded", False)


@pytest.fixture(autouse=True)
def _no_real_s2_bundle(monkeypatch):
    """S2 묶음 검색(2026-12-25)은 `find_new_papers_since` 를 가짜로 덮은 기존 스캔 테스트를 비켜 실제 API 를 친다. 기본은 "못 쓴다"(None)라
    스캔이 키워드별 검색으로 돌아가고, 묶음 자체를 보는 테스트는 `_real_search_bundle_since` 를 되살린다."""
    import s2_delta

    async def unavailable(*args, **kwargs):
        return None
    monkeypatch.setattr(s2_delta, "_real_search_bundle_since", s2_delta.search_bundle_since, raising=False)
    monkeypatch.setattr(s2_delta, "search_bundle_since", unavailable)


@pytest.fixture(autouse=True)
def _no_real_shadow_search(monkeypatch):
    """주간 에이전트가 적용 직전에 격리 검색(shadow_search)을 부른다(2026-09-17). 테스트가 실제 arXiv·S2 를 치면 안 된다 —
    검색 함수를 덮으면 그 아래를 가짜로 대는 다른 테스트가 깨지므로(첫 시도에서 74개), **호출 지점**(`agent_maintenance.shadow_of`)만 끈다.
    격리 검색 자체는 test_shadow_search 가 자기 가짜로, 연결은 test_agent_maintenance 가 shadow_of 를 다시 살려 검증한다."""
    import agent_maintenance
    if not hasattr(agent_maintenance, "_real_shadow_of"):
        agent_maintenance._real_shadow_of = agent_maintenance.shadow_of      # 원 함수 보관 — 연결을 검증하는 테스트가 되살린다
    monkeypatch.setattr(agent_maintenance, "shadow_of", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _no_real_link_audit_network(monkeypatch):
    """발송 직전 링크 감사(2026-09-30)가 테스트에서 실제 DNS·HTTP 를 치지 않게 한다. DNS 는 공인 주소 하나로 답하고, 리다이렉터 확인은
    실패시킨다(= doi.org 링크는 막힌다). 감사 자체를 보는 테스트(test_mail_link_audit)는 자기 가짜를 다시 넣는다.
    프로세스 공유 판정 캐시도 테스트마다 비운다 — 앞 테스트의 판정이 뒤 테스트로 새면 안 된다."""
    import link_policy

    def refuse(url, timeout):
        raise ConnectionError(f"테스트에서 실제 HTTP 호출: {url!r}")
    monkeypatch.setattr(link_policy, "_dns_lookup", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(link_policy, "_http_probe", refuse)
    monkeypatch.setattr(link_policy, "_SHARED", None)


@pytest.fixture(autouse=True)
def _no_real_sota_lookups(monkeypatch, tmp_path_factory):
    """성능 동향·외부 신호(2026-09-30)가 테스트에서 실제 네트워크·헤드리스 에이전트를 부르지 않게 한다. S2·HF·GitHub 는 조회 실패,
    arXiv HTML 표는 없음, 외부 조사 에이전트는 실패(= "외부 비교 미완료")로 간다. 각 모듈 테스트는 자기 가짜를 다시 넣는다."""
    import adoption_signals
    import external_evidence
    import research_frontier

    def refuse(url, *args, **kwargs):
        raise ConnectionError(f"테스트에서 실제 HTTP 호출: {url!r}")

    def no_agent(prompt, timeout):
        raise ConnectionError("테스트에서 실제 헤드리스 에이전트 호출")
    monkeypatch.setattr(adoption_signals, "_get_json", refuse)
    monkeypatch.setattr(adoption_signals, "_post_json", refuse)
    monkeypatch.setattr(external_evidence, "_real_fetch", external_evidence._fetch, raising=False)   # 받기 함수 자체를 보는 테스트용
    monkeypatch.setattr(external_evidence, "_fetch", refuse)
    monkeypatch.setattr(external_evidence, "_run_agent", no_agent)
    # 가짜 응답도 운영 로그에 남았으므로 테스트마다 저장 경로를 격리한다(2026-10-13).
    monkeypatch.setattr(external_evidence, "AGENT_LOG_DIR", tmp_path_factory.mktemp("frontier-agent"))
    monkeypatch.setattr(research_frontier, "_arxiv_tables", lambda arxiv_id: [])
    monkeypatch.setattr(research_frontier, "_HTML_CACHE", {})
    monkeypatch.setattr(research_frontier, "_CALLED_ON", set())
    monkeypatch.setattr(research_frontier, "_RESULTS", {})
    monkeypatch.setattr(research_frontier, "_SIGNALS", {})
    monkeypatch.setattr(research_frontier, "STATUS_PATH", tmp_path_factory.mktemp("frontier") / "frontier_status.jsonl")


@pytest.fixture(autouse=True)
def _no_real_hot_papers(monkeypatch):
    """인기 논문(2026-12-29)은 httpx 를 직접 부른다. 스캔·주간 관리 테스트가 실제 Hugging Face 를 치지 않게 막고 실행 중 캐시도 비운다."""
    import hot_papers

    def refuse(day, timeout):
        raise ConnectionError("테스트에서 실제 인기 논문 받기")
    monkeypatch.setattr(hot_papers, "_real_get", hot_papers._get, raising=False)
    monkeypatch.setattr(hot_papers, "_get", refuse)
    monkeypatch.setattr(hot_papers, "_CACHE", {})


@pytest.fixture(autouse=True)
def _no_real_research_assets_collect(monkeypatch):
    """참고 자료 수집기(2026-11-02)는 `code_finder` 를 안 거치고 gh·httpx·모델 CLI 를 직접 부른다 — 위의 차단이 안 닿는다. 그날 테스트 하나가
    `main()` 을 불러 실제 gh 검색·헤드리스 모델 호출을 탔다. 받기 두 함수와 CLI 한 곳을 막는다. 수집기 테스트는 가짜 Fetcher·Runner 를 넘기고,
    CLI 격리 플래그를 보는 테스트는 `_real_cli` 를 되살린다."""
    import research_assets_collect as rac

    def refuse(*args, **kwargs):
        raise ConnectionError("테스트에서 실제 참고 자료 수집 호출")
    if not hasattr(rac, "_real_cli"):
        rac._real_cli = rac._cli
        rac._real_net_get = rac.NetFetcher._get      # 받기 경로를 MockTransport 로 보는 테스트가 되살린다
        rac._real_net_gh = rac.NetFetcher._gh        # gh 호출 경로(재시도·걸러 받기)를 가짜 subprocess 로 보는 테스트가 되살린다
    monkeypatch.setattr(rac, "_cli", refuse)
    monkeypatch.setattr(rac.NetFetcher, "_gh", refuse)
    monkeypatch.setattr(rac.NetFetcher, "_get", refuse)


@pytest.fixture(autouse=True)
def _no_real_base_review(monkeypatch):
    """기초 논문 리뷰(2026-11-29)는 S2·OpenAlex·arXiv 본문 목차(12-01)를 httpx 로, Claude 를 CLI 로 직접 부른다 — 다른 차단이 안 닿는다. 네 자리를 막는다.
    시험은 가짜 Runner 를 넘기거나 이 이름들을 자기 가짜로 다시 덮는다."""
    import base_review

    def refuse(*args, **kwargs):
        raise ConnectionError("테스트에서 실제 기초 논문 리뷰 외부 호출")
    for name in ("_http_get", "_http_post", "_http_text", "_cli"):
        monkeypatch.setattr(base_review, name, refuse)


@pytest.fixture(autouse=True)
def _no_real_research_hub(monkeypatch, tmp_path_factory):
    """참고 자료 수집이 공유 폴더의 과업 단계 파일을 읽는다(2026-12-15) — 시험이 실제 ~/research-hub 를 읽지 않게 빈 임시 폴더로 돌린다."""
    monkeypatch.setenv("RESEARCH_HUB_DIR", str(tmp_path_factory.mktemp("hub_isolated")))


@pytest.fixture(autouse=True)
def _no_real_hub_proposals(monkeypatch):
    """research-hub 과업 후보 제안(2026-12-07)은 Claude CLI 를 직접 부른다 — 다른 차단이 안 닿는다. 시험은 가짜 Runner 를 넘긴다."""
    import hub_proposals

    def refuse(*args, **kwargs):
        raise ConnectionError("테스트에서 실제 과업 후보 모델 호출")
    monkeypatch.setattr(hub_proposals, "_cli", refuse)


@pytest.fixture(autouse=True)
def _no_real_external_scout(monkeypatch):
    """외부 정찰(2026-09-30)이 테스트에서 실제 Codex 웹검색·Claude·S2 를 부르지 않게 한다. 정찰 테스트는 가짜를 인자로 넘긴다."""
    import external_scout

    def refuse(*args, **kwargs):
        raise ConnectionError("테스트에서 실제 외부 정찰 호출")
    for name in ("_run_codex_scout", "_run_claude_verify", "_s2_batch", "_arxiv_batch"):
        monkeypatch.setattr(external_scout, name, refuse)


@pytest.fixture(autouse=True)
def _no_real_github_search(monkeypatch):
    """테스트가 GitHub 검색을 실제로 부르지 않게 한다(2026-09-16 실측: 스캔 테스트가 ⑦ 사다리를 거쳐 gh 를 세 번 불렀고 운영 DB 에 행을
    남겼다). 검색이 필요한 테스트는 자기 가짜로 다시 monkeypatch 한다 — 그러면 이 기본값을 덮는다."""
    import code_finder

    def refuse(query, limit=5):
        raise AssertionError(f"테스트에서 실제 GitHub 검색 호출: {query!r} — 가짜로 막아라")
    # 검색 함수 자체를 검사하는 테스트는 이 이름으로 원본을 부른다(gh 경로 처리 회귀 — 2026-09-16).
    monkeypatch.setattr(code_finder, "_real_github_search", code_finder.github_search, raising=False)
    monkeypatch.setattr(code_finder, "github_search", refuse)


@pytest.fixture(autouse=True)
def _no_real_codex_cli(monkeypatch):
    """테스트가 구독 CLI(Codex)를 실제로 부르지 않게 한다.

    2026-09-18 실측: 동향 서술 엔진을 Codex 우선으로 바꾼 직후 전체 pytest 가 **진짜 codex 를 호출했다**
    (로그에 `[동향] 서술 엔진 codex (574자)`). 옛 경로(`summarize_engine`)만 가짜로 덮던 테스트들이
    새 경로를 안 덮었기 때문이다. 사용 한도를 테스트가 태우고 결과가 실행마다 달라진다.

    막는 자리는 **CLI 탐색**이다 — `codex` 를 못 찾은 것으로 만들면 `narrative_engine._codex` 가
    조용히 다음 엔진으로 넘어간다(설치 안 된 컴퓨터와 같은 경로). Codex 경로 자체를 보는 테스트는
    `shutil.which` 를 자기 가짜로 다시 덮으므로(테스트 픽스처가 autouse 뒤에 걸린다) 영향받지 않는다.
    다른 실행 파일 탐색(docker 등)은 그대로 통과시킨다."""
    import shutil

    real_which = shutil.which

    def which(cmd, *args, **kwargs):
        if cmd == "codex":
            return None
        return real_which(cmd, *args, **kwargs)
    monkeypatch.setattr(shutil, "which", which)


@pytest.fixture(autouse=True)
def _reset_codex_block(monkeypatch):
    """`narrative_engine._codex_blocked`(실행 단위 Codex 차단, 2026-10-23)는 프로세스 전역이다 — 한 테스트의 Codex 실패가
    다음 테스트의 엔진 순서를 바꾸지 않게 테스트마다 풀어 둔다."""
    import narrative_engine
    monkeypatch.setattr(narrative_engine, "_codex_blocked", False)


@pytest.fixture(autouse=True)
def _no_real_mail_brief(monkeypatch):
    """새 메일 양식(2026-12-23)은 arXiv 를 httpx·헤드리스 브라우저로, Claude 를 CLI 로 직접 부른다 — 다른 차단이 안 닿는다. 세 자리를 막는다."""
    import brief_cards
    import brief_figures

    def refuse(*args, **kwargs):
        raise ConnectionError("테스트에서 실제 새 양식 외부 호출")
    if not hasattr(brief_figures, "_real_get"):
        brief_figures._real_get = brief_figures._get            # 호스트 검사를 보는 테스트가 되살린다
    monkeypatch.setattr(brief_figures, "_get", refuse)
    monkeypatch.setattr(brief_figures, "_shoot", refuse)
    monkeypatch.setattr(brief_cards, "ask", refuse)
