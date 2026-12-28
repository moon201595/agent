"""④⑤ 성능 표 추출 — 2026-12-26 Codex 검토가 찾은 오류의 회귀 시험(§306).

규칙마다 **버려야 할 것**과 **남겨야 할 것**을 짝으로 둔다. 표는 전부 지어낸 것이다 — 원문 HTML 은 재배포 권한 때문에 싣지 않는다."""
import time

import pytest

import arxiv_tables as at
import performance_results as pr
import sentence_grounding as sg

RULE = 'class="ltx_border_t"'


def _page(caption: str, rows: str) -> str:
    return (f'<html><body><figure class="ltx_table" id="S1.T1"><figcaption>Table 1: {caption}</figcaption>'
            f'<table class="ltx_tabular"><tbody>{rows}</tbody></table></figure></body></html>')


def _tr(*cells, tag="td", attrs="") -> str:
    """칸은 글이거나 (글, colspan)."""
    out = ""
    for c in cells:
        text, span = c if isinstance(c, tuple) else (c, 1)
        out += f'<{tag} {attrs}{f" colspan={chr(34)}{span}{chr(34)}" if span > 1 else ""}>{text}</{tag}>'
    return f"<tr>{out}</tr>"


def _head(*cells) -> str:
    return _tr(*cells, tag="th", attrs='class="ltx_th_column" scope="col"')


def _read(caption: str, rows: str, benchmarks, method="", context=""):
    tables = at.parse_tables(_page(caption, rows))
    assert len(tables) == 1
    return [(r["model"], r["benchmark"], r["metric"], r["value"]) for r in
            pr.table_results(tables, method=method, benchmarks=list(benchmarks), context=context)]


# ---- ①⑪ 처리시간

def _elapsed(call) -> float:
    start = time.perf_counter()
    call()
    return time.perf_counter() - start


def test_long_digit_run_in_a_model_name_stays_fast():
    """망가뜨리면 실패하는 것: 숫자 묶음을 되돌아가며 나누면 22자리에서 0.35초, 40자리는 끝나지 않는다. 판정 자체는 그대로다."""
    assert _elapsed(lambda: pr._MODEL_NAME_RE.fullmatch("GPT-" + "1" * 24 + "!")) < 0.1
    assert all(pr._MODEL_NAME_RE.fullmatch(name) for name in ("GPT-4o mini", "Qwen3.5-35B-A3B", "GR00T N1.7", "RTX 5090"))
    assert not any(pr._MODEL_NAME_RE.fullmatch(name) for name in ("GPT-4V-Eval", "LLaVA-Bench", "Qwen3-8B Arena"))


def test_long_punctuation_run_stays_fast():
    """망가뜨리면 실패하는 것: 구두점마다 다시 시작하면 2만 자에 수 초가 든다(4천 자 0.27초, 제곱)."""
    assert _elapsed(lambda: sg.segment_sentences("Contents " + "." * 20000 + "x tail.")) < 0.5
    assert _elapsed(lambda: sg.segment_sentences("see fig. " * 20000)) < 2.0


def test_sentence_boundaries_did_not_move():
    """망가뜨리면 실패하는 것: 경계가 하나라도 움직이면 저장된 요약의 인용 번호가 다른 문장을 가리킨다("A" 는 이니셜로 보아 잇는다 — 고치기 전과 같다)."""
    text = "We test A... It works?! See Fig. 3 for J. Smith et al. results. Score is 92.4% overall... done"
    assert sg.segment_sentences(text) == ["We test A... It works?!", "See Fig. 3 for J. Smith et al. results.", "Score is 92.4% overall...", "done"]


# ---- ② 평가 조건 이름

TRAVEL = "We evaluate FlyNet on the SkyRoute benchmark. Prior work trains on the OldRoute benchmark."


