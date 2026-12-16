"""④ 메일용 요약의 빈칸 규칙과 Gemini 재시도 경로를 검증한다."""

import asyncio
import json

import httpx
import pytest

import summarize_engine as engine


_PAPER = "The authors compare the two groups. Their analysis describes interactions."
_FOREIGN = "상호작용의 차이는 显著하다."


@pytest.fixture(autouse=True)
def fake_model_config(monkeypatch):
    monkeypatch.setattr(engine, "ENV", {"GOOGLE_API_KEY": "fake", "GROQ_API_KEY": "fake"})
    monkeypatch.setattr(engine, "_gemini_model_cursor", 0)
    monkeypatch.setattr(engine, "_gemini_key_cursor", 0)
    monkeypatch.setattr(engine, "_groq_reset_seconds", None)


async def _summarize(handler, paper=_PAPER):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await engine.summarize(client, paper, "템플릿")


def _gemini_response(output):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": output}]}}]})


def _groq_response(output):
    return httpx.Response(200, json={"choices": [{"message": {"content": output}}]},
                          headers={"x-ratelimit-reset-tokens": "0s"})


def _model(request):
    return request.url.path.rsplit("/", 1)[-1].split(":")[0]


@pytest.mark.parametrize("variant", ["default", "survey"])
def test_template_limits_and_comparisons(variant):
    """해당 템플릿에서 한계 없음 문구나 근거 있는 조건 비교의 요구·생략 규칙을 빼면 실패한다."""
    prompt = engine.select_template("", force=variant)
    assert '정확히 "논문에 한계 절 없음" 한 줄만' in prompt
    assert "저자가 밝히지 않은 한계는 추정하지 않는다" in prompt
    assert "- 요약자가 판단한 한계" in prompt
    assert "조건별 비교가 있으면 조건·비교군별 차이를 최소 하나" in prompt
    assert "원문에 조건별 비교가 없으면 생략한다" in prompt


def test_default_template_method_fields_and_mail_result():
    """방법 상세의 해당 없음·파일명 금지나 메일 주요 결과에 대한 비교 지시를 빼면 실패한다."""
    prompt = engine.select_template("", force="default")
    overview = prompt.split("### 연구 개요", 1)[1].split("### 방법 상세", 1)[0]
    method = prompt.split("### 방법 상세", 1)[1].split("### 실험 설정", 1)[0]
    assert '논문에 해당하지 않는 항목은\n"해당 없음(평가 연구)"' in method
    assert '"명시되지 않음"으로 적는다' in method
    assert "- 출력 : 모델·시스템이 내는 것의 의미를 한 줄로 쓴다. 파일 이름은 나열하지 않는다." in method
    assert "주요 결과에 조건·비교군별 차이를 최소 하나 수치 없이" in overview


def test_gemini_timeout_retries_same_prompt_with_longer_timeout():
    """timeout 재시도를 빼거나 재시도 시간 값을 HTTP에 넘기지 않으면 실패한다."""
    requests = []

    def handler(request):
        assert request.url.host == "generativelanguage.googleapis.com"
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("")
        return _gemini_response("시간 초과 뒤 성공한 요약")

    assert asyncio.run(_summarize(handler)) == ("시간 초과 뒤 성공한 요약", "gemini", 1.0)
    initial, retry = requests
    assert initial.content == retry.content
    assert initial.extensions["timeout"]["read"] == 180
    assert retry.extensions["timeout"]["read"] == 300


@pytest.mark.parametrize("retry_output, expected", [
    ("조건별 차이를 정리했다.", "gemini"),
    (_FOREIGN, "groq"),
])
def test_non_korean_output_retries_on_the_next_model(retry_output, expected):
    """언어 위반 재시도나 모델 순환을 빼거나 재위반을 허용하면 실패한다."""
    calls = []

    def handler(request):
        if request.url.host == "api.groq.com":
            calls.append(("groq", request.content))
            return _groq_response("대체 요약")
        assert request.url.host == "generativelanguage.googleapis.com"
        calls.append((_model(request), request.content))
        return _gemini_response(_FOREIGN if len(calls) == 1 else retry_output)

    result = "대체 요약" if expected == "groq" else retry_output
    assert asyncio.run(_summarize(handler)) == (result, expected, 1.0)
    first, second = engine._GEMINI_MODELS
    assert [model for model, _ in calls] == (
        [first, second, first, second, "groq"] if expected == "groq" else [first, second]
    )
    assert calls[0][1] == calls[1][1]


