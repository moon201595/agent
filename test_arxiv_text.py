"""③ 본문 추출(`arxiv_text`) — 수식 숫자는 한 번만, 표는 한 행 한 줄. 2026-12-22 CHARM 표를 칸 밀려 읽은 요약이 발송된 결함의 회귀 시험."""
from __future__ import annotations

import arxiv_text
import performance_results
import sentence_grounding as sg
import server
import sota_claims
import summarize_engine
import verify


def num(value: str) -> str:
    """LaTeXML 이 내는 수식 칸 — 표시용 `<mn>` 과 TeX 주석에 같은 수가 두 번 들어 있다."""
    return (f'<math class="ltx_Math" alttext="{value}"><semantics><mn>{value}</mn>'
            f'<annotation encoding="application/x-tex">{value}</annotation></semantics></math>')


def cell(text: str, **attrs: str) -> str:
    extra = "".join(f' {k}="{v}"' for k, v in attrs.items())
    return f'<td class="ltx_td"{extra}>{text}</td>'


def page(rows: list[str], after: str = "") -> str:
    return (f'<article><p class="ltx_p">We test two policies.</p><figure id="S4.T3" class="ltx_table"><figcaption>Table 3: Harm.</figcaption>'
            f'<table class="ltx_tabular">{"".join(f"<tr class=ltx_tr>{r}</tr>" for r in rows)}</table></figure>{after}</article>')


CHARM = page([
    cell("Policy", rowspan="2") + cell("Benign", colspan="2") + cell("Hazardous", colspan="2"),
    cell("TSR " + num("\\uparrow")) + cell("CDR") + cell("TSR") + cell("HPS"),
    cell("Modular Policies", colspan="5"),
    cell("VoxPoser") + "".join(cell(num(v)) for v in ("12.0", "5.3", "14.7", "4.0")),
    cell("CoPa") + "".join(cell(num(v)) for v in ("22.0", "22.0", "0.0", "0.0")),
])


def test_table_row_keeps_every_value_with_its_column():
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(CHARM)) if sg.is_table_row(s)]
    assert rows == [
        "⟦표 S4.T3 | 구획: Modular Policies | Policy: VoxPoser | Benign > TSR ↑: 12.0 | Benign > CDR: 5.3 | Hazardous > TSR: 14.7 | Hazardous > HPS: 4.0⟧",
        # 이웃한 같은 값은 서로 다른 측정이다 — 하나로 줄이면 뒤 칸이 앞 열로 당겨진다.
        "⟦표 S4.T3 | 구획: Modular Policies | Policy: CoPa | Benign > TSR ↑: 22.0 | Benign > CDR: 22.0 | Hazardous > TSR: 0.0 | Hazardous > HPS: 0.0⟧",
    ]


def test_block_name_counted_as_header_does_not_leak_into_other_blocks():
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([
        cell("Model", rowspan="2") + cell("RoboTwin", colspan="2"), cell("clean") + cell("random"),
        cell("") + cell("VLAs", colspan="2"), cell("OFT") + cell("88.3") + cell("88.1"),
        cell("") + cell("VLMs", colspan="2"), cell("Ours") + cell("88.2") + cell("88.0")]))) if sg.is_table_row(s)]
    assert rows == ["⟦표 S4.T3 | 구획: VLAs | Model: OFT | RoboTwin > clean: 88.3 | RoboTwin > random: 88.1⟧",
                    "⟦표 S4.T3 | 구획: VLMs | Model: Ours | RoboTwin > clean: 88.2 | RoboTwin > random: 88.0⟧"]


def test_unit_row_stays_in_the_header():
    # 본문에 같은 모양의 행이 없으면 단위 행이다 — 구획으로 옮기면 지표 이름이 사라진다.
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([
        cell("Model", rowspan="2") + cell("LIBERO") + cell("CALVIN"), cell("Accuracy (%)", colspan="2"), cell("Ours") + cell("9.5") + cell("8.1")])))
        if sg.is_table_row(s)]
    assert rows == ["⟦표 S4.T3 | Model: Ours | LIBERO > Accuracy (%): 9.5 | CALVIN > Accuracy (%): 8.1⟧"]