@pytest.mark.parametrize("name", ["Out-of-Distribution", "Test Seen Set", "Seen Environments", "Unseen-Hard", "Real-world", "Very Hard"])
def test_evaluation_condition_is_not_a_benchmark(name):
    """망가뜨리면 실패하는 것: 조건 이름으로 묶으면 서로 다른 벤치마크의 실험이 한 벤치마크 성적으로 나란히 놓인다(2612.03001)."""
    rows = _head("Method", "SR ↑") + _tr("Base", "4.18") + _tr("Ours", "37.58")
    got = _read(f"Generalization on {name}. SR in percentage.", rows, ["SkyRoute", "OldRoute", name], context=TRAVEL)
    assert got == [("Base", "SkyRoute", f"{name} / SR", 4.18), ("Ours", "SkyRoute", f"{name} / SR", 37.58)]
    assert _read(f"Generalization on {name}.", rows, [name], context="") == []           # 어느 벤치마크인지 모르면 비운다


@pytest.mark.parametrize("name", ["OOD-Bench", "Real-IAD", "SeenNav", "LIBERO-Long", "RealWorldQA"])
def test_benchmark_with_a_condition_like_name_survives(name):
    """망가뜨리면 실패하는 것: 조건 낱말이 들었다고 진짜 벤치마크를 버린다."""
    assert _read(f"Accuracy on {name}.", _head("Method", "Accuracy") + _tr("Base", "81.0"), [name]) == [("Base", name, "Accuracy", 81.0)]


def test_a_benchmark_that_is_also_a_rival_method_keeps_both_roles():
    """망가뜨리면 실패하는 것: 비교 방법 "SkyRoute [8]" 의 이름이 벤치마크로 지워지거나, 그 이름의 벤치마크가 후보에서 빠진다(원래 지적된 6행)."""
    rows = _head("Method", "SR ↑") + _tr("SkyRoute [8]", "4.18") + _tr("Ours", "37.58")
    got = _read("Zero-shot generalization on Out-of-Distribution environments.", rows, ["SkyRoute", "Out-of-Distribution"], context=TRAVEL)
    assert [(m, b, v) for m, b, _, v in got] == [("SkyRoute [8]", "SkyRoute", 4.18), ("Ours", "SkyRoute", 37.58)]


def test_two_evaluated_benchmarks_leave_a_condition_table_unassigned():
    """망가뜨리면 실패하는 것: 평가 벤치마크가 둘인데 하나를 골라 적는다."""
    rows = _head("Method", "SR ↑") + _tr("Base", "4.18")
    assert _read("Results on Out-of-Distribution scenes.", rows, ["SkyRoute", "OldRoute", "Out-of-Distribution"],
                 context="We evaluate on the SkyRoute benchmark. We also evaluate on the OldRoute benchmark.") == []


@pytest.mark.parametrize("sentence, expected", [
    ("Table 1 reports results on OldRoute.", []), ("Tables 1 and 2 report results on OldRoute.", []), ("On OldRoute we report results in Tab. 1.", []),
    ("Tables 1–3 cover OldRoute.", []), ("Tabs. 2, 3, and 1 cover OldRoute.", []), ("Tables 2 and 3 cover OldRoute.", ["SkyRoute"]), ("As Table 1.2 shows, OldRoute is hard.", ["SkyRoute"]), ("Tables 0–2 cover OldRoute.", []), ("Table 1 shows the unseen maps.", ["SkyRoute"]), ("Table 2 reports results on OldRoute.", ["SkyRoute"])])
def test_sentence_about_this_table_beats_the_global_benchmark(sentence, expected):
    """망가뜨리면 실패하는 것: 표 1 을 다른 벤치마크로 설명한 문장이 있는데도 본문 전체의 유일 후보를 붙인다. 다른 표의 문장은 상관없다."""
    rows = _head("Method", "SR ↑") + _tr("Base", "4.18")
    got = _read("Results on Out-of-Distribution.", rows, ["SkyRoute", "OldRoute", "Out-of-Distribution"],
                context="We evaluate on the SkyRoute benchmark. " + sentence)
    assert [b for _, b, *_ in got] == expected


