"""④⑤ 성능 표 추출의 이름·값 규칙(2026-12-25, §304) — 관측 DB 를 원문과 대조해 찾은 오류 유형을 합성 표로 고정한다.

규칙마다 **버려야 할 것**과 **남겨야 할 것**을 짝으로 둔다 — 1차 교정이 옳은 AUROC 42행을 지웠던 것처럼, 거르는 규칙은 지나치기 쉽다.
표 내용은 전부 지어낸 것이다(원문 표는 재배포 권한 때문에 싣지 않는다). 괄호의 논문 번호는 그 오류가 실제로 나온 곳이다."""
import pytest

import arxiv_tables
import performance_results as pr


def _table(caption: str, *grid: list[str], header_rows: int = 1, id: str = "S1.T1") -> dict:
    return {"id": id, "caption": caption, "header_rows": header_rows, "grid": [list(r) for r in grid]}


def _rows(tables, benchmarks, method="", context=""):
    tables = tables if isinstance(tables, list) else [tables]
    return [(r["model"], r["benchmark"], r["metric"], r["value"]) for r in pr.table_results(tables, method=method, benchmarks=benchmarks, context=context)]


def _values(*args, **kw):
    return [r[3] for r in _rows(*args, **kw)]


# ---- 칸 읽기

def test_standard_deviation_in_subscript_is_not_the_value():
    """망가뜨리면 실패하는 것: 첨자 속 ± 앞의 밑줄을 안 걷으면 표준편차 0.1 이 성능값이 된다(2610.32964)."""
    assert arxiv_tables.cell_number(arxiv_tables.math_number_text(r"79.5_{\scriptstyle\pm 0.1}")) == 79.5


@pytest.mark.parametrize("text", [r"\leq 15.63", r"\geq 3", "<0.5", "≥ 90"])
def test_bound_is_not_a_measured_value(text):
    """망가뜨리면 실패하는 것: 부등호가 붙은 한계값을 측정값으로 적는다(2611.20144). 부등호 없는 값은 그대로 읽는다."""
    assert arxiv_tables.cell_number(text) is None
    assert arxiv_tables.cell_number("15.63") == 15.63


def test_bound_cell_does_not_become_part_of_the_row_name():
    """망가뜨리면 실패하는 것: 한계값 칸을 행 이름으로 읽어 "MilaMem ≤ 100.00" 같은 모델 이름이 생긴다(2611.20144 표 7)."""
    t = _table("Recall (%) on Bench-A", ["System", "Prohibited recall", "Permitted recall"], ["Base", r"\leq 100.00", "84.0"], ["Ours", r"\leq 15.63", "91.0"])
    assert [(m, v) for m, _, _, v in _rows(t, ["Bench-A"])] == [("Base", 84.0), ("Ours", 91.0)]


def test_repeated_lower_header_keeps_the_upper_names():
    """망가뜨리면 실패하는 것: 본문 중간에 머리의 아랫단만 다시 나오면 윗단(AUROC·TPR)을 잃어 값을 못 붙인다(2612.16143 표 10~12 — 옳은 42행을 지운 원인).
    묶음이 갈리는 자리가 다르면 새 열의 뜻을 모르니 이어받지 않는다."""
    def table(second):
        t = _table("Failure detection.", ["Method", "AUROC", "TPR", "AUROC", "TPR"], ["", "Bench-A, X", "Bench-A, X", "Bench-B, X", "Bench-B, X"],
                   ["Old", "81.0", "41.0", "82.0", "42.0"], second, ["Old", "61.0", "21.0", "62.0", "22.0"], header_rows=2)
        return {**t, "reheads": [3]}
    same = table(["", "Bench-A, Y", "Bench-A, Y", "Bench-B, Y", "Bench-B, Y"])
    assert arxiv_tables.column_path(same, 2, 4) == ["TPR", "Bench-A, Y"]
    assert [(b, v) for _, b, m, v in _rows(same, ["Bench-A", "Bench-B"]) if "AUROC" in m] == [("Bench-A", 81.0), ("Bench-B", 82.0), ("Bench-A", 61.0), ("Bench-B", 62.0)]
    other = table(["", "Bench-A, Y", "Bench-A, Y", "Bench-A, Y", "Bench-B, Y"])
    assert arxiv_tables.column_path(other, 2, 4) == ["Bench-A, Y"]


# ---- 벤치마크 자리에 온 다른 이름