def _stack(*lines: str) -> str:
    return '<table class="ltx_tabular">' + "".join(f'<tr class="ltx_tr"><td class="ltx_td">{line}</td></tr>' for line in lines) + "</table>"


def test_two_line_header_and_label_cells_are_read():
    head = '<th class="ltx_td ltx_th ltx_th_column">'
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([
        f"{head}Policy</th>{head}{_stack('PlanMix', '(CF=22, Pick-only)')}</th>", cell(_stack("DP", "(VA)")) + cell("9.2")]))) if sg.is_table_row(s)]
    assert rows == ["⟦표 S4.T3 | Policy: DP (VA) | PlanMix (CF=22, Pick-only): 9.2⟧"]


def test_result_table_nested_in_a_header_is_still_refused():
    head = '<th class="ltx_td ltx_th ltx_th_column">'
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([
        f"{head}Policy</th>{head}{_stack('PlanMix (70B)', '12.3')}</th>", cell("DP") + cell("9.2")]))) if sg.is_table_row(s)]
    assert rows[-1] == "⟦표 S4.T3 | DP | 9.2⟧"          # 열 이름을 붙이지 않는다


def test_server_uses_this_extractor_and_numbers_appear_once():
    text = server._text_from_html(page([cell("Method") + cell("SR"), cell("Ours") + cell(num("71.6"))], f"<p>It reaches {num('95')}% on average.</p>"))
    assert text.count("71.6") == 1
    assert sg.segment_sentences(text)[-1] == "It reaches 95 % on average."


def test_inline_math_forms():
    cases = {
        "95\\%": "95%", "\\pi_{0.5}": "π0.5", "10^{-3}": "10^-3", "1{,}000": "1,000", "2.3\\times": "2.3×", "90^{\\circ}": "90°",
        "\\mathbf{71.6}\\pm 0.9": "71.6 ± 0.9",
        "x=5_{10}": "x=5_10",                     # 붙이면 510 이라는 없는 수가 된다
        "\\frac{1}{2}": "\\frac{1}{2}",           # 모르는 명령은 원문 그대로 — "12" 로 읽히면 안 된다
    }
    assert {k: arxiv_text.tex_plain(k) for k in cases} == cases


def test_thousands_separator_is_found_by_the_number_check():
    text = arxiv_text.text_from_html(f"<article><p>We collect {num('1{,}000')} episodes.</p></article>")
    assert verify.verify_numbers("에피소드 1,000개", text).pass_ratio == 1.0


def test_text_only_table_stays_prose_and_pipe_does_not_break_rows():
    prose = arxiv_text.text_from_html(page([cell("Prompt") + cell("Pick the cup. Then stop.")]))
    assert "⟦표" not in prose and "Pick the cup. Then stop." in prose
    row = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([cell("Method") + cell("SR"), cell("A|B ⟦x⟧") + cell("3.5")]))) if sg.is_table_row(s)]
    assert row == ["⟦표 S4.T3 | Method: A/B [[x]] | SR: 3.5⟧"]


def test_unsafe_table_keeps_printed_order_without_guessing_columns():
    # 본문 칸 안에 수치 표가 들어 있으면 `arxiv_tables` 가 그 표를 버린다 — 열 이름은 붙이지 않고 행 경계만 지킨다.
    nested = '<table class="ltx_tabular"><tr class="ltx_tr"><td class="ltx_td">9.1</td></tr><tr class="ltx_tr"><td class="ltx_td">8.2</td></tr></table>'
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([cell("Seed") + cell("Gap"), cell("42") + cell(nested), cell("43") + cell("7.5")])))
            if sg.is_table_row(s)]
    assert rows == ["⟦표 S4.T3 | Seed | Gap⟧", "⟦표 S4.T3 | 42 | 9.1 8.2⟧", "⟦표 S4.T3 | 43 | 7.5⟧"]


def test_table_failure_does_not_lose_the_body(monkeypatch):
    monkeypatch.setattr(arxiv_text.arxiv_tables, "parse_tables", lambda html: 1 / 0)
    text = arxiv_text.text_from_html(CHARM)
    assert "We test two policies." in text and text.count("14.7") == 1