def test_condition_column_belongs_to_the_captioned_benchmark():
    """망가뜨리면 실패하는 것: "Very Hard" 열이 "Very Hard 벤치마크"가 되거나, 옳은 값이 통째로 사라진다(2612.14599 표 3)."""
    rows = _head("Method", "Easy", "Very Hard") + _tr("Base", "86.1", "46.0")
    names = ["Toy-World MT5", "Toy-World", "MT5", "Very Hard"]
    assert _read("Success rate (%) on Toy-World MT5.", rows, names) == [("Base", "Toy-World MT5", "Success rate / Very Hard", 46.0)]
    assert _read("Success rate (%) on Toy-World and Other.", rows, ["Toy-World", "Other", "Very Hard"]) == []


# ---- ③ 첨자

@pytest.mark.parametrize("alt, text, value", [
    (r"87.2_{\pm 0.3}", "87.2 ± 0.3", 87.2), (r"87.2_{\pm 0.3}^{*}", "87.2 ± 0.3*", 87.2), (r"87.2^{\dagger}_{\pm 0.3}", "87.2 ± 0.3†", 87.2),
    (r"\mathbf{87.2}^{**}", "87.2**", 87.2), (r"87.2_{0.3}^{*}", "87.2 ± 0.3*", 87.2),
    (r"87.2_{\pm 0.3}^{a}", r"87.2_{\pm 0.3}^{a}", 87.2), (r"87.2^{1}", r"87.2^{1}", 87.2),
    (r"2.11\times 10^{1}", r"2.11\times 10^{1}", None), (r"10^{-3}", r"10^{-3}", None), (r"\pi_{0.5}", r"\pi_{0.5}", None)])
def test_math_scripts_are_not_the_value(alt, text, value):
    """망가뜨리면 실패하는 것: 위첨자가 붙으면 표준편차 0.3 이 성능값이 되고, 지수 꼴 2.11×10¹ 이 2.11 로 저장된다(2611.37034 표 3 에 4행 있었다)."""
    rows = _head("Method", "Accuracy") + _tr("Plain", "70.0") + _tr("Base", f'<math alttext="{alt}"></math>')
    table = at.parse_tables(_page("Accuracy on Atlas.", rows))[0]
    assert table["grid"][2][1] == text and at.cell_number(text) == value
    assert _read("Accuracy on Atlas.", rows, ["Atlas"])[1:] == ([("Base", "Atlas", "Accuracy", value)] if value is not None else [])


@pytest.mark.parametrize("cell, text, value", [
    ("87.2<sup>1</sup>", "87.2 ¹", 87.2), ("<b>87.2</b><sup>12</sup>", "87.2 ¹²", 87.2), ("87.2<sub>0.3</sub>", "87.2 ± 0.3", 87.2),
    ("87.2<sup>*</sup>", "87.2*", 87.2), ("87.2<sub>±0.3</sub>", "87.2±0.3", 87.2), ("10<sup>-3</sup>", "10^{-3}", None),
    ("10<sup>3</sup>", "10^{3}", None), ("87.2%<sup>1</sup>", "87.2% ¹", 87.2),
    ("87.2<sup>1,2</sup>", "87.2 ¹,²", 87.2), ("87.2<sup>1*</sup>", "87.2 ¹*", 87.2), ("87.2<sup>a</sup>", "87.2 a", 87.2), ("87<sup>1,2</sup>", "87 ¹,²", 87.0),
    ("78.2<sup>6.4↑</sup>", "78.2 (6.4↑)", 78.2), ("78<sup>+6.4%</sup>", "78 (+6.4%)", 78.0), ("78<sup>+6.4</sup>", "78 (+6.4)", 78.0),
    ("10<sup>-3</sup>", "10^{-3}", None), ("10<sup>-2.5</sup>", "10^{-2.5}", None)])
