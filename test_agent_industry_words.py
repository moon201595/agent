"""② 에이전트 프로필의 산업 낱말 문맥 조건(match-v6, 2026-12-29, §308)."""
import pytest

import profile_scoring as ps

WORDS = ["industrial automation", "predictive maintenance", "fault diagnosis", "industrial maintenance", "runtime verification"]


@pytest.mark.parametrize("word", WORDS)
def test_word_alone_or_with_plain_agents_does_not_count(word):
    """LLM 을 쓰지 않는 신호 진단·강화학습 multi-agent 논문이 산업 낱말 하나로 메일 자리를 차지하면 실패한다."""
    assert not ps.mentions(word, f"A convolutional network for {word} of rolling bearings")
    assert not ps.mentions(word, f"Multi-agent reinforcement learning agents for {word}")


@pytest.mark.parametrize("word", WORDS)
@pytest.mark.parametrize("context", ["LLMs", "a large language model", "language-model planners", "an agentic workflow", "AI agents", "the Model Context Protocol", "an agent harness"])
def test_word_counts_in_language_model_context(word, context):
    """문맥 표현 하나라도 빠지거나 대소문자·하이픈에서 어긋나면 실패한다."""
    assert ps.mentions(word, f"{word.capitalize()} with {context}")


def test_industrial_agent_needs_no_context_and_core_hits_follow_the_guard():
    """채점이 가드를 건너뛰거나 'industrial agent' 까지 조건을 걸면 실패한다."""
    profile = {"core_topics": ["industrial agent", "fault diagnosis"], "core_weights": {"industrial agent": 1.2, "fault diagnosis": 1.2}}
    hits = lambda title: ps.score_paper({"title": title, "abstract": ""}, profile)["core_hits"]
    assert hits("Trustworthy Execution of Industrial Agents") == ["industrial agent"]
    assert hits("Fault Diagnosis of Planetary Gears") == []
    assert hits("Evidence-Guided LLM Agent for Gear Fault Diagnosis") == ["fault diagnosis"]