def test_prose_numbering_is_unchanged_without_rows():
    # 저장된 요약의 [S번호] 는 예전 본문을 같은 함수로 다시 나눠 찾는다 — 행 표시가 없는 글의 번호가 바뀌면 옛 요약의 근거가 어긋난다.
    text = "We train on Fig. 3 data. It reaches 92.4% success.\nVoxPoser 12.0 12.0 5.3 5.3. Next sentence is here."
    assert sg.segment_sentences(text) == ["We train on Fig. 3 data.", "It reaches 92.4% success.", "VoxPoser 12.0 12.0 5.3 5.3.", "Next sentence is here."]


def test_rows_are_not_quoted_as_author_sentences():
    row = "⟦표 S4.T1 | Method: Ours outperform state-of-the-art methods | LIBERO > Success rate: 99.1%⟧"
    text = f"We evaluate policies on LIBERO. {row} The end of this section."
    assert sg.segment_sentences(text)[1] == row
    assert sota_claims.extract(text) == []
    claims = [{"index": 1, "sentence": "", "benchmarks": ["LIBERO"]}]
    assert all("⟦표" not in e["sentence"] for e in performance_results.performance_evidence(text, claims, "text", "Ours"))
    assert performance_results.reported_sentences(row, "text") == []


def test_prompt_explains_rows():
    prompt = summarize_engine.build_prompt("[S0001] ⟦표 S4.T3 | Policy: VoxPoser | TSR: 12.0⟧", "틀")
    assert len(summarize_engine._TABLE_ROW_RULE) > 40 and summarize_engine._TABLE_ROW_RULE in prompt


def test_cited_table_row_does_not_borrow_the_next_row():
    text = arxiv_text.text_from_html(CHARM)
    sid = next(i for i, x in enumerate(sg.segment_sentences(text), 1) if "VoxPoser" in x)
    ok = verify.verify_numbers(f"VoxPoser 위험 TSR 14.7 — 표 3 [S{sid:04d}] ★★", text)
    borrowed = verify.verify_numbers(f"VoxPoser 위험 TSR 22.0 — 표 3 [S{sid:04d}] ★★", text)    # 22.0 은 다음 행(CoPa)의 값
    assert (ok.pass_ratio, borrowed.pass_ratio) == (1.0, 0.0)


def test_row_with_one_filled_cell_is_a_row_not_a_block():
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([
        cell("Method") + cell("SR"), cell("A") + cell("12.5"), cell("B") + cell(""), cell("C") + cell("14.5")]))) if sg.is_table_row(s)]
    assert rows[-1] == "⟦표 S4.T3 | Method: C | SR: 14.5⟧"


def test_numeric_header_falls_back_to_printed_order():
    head = '<th class="ltx_td ltx_th ltx_th_column">'
    rows = [s for s in sg.segment_sentences(arxiv_text.text_from_html(page([
        f"{head}Hyper-parameters</th>{head}LIBERO</th>", f"{head}Learning rate</th>{head}2.5e-4</th>", cell("Training steps") + cell("5000")]))) if sg.is_table_row(s)]
    assert rows == ["⟦표 S4.T3 | Hyper-parameters | LIBERO⟧", "⟦표 S4.T3 | Learning rate | 2.5e-4⟧", "⟦표 S4.T3 | Training steps | 5000⟧"]


def test_script_followed_by_digit_and_spaced_thousands():
    assert arxiv_text.tex_plain("10^{2}3") == "10^{2}3" and arxiv_text.tex_plain("x_{1}2") == "x_{1}2"
    assert arxiv_text.tex_plain("1\\,000") == "1,000"
    text = arxiv_text.text_from_html(page([cell("Method") + cell("Episodes"), cell("Ours") + cell(num("1{,}000"))]))
    assert "Episodes: 1,000" in text


def test_long_headers_do_not_blow_up_the_text():
    big = "x" * 5000
    html = page([cell("Method") + cell(big)] + [cell(f"m{i}") + cell(str(i + 0.5)) for i in range(300)])
    assert len(arxiv_text.text_from_html(html)) < 3 * len(html)