def test_html_scripts_are_not_glued_to_the_value(cell, text, value):
    """망가뜨리면 실패하는 것: 각주 번호가 값에 붙어 87.2 가 87.21 이 된다."""
    table = at.parse_tables(_page("x", _head("Method", "Accuracy") + _tr("Base", cell)))[0]
    assert table["grid"][1][1] == text and at.cell_number(text) == value


@pytest.mark.parametrize("cell, text", [("AP<sub>50</sub>", "AP50"), ("P<sup>3</sup>-SAM", "P3-SAM"), ("π<sub>0.5</sub>", "π0.5"), ("H<sub>2</sub>O", "H2O"),
    ("the 3<sup>rd</sup> run", "the 3rd run"), ("LBP8<sup>riu</sup>", "LBP8riu")])
def test_scripts_inside_names_stay_joined(cell, text):
    """망가뜨리면 실패하는 것: 이름 속 첨자까지 떼어 지표 AP50·모델 π0.5 를 못 알아본다."""
    assert at.plain_text(f"<p>{cell}</p>") == text


# ---- ④⑩ 병합 칸

def _two_level(second, extra="", top=("", ("Atlas", 2))) -> str:
    return (_head("Method", "Accuracy ↑", "MAE ↓") + _head(*top) + _tr("Base", "90", "2", attrs=RULE)
            + _tr(*second, attrs=RULE) + _tr("Star", "88", "3", attrs=RULE) + extra)


def test_repeated_merged_dataset_name_replaces_the_old_one():
    """망가뜨리면 실패하는 것: 표 중간의 "Nova(병합)" 를 놓쳐 Nova 의 값이 Atlas 성적이 된다. 지표 이름(다른 단)은 이어받아야 값이 남는다."""
    got = _read("Results on two datasets.", _two_level(("", ("Nova", 2))), ["Atlas", "Nova"])
    assert [(m, b, v) for m, b, _, v in got] == [("Base", "Atlas", 90.0), ("Base", "Atlas", 2.0), ("Star", "Nova", 88.0), ("Star", "Nova", 3.0)]


def test_repeated_top_level_keeps_the_metric_row_below():
    """망가뜨리면 실패하는 것: 데이터셋 이름이 윗단인 표에서 이름만 바뀌면 아랫단의 지표 이름을 잃는다."""
    rows = (_head("", ("Atlas", 2)) + _head("Method", "Accuracy ↑", "MAE ↓") + _tr("Base", "90", "2", attrs=RULE)
            + _tr("", ("Nova", 2), attrs=RULE) + _tr("Star", "88", "3", attrs=RULE))
    assert [(m, b, v) for m, b, _, v in _read("Results.", rows, ["Atlas", "Nova"])][2:] == [("Star", "Nova", 88.0), ("Star", "Nova", 3.0)]


def test_unknown_repeated_name_does_not_inherit_the_old_dataset():
    """망가뜨리면 실패하는 것: 후보에 없는 데이터셋 이름이 나오면 앞의 Atlas 를 그대로 붙인다."""
    got = _read("Results on two datasets.", _two_level(("", ("Unlisted", 2))), ["Atlas"])
    assert [(m, v) for m, _, _, v in got] == [("Base", 90.0), ("Base", 2.0)]


@pytest.mark.parametrize("title", ["Zero-shot", "Large models", "Suite B"])
def test_section_title_under_a_metric_level_is_not_a_header(title):
    """망가뜨리면 실패하는 것: 지표 단과 폭이 같은 구획 제목("Zero-shot")이 지표 이름을 지워 아래 값이 사라진다."""
    rows = (_head("", ("Success rate (%)", 2)) + _head("Method", "Atlas", "Nova") + _tr("Base", "70", "71", attrs=RULE)
            + _tr("", (title, 2), attrs=RULE) + _tr("Star", "80", "81", attrs=RULE))
    assert [v for *_, v in _read("Results.", rows, ["Atlas", "Nova"])] == [70.0, 71.0, 80.0, 81.0]


