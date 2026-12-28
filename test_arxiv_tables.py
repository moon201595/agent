"""④⑤ 표 구조 — 실제 HTML 교차 셀의 고정값으로 행·열 이동 회귀를 잡는다."""
from pathlib import Path

import pytest

import arxiv_tables as at


# 공용 autouse가 무관한 운영 모듈과 .env를 읽으므로 이 파일 안에서만 대체한다.
def _pure_parser_only() -> None:
    """독립 파서 검증이 운영 설정·DB·네트워크에 의존하지 않게 한다."""


for _name in (
    '_no_real_feedback_config', '_no_real_shadow_search', '_no_real_link_audit_network',
    '_no_real_sota_lookups', '_no_real_github_search', '_no_real_codex_cli',
):
    globals()[_name] = pytest.fixture(name=_name, autouse=True)(_pure_parser_only)


FIXTURES = Path(__file__).parent / 'fixtures' / 'arxiv_tables'


def _fixture(paper: str, table_id: str) -> dict:
    return next(t for t in at.parse_tables((FIXTURES / f'{paper}.html').read_text(encoding='utf-8'))
                if t['id'] == table_id)


def _html(rows: str, caption: str = '', attrs: str = '') -> str:
    return f'<figure class="ltx_table" {attrs}><figcaption>{caption}</figcaption><table>{rows}</table></figure>'


def test_real_grim() -> None:
    """병합된 방법 분류나 벤치마크 열을 밀어 GRIM의 네 수치를 바꾸면 실패한다."""
    table = _fixture('2609.35059', 'S3.T1')
    assert table['header_rows'] == 2
    assert len(table['grid']) == 18
    assert {len(row) for row in table['grid']} == {6}
    cells = at.find_cells(table, lambda s: s == 'Unified GRIM (Ours)',
                          lambda p: any('AUROC' in s for s in p))
    assert [(c['row'], c['col'], c['column_path'], c['value']) for c in cells] == [
        (17, 2, ['Anomaly-ShapeNet', r'O-AUROC(\uparrow)'], 97.4),
        (17, 3, ['Anomaly-ShapeNet', r'P-AUROC(\uparrow)'], 94.5),
        (17, 4, ['Real3D-AD', r'O-AUROC(\uparrow)'], 87.2),
        (17, 5, ['Real3D-AD', r'P-AUROC(\uparrow)'], 91.3),
    ]
    assert at.column_path(table, 0) == ['Method']
    assert at.find_cells(table, lambda s: 'IMRNet' in s,
                         lambda p: p == ['Real3D-AD', r'P-AUROC(\uparrow)']) == []


@pytest.mark.skipif(not (Path(__file__).parent / 'fixtures' / 'arxiv_tables' / '2609.21424.html').exists(), reason='원문 픽스처는 로컬 전용(재배포 권한)')
def test_real_surface_ours() -> None:
    """데이터셋·백본 rowspan을 잃거나 1-shot의 MEAN을 Fold/5-shot과 섞으면 실패한다."""
    table = _fixture('2609.21424', 'S3.T1')
    assert table['header_rows'] == 2
    assert {len(row) for row in table['grid']} == {13}
    assert not any('P³-SAM' in s for row in table['grid'] for s in row)
    cells = at.find_cells(table, lambda s: s == 'Surface Defects-4i Ours ResNet50',
                          lambda p: p == ['mIoU(1-shot)', 'MEAN'])
    assert cells == [{'row': 15, 'col': 6, 'row_label': 'Surface Defects-4i Ours ResNet50',
                      'column_path': ['mIoU(1-shot)', 'MEAN'], 'text': '55.41', 'value': 55.41}]
    baseline = at.find_cells(table, lambda s: s == 'Surface Defects-4i VRP-SAM ResNet50',
                             lambda p: p == ['mIoU(1-shot)', 'MEAN'])
    assert len(baseline) == 1
    assert baseline[0]['value'] == 43.41