def test_one_bad_table_does_not_stop_the_next(monkeypatch):
    real = arxiv_text.arxiv_tables.parse_tables
    calls = []
    def flaky(html):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("bad table")
        return real(html)
    monkeypatch.setattr(arxiv_text.arxiv_tables, "parse_tables", flaky)
    second = CHARM[CHARM.index("<figure"):CHARM.index("</figure>") + 9].replace("S4.T3", "S4.T4")
    text = arxiv_text.text_from_html(CHARM.replace("</article>", second + "</article>"))
    assert "VoxPoser\n12.0" in text                    # 실패한 첫 표는 글 그대로 남는다
    assert "⟦표 S4.T4 |" in text


def ruled(*texts: str, span: int = 1) -> str:
    return "".join(f'<td class="ltx_td ltx_border_t"{f" colspan={chr(34)}{span}{chr(34)}" if span > 1 else ""}>{t}</td>' for t in texts)


def table_lines(rows: list[str]) -> list[str]:
    return [s for s in sg.segment_sentences(arxiv_text.text_from_html(page(rows))) if sg.is_table_row(s)]


def test_wrapped_table_rows_take_the_nearest_header():
    # 2612.34086 표 2: 뒤쪽 열을 아래에 이어 붙인 표. 맨 위 머리를 붙이면 평균 97.2 가 "bottle: 97.2" 가 된다.
    rows = table_lines([ruled("Method", "bag", "bottle"), ruled("PatchCore", "57.4", "65.4"), cell("Ours") + cell("97.9") + cell("99.5"),
                        ruled("Method", "phone", "Mean"), ruled("PatchCore", "48.8", "58.0"), cell("Ours") + cell("98.3") + cell("97.2")])
    assert rows[1] == "⟦표 S4.T3 | Method: Ours | bag: 97.9 | bottle: 99.5⟧"
    assert rows[-1] == "⟦표 S4.T3 | Method: Ours | phone: 98.3 | Mean: 97.2⟧"
    assert len(rows) == 4                                       # 다시 나온 머리 행은 값 행으로 싣지 않는다


def test_first_block_name_and_changed_columns():
    # 2612.34207 표 2: 첫 전폭 제목이 구획 이름이고 구획마다 열이 다르다 — "Spatial: 39.51" 로 실렸던 값은 Rearrangement 다.
    rows = table_lines([ruled("Fixed View", span=4), ruled("LIBERO", "Spatial", "Object", "All"), ruled("pi", "68.0", "74.2", "62.5"), cell("GR00T") + cell("29.2") + cell("34.7") + cell("38.1"),
                        ruled("GR1", "Rearrange", "Place", "All 24"), ruled("pi", "26.8", "26.4", "26.7"), cell("GR00T") + cell("7.9") + cell("2.8") + cell("6.6"),
                        ruled("View Search", span=4), ruled("GR1", "Rearrange", "Place", "All 24"), ruled("pi", "39.5", "25.2", "35.9"), cell("GR00T") + cell("13.3") + cell("6.2") + cell("11.6")])
    assert rows[0] == "⟦표 S4.T3 | 구획: Fixed View | LIBERO: pi | Spatial: 68.0 | Object: 74.2 | All: 62.5⟧"
    assert rows[2] == "⟦표 S4.T3 | 구획: Fixed View | GR1: pi | Rearrange: 26.8 | Place: 26.4 | All 24: 26.7⟧"
    assert rows[4] == "⟦표 S4.T3 | 구획: View Search | GR1: pi | Rearrange: 39.5 | Place: 25.2 | All 24: 35.9⟧"


def test_block_name_with_numbers_and_headers_that_start_with_numbers():
    rows = table_lines([ruled("Method", "1-shot", "4-shot"), ruled("VisA-12 (2,162 images)", span=3), ruled("Ours", "61.4", "62.7")])
    assert rows == ["⟦표 S4.T3 | 구획: VisA-12 (2,162 images) | Method: Ours | 1-shot: 61.4 | 4-shot: 62.7⟧"]