def test_value_merged_across_two_metrics_is_left_out():
    """망가뜨리면 실패하는 것: Accuracy ↑ 와 MAE ↓ 에 걸친 88 하나가 방향이 반대인 두 지표의 값으로 저장된다."""
    rows = _head("Method", "Accuracy ↑", "MAE ↓") + _tr("Base", ("88", 2)) + _tr("Star", "91", "3")
    assert [(m, v) for m, _, _, v in _read("Results on Atlas.", rows, ["Atlas"])] == [("Star", 91.0), ("Star", 3.0)]


def test_value_merged_under_one_name_counts_once():
    """망가뜨리면 실패하는 것: 머리도 함께 병합된 평균 열의 값을 두 번 세어 "같은 이름의 열 둘"로 버린다(2612.34086 의 Mean 24행)."""
    rows = _head("Method", ("Accuracy", 2)) + _tr("Base", ("88", 2)) + _tr("Star", ("91", 2))
    assert [(m, v) for m, _, _, v in _read("Results on Atlas.", rows, ["Atlas"])] == [("Base", 88.0), ("Star", 91.0)]


@pytest.mark.parametrize("name", ["Zero-shot", "Fine-tuned", "Out-of-Distribution", "5-shot setting", "Zero-shot transfer", "Zero-shot (w/o tuning)", "Large models", "Open-source methods"])
def test_setting_title_keeps_the_dataset(name):
    """망가뜨리면 실패하는 것: 데이터셋 단과 폭이 같은 실험 설정 줄을 새 데이터셋 이름으로 보고 아래의 옳은 값을 버린다."""
    got = _read("Results on Atlas.", _two_level(("", (name, 2))), ["Atlas"])
    assert [(m, b, v) for m, b, _, v in got][2:] == [("Star", "Atlas", 88.0), ("Star", "Atlas", 3.0)]


def test_dataset_name_that_comes_back_is_followed():
    """망가뜨리면 실패하는 것: 맨 위 이름과만 견줘 Atlas → Nova → Atlas 의 마지막 구획이 Nova 성적이 된다."""
    back = _tr("", ("Atlas", 2), attrs=RULE) + _tr("Moon", "77", "4", attrs=RULE)
    got = _read("Results on two datasets.", _two_level(("", ("Nova", 2)), extra=back), ["Atlas", "Nova"])
    assert [(m, b, v) for m, b, _, v in got][2:] == [("Star", "Nova", 88.0), ("Star", "Nova", 3.0), ("Moon", "Atlas", 77.0), ("Moon", "Atlas", 4.0)]


def test_unknown_name_that_looks_like_a_group_still_replaces_the_dataset():
    """망가뜨리면 실패하는 것: 구획 제목 규칙이 "Nova methods"·"Nova" 까지 받아 다른 데이터셋의 값이 Atlas 성적이 된다."""
    for name in ("Nova", "Nova methods", "Large-Nova"):
        assert "Star" not in [m for m, *_ in _read("Results on Atlas.", _two_level(("", (name, 2))), ["Atlas"])], name


def test_text_version_of_the_table_follows_the_new_dataset():
    """망가뜨리면 실패하는 것: 요약에 넣는 본문에서 Star 의 구획이 Atlas 로 남고 지표 이름이 "Nova" 로 바뀐다."""
    import arxiv_text
    table = at.parse_tables(_page("Results.", _two_level(("", ("Nova", 2)))))[0]
    rows = [(r.block, r.cells, r.heads) for r in arxiv_text.read_table(table)]
    assert rows == [("Atlas", ["Base", "90", "2"], ["Method", "Accuracy ↑", "MAE ↓"]), ("Nova", ["Star", "88", "3"], ["Method", "Accuracy ↑", "MAE ↓"])]