def test_repeated_empty_timeout_logs_exception_types(capsys):
    """첫 실패나 Groq 전환 로그에서 빈 메시지의 예외 종류를 빼면 실패한다."""
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            return _groq_response("대체 요약")
        if len(hosts) == 1:
            raise httpx.ReadTimeout("")
        raise httpx.ConnectTimeout("")

    assert asyncio.run(_summarize(handler)) == ("대체 요약", "groq", 1.0)
    assert hosts == ["generativelanguage.googleapis.com"] * (1 + engine._GEMINI_RETRIES) + ["api.groq.com"]
    stderr = capsys.readouterr().err
    assert "Gemini 실패(ReadTimeout:" in stderr
    assert "Gemini 실패(ConnectTimeout: ) → Groq로 전환" in stderr


def test_gemini_retry_has_elapsed_time_cap(monkeypatch, capsys):
    """HTTP timeout과 별개인 재시도 경과 시간 상한을 빼면 실패한다."""
    monkeypatch.setattr(engine, "_GEMINI_RETRY_TIMEOUT", 0)
    gemini_calls = 0

    async def handler(request):
        nonlocal gemini_calls
        if request.url.host == "api.groq.com":
            return _groq_response("상한 경과 뒤 대체 요약")
        gemini_calls += 1
        if gemini_calls == 1:
            raise httpx.ReadTimeout("")
        await asyncio.sleep(0)
        return _gemini_response("상한 뒤 도착한 요약")

    assert asyncio.run(_summarize(handler)) == ("상한 경과 뒤 대체 요약", "groq", 1.0)
    assert gemini_calls == 1 + engine._GEMINI_RETRIES
    assert "Gemini 실패(TimeoutError:" in capsys.readouterr().err


def test_gemini_addendum_timeout_only_retries_the_failed_chunk(monkeypatch):
    """앞 청크부터 다시 시작하거나 재시도 뒤 일반 청크에도 300초를 쓰면 실패한다."""
    monkeypatch.setattr(engine, "CHUNK_SIZE", 45)
    monkeypatch.setattr(engine, "GEMINI_CHUNK_DELAY", 0)
    requests = []
    paper = _PAPER + " The final section provides a conclusion."

    def handler(request):
        assert request.url.host == "generativelanguage.googleapis.com"
        requests.append(request)
        if len(requests) == 2:
            raise httpx.ReadTimeout("")
        return _gemini_response(f"요약 {len(requests)}")

    assert asyncio.run(_summarize(handler, paper)) == ("요약 1\n\n요약 3\n\n요약 4", "gemini", 1.0)
    assert [request.extensions["timeout"]["read"] for request in requests] == [180, 180, 300, 180]
    assert requests[0].content != requests[1].content == requests[2].content != requests[3].content


def test_gemini_shares_one_retry_across_chunks_and_failure_types(monkeypatch):
    """청크별이나 실패 종류별로 재시도 예산을 새로 주면 실패한다."""
    monkeypatch.setattr(engine, "CHUNK_SIZE", 45)
    monkeypatch.setattr(engine, "GEMINI_CHUNK_DELAY", 0)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            return _groq_response("대체 요약")
        if len(hosts) == 1:
            raise httpx.ReadTimeout("")
        return _gemini_response("첫 청크" if len(hosts) == 2 else _FOREIGN)

    # 첫 청크 시간 초과(재시도 1) → 첫 청크 성공 → 둘째 청크 언어 위반 3번(재시도 2·3, 예산 소진) → 첫 청크 요약을 살림.
    # 청크마다 예산을 새로 주면 둘째 청크가 3번 더 불려 Gemini 가 6번이 된다.
    summary, engine_name, coverage = asyncio.run(_summarize(handler))
    assert (summary, engine_name) == ("첫 청크", "gemini")
    assert 0 < coverage < 1
    assert hosts == ["generativelanguage.googleapis.com"] * 5


def test_groq_long_429_returns_existing_summary(monkeypatch):
    """긴 429 대기에서 재시도하거나 이미 성공한 청크의 요약·커버리지를 버리면 실패한다."""
    monkeypatch.setattr(engine, "GROQ_CHUNK_SIZE", 45)
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.host == "generativelanguage.googleapis.com":
            return httpx.Response(400)
        if len(requests) == 2:
            return _groq_response("첫 청크 요약")
        assert len(requests) == 3
        return httpx.Response(429, headers={"retry-after": "1200"})

    async def no_sleep(seconds):
        pytest.fail(f"긴 429 대기를 요청함: {seconds}초")

    monkeypatch.setattr(engine.asyncio, "sleep", no_sleep)
    assert asyncio.run(_summarize(handler)) == ("첫 청크 요약", "groq", 0.5)
    assert [req.url.host for req in requests] == ["generativelanguage.googleapis.com", "api.groq.com", "api.groq.com"]
    addendum = json.loads(requests[-1].content)["messages"][-1]["content"]
    assert "[S0002] Their analysis" in addendum