@pytest.mark.skipif(not (Path(__file__).parent / 'fixtures' / 'arxiv_tables' / '2609.18623.html').exists(), reason='원문 픽스처는 로컬 전용(재배포 권한)')
def test_real_simlingo() -> None:
    """thead 없는 표의 그룹명을 머리에 넣거나 DS·SR·다른 데이터셋을 섞으면 실패한다."""
    table = _fixture('2609.18623', 'S5.T1')
    assert table['header_rows'] == 2
    assert {len(row) for row in table['grid']} == {13}
    # 설정 표시(✓/✗)는 이름이 겹치지 않으면 행 이름에서 뺀다(2026-10-19 — 카드가 "SFT ✘ ✓" 를 방법 이름으로 찍었다).
    cells = at.find_cells(table, lambda s: s == 'SimLingo [18] S',
                          lambda p: p == ['Bench2Drive', r'DS \uparrow'])
    assert cells == [{'row': 17, 'col': 3, 'row_label': 'SimLingo [18] S',
                      'column_path': ['Bench2Drive', r'DS \uparrow'], 'text': '85.07', 'value': 85.07}]
    cells = at.find_cells(table, lambda s: s.startswith('SimLingo '),
                          lambda p: p == ['Fail2Drive Generalisation', r'DS \uparrow'])
    assert len(cells) == 1
    assert cells[0]['text'] == '71.7 (-13.2%)'
    assert cells[0]['value'] == 71.7


def test_spans_math_caption_and_missing() -> None:
    """빈 병합 셀을 덮거나 math 내부를 중복 수집하거나 서식의 글자를 버리면 실패한다."""
    html = _html('''<thead>
    <tr><th rowspan="2">Method</th><th colspan="2">Bench</th></tr>
    <tr><th>DS <math alttext="↑"><mo>WRONG</mo></math></th><th>SR</th></tr></thead>
    <tbody><tr><td rowspan="2">P<sup>3</sup>-<b>SAM</b></td><td><u>87.2</u>±0.3</td><td>N/A</td></tr>
    <tr><td></td><td>−3.1%</td></tr><tr><td>Other<br>model</td><td colspan="2"></td></tr></tbody>''',
                 'Table <b>1</b>: A&nbsp;&amp; B <math alttext="x"><mi>ignored</mi></math>')
    table, = at.parse_tables(html)
    assert table == {'id': 'T1', 'caption': 'Table 1: A & B x', 'header_rows': 2, 'group_rows': [],   # 빈 병합 칸 행은 구획 머리 후보가 아니다
                     'reheads': [], 'merged': {}, 'lead_block': False,
                     'grid': [['Method', 'Bench', 'Bench'], ['Method', 'DS ↑', 'SR'],
                              ['P3-SAM', '87.2±0.3', 'N/A'], ['P3-SAM', '', '−3.1%'],
                              ['Other model', '', '']]}
    assert at.column_path(table, 1) == ['Bench', 'DS ↑']
    cells = at.find_cells(table, lambda s: s == 'P3-SAM', lambda p: 'Bench' in p)
    assert [(c['row'], c['col'], c['value']) for c in cells] == [(2, 1, 87.2), (3, 2, -3.1)]


@pytest.mark.parametrize(('text', 'value'), [
    ('87.2', 87.2), ('87.2±0.3', 87.2), ('87.2 (+1.3)', 87.2), ('87.2%', 87.2),
    ('−3.1', -3.1), ('N/A', None), ('-', None), ('', None), ('—', None),
    ('accuracy: 12.5', 12.5), ('ResNet50', None), ('1e-3', .001), ('.5', .5), ('1e999', None),
    # 천 단위 쉼표 — 1,000 을 1.0 으로 읽어 관측 DB 에 29건이 들어갔다(2026-12-23). 세 자리 묶음이 아닌 쉼표는 나열이다.
    ('1,000', 1000), ('-2,866.5 ± 12.1', -2866.5), ('1{,}540', 1540), ('1\\,540', 1540), ('12,5', 12), ('48, 100', 48), ('1,0000', 1), ('1,234,567', 1234567), ('0.123,456', .123),
])
def test_number(text: str, value: float | None) -> None:
    """첫 수치 대신 오차·개선량을 택하거나 결측·모델명·무한대를 수치화하면 실패한다."""
    assert at.cell_number(text) == value