@pytest.mark.parametrize("name", ["GR00T N1", "GPT-4o", "Qwen3-8B", "SmolVLA", "FLUX", "Wan 2", "V-JEPA", "Diffusion Policy", "ASR", "VLA", "PPO"])
def test_model_or_acronym_is_not_a_benchmark_candidate(name):
    """망가뜨리면 실패하는 것: "on GPT-4o" 의 모델 이름을 벤치마크 후보로 뽑는다. 모델 이름으로 시작하는 진짜 벤치마크는 남는다."""
    assert name not in pr.benchmark_candidates(f"We evaluate on {name}. We report results on LIBERO.", [{"benchmarks": [name, "LIBERO"]}])
    assert {"GPT-4V-Eval", "LLaVA-Bench"} <= set(pr.benchmark_candidates("", [{"benchmarks": ["GPT-4V-Eval", "LLaVA-Bench"]}]))


def test_own_method_name_is_not_the_benchmark():
    """망가뜨리면 실패하는 것: 제목의 방법 이름을 벤치마크로 묶어 표 전체가 "RAD-X 벤치마크" 성적이 된다(2612.31859 의 259행)."""
    t = _table("RAD-X on MVTec AD. AUROC (%).", ["Method", "AUROC"], ["PatchNet", "95.0"], ["RAD-X", "98.0"])
    assert {b for _, b, _, _ in _rows(t, ["RAD-X", "MVTec AD"], method="RAD-X")} == {"MVTec AD"}
    versioned = _table("Pass@1 (%) of AmphiX-1", ["System", "Pass@1"], ["Old", "70.0"], ["Other", "46.0"])
    assert _rows(versioned, ["AmphiX-1"], method="AmphiX") == []
    # 논문이 벤치마크라고 부르는 이름은 제목과 같아도 벤치마크다(2612.14961)
    named = _table("Quality on the CraftSet benchmark. AUROC (%).", ["Method", "AUROC"], ["PatchNet", "95.0"])
    assert {b for _, b, _, _ in _rows(named, ["CraftSet"], method="CraftSet")} == {"CraftSet"}


@pytest.mark.parametrize("label", ["VSX (Ours)", "SmolNet + VSX (Ours)"])
def test_name_marked_ours_is_a_method(label):
    """망가뜨리면 실패하는 것: 제목에 이름이 없는 논문의 "VSX (Ours)" 를 벤치마크로 둔다(2612.16143). 데이터셋 열의 "(Ours)" 는 논문이 만든 데이터셋이다(2612.24290)."""
    t = _table("Steering with VSX in the lab. Success rate (%).", ["Policy ID", "Success"], ["Base", "49.0"], [label, "65.6"])
    assert _rows(t, ["VSX"]) == []
    data = _table("Datasets. AUROC (%).", ["Dataset", "AUROC"], ["MVTec AD", "91.0"], ["RoboSet-40 (Ours)", "77.0"])
    assert [(b, v) for _, b, _, v in _rows(data, ["MVTec AD", "RoboSet-40"])] == [("MVTec AD", 91.0), ("RoboSet-40", 77.0)]


@pytest.mark.parametrize("label", ["MemX", "MemX [12]", "AEGIS-style MemX"])
def test_comparator_listed_in_the_method_column_is_not_a_benchmark(label):
    """망가뜨리면 실패하는 것: 본문이 "on MemX" 라고 쓴 비교 방법의 행만 "MemX 벤치마크" 로 갈라진다(2611.21019 의 A-Mem, 2610.29329 의 MemER)."""
    t = _table("Accuracy (%) on Gallery-Bench", ["Method", "Accuracy"], ["Base", "60.0"], [label, "70.0"], ["Ours", "80.0"])
    got = _rows(t, ["MemX", "Gallery-Bench"])
    assert {b for _, b, _, _ in got} == {"Gallery-Bench"} and [v for *_, v in got] == [60.0, 70.0, 80.0]
    # 설명문에 그 방법 이름만 나와도 표 전체가 그 이름의 성적이 되지 않는다(2611.15589 의 DualMap·2612.14886 의 CBF-QP)
    alone = _table("Accuracy (%) compared with MemX", ["Method", "Accuracy"], ["Base", "60.0"], [label, "70.0"], ["Ours", "80.0"])
    assert _rows(alone, ["MemX"]) == []
    assert "MemX" in got[1][0]                                         # 이름을 벤치마크로 떼어 내면 모델 이름이 빈다