def test_gemini_retries_three_times_with_growing_waits(monkeypatch):
    """재시도 횟수를 1로 되돌리거나 재시도 앞 대기를 빼거나 순서를 바꾸면 실패한다(2026-12-08 사용자 결정 — Groq 보다 Gemini 재시도)."""
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(engine, "_retry_sleep", fake_sleep)
    calls = 0

    def handler(request):
        nonlocal calls
        assert request.url.host == "generativelanguage.googleapis.com"
        calls += 1
        if calls <= 3:
            raise httpx.ReadTimeout("")
        return _gemini_response("세 번 끊긴 뒤 성공한 요약")

    assert asyncio.run(_summarize(handler)) == ("세 번 끊긴 뒤 성공한 요약", "gemini", 1.0)
    assert calls == 4
    assert waits == [15.0, 30.0, 60.0]


def test_gemini_retries_server_error_but_not_client_error():
    """5xx 를 재시도 대상에서 빼거나 4xx(키·요청 오류)까지 재시도하면 실패한다."""
    def run(status):
        hosts = []

        def handler(request):
            hosts.append(request.url.host)
            if request.url.host == "api.groq.com":
                return _groq_response("대체 요약")
            if len(hosts) == 1:
                return httpx.Response(status, json={"error": {"message": "x"}})
            return _gemini_response("재시도로 받은 요약")

        return asyncio.run(_summarize(handler)), hosts

    gemini = "generativelanguage.googleapis.com"
    result, hosts = run(500)
    assert result == ("재시도로 받은 요약", "gemini", 1.0)
    assert hosts == [gemini, gemini]
    result, hosts = run(400)
    assert result == ("대체 요약", "groq", 1.0)
    assert hosts == [gemini, "api.groq.com"]


def test_gemini_retries_connection_errors_not_only_timeouts():
    """재시도 대상을 시간 초과로만 좁히면 실패한다 — 연결이 끊긴 빈 메시지 실패가 30건이었다(2026-12-08 로그)."""
    calls = 0

    def handler(request):
        nonlocal calls
        assert request.url.host == "generativelanguage.googleapis.com"
        calls += 1
        if calls == 1:
            raise httpx.ReadError("")
        return _gemini_response("끊긴 뒤 받은 요약")

    assert asyncio.run(_summarize(handler)) == ("끊긴 뒤 받은 요약", "gemini", 1.0)
    assert calls == 2


def test_addendum_retry_exhaustion_keeps_first_chunk_summary(monkeypatch):
    """보충 청크가 끝내 실패할 때 첫 청크 요약을 버리고 Groq 로 넘기면 실패한다(fff4ec0 이전 동작 보존)."""
    monkeypatch.setattr(engine, "CHUNK_SIZE", 45)
    monkeypatch.setattr(engine, "GEMINI_CHUNK_DELAY", 0)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            return _groq_response("대체 요약")
        if len(hosts) == 1:
            return _gemini_response("첫 청크 요약")
        return httpx.Response(500, json={"error": {"message": "x"}})

    summary, engine_name, coverage = asyncio.run(_summarize(handler))
    assert (summary, engine_name) == ("첫 청크 요약", "gemini")
    assert 0 < coverage < 1
    assert "api.groq.com" not in hosts


def test_after_exhausted_paper_next_paper_retries_once_until_gemini_recovers():
    """혼잡 표지를 빼면(다음 논문도 3회) 또는 성공 뒤에 풀지 않으면 실패한다."""
    gemini = "generativelanguage.googleapis.com"

    def failing(hosts):
        def handler(request):
            hosts.append(request.url.host)
            if request.url.host == "api.groq.com":
                return _groq_response("대체 요약")
            raise httpx.ReadTimeout("")
        return handler

    first, second = [], []
    asyncio.run(_summarize(failing(first)))
    assert first.count(gemini) == 1 + engine._GEMINI_RETRIES
    asyncio.run(_summarize(failing(second)))
    assert second.count(gemini) == 2  # 상수에서 읽지 않는다 — 상수를 3 으로 되돌리는 회귀를 잡아야 한다

    recovered = []

    def ok(request):
        recovered.append(request.url.host)
        return _gemini_response("회복한 요약")
    asyncio.run(_summarize(ok))
    assert engine._gemini_degraded is False


def test_gemini_does_not_retry_non_5xx_status():
    """5xx 범위를 '500 이상'으로 넓히면 실패한다."""
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            return _groq_response("대체 요약")
        return httpx.Response(600, json={})

    asyncio.run(_summarize(handler))
    assert hosts == ["generativelanguage.googleapis.com", "api.groq.com"]