@pytest.mark.parametrize(('rows', 'headers'), [
    ('<thead><tr><td>2025</td><td>2026</td></tr></thead><tr><td>A</td><td>1</td></tr>', 1),
    ('<tr><td class="ltx_th ltx_th_column">2025</td><th>2026</th></tr><tr><th scope="row">A</th><td>1</td></tr>', 1),
    ('<tr><td>Method</td><td>Score</td></tr><tr><th class="ltx_th_row">A</th><td>1</td></tr>', 1),
    ('<tr><td>Method</td><td>Score</td></tr><tr><td class="ltx_border_t" colspan="2">Group</td></tr><tr><td>A</td><td>1</td></tr>', 1),
    ('<tr><td>Method</td><td>Score</td></tr><tr><td>A</td><td>N/A</td></tr><tr><td>B</td><td>1</td></tr>', 1),
    ('<tr><th scope="row">A</th><td>1</td></tr>', 0),
])
def test_headers(rows: str, headers: int) -> None:
    """명시 머리·행 th·전폭 그룹·결측 행을 구분하는 경계를 바꾸면 실패한다."""
    table, = at.parse_tables(_html(rows))
    assert table['header_rows'] == headers


def test_rowspan_zero_and_padding() -> None:
    """rowspan=0을 다음 tbody까지 늘리거나 짧은 행의 빈 칸을 채우지 않으면 실패한다."""
    table, = at.parse_tables(_html('''<tbody><tr><td rowspan="0">A</td><td>1</td></tr>
    <tr><td>2</td></tr></tbody><tbody><tr><td>B</td></tr></tbody>'''))
    assert table['grid'] == [['A', '1'], ['A', '2'], ['B', '']]
    assert at.row_label(table, 1) == 'A'
    assert at.row_label(table, -1) == ''
    assert at.column_path(table, -1) == []
    assert at.column_path(table, 2) == []


def test_scope_and_ids() -> None:
    """일반 표를 수집하거나 중첩 figure의 표를 중복 반환하거나 figure id를 잃으면 실패한다."""
    html = '<table><tr><td>outside</td></tr></table>'
    html += _html('<tr><td>A</td><td>1</td></tr>', attrs='id="S1.T1"')
    html += '<figure class="ltx_table">' + _html('<tr><td>B</td><td>2</td></tr>') + '</figure>'
    tables = at.parse_tables(html)
    assert [t['id'] for t in tables] == ['S1.T1', 'T2']
    assert [t['grid'] for t in tables] == [[['A', '1']], [['B', '2']]]


@pytest.mark.parametrize('span', ['9999999999999999999', '-1', 'x', '257'])
def test_bad_colspan(span: str) -> None:
    """비정상·거대 colspan을 축소하거나 배치를 추측해 결과로 내놓으면 실패한다."""
    assert at.parse_tables(_html(f'<tr><td colspan="{span}">1</td></tr>')) == []


def test_bad_geometry_and_unclosed() -> None:
    """겹친 셀·행 밖 병합·미완성·중첩 표를 정상 교차점으로 반환하면 실패한다."""
    assert at.parse_tables(_html('<tr><td>A</td><td rowspan="2">B</td></tr><tr><td colspan="2">9</td></tr>')) == []
    assert at.parse_tables(_html('<tr><td rowspan="2">9</td></tr>')) == []
    assert at.parse_tables('<figure class="ltx_table"><table><tr><td>1</td>') == []
    assert at.parse_tables(_html('<tr><td><table><tr><td>9</td></tr></table></td></tr>')) == []