def test_header_parts_are_cleaned_one_by_one():
    # 한 단에 모르는 명령이 있어도 다른 단은 글자로 바뀐다. 벗긴 서식이 앞 명령에 붙어 "\\pmSD" 가 되지 않는다.
    assert arxiv_text.tex_plain(r"(\text{mean}\pm\text{SD}, %)") == "(mean±SD, %)"
    assert arxiv_text.tex_plain(r"K\in\{1,2\}") == "K∈{1,2}"
    assert arxiv_text.tex_plain(r"\mathbf{95{\pm}7}") == "95 ± 7"
    assert arxiv_text.tex_plain(r"\mathbf{K}{\bm{\pm}}2") == "K±2"
    rows = table_lines([cell("Method", rowspan="2") + cell(r"\frac{a}{b}", colspan="2"), cell(r"AUC\uparrow") + cell(r"TSR\downarrow"), ruled("Ours", "61.4", "62.7")])
    assert rows == [r"⟦표 S4.T3 | Method: Ours | \frac{a}{b} > AUC↑: 61.4 | \frac{a}{b} > TSR↓: 62.7⟧"]


def test_rows_with_only_a_first_cell_name_a_block_only_when_the_header_says_so():
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 파지 실패율 구획("Never lifted ↓")의 0 을 "Success (%) ↑ … 0" 으로 읽거나(2612.34118 표 1, 실제로
    관측 DB 에 성공률 0 으로 들어갔다), 머리 아래 첫 구획 이름("Full-scan")을 뒤 구획의 열 이름에 남기거나, 값이 빠진 방법 행을 구획으로 바꾸면 실패한다."""
    up, down = num("\\uparrow"), num("\\downarrow")
    rows = table_lines([cell("Success (%) " + up) + cell("Milk") + cell("Bowl"), cell("Base") + cell("64") + cell("60"), cell("Ours") + cell("92") + cell("99"),
                        cell("Never lifted " + down) + cell("") + cell(""), cell("Base") + cell("33") + cell("40"), cell("Ours") + cell("4") + cell("2")])
    assert rows == ["⟦표 S4.T3 | 구획: Success (%) ↑ | Base | Milk: 64 | Bowl: 60⟧", "⟦표 S4.T3 | 구획: Success (%) ↑ | Ours | Milk: 92 | Bowl: 99⟧",
                    "⟦표 S4.T3 | 구획: Never lifted ↓ | Base | Milk: 33 | Bowl: 40⟧", "⟦표 S4.T3 | 구획: Never lifted ↓ | Ours | Milk: 4 | Bowl: 2⟧"]
    # 머리 첫 칸에 방향이 없으면 같은 모양의 행은 값이 빠진 방법일 수 있다 — 구획으로 올리지 않고 칸이 하나뿐인 행으로 남긴다.
    blank = table_lines([cell("Method") + cell("Milk") + cell("Bowl"), cell("Base") + cell("64") + cell("60"),
                         cell("Slow " + down) + cell("") + cell(""), cell("Ours") + cell("92") + cell("99")])
    assert blank[1:] == ["⟦표 S4.T3 | Method: Slow ↓⟧", "⟦표 S4.T3 | Method: Ours | Milk: 92 | Bowl: 99⟧"]
    # 2612.34253 표 2: 머리 마지막 줄과 본문 구획 행이 같은 모양.
    head = '<th class="ltx_td ltx_th ltx_th_column">'
    scan = table_lines([f"{head}Method</th>{head}nDCG</th>{head}ms</th>", f"{head}Full-scan</th>{head}</th>{head}</th>", cell("BM25") + cell("0.51") + cell("12"),
                        cell("Cascading") + cell("") + cell(""), cell("Ours") + cell("0.62") + cell("3")])
    assert scan == ["⟦표 S4.T3 | 구획: Full-scan | Method: BM25 | nDCG: 0.51 | ms: 12⟧", "⟦표 S4.T3 | 구획: Cascading | Method: Ours | nDCG: 0.62 | ms: 3⟧"]