@pytest.mark.parametrize("value", ["≈ 88", "~88", "88.0 ± 1.2"])
def test_merged_approximate_value_is_left_out(value):
    """망가뜨리면 실패하는 것: 병합 칸을 온전한 수일 때만 기억해 어림값은 두 지표에 복제한다."""
    rows = _head("Method", "Accuracy ↑", "MAE ↓") + _tr("Plain", "90", "2") + _tr("Base", (value, 2))
    assert [v for *_, v in _read("Results on Atlas.", rows, ["Atlas"])] == [90.0, 2.0]


def test_text_version_writes_a_merged_value_once():
    """망가뜨리면 실패하는 것: 요약에 넣는 본문이 두 지표에 걸친 값 하나를 Accuracy 와 MAE 에 되풀이한다. 두 칸에 따로 적힌 같은 값은 그대로 둔다."""
    import arxiv_text
    rows = _head("Method", "Accuracy ↑", "MAE ↓") + _tr("Base", "5", "5") + _tr("Star", ("≈ 86 ± 2", 2))
    lines = arxiv_text.table_rows(at.parse_tables(_page("Results.", rows))[0], "표 1")
    assert "Accuracy ↑ + MAE ↓ (병합된 칸): ≈ 86 ± 2" in lines[1] and lines[1].count("86") == 1
    assert "Accuracy ↑: 5 | MAE ↓: 5" in lines[0]


def test_crafted_scripts_stay_fast():
    """망가뜨리면 실패하는 것: 원문이 내부 표시 글자를 흉내 내거나 "1^" 뒤에 공백을 길게 두면 길이의 제곱으로 느려진다."""
    assert _elapsed(lambda: at.cell_number("1^" + " " * 40000 + "z")) < 0.5
    crafted = "\ue000^" * 20000 + "a" + "\ue001" * 20000
    assert _elapsed(lambda: at.parse_tables(_page("x", _head("Method", "Accuracy") + _tr("Base", crafted)))) < 2.0


# ---- ⑤⑨ 전치 표

def test_transposed_table_checks_resources_and_impossible_rates():
    """망가뜨리면 실패하는 것: "Latency (ms)" 가 방법이 되어 정확도 221 이 저장되고, 정확도 101 이 통과한다."""
    rows = (_head("Task", "Base", "Ours", "Latency (ms)", "Steps", "# Demos", "Footprint (GB)") + _tr("Task 1", "90", "101", "221", "12", "50", "24")
            + _tr("Task 2", "80", "85", "35", "14", "50", "24"))
    assert _read("Accuracy on Atlas benchmark.", rows, ["Atlas"]) == [
        ("Base", "Atlas", "Accuracy / Task 1", 90.0), ("Base", "Atlas", "Accuracy / Task 2", 80.0), ("Ours", "Atlas", "Accuracy / Task 2", 85.0)]


@pytest.mark.parametrize("name", ["Memory (GB) ↓", "FLOPs (G)", "Params (M)", "Epochs", "Peak GPU memory", "Inference time (s)", "GFLOPs", "GPU Hours", "Memory usage", "Wall-clock time"])
def test_transposed_resource_columns_are_not_methods(name):
    """망가뜨리면 실패하는 것: 단위 뒤의 화살표나 단위 없는 이름 때문에 자원 열이 방법이 된다. 자원 낱말로 시작하는 방법 이름은 남긴다."""
    rows = _head("Task", "Token Merging", "Ours", name) + _tr("Task 1", "85", "90", "5")
    assert [(m, v) for m, _, _, v in _read("Accuracy on Atlas benchmark.", rows, ["Atlas"])] == [("Token Merging", 85.0), ("Ours", 90.0)]