def test_one_bad_table_is_skipped_not_the_whole_page() -> None:
    """2026-10-07 실측 2608.01265: 표 13개 중 하나의 머리 구조 때문에 페이지 전체가 0개가 됐다.
    실패시키는 것: 나쁜 표 하나로 다시 페이지 전체를 버리는 것, 나쁜 표를 추측해 결과에 넣는 것, 좋은 표의 셀을 바꾸는 것."""
    good = _html('<tr><th>Method</th><th>SR</th></tr><tr><td>A</td><td>91.5</td></tr>', 'Table 2: good', 'id="S4.T2"')
    for bad_rows in ('<tr><td>A</td><td rowspan="2">B</td></tr><tr><td colspan="2">9</td></tr>',
                     '<tr><td><table><tr><td>9</td></tr></table></td></tr>'):
        bad = _html(bad_rows, 'Table 1: bad', 'id="S3.T1"')
        tables = at.parse_tables(bad + good)
        assert [t['id'] for t in tables] == ['S4.T2']
        assert tables[0]['grid'] == [['Method', 'SR'], ['A', '91.5']]


def test_input_byte_limit() -> None:
    """5MiB 상한을 문자 수로만 검사하거나 상한 초과 접두부 표를 반환하면 실패한다."""
    html = _html('<tr><td>A</td><td>1</td></tr>')
    assert len(at.parse_tables(html + ' ' * (at.MAX_INPUT_BYTES - len(html)))) == 1
    assert at.parse_tables(html + ' ' * at.MAX_INPUT_BYTES) == []
    assert at.parse_tables(html + '가' * (at.MAX_INPUT_BYTES // 3 + 1)) == []


def test_table_limit() -> None:
    """표 수 상한을 넘긴 문서를 부분 성공으로 반환하면 실패한다."""
    html = _html('<tr><td>1</td></tr>')
    assert len(at.parse_tables(html * at.MAX_TABLES)) == at.MAX_TABLES
    assert at.parse_tables(html * (at.MAX_TABLES + 1)) == []


def test_expanded_cell_limit(monkeypatch) -> None:
    """원본 셀만 세어 병합·직사각형 패딩으로 증가한 셀을 제한하지 않으면 실패한다."""
    monkeypatch.setattr(at, 'MAX_CELLS', 6)
    small = _html('<tr><td colspan="3">H</td></tr><tr><td>A</td><td>1</td></tr>')
    assert at.parse_tables(small)[0]['grid'] == [['H', 'H', 'H'], ['A', '1', '']]
    assert at.parse_tables(_html('<tr><td colspan="4">H</td></tr><tr><td>A</td></tr>')) == []
    monkeypatch.setattr(at, 'MAX_TOTAL_CELLS', 11)
    assert at.parse_tables(small * 2) == []


def test_depth_node_and_row_limits(monkeypatch) -> None:
    """셀 외부의 과도한 중첩·노드·빈 행도 자원 상한으로 제한하지 않으면 실패한다."""
    assert at.parse_tables('<div>' * (at.MAX_DEPTH + 1)) == []
    monkeypatch.setattr(at, 'MAX_NODES', 3)
    assert at.parse_tables(_html('<tr><td>1</td></tr>')) == []
    monkeypatch.setattr(at, 'MAX_NODES', 100)
    monkeypatch.setattr(at, 'MAX_ROWS', 2)
    assert at.parse_tables(_html('<tr></tr>' * 3)) == []


def test_math_fallback_and_ignored_content() -> None:
    """alttext 수치를 MathML과 합치거나 alttext 없는 annotation을 중복해 넣으면 실패한다."""
    table, = at.parse_tables(_html('''<tr><td>Model</td>
    <td><math alttext="87.2"><mn>99</mn><annotation>99</annotation></math></td>
    <td><math><semantics><mn>3.5</mn><annotation>3.5</annotation></semantics></math></td>
    <td>4<script>999</script><style>999</style></td></tr>'''))
    assert table['grid'] == [['Model', '87.2', '3.5', '4']]
    assert table['header_rows'] == 0
    cells = at.find_cells(table, lambda s: s == 'Model', lambda p: True)
    assert [c['value'] for c in cells] == [87.2, 3.5, 4.0]


def test_column_path_only_adjacent_duplicates() -> None:
    """빈 머리를 경로에 넣거나 떨어져 재등장한 머리까지 제거하면 실패한다."""
    table, = at.parse_tables(_html('''<thead>
    <tr><th>A</th></tr><tr><th></th></tr><tr><th>A</th></tr>
    <tr><th>B</th></tr><tr><th>A</th></tr></thead><tr><td>7</td></tr>'''))
    assert table['header_rows'] == 5
    assert at.column_path(table, 0) == ['A', 'B', 'A']
    assert at.find_cells(table, lambda s: True, lambda p: p == ['A', 'B', 'A']) == [
        {'row': 5, 'col': 0, 'row_label': '', 'column_path': ['A', 'B', 'A'],
         'text': '7', 'value': 7.0}]


@pytest.mark.parametrize('role', ['span', 'div'])
def test_class_spans_match_attribute_geometry(role):
    """무엇을 망가뜨리면 실패하는가: 클래스 병합이나 전폭 그룹 경계를 무시해 열 머리·본문 위치를 밀면 실패한다."""
    rows = '''<tr><td rowspan="2">Method</td><td colspan="2">Bench A</td><td rowspan="2">Bench B</td></tr>
    <tr><td>Easy</td><td>Hard</td></tr>
    <tr><td colspan="4">Backbone</td></tr>
    <tr><td>Model</td><td>11</td><td>22</td><td>33</td></tr>'''
    attribute, = at.parse_tables(_html(rows))
    classes = rows.replace('rowspan="2"', 'class="ltx_rowspan ltx_rowspan_2"').replace(
        'colspan="2"', 'class="ltx_colspan ltx_colspan_2"').replace(
        'colspan="4"', 'class="ltx_colspan ltx_colspan_4"')
    import re
    classes = re.sub(r'<(tr|td)([^>]*)>', lambda m: (
        f'<{role} class="ltx_{m[1]} ' + m[2].replace('class="', '').strip().rstrip('"') + '">'), classes)
    classes = re.sub(r'</(?:tr|td)>', f'</{role}>', classes)
    page = f'<figure class="ltx_table"><{role} class="ltx_tabular">{classes}</{role}></figure>'
    table, = at.parse_tables(page)
    assert table == attribute
    assert table['header_rows'] == 2
    assert table['grid'] == [['Method', 'Bench A', 'Bench A', 'Bench B'],
                             ['Method', 'Easy', 'Hard', 'Bench B'],
                             ['Backbone'] * 4, ['Model', '11', '22', '33']]
    assert at.find_cells(table, lambda r: r == 'Model', lambda c: c == ['Bench B'])[0]['value'] == 33


@pytest.mark.parametrize('attrs', [
    'class="ltx_colspan ltx_colspan_257"', 'class="ltx_rowspan ltx_rowspan_2001"',
    'class="ltx_colspan ltx_colspan_bad"', 'class="ltx_colspan ltx_colspan_0"',
    'class="ltx_colspan ltx_colspan_2 ltx_colspan_3"',
    'colspan="2" class="ltx_colspan ltx_colspan_3"', 'class="ltx_colspan"',
])
def test_class_span_limits_and_ambiguity(attrs):
    """무엇을 망가뜨리면 실패하는가: 클래스형의 잘못된 크기·상한·상충 선언을 무시하면 실패한다."""
    assert at.parse_tables(_html(f'<tr><td {attrs}>1</td></tr>')) == []


def test_class_rowspan_zero_and_expanded_limit(monkeypatch):
    """무엇을 망가뜨리면 실패하는가: 클래스 rowspan=0이 행 그룹을 침범하거나 펼친 셀 상한을 우회하면 실패한다."""
    page = _html('<tbody><tr><td class="ltx_rowspan ltx_rowspan_0">A</td><td>1</td></tr>'
                 '<tr><td>2</td></tr></tbody><tbody><tr><td>B</td></tr></tbody>')
    assert at.parse_tables(page)[0]['grid'] == [['A', '1'], ['A', '2'], ['B', '']]
    monkeypatch.setattr(at, 'MAX_CELLS', 5)
    assert at.parse_tables(page) == []


def _line(*texts: str, rule: bool = False) -> str:
    """한 행. "글*3" 은 세 칸을 합친 칸, rule 은 위에 줄이 있는 행(LaTeXML 의 \\hline)."""
    cells = []
    for text in texts:
        name, _, span = text.partition('*')
        cells.append(f'<td class="ltx_td{" ltx_border_t" if rule else ""}"{f" colspan={span}" if span else ""}>{name}</td>'.replace('colspan=' + span, f'colspan="{span}"') if span
                     else f'<td class="ltx_td{" ltx_border_t" if rule else ""}">{name}</td>')
    return '<tr>' + ''.join(cells) + '</tr>'


WRAPPED = _html(
    _line('Method', 'ashtray', 'bag', 'bottle') + _line('PatchCore', '59.7', '57.4', '65.4', rule=True) + _line('Ours', '98.9', '97.9', '99.5')
    + _line('Method', 'headset', 'phone', 'Mean', rule=True) + _line('PatchCore', '46.4', '48.8', '58.0', rule=True) + _line('Ours', '99.0', '98.3', '97.2'))


def test_wrapped_table_uses_the_nearest_header() -> None:
    """긴 표를 접어 머리를 다시 쓰면 뒤 행은 그 머리로 읽는다 — 맨 위 머리로 읽으면 Mean 97.2 가 bottle 값이 된다(2612.34086 표 2)."""
    table = at.parse_tables(WRAPPED)[0]
    assert (table['header_rows'], table['reheads']) == (1, [3])
    cells = {(c['row_label'], c['column_path'][0]): c['value'] for c in at.find_cells(table, lambda _: True, lambda _: True)}
    assert cells['Ours', 'bottle'] == 99.5 and cells['Ours', 'Mean'] == 97.2 and cells['PatchCore', 'headset'] == 46.4
    assert len(cells) == 12                                   # 다시 나온 머리 행 자체는 값 행이 아니다
    assert at.column_path(table, 3) == ['bottle'] and at.column_path(table, 3, 5) == ['Mean']


def test_blocks_with_their_own_columns_and_a_leading_block_name() -> None:
    """구획마다 열이 다르면 구획의 머리를 쓴다. 맨 위 전폭 제목은 아래 전폭 제목과 짝이면 열 이름이 아니다(2612.34207 표 2: Rearrangement 값이 Spatial 로)."""
    table = at.parse_tables(_html(
        _line('Fixed View*4', rule=True) + _line('LIBERO-HVP', 'Spatial', 'Object', 'All 40', rule=True)
        + _line('pi', '68.00', '74.25', '62.55', rule=True) + _line('GR00T', '29.25', '34.75', '38.11')
        + _line('GR1-HVP', 'Rearrangement*2', 'All 24', rule=True) + _line('pi', '26.85*2', '26.74', rule=True) + _line('GR00T', '7.87*2', '6.60')
        + _line('View Search*4', rule=True) + _line('LIBERO-HVP', 'Spatial', 'Object', 'All 40', rule=True)
        + _line('pi', '90.50', '95.75', '87.41', rule=True) + _line('GR00T', '79.42', '86.25', '82.19')
        + _line('GR1-HVP', 'Rearrangement*2', 'All 24', rule=True) + _line('pi', '39.51*2', '35.94', rule=True) + _line('GR00T', '13.35*2', '11.57')))[0]
    assert (table['header_rows'], table['reheads'], table['lead_block']) == (2, [4, 8, 11], True)
    assert [at.column_path(table, 1, r) for r in (2, 5, 9, 12)] == [['Spatial'], ['Rearrangement'], ['Spatial'], ['Rearrangement']]
    assert at.column_path(table, 3, 13) == ['All 24']


def test_new_header_without_shared_names_keeps_the_common_title() -> None:
    """부분 표를 이어 붙인 표 — 열 이름이 하나도 안 겹쳐도 줄로 갈린 글자 행은 머리다. 값 열 전체의 제목("Metrics")은 이어받는다(2612.31859 표 9)."""
    table = at.parse_tables(_html(
        _line('Variant', 'Metrics*2') + _line('(a) RGB', 'P-AP', 'P-F1', rule=True) + _line('Single layer', '70.3', '66.2', rule=True) + _line('Multi-layer', '74.0', '70.0')
        + _line('(b) RGB-D', 'I-AUROC', 'P-PRO', rule=True) + _line('RGB only', '93.88', '65.81', rule=True) + _line('RGB+normal', '95.22', '59.47')))[0]
    assert (table['header_rows'], table['reheads']) == (2, [4])
    assert at.column_path(table, 1, 3) == ['Metrics', 'P-AP'] and at.column_path(table, 1, 5) == ['Metrics', 'I-AUROC']


@pytest.mark.parametrize('rows', [
    # 줄이 없는 설정 행 — "Full | LoRA" 를 머리로 보면 아래 학습률이 "Full" 열이 된다(2612.30045 표 10).
    _line('Setting', 'LIBERO', 'Real', rule=True) + _line('Steps', '30', '50', rule=True) + _line('Action-expert tuning', 'Full', 'LoRA')
    + _line('Batch', '32', '16') + _line('Epochs', '10', '20'),
    # 세로로 합친 묶음 이름의 첫 행 — 아래 행도 같은 묶음이다(2612.30095 표 2).
    _line('Part', 'Item', 'Value', rule=True) + _line('Data', 'Size', '512', rule=True)
    + '<tr><td class="ltx_td ltx_border_t" rowspan="2">Encoder</td><td class="ltx_td ltx_border_t">Backbone</td><td class="ltx_td ltx_border_t">ViT</td></tr>'
    + _line('Layers', '12') + _line('Head', 'Width', '256', rule=True),
    # 값이 결측뿐인 방법 행.
    _line('Method', 'A', 'B', rule=True) + _line('Foo', '1.0', '2.0', rule=True) + _line('Bar', 'OOM', 'N/A', rule=True) + _line('Baz', '3.0', '4.0', rule=True),
    # 행마다 줄이 있는 표에서 앞 머리와 겹치는 이름이 없는 글자 행 — 머리인지 상태어인지 모른다.
    _line('Method', 'A', 'B', rule=True) + _line('Foo', '1.0', '2.0', rule=True) + _line('Bar', 'fail', 'timeout', rule=True) + _line('Baz', '3.0', '4.0', rule=True),
])
def test_text_rows_that_are_not_headers(rows: str) -> None:
    """글자 행을 머리로 잘못 보면 그 아래 값 전부의 열 이름이 틀어진다."""
    table = at.parse_tables(_html(rows))[0]
    assert table['reheads'] == []


def test_error_bars_in_braces() -> None:
    r"""`\mathbf{95{\pm}7}` 처럼 안쪽 묶음이 있어도 값과 오차를 읽는다."""
    assert at.math_number_text(r'\mathbf{95{\pm}7}') == '95 ± 7'


def test_column_names_that_start_with_a_number() -> None:
    """"1-shot"·"95% CI" 는 열 이름이다 — 수치로 보면 머리가 0행이 되어 표 전체가 열 이름을 잃는다(2612.35470 의 few-shot 표, 2612.34037 표 1)."""
    table = at.parse_tables(_html(_line('Method', '1-shot', '2-shot', 'All-shot', rule=True) + _line('Ours', '61.4', '62.8', '64.4', rule=True)))[0]
    assert table['header_rows'] == 1 and at.column_path(table, 1) == ['1-shot']
    # 두 단 머리 — 첫 칸이 비고 아래가 글자뿐이면 줄이 없어도 머리다. 둘째 단의 첫 칸은 위와 합쳐져 있다.
    table = at.parse_tables(_html(_line('', 'All 40 tasks*2', '12 held-out tasks*2') + _line('Offset', 'Stay', 'Homing', 'Coverage', 'Home')
                                  + _line('-15', '30/11', '40/8', '5/4', '9/4', rule=True)))[0]
    assert at.column_path(table, 3) == ['12 held-out tasks', 'Coverage']
    table = at.parse_tables(_html('<tr><td rowspan="2">Method</td><td colspan="2">MVTec</td></tr>' + _line('0 ref.', '1 ref.') + _line('Ours', '20.1', '60.6', rule=True)))[0]
    assert at.column_path(table, 2) == ['MVTec', '1 ref.']


@pytest.mark.parametrize('rows', [
    _line('Latency', '30 ms', '40 ms') + _line('Memory', '12 GB', '16 GB'),                                              # 줄이 없는 값 행
    _line('Method', 'A', 'B', rule=True) + _line('Latency', '30 ms', '40 ms', rule=True) + _line('Ours', '1.0', '2.0', rule=True),  # 첫 칸에 이름이 있다
    _line('tau', '0.25', '0.5', rule=True) + _line('0.65', '21.4', '21.5', rule=True),                                   # 숫자뿐인 머리 — 이름인지 값인지 모른다
    _line('Batch', '32 per GPU', rule=True) + _line('Epochs', '10', rule=True),                                          # 두 칸짜리 설정 표
])
def test_value_rows_do_not_become_headers(rows: str) -> None:
    table = at.parse_tables(_html(rows))[0]
    assert table['header_rows'] == (1 if 'Method' in rows else 0)


def test_numbers_inside_names_are_not_values() -> None:
    """행 이름 속 숫자를 값으로 읽으면 첫 칸 머리가 벤치마크 이름인 표에서 "pi 0.5" 가 성공률 0.5 가 된다(2612.34207 표 2)."""
    table = at.parse_tables(_html(_line('LIBERO', 'Backbone', 'Spatial', rule=True) + _line(r'\pi_{0.5} + UGVS (Ours)', 'DINOv2-G 1.1B', '90.5', rule=True)
                                  + _line('Ours', 'ViT', 'accuracy: 12.5')))[0]
    assert [(c['row'], c['col'], c['value']) for c in at.find_cells(table, lambda _: True, lambda _: True)] == [(1, 2, 90.5)]


def test_two_column_table_can_change_its_metric_midway() -> None:
    """이 테스트가 무엇을 망가뜨리면 실패하는가: 열이 둘뿐인 표에서 되풀이된 머리("Method | RMSE")를 못 알아봐 RMSE 2.1 이 Accuracy 로 읽히거나,
    첫 칸이 머리와 다른 글자 행까지 머리로 보면 실패한다(2026-12-23 Codex 검토)."""
    rows = lambda name: (_line('Method', 'Accuracy', rule=True) + _line('Base', '85') + _line(name, 'RMSE', rule=True) + _line('Ours', '2.1') + _line('Ours+', '1.9'))
    table, = at.parse_tables(_html(rows('Method')))
    assert table["reheads"] == [2]
    table, = at.parse_tables(_html(rows('Setting')))
    assert not table.get("reheads")


def test_run_status_row_is_not_a_header() -> None:
    """이 테스트가 무엇을 망가뜨리면 실패하는가: "Failed | OOM | Timeout" 행을 머리로 보아 아래 방법의 정확도 90 이 OOM 열에 붙으면 실패한다."""
    table, = at.parse_tables(_html(_line('Method', 'Accuracy', 'F1', rule=True) + _line('Base', '80', '81') + _line('Failed', 'OOM', 'Timeout', rule=True)
                                   + _line('Ours', '90', '91')))
    assert not table.get("reheads")
