"""⑨ 기초 논문 리뷰 — 게재처 등급 매처(venue_grades) 시험."""
from __future__ import annotations

import pytest

import venue_grades as vg


@pytest.mark.parametrize("names,want", [
    (["Neural Information Processing Systems"], ("NeurIPS", "S")),          # S2 의 줄인 이름
    (["International Conference on Learning Representations"], ("ICLR", "S")),
    (["Proceedings of the 41st International Conference on Machine Learning"], ("ICML", "S")),
    (["AAAI Conference on Artificial Intelligence"], ("AAAI", "S")),
    (["The Web Conference"], ("WWW", "S")),
    (["International Conference on Autonomous Agents and Multiagent Systems"], ("AAMAS", "A")),   # multi-agent 표기 차이
    (["Robotics: Science and Systems"], ("RSS", "A")),
    (["IEEE/RSJ International Conference on Intelligent Robots and Systems"], ("IROS", "A")),
    (["Findings of the Association for Computational Linguistics: EMNLP 2024"], ("EMNLP Findings", "A")),
    (["arXiv.org", "NeurIPS"], ("NeurIPS", "S")),                           # S2 다른 이름의 약칭
    (["Advances in Neural Information Processing Systems"], ("NeurIPS", "S")),   # NeurIPS 공식 논문집 이름(SWE-agent)
])
def test_known_venues_get_their_kiise_grade(names, want):
    """이 테스트가 무엇을 망가뜨리면 실패하는가: S2·OpenAlex 가 실제로 주는 게재처 표기(줄인 이름·회차·출판사 접두어·하이픈 차이·약칭)를
    2024 정보과학회 등급에 못 맞추거나, Findings 를 본 학회(S)로 올리면 실패한다."""
    row = vg.match(names)
    assert row and (row["abbr"], row["grade"]) == want


@pytest.mark.parametrize("names", [
    ["European Conference on Artificial Intelligence"],      # AAAI 를 접두어로 지웠을 때 AAAI(S)로 잡혔다(2026-11-29)
    ["NeurIPS 2024 Workshop on Open-World Agents"],          # 워크숍은 본 학회 등급이 아니다
    ["Trans. Mach. Learn. Res."], ["arXiv.org"], [None, ""],
    ["Transactions of the Association for Computational Linguistics"],
    ["FSE"],                                                  # 같은 약칭이 두 분야(SE S·암호 A) — 약칭만으로 고르지 않는다
    ["Conference on Artificial Intelligence"],                # AAAI·IJCAI 둘 다 이 꼬리로 끝난다 — 목록 첫 행(AAAI S)을 고르면 안 된다(Codex 검토)
])
def test_unlisted_or_ambiguous_venues_get_no_grade(names):
    """목록 밖 학회·학술지·워크숍·모호한 약칭에 등급을 지어 붙이면 실패한다(규칙 7)."""
    assert vg.match(names) is None


def test_reference_list_is_complete_and_labels_are_honest():
    """원문 목록(216개: S 73·A 143)에서 행이 빠지거나 PDF 줄바꿈으로 깨진 이름이 남거나, 목록 밖을 빈칸으로 표시하면 실패한다."""
    rows = vg.rows()
    assert len(rows) == 216 and sum(r["grade"] == "S" for r in rows) == 73
    assert not [r["name"] for r in rows if "Conferenc e" in r["name"] or "Symposi um" in r["name"]]
    assert vg.label(None) == "정보과학회 2024 목록 밖"
    assert vg.label(vg.match(["ICLR"])) == "정보과학회 2024 최우수(S)"