def test_own_dataset_column_is_not_a_transposed_table():
    """망가뜨리면 실패하는 것: "Atlas (Ours)" 열 때문에 방법과 데이터셋의 축을 바꿔 읽어 0행이 된다."""
    rows = _head("Method", "Atlas (Ours)", "Nova") + _tr("Base", "70", "71") + _tr("Star", "80", "81")
    assert [(m, b, v) for m, b, _, v in _read("Accuracy on Atlas and Nova.", rows, ["Atlas", "Nova"])] == [
        ("Base", "Atlas", 70.0), ("Base", "Nova", 71.0), ("Star", "Atlas", 80.0), ("Star", "Nova", 81.0)]


# ---- ⑦ 데이터셋 열

def test_dataset_column_wins_over_the_same_method_name():
    """망가뜨리면 실패하는 것: 논문 방법과 이름이 같은 데이터셋을 버려 그 행이 다른 데이터셋(Nova)의 성적이 된다."""
    rows = _head("Dataset", "Method", "Accuracy") + _tr("Atlas", "Star", "90") + _tr("Nova", "Base", "91")
    for caption in ("Results on the Atlas and Nova datasets.", "Results on Nova."):
        assert _read(caption, rows, ["Atlas", "Nova"], method="Atlas") == [("Star", "Atlas", "Accuracy", 90.0), ("Base", "Nova", "Accuracy", 91.0)]


def test_dataset_cell_is_removed_without_cutting_the_method_name():
    """망가뜨리면 실패하는 것: 데이터셋 이름을 글자로 지워 "Atlas Pro" 가 "Pro" 가 되고, 데이터셋 칸의 인용 번호가 방법 이름 앞에 붙는다."""
    rows = (_head("Dataset", "Method", "Accuracy") + _tr("Atlas [3]", "Atlas Pro", "90") + _tr("Atlas [3]", "Base + Atlas", "91") + _tr("Nova", "Base", "92"))
    assert [(m, b) for m, b, *_ in _read("Results.", rows, ["Atlas", "Nova"], method="Atlas")] == [("Atlas Pro", "Atlas"), ("Base + Atlas", "Atlas"), ("Base", "Nova")]
    plus = _head("Dataset", "Method", "Accuracy") + _tr("Atlas [3]", "Base", "90") + _tr("Atlas [3]", "+ Ours", "94") + _tr("Nova", "+ Ours", "95")
    assert [m for m, *_ in _read("Results.", plus, ["Atlas", "Nova"])] == ["Base", "Base + Ours", "+ Ours"]
    own = _head("Dataset", "Method", "Accuracy") + _tr("Atlas (Ours)", "Star", "90") + _tr("Nova", "Base", "91")
    assert [(m, b) for m, b, *_ in _read("Results on Nova.", own, ["Atlas", "Nova"], method="Atlas")] == [("Star", "Atlas"), ("Base", "Nova")]


def test_own_dataset_without_a_method_is_not_our_method():
    """망가뜨리면 실패하는 것: 방법 열이 없는 표의 "Atlas (Ours)" 데이터셋 행이 이 논문 방법의 성적(own)이 된다."""
    tables = at.parse_tables(_page("Results.", _head("Dataset", "Accuracy") + _tr("Atlas (Ours)", "90") + _tr("Nova", "91")))
    got = pr.table_results(tables, method="Atlas", benchmarks=["Atlas", "Nova"], context="")
    assert [(r["model"], r["own"], r["value"]) for r in got] == [("Atlas", False, 90.0), ("Nova", False, 91.0)]


def test_dataset_written_in_the_method_cell_is_split_off():
    """망가뜨리면 실패하는 것: "Atlas Base" 칸에서 데이터셋 이름을 떼지 않아 같은 방법이 데이터셋마다 다른 이름이 된다."""
    rows = _head("Method", "Accuracy") + _tr("Atlas Base", "90") + _tr("Nova Base", "92")
    assert [(m, b) for m, b, *_ in _read("Results.", rows, ["Atlas", "Nova"])] == [("Base", "Atlas"), ("Base", "Nova")]