def test_method_sharing_the_name_of_its_dataset_and_group_heads_stay():
    """망가뜨리면 실패하는 것: 방법 열에 나온다는 이유만으로 진짜 데이터셋을 버린다 — 이름이 같은 논문(2612.04956 의 VID-AD)과 구획 머리 행."""
    same = _table("Image-level AUROC on VID-X (%).", ["Method", "AUROC"], ["LogiNet", "81.7"], ["VID-X [23]", "83.0"], ["Ours", "90.5"])
    assert _rows(same, ["VID-X"]) and {(b, v) for _, b, _, v in _rows(same, ["VID-X"])} == {("VID-X", 81.7), ("VID-X", 83.0), ("VID-X", 90.5)}
    heads = _table("AUROC (%)", ["Method", "AUROC"], ["VisA", "VisA"], ["Ours", "90.5"])
    assert not pr._listed_as_method("VisA", [heads])


def test_dataset_column_with_citation_is_still_a_dataset():
    """망가뜨리면 실패하는 것: "Dataset | Method" 표의 "MVTec AD [1]" 을 인용이 붙었다고 방법으로 읽어 표 전체를 버린다(2611.40547·2612.01546·2612.23687, 303행)."""
    t = _table("Comparison. AUROC (%).", ["Dataset", "Method", "AUROC"], ["MVTec AD [1]", "PatchNet [5]", "95.0"], ["VisA [42]", "PatchNet [5]", "88.0"])
    assert [(b, v) for _, b, _, v in _rows(t, ["MVTec AD", "VisA"])] == [("MVTec AD", 95.0), ("VisA", 88.0)]


def test_method_and_benchmark_in_one_cell():
    """망가뜨리면 실패하는 것: 방법 열을 통째로 떼어 "OurNet Bench-A" 를 잃거나, 비교 방법 하나 때문에 그 완화가 켜진다(2610.37219 의 Ovis-U1)."""
    t = _table("Accuracy (%)", ["Method", "Accuracy"], ["OurNet Bench-A", "85.0"], ["Base Bench-B", "95.0"], ["Old Bench-A", "80.0"])
    assert [(b, v) for _, b, _, v in _rows(t, ["Bench-A", "Bench-B"])] == [("Bench-A", 85.0), ("Bench-B", 95.0), ("Bench-A", 80.0)]
    one = _table("Success rate (%)", ["Method", "Success"], ["Base", "85.0"], ["JAM (Ovis-X)", "95.0"], ["Old", "80.0"])
    assert _rows(one, ["Ovis-X", "Bench-B"]) == []


def test_corner_cell_names_the_dataset_of_the_table():
    """망가뜨리면 실패하는 것: 한 그림의 두 표 가운데 왼쪽 위 칸이 모르는 데이터셋인 표를 설명문의 데이터셋 성적으로 적는다(2612.31859 표 A18)."""
    known = _table("Per-class AUROC (%), MVTec AD protocol.", ["MVTec AD (dev.)", "AUROC"], ["rope", "98.9"])
    other = _table("Per-class AUROC (%), MVTec AD protocol.", ["Sweets (frozen)", "AUROC"], ["mallow", "64.8"])
    assert [(m, b, v) for m, b, _, v in _rows([known, other], ["MVTec AD"])] == [("rope", "MVTec AD", 98.9)]


# ---- 성능이 아닌 값

@pytest.mark.parametrize("caption", ["Change from regular lighting on Bench-A, AUROC (%)", "Paired difference in success rate (%) on Bench-A",
                                     "Relative SR drop on Bench-A (%)", "Pooled BD-Rate (%) on Bench-A, success rate"])
def test_table_of_differences_is_skipped(caption):
    """망가뜨리면 실패하는 것: 하락폭 19.9 를 성공률 19.9 로 적는다(2610.30814 표 11·2611.01230 표 14)."""
    grid = (["Method", "Success rate"], ["Base", "30.2"], ["Ours", "19.9"])
    assert _rows(_table(caption, *grid), ["Bench-A"]) == []
    assert _values(_table("Success rate (%) on Bench-A", *grid), ["Bench-A"]) == [30.2, 19.9]


def test_resource_columns_are_not_scores():
    """망가뜨리면 실패하는 것: 윗단이 Success 라는 이유로 걸음 수·비용을 성공률로 적는다(2611.07932·2612.13815). "50 episodes" 조건 열은 남긴다."""
    t = _table("Results on Bench-A", ["Method", "Success", "Success", "Success"], ["Method", "Rate", "Avg. steps", "Cost ($)"], ["Base", "61.0", "12.5", "3.1"], header_rows=2)
    assert _values(t, ["Bench-A"]) == [61.0]
    cost = _table("Results on Bench-A", ["Method"] + ["Binary success, 10 runs"] * 3, ["Method", "Eps.", "Latency (s)", "Saved"], ["Base", "12", "31", "45"], header_rows=2)
    assert _rows(cost, ["Bench-A"]) == []
    kept = _table("Results on Bench-A", ["Method", "Success rate (50 episodes)"], ["Base", "61.0"])
    assert _values(kept, ["Bench-A"]) == [61.0]