def test_method_name_in_a_plain_first_column_is_still_a_method():
    """망가뜨리면 실패하는 것: 데이터셋 열이 없는 표에서도 방법 이름을 벤치마크로 읽는다."""
    rows = _head("Method", "Accuracy") + _tr("Base + Atlas", "90")
    assert _read("Accuracy on Nova.", rows, ["Atlas", "Nova"], method="Atlas") == [("Base + Atlas", "Nova", "Accuracy", 90.0)]


# ---- ⑧ 횟수·설정·차이

def test_rate_column_survives_next_to_a_count_column():
    """망가뜨리면 실패하는 것: 횟수 열이 있다고 성공률 80% 까지 버리거나, 거꾸로 횟수 40 을 성공률로 적는다."""
    rows = _head("Method", "Success rate (%)", "Success count") + _tr("Base", "80", "40") + _tr("Star", "90", "45")
    assert [v for *_, v in _read("Success counts out of 50 on Atlas.", rows, ["Atlas"])] == [80.0, 90.0]
    # 설명문이 횟수를 말하지 않아도 "Success count"·"# Success" 열은 횟수다
    for name in ("Success count", "# Success", "Accuracy count (n)"):
        assert [v for *_, v in _read("Results on Atlas.", rows.replace("Success count", name), ["Atlas"])] == [80.0, 90.0], name
    plain = _head("Method", "Success") + _tr("Base", "40") + _tr("Star", "45")
    assert _read("Success counts out of 50 on Atlas.", plain, ["Atlas"]) == []


def test_absolute_column_survives_next_to_differences():
    """망가뜨리면 실패하는 것: 설명문에 "paired differences" 가 있다고 Accuracy 90 까지 버리거나, 차이 2.5 를 성적으로 적는다."""
    rows = _head("Method", "Accuracy", "Accuracy difference") + _tr("Base", "90", "2.5") + _tr("Star", "92", "+1.5")
    assert [v for *_, v in _read("Accuracy and paired differences on Atlas.", rows, ["Atlas"])] == [90.0, 92.0]
    assert _read("Paired differences in accuracy on Atlas.", rows, ["Atlas"]) == []


def test_changes_in_a_condition_are_not_changes_in_performance():
    """망가뜨리면 실패하는 것: "Changes in training data." 표의 절대 성능을 증감표로 보고 버린다. 성능의 변화는 계속 버린다."""
    rows = _head("Method", "Accuracy", "F1") + _tr("Base", "81", "71")
    assert [v for *_, v in _read("Changes in training data. Results on Atlas.", rows, ["Atlas"])] == [81.0, 71.0]
    for caption in ("Changes in mean absolute error (MAE) on Atlas.", "Changes in BLEU-4 on Atlas.", "Changes in MAE on Atlas.", "Changes in PSNR on Atlas.", "Differences in BLEU on Atlas.", "Changes in success rate on Atlas.", "Difference between seeds on Atlas.", "Changes from the baseline on Atlas."):
        assert _read(caption, rows, ["Atlas"]) == []


def test_setting_values_as_rows_are_a_comparison():
    """망가뜨리면 실패하는 것: "Batch size 32"·"Batch size 64" 행이 있다고 설정 표로 보고 Base 의 정확도까지 버린다. 값이 칸에 있는 설정 표는 계속 버린다."""
    rows = _head("Variant", "Atlas", "Nova") + _tr("Base", "80", "70") + _tr("Batch size 32", "81", "71") + _tr("Batch size 64", "82", "72")
    assert [v for *_, v in _read("Accuracy on Atlas and Nova.", rows, ["Atlas", "Nova"])] == [80.0, 70.0, 81.0, 71.0, 82.0, 72.0]
    config = _head("Setting", "Atlas", "Nova") + _tr("Batch size", "32", "64") + _tr("Weight decay", "0.1", "0.2")
    assert _read("Settings. Accuracy on Atlas and Nova.", config, ["Atlas", "Nova"]) == []