def test_success_counts_are_not_success_rates():
    """망가뜨리면 실패하는 것: 50회 중 41회 성공을 성공률 41 로 적는다(2611.06184). 같은 표의 백분율 칸은 남긴다."""
    t = _table("Successes out of 50 on Bench-A", ["Method", "Success"], ["Base", "41"], ["Ours", "82.0%"])
    assert _values(t, ["Bench-A"]) == [82.0]


def test_impossible_rows_do_not_take_valid_rows_with_them():
    """망가뜨리면 실패하는 것: 100 넘는 성공률을 남기거나, 횟수 행 둘 때문에 같은 열의 옳은 72.6·81.5 를 버린다(2610.19579)."""
    t = _table("Success rate (%) on Bench-A", ["Method", "Success rate"], ["Base", "72.6"], ["Ours", "81.5"], ["Rescued", "369"], ["Broken", "102"])
    assert _values(t, ["Bench-A"]) == [72.6, 81.5]
    signed = _table("Accuracy (%) on Bench-A", ["Method", "Accuracy", "Accuracy shift"], ["Base", "72.6", "+1.2"], ["Ours", "81.5", "+3.4"])
    assert _values(signed, ["Bench-A"]) == [72.6, 81.5]


def test_success_criterion_text_is_not_a_success_metric():
    """망가뜨리면 실패하는 것: "Success criterion" 열의 문턱값 80 을 성공률로 적는다(2612.03264 표 5)."""
    t = _table("Deployment on Bench-A", ["Task", "Objective success criterion"], ["Zipper", "80"])
    assert _rows(t, ["Bench-A"]) == []


def test_configuration_names_containing_a_metric_word():
    """망가뜨리면 실패하는 것: 설정 이름 "Recall only" 를 재현율로 적는다(2611.20144 표 29)."""
    t = _table("MPX-Bench resistance (%) under memory configurations", ["Attack", "Recall only", "Retention + recall"], ["Explicit", "86.7", "91.7"])
    assert _rows(t, ["MPX-Bench"]) == []


def test_attack_success_has_no_assumed_direction():
    """망가뜨리면 실패하는 것: 공격 성공률을 "높을수록 좋다"로 적는다(2610.05640). 저자가 화살표를 달면 그것을 따른다."""
    assert pr.direction("Attack Success Rate") is None and pr.direction("ASR") is None
    assert pr.direction("Success Rate") == "higher"
    assert pr.direction("Attack Success Rate ↓") == "lower"


# ---- 본문에서 지표를 빌리는 조건

def test_arrow_legend_does_not_block_the_metric_of_the_text():
    """망가뜨리면 실패하는 것: "with ↑ indicating gains" 같은 화살표 풀이를 지표 표기로 읽어 옳은 평균을 버린다(2610.12914).
    "PRX@0.5↑" 처럼 설명문이 자기 지표에 화살표를 달면 본문 지표를 빌리지 않는다(2611.35777)."""
    context = "We report nDCG@10 on BrowseSet."
    grid = (["Method", "BrowseSet"], ["Base", "43.0"], ["Ours", "51.0"])
    assert _values(_table(r"Main results, with \uparrow indicating gains over Base", *grid), ["BrowseSet"], context=context) == [43.0, 51.0]
    assert _rows(_table("PRX@0.5↑ of each harness", *grid), ["BrowseSet"], context=context) == []


def test_metric_word_inside_a_method_name_is_not_a_metric_row():
    """망가뜨리면 실패하는 것: "PatchNet (Point-MAE)" 를 지표 행으로 읽어 나머지 행의 지표를 지운다(2612.33952)."""
    context = "We report AUROC on ShapeSet."
    t = _table("Main results", ["Method", "ShapeSet"], ["PatchNet (Point-MAE)", "91.0"], ["Point-MAE", "88.0"], ["Other", "72.0"])
    assert _values(t, ["ShapeSet"], context=context) == [91.0, 88.0, 72.0]
    listed = _table("Main results", ["Quantity", "ShapeSet"], ["AUROC", "91.0"], ["Documents", "72.0"])
    assert 72.0 not in _values(listed, ["ShapeSet"], context=context)
