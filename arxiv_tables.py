"""④⑤ 표 구조 — 수치를 행·열 교차점에 묶어 PDF 평문에서 잃는 대응을 보존한다.

표준 라이브러리만 쓰며 파일·네트워크·LLM에 접근하지 않는다.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html.parser import HTMLParser
import math
import re

MAX_INPUT_BYTES = 5 * 1024 * 1024
MAX_TABLES = 128
MAX_CELLS = 10_000
MAX_TOTAL_CELLS = 100_000
MAX_ROWS = 2_000
MAX_COLUMNS = 256
MAX_NODES = 100_000
MAX_DEPTH = 128
_VOID = frozenset('area base br col embed hr img input link meta param source track wbr'.split())
_MISSING = frozenset({'n/a', 'na', '-', '–', '—', '−'})
_NUMBER = re.compile(r'(?<![\w.])[+\-−]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+\-]?[0-9]+)?(?![\w.])')


# 천 단위 쉼표("1,000")와 그 LaTeX 꼴("1{,}000"·"1\\,000"). 이것을 안 걷어 1,000 을 1.0 으로 읽은 칸이 관측 DB 에 29건 있었다(2026-12-23 실측).
# 앞이 한~세 자리이고 뒤가 세 자리 묶음일 때만 한 수다 — "0.123,456"·"12,5" 는 나열이다.
_GROUPED = re.compile(r'(?<![\w.])[0-9]{1,3}(?:(?:,|\{,\}|\\[,;])[0-9]{3})+(?![0-9])')


class _Limit(ValueError):
    """상한을 넘긴 일부 표를 정상 결과로 오인하지 않게 전체 처리를 중단한다."""


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_Node | str] = field(default_factory=list)
    closed: bool = False
    source_tag: str = ''

    @property
    def classes(self) -> set[str]:
        return set(self.attrs.get('class', '').split())


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node('root')
        self.stack = [self.root]
        self.nodes = 0
        self.tables = 0
        self.cells = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        source_tag = tag
        classes = set((dict(attrs).get('class') or '').split())
        if tag in {'span', 'div'}:
            roles = {'ltx_tabular': 'table', 'ltx_thead': 'thead', 'ltx_tbody': 'tbody',
                     'ltx_tfoot': 'tfoot', 'ltx_tr': 'tr', 'ltx_td': 'td'}
            tag = next((role for cls, role in roles.items() if cls in classes), tag)
            if tag == 'td' and 'ltx_th' in classes:
                tag = 'th'
        self.nodes += 1
        self.tables += tag == 'table'
        self.cells += tag in {'td', 'th'}
        if (self.nodes > MAX_NODES or len(self.stack) > MAX_DEPTH
                or self.tables > MAX_TABLES or self.cells > MAX_TOTAL_CELLS):
            raise _Limit
        node = _Node(tag, {k: v or '' for k, v in attrs}, source_tag=source_tag)
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)
        else:
            node.closed = True

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, 0, -1):
            if (self.stack[i].source_tag or self.stack[i].tag) == tag:
                self.stack[i].closed = True
                del self.stack[i:]
                break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        self.stack[-1].children.append(data)


def _descendants(node: _Node, tag: str, stop: tuple[str, ...] = ()) -> Iterator[_Node]:
    for child in node.children:
        if isinstance(child, _Node):
            if child.tag == tag:
                yield child
            if child.tag not in stop:
                yield from _descendants(child, tag, stop)


_MATH_STYLE = re.compile(r'\\(?:scriptscriptstyle|scriptstyle|displaystyle|textstyle)(?![A-Za-z])')
_MATH_WRAP = re.compile(r'\\(?:mathbf|boldsymbol|bm|textbf|underline|uline|mathit|mathrm|textit|textrm|text)\s*\{([^{}]*)\}')
_MATH_NUMBER = re.compile(r'([+\-−]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*%?)(?:\s*([±∓])\s*((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*%?))?')
_MATH_COLOR = re.compile(r'\\color\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}')
_MATH_TEXTCOLOR = re.compile(r'\\textcolor\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}\s*\{([^{}]*)\}')
_SUBSCRIPT_DIGITS = str.maketrans('0123456789%', '₀₁₂₃₄₅₆₇₈₉%')
_SUPERSCRIPT_DIGITS = str.maketrans('0123456789', '⁰¹²³⁴⁵⁶⁷⁸⁹')
_BRACED = r'\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}'
_MATH_SUPERSCRIPT = re.compile(r'\^\s*(' + _BRACED + r'|\\[A-Za-z]+|[^\s{}\\])')
_MARK_NAMES = {'ast': '*', 'star': '*', 'dagger': '†', 'dag': '†', 'ddagger': '‡', 'ddag': '‡', 'S': '§', 'P': '¶'}
_MATH_SUBSCRIPT_ERROR = re.compile(r'^([+\-−]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*%?) ?_ ?((?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)\s*%?)$')


def _superscript_marks(text: str) -> tuple[str, str] | None:
    """위첨자가 유의성·각주 기호(*·†)뿐이면 (기호를 뗀 수식, 기호). 글자·숫자가 섞이면 None — "10^{-3}" 의 지수일 수 있다."""
    marks = []
    for m in _MATH_SUPERSCRIPT.finditer(text):
        body = re.sub(r'\\([A-Za-z]+)', lambda n: _MARK_NAMES.get(n[1], '?'), _MATH_WRAP.sub(r'\1', m[1]))
        body = re.sub(r'[{}\s,]', '', body)
        if not re.fullmatch(r'[*∗⋆†‡§¶]+', body):
            return None
        marks.append(body)
    return _MATH_SUPERSCRIPT.sub(' ', text), ''.join(marks)


def math_number_text(text: str) -> str | None:
    """서식만 입힌 수치 수식을 평문 수치로 — "\\mathbf{71.6}{\\scriptstyle\\,\\bm{\\pm}\\,\\mathbf{0.9}}" → "71.6 ± 0.9".

    2026-10-19 카드가 이 alttext 를 그대로 찍었고("무슨 스크립트"), 숫자로 시작하지 않아 행 이름이 값 칸까지 삼켰다(2610.22791 표 1).
    굵게·밑줄·글자 크기·좁은 띄어쓰기·묶음 괄호만 걷어 **수치(± 오차) 하나로 끝나는 경우에만** 바꾼다 — 그 밖의 수식은 None(원문 유지)."""
    # "87.2_{\\pm 0.3}^{*}"(2026-12-28 Codex 검토 §306) — 위첨자가 남으면 수식 전체가 안 읽혀, 뒤의 표준편차 0.3 이 성능값이 됐다. 기호는 값 뒤에 남긴다.
    split = _superscript_marks(text)
    if split is None:
        return None
    text, marks = split
    styled = bool(_MATH_STYLE.search(text) or _MATH_COLOR.search(text) or '\\textcolor' in text)
    out = _MATH_STYLE.sub(' ', text)
    out = re.sub(r'(?<![A-Za-z])\{\s*\\(pm|mp)\s*\}', r'\\\1 ', out)   # "\mathbf{95{\pm}7}"(2026-12-23, 2612.34118 표 1) — 안쪽 묶음이 남으면 굵게를 못 걷어 이 논문 행만 글자가 됐다
    out = re.sub(r'\\[,;:! ]|~', ' ', out)
    # 글자색 — "43.17_{{\color[rgb]{0.45,0.45,0.45}\scriptscriptstyle 2.18}}"(2026-11-03, 2610.41378 표 1). 걷지 않으면 칸이 수치로 안 읽혀
    # 행 이름이 값 칸을 삼켰고, 값 추출이 색 성분 0.45 를 성능값으로 저장했다.
    out = _MATH_TEXTCOLOR.sub(r'\1', out)
    out = _MATH_COLOR.sub(' ', out)
    for _ in range(4):                                       # \bm{\mathbf{..}} 같은 겹친 서식
        out = _MATH_WRAP.sub(r'\1', out)
    out = out.replace('\\pm', '±').replace('\\mp', '∓').replace('\\%', '%').replace('{', ' ').replace('}', ' ')
    # "79.5_{\\scriptstyle\\pm 0.1}"(2026-12-25, 2610.32964 표 2) — 첨자 안에 ± 가 이미 있으면 밑줄만 걷는다. 못 걷으면 칸이 수치로 안 읽혀
    # 첫 온전한 수 0.1(표준편차)이 성능값으로 저장되고 행 이름이 앞 칸들을 삼켰다.
    out = re.sub(r'_\s*(?=[±∓])', ' ', out)
    # 수치 아래첨자 하나("평균_{표준편차}")는 오차 표기로 읽는다 — 그 표 설명이 "standard deviations over three seeds in subscripts" 였다.
    # 아래첨자가 수치가 아니면(x_{t}) 그대로 두어 None 이 된다.
    sub = _MATH_SUBSCRIPT_ERROR.fullmatch(' '.join(out.split()))
    if sub:
        # 오차로 읽는 것은 소수 첨자이거나 작게·색으로 꾸민 첨자만 — 꾸밈 없는 정수 첨자("87.2_{1}")는 각주·순위일 수 있어 원문에 없는 오차를
        # 만들지 않는다. 그때는 첨자 글자로 남긴다(본 값 87.2 는 수치로 읽힌다)(Codex 검토 2026-11-03).
        if '.' in sub[2] or styled:
            out = f'{sub[1]} ± {sub[2]}'
        else:
            return f"{sub[1].replace(' ', '')}{marks} {sub[2].replace(' ', '').translate(_SUBSCRIPT_DIGITS)}"
    match = _MATH_NUMBER.fullmatch(' '.join(out.split()))
    if match is None:
        return None
    value, sign, error = match.groups()
    return value.replace(' ', '') + (f' {sign} {error.replace(" ", "")}' if sign else '') + marks


# HTML 첨자(<sup>·<sub>)의 자리 — 글자만 이으면 각주가 값에 붙는다("87.2<sup>1</sup>" → 87.21, 2026-12-28 Codex 검토 §306).
# 앞 글자는 형제 노드에 있을 수 있어 표시만 남기고 글을 다 이은 뒤 `_resolve_scripts` 가 푼다.
_SCRIPT_MARK = re.compile('\ue000([_^])([^\ue000\ue001]*)\ue001')


def _resolve_scripts(text: str) -> str:
    """숫자 뒤에 온 숫자 첨자만 떼어 적는다 — 각주 "87.2 ¹", 오차 "87.2 ± 0.3", 지수일 수 있는 것 "10^{-3}". "AP<sub>50</sub>" 같은 이름은 붙여 둔다."""
    def write(m: re.Match) -> str:
        kind, body, at = m[1], m[2].strip(), m.start()
        while at and m.string[at - 1] in ' %':
            at -= 1
        if not at or not m.string[at - 1].isdecimal() or not re.match(r'[+\-−]?[^\W_]', body):
            return m[2]
        first = at
        while first and at - first < 20 and (m.string[first - 1].isdecimal() or m.string[first - 1] == '.'):
            first -= 1
        whole = '.' not in m.string[first:at] and not (first and m.string[first - 1].isalpha())
        if not re.fullmatch(r'[+\-−]?\d+(?:\.\d+)?\s*%?', body):
            # 각주 여럿("1,2"·"1*")·글자 각주("a")·향상폭("78.2<sup>6.4↑</sup>", 2612.30461 표 2) — 값에 붙이지 않는다. 이름 속("3<sup>rd</sup>"·"π0<sup>x</sup>")은 그대로 잇는다.
            return m[2] if whole and not body[0].isdecimal() or not whole and first and m.string[first - 1].isalpha() else (
                f' ({body})' if '.' in body else ' ' + body.translate(_SUPERSCRIPT_DIGITS if kind == '^' else _SUBSCRIPT_DIGITS))
        if kind == '^' and ('%' in body or '.' in body) and m.string[first:at] not in ('10', '2'):
            return f' ({body})'                  # "78<sup>+6.4%</sup>" 은 증감이다 — 지수는 정수이고 밑은 10 이다(2026-12-28 Codex 재검토)
        if body.isdecimal():
            if kind == '^' and whole:
                return '^{' + body + '}'
            return ' ' + body.translate(_SUPERSCRIPT_DIGITS if kind == '^' else _SUBSCRIPT_DIGITS)
        if kind == '_' and body[0].isdecimal():
            return ' ± ' + body
        return kind + '{' + body + '}'
    while '\ue000' in text:
        done = _SCRIPT_MARK.sub(write, text)
        if done == text:
            return text.replace('\ue000', '').replace('\ue001', '')
        text = done
    return text


def _no_marks(text: str) -> str:
    """원문에 든 표시 글자를 뺀다 — 비신뢰 입력이 첨자 표시를 겹겹이 흉내 내면 풀이가 제곱으로 느려진다(2026-12-28 Codex 재검토)."""
    return text.replace('\ue000', '').replace('\ue001', '')


def _plain(node: _Node, numbers: bool = True) -> str:
    """alttext를 원문 그대로 택해 MathML·TeX annotation의 같은 수치 중복을 막는다. 서식만 입힌 수치는 평문 수치로 바꾼다(`math_number_text`).
    `numbers=False` 는 원래 alttext — 머리 판정이 쓴다(Codex 검토 P2: 머리 칸의 "\\mathbf{1}"·"\\mathbf{5}" 가 수치가 되면 머리 경계가 앞당겨진다)."""
    if node.tag in {'script', 'style', 'annotation', 'annotation-xml'}:
        return ''
    if node.tag == 'math' and 'alttext' in node.attrs:
        alt = _no_marks(node.attrs['alttext'])
        return (math_number_text(alt) or alt) if numbers else alt
    if node.tag == 'br':
        return ' '
    parts = ''.join(_no_marks(child) if isinstance(child, str) else _plain(child, numbers) for child in node.children)
    if node.tag in {'p', 'div', 'tr'} or 'ltx_p' in node.classes:
        parts = ' ' + parts + ' '
    if node.tag in {'sup', 'sub'} and parts.strip():
        return '\ue000' + ('^' if node.tag == 'sup' else '_') + parts + '\ue001'
    return parts


def _text(node: _Node, numbers: bool = True) -> str:
    return ' '.join(_resolve_scripts(_plain(node, numbers)).split())


def plain_text(html: str) -> str:
    """HTML 조각의 글 — 수식은 alttext 한 번만(칸 읽기와 같은 규칙). 상한을 넘으면 빈 글."""
    parser = _Parser()
    try:
        parser.feed(html)
        parser.close()
    except _Limit:
        return ''
    return _text(parser.root)


# 부등호가 앞에 붙은 수 — 값 자리에 온 한계값(2026-12-25, 2611.20144 표 7 "\\leq 100.00" 이 행 이름으로 읽혔다).
_BOUND = re.compile(r'(?:\\(?:leq?|geq?|lt|gt|leqslant|geqslant)(?![A-Za-z])|[<>≤≥])\s*[+\-−]?\.?\d')
_APPROX = re.compile(r'(?:\\(?:approx|sim)(?![A-Za-z])|[≈~∼])\s*\.?\d')


def _value_start(text: str) -> bool:
    """행 이름이 끝나고 값이 시작되는 칸 — 수치·결측에 더해 한계값·어림값("\\approx 4760")도 값 자리다."""
    return _numeric_cell(text) or text.lower() in _MISSING or bool(_BOUND.match(text) or _APPROX.match(text))


_SCRIPT_PART = re.compile(r'[_^]\s*(?:' + _BRACED + r'|\\[A-Za-z]+|[^\s{}\\])')
_POWER = re.compile(r'(?<![\w.])\d+\s*\^[\s{]*[+\-−]?\d|(?:\\times|\\cdot|×|·)\s*10\s*\^')


def _unscripted(text: str) -> str:
    """못 푼 수식에서 첨자와 글자색을 뺀 글 — 첨자 속의 수(오차·판 번호)와 색 성분은 측정값이 아니다."""
    if '\\' not in text and '_' not in text and '^' not in text:
        return text
    return _SCRIPT_PART.sub(' ', _MATH_COLOR.sub(' ', _MATH_TEXTCOLOR.sub(r'\1', text)))


def cell_number(text: str) -> float | None:
    """오차·개선량보다 먼저 쓰인 유한 수치를 택하며 방법명 속 숫자는 수치로 보지 않는다."""
    text = text.strip()
    # 시행 횟수 13/20을 13점으로 읽으면 분모가 사라진다(2026-10-12 Human2Dex).
    if re.search(r"\d\s*/\s*\d", text):
        return None
    if text.lower() in _MISSING or _BOUND.match(text):
        return None                              # "\\leq 15.63" 은 측정값이 아니라 한계값이다 — 15.63 으로 적으면 없는 성적이 된다
    if _POWER.search(text):
        return None                              # "2.5\\times 10^{-3}"·"10^{3}" — 앞자리만 적으면 크기가 다른 값이 된다
    match = _NUMBER.search(_GROUPED.sub(lambda m: re.sub(r'[^0-9]', '', m[0]), _unscripted(text)))
    if match is None:
        return None
    value = float(match.group().replace('−', '-'))
    return value if math.isfinite(value) else None


def _numeric_cell(text: str) -> bool:
    # 인용 연도나 ResNet50을 측정값으로 보면 행 라벨과 머리 경계가 잘린다.
    return _NUMBER.match(_unscripted(text).strip()) is not None


def _span(cell: _Node, key: str, maximum: int) -> int:
    # 클래스형 병합도 같은 검사를 거쳐야 열 이동과 자원 상한 우회를 막는다(2026-10-13).
    prefix = f'ltx_{key}_'
    declared = [c[len(prefix):] for c in cell.classes if c.startswith(prefix)]
    if key in cell.attrs:
        declared.append(cell.attrs[key].strip())
    if not declared:
        if f'ltx_{key}' in cell.classes:
            raise _Limit
        return 1
    if len(set(declared)) != 1:
        raise _Limit
    raw = declared[0]
    if not raw.isascii() or not raw.isdigit() or len(raw) > 6:
        raise _Limit
    value = int(raw)
    if value > maximum:
        raise _Limit
    if key == 'colspan' and value == 0:
        raise _Limit
    return value


def _rows(table: _Node) -> list[tuple[_Node, str, int]]:
    """행 그룹을 보존해야 rowspan=0이 다음 tbody까지 침범하지 않는다."""
    result = []
    group_id = 0
    for child in table.children:
        if not isinstance(child, _Node):
            continue
        if child.tag == 'tr':
            result.append((child, '', group_id))
        elif child.tag in {'thead', 'tbody', 'tfoot'}:
            group_id += 1
            result.extend((row, child.tag, group_id) for row in child.children
                          if isinstance(row, _Node) and row.tag == 'tr')
            group_id += 1
    return result


def _grid(table: _Node, merged: dict[tuple[int, int], tuple[int, int]] | None = None
          ) -> tuple[list[list[str]], list[tuple[_Node, str, int]], list[list[_Node]]]:
    """`merged` 를 주면 가로로 병합된 수치 칸의 (행, 열) → (첫 열, 끝 열)을 거기에 적는다."""
    rows = _rows(table)
    if len(rows) > MAX_ROWS:
        raise _Limit
    occupied: dict[tuple[int, int], str] = {}
    originals = []
    width = 0
    for r, (row, _, group) in enumerate(rows):
        cells = [c for c in row.children if isinstance(c, _Node) and c.tag in {'td', 'th'}]
        originals.append(cells)
        col = 0
        end = r + 1
        while end < len(rows) and rows[end][2] == group:
            end += 1
        for cell in cells:
            # 칸 안에 칸·행이 또 있으면 닫힘이 빠진 HTML 이다(`<td>9<td>1.5</td>`). 글자를 이어 붙이면 없는 수치 "91.5" 가 생긴다
            # (2026-10-07 Codex 독립 검토 P1) — 그 표는 위험한 표로 건너뛴다.
            # 안쪽 table 노드 아래는 보지 않는다 — 머리 칸의 글자뿐인 중첩 표(§229)는 따로 검사한다.
            if any(True for tag in ('td', 'th', 'tr') for _ in _descendants(cell, tag, ('table',))):
                raise _Limit
            while (r, col) in occupied:
                col += 1
            rs = _span(cell, 'rowspan', MAX_ROWS) or (end - r)
            cs = _span(cell, 'colspan', MAX_COLUMNS)
            if r + rs > end or col + cs > MAX_COLUMNS:
                raise _Limit
            width = max(width, col + cs)
            if len(rows) * width > MAX_CELLS:
                raise _Limit
            value = _text(cell)
            for rr in range(r, r + rs):
                for cc in range(col, col + cs):
                    if (rr, cc) in occupied:
                        # 충돌을 옆으로 밀면 다른 벤치마크의 숫자로 둔갑한다.
                        raise _Limit
                    occupied[rr, cc] = value
                    if merged is not None and cs > 1 and re.search(r'\d', value):      # 값인지는 읽는 쪽이 정한다 — "≈ 88" 도 값이다
                        merged[rr, cc] = (col, col + cs - 1)
            col += cs
    return ([[occupied.get((r, c), '') for c in range(width)] for r in range(len(rows))],
            rows, originals)


def _group_rows(grid: list[list[str]], originals: list[list[_Node]]) -> list[int]:
    """첫 칸 하나 + 나머지 전폭 한 칸으로 된 행 — 본문의 두 겹 구획 머리 후보("모델 이름 | 설정 이름(나머지 전부)"). 글자가 아니라 **칸 구조**로 본다 —
    모든 칸이 "OOM" 같은 같은 글인 방법 행을 구획으로 오인하지 않게(2026-11-03)."""
    return [r for r in range(1, len(originals))
            if len(originals[r]) == 2 and len(grid[r]) > 2 and _span(originals[r][1], 'colspan', MAX_COLUMNS) == len(grid[r]) - 1
            and _text(originals[r][1], numbers=False)]          # 빈 병합 칸(결과 없는 행)은 구획 이름이 아니다


def _full_width(cells: list[_Node], width: int) -> bool:
    return len(cells) == 1 and width > 1 and _span(cells[0], 'colspan', MAX_COLUMNS) == width


def _ruled(cells: list[_Node]) -> bool:
    """행의 모든 칸 위에 줄이 있는가 — LaTeXML 은 \\hline·\\midrule 을 칸 클래스로 남긴다."""
    return bool(cells) and all(c.classes & {'ltx_border_t', 'ltx_border_tt'} for c in cells)


def _value_like(text: str) -> bool:
    """값으로 시작하는 칸 — "0.2s"·"49.98/50.00"·"~3" 도 값이다. 열 이름은 글자로 시작한다."""
    return bool(re.match(r'[~≈<>≤≥+\-−(]*\s*\.?\d', text.strip())) or text.strip().lower() in _MISSING


# 값 자리에 온 실행 상태 — 열 이름이 아니다. "Failed | OOM | Timeout" 행을 머리로 보면 아래 방법의 값이 OOM 열에 붙는다(2026-12-23 Codex 검토).
_STATUS_RE = re.compile(r"(?i)(?:oom|out of memory|time-?\s?outs?|timed out|fail(?:ed|s|ure)?|diverged?|crash(?:ed)?|error|nan|n/?a|not (?:reported|available|applicable)|unsupported|not supported|tbd|yes|no)\.?")


def _repeated_headers(grid: list[list[str]], originals: list[list[_Node]], start: int) -> list[int]:
    """본문 중간에 다시 나온 머리 행 번호. 긴 표를 접어 뒤쪽 열을 아래에 이어 붙이거나("Method | headset1 | …", 2612.34086 표 2),
    구획마다 다른 열을 쓰는 표("GR1-HVP | Rearrangement | …", 2612.34207 표 2)에서 뒤 행의 값에 **맨 위 머리의 열 이름**이 붙었다(2026-12-23 실측 —
    그날 새 본문 추출이 "Spatial: 39.51" 이라고 적었는데 그 칸은 Rearrangement 였다).

    글자 행을 머리로 잘못 보면 뒤 행 전부의 열 이름이 틀어지므로 아래를 모두 만족할 때만 머리로 본다.
    - 첫 칸 밖에 값이 하나도 없고 서로 다른 글이 둘 이상이다. 그 글이 놓인 열의 절반 이상은 다른 행에서 값이 차지한다(설명 글 열이 섞인 설정 표 제외).
    - 모든 칸 위에 줄이 있다("Action-expert tuning | Full | LoRA" 같은 설정 행은 줄이 없다, 2612.30045 표 10).
    - 아래(구획 이름 행은 건너뛴다)가 값 행이고 첫 칸이 그 행과 다르다(세로로 합친 묶음 이름 "Encoder" 의 첫 행 제외, 2612.30095 표 2).
    - 앞선 머리와 같은 글자를 나눠 갖거나, 본문이 행마다 줄로 나뉜 표가 아니다."""
    width = len(grid[0]) if grid else 0
    value_rows = [r for r in range(start, len(grid)) if any(_value_like(t) for t in grid[r][1:] if t)]
    if width < 2 or len(value_rows) < 2:
        return []
    corner = {row[0] for row in grid[:start] if row[0]}
    crowded = sum(_ruled(originals[r]) for r in value_rows) > len(value_rows) / 2
    named = {t for row in grid[:start] for t in row if t}
    numeric = {c for c in range(1, width) if sum(_value_like(grid[r][c]) for r in value_rows) >= 0.6 * len(value_rows)}
    found: list[int] = []
    for r in range(start + 1, len(grid) - 1):
        rest = [t for t in grid[r][1:] if t]
        if any(_value_like(t) or _STATUS_RE.fullmatch(t) for t in rest) or not _ruled(originals[r]):
            continue
        # 열이 둘뿐이면 "서로 다른 글 둘"을 볼 수 없다 — 첫 칸이 맨 위 머리와 똑같을 때만("Method | Accuracy" … "Method | RMSE") 머리로 본다
        renamed = _renames_level(grid, originals, start, r, found[-1] if found else None)
        if len(set(rest)) < 2 and not (width == 2 and rest and grid[r][0] in corner) and not renamed:
            continue
        filled = [c for c in range(1, width) if grid[r][c]]
        if sum(c in numeric for c in filled) * 2 < len(filled):
            continue
        below = next((k for k in range(r + 1, len(grid)) if not _full_width(originals[k], width)), None)
        if below not in value_rows or (grid[r][0] and grid[below][0] == grid[r][0]):
            continue
        if named & set(grid[r]) or not crowded or renamed:       # 이름만 바뀐 단은 병합 모양이 근거라 줄이 빽빽한 표에서도 받는다
            found.append(r)
            named |= {t for t in grid[r] if t}
    return found


def _merges(row: list[str]) -> tuple[int, ...]:
    """앞 칸과 같은 글이 이어지는 열 번호 — 병합 머리가 어디서 갈리는지."""
    return tuple(c for c in range(2, len(row)) if row[c] and row[c] == row[c - 1])


def _replaced_level(grid: list[list[str]], levels: list[int], again: int) -> int | None:
    """다시 나온 머리 한 줄이 **이름만 바꾼** 머리 단의 행 번호 — 병합이 갈리는 자리가 같은 단이 하나일 때만. 아니면 None."""
    merged = _merges(grid[again])
    same = [r for r in levels if merged and _merges(grid[r]) == merged and [not t for t in grid[r][1:]] == [not t for t in grid[again][1:]]]
    return same[0] if len(levels) > 1 and len(same) == 1 else None


def _renames_level(grid: list[list[str]], originals: list[list[_Node]], start: int, r: int, previous: int | None = None) -> bool:
    """전 열에 걸친 이름 하나짜리 행이 맨 위 머리의 같은 단을 바꾸는가 — "Accuracy ↑ | MAE ↓" 아래 "Atlas(병합)" 이 있는 표의 중간에 나온
    "Nova(병합)"(2026-12-28 Codex 검토 §306: 놓치면 Nova 의 값이 전부 Atlas 성적이 된다).
    첫 칸이 비어 있고 바로 아래 행이 자기 이름을 가질 때만 — 첫 칸이 빈 행들이 이어지면 두 겹 구획이다(`_group_rows`). 지표 이름을 지표 아닌 말로
    바꾸는 줄("Success rate (%)" 단과 폭이 같은 "Zero-shot")은 구획 제목이라 그대로 둔다."""
    import performance_results
    levels = list(range(start))
    level = _replaced_level(grid, levels, r)
    if level is None or len(originals[r]) != 2 or grid[r][0] or r + 1 >= len(grid) or not grid[r + 1][0]:
        return False
    # 바로 앞에서 바뀐 이름과 견준다 — 맨 위 이름과만 견주면 Atlas → Nova → Atlas 로 돌아온 줄을 놓쳐 마지막 구획이 Nova 성적이 된다
    old = grid[previous if previous is not None and _replaced_level(grid, levels, previous) == level else level][1]
    new = grid[r][1]
    if performance_results.setting_name(new):
        return False                             # "Zero-shot"·"Fine-tuned" 는 같은 데이터셋의 실험 설정이다 — 데이터셋 이름을 지우면 옳은 값이 사라진다
    return old != new and (not performance_results._is_metric(old) or performance_results._is_metric(new))


def counted_name(text: str) -> bool:
    """숫자 뒤에 낱말이 붙은 이름("1-shot"·"95% CI"·"12 held-out tasks"). "2.5e-4"·"30/11" 은 아니다."""
    return bool(re.match(r'[^A-Za-z]*\d[\d.,]*\s*[%.\-‐-―]?\s*[A-Za-z]{2,}', text.strip()))


def _counted_names(grid: list[list[str]], originals: list[list[_Node]], r: int) -> bool:
    """"1-shot"·"95% CI"·"2. Temporal"·"12 held-out tasks" 처럼 숫자로 시작하는 열 이름만 있는 머리 행인가. 이걸 수치로 보면 머리가 0행이 되어
    표 전체가 열 이름을 잃는다(2026-12-23 실측: 280개 표 중 10개, 비전 메일의 few-shot 주 결과표가 여기 있다).

    값 행("Latency | 30 ms | 40 ms")과 가르려고 세 가지를 함께 본다: 세 칸 이상이고 숫자로 시작하는 칸마다 낱말이 붙는다 · 아래 행과 줄로 갈리거나
    첫 칸이 비고 아래가 글자뿐인 머리 행이다 · 첫 행이거나, 첫 칸이 비었거나 위 머리와 합쳐져 있다(값 행의 첫 칸에는 방법 이름이 있다)."""
    texts = [_text(c, numbers=False) for c in originals[r]]
    if len(grid[r]) < 3 or r + 1 >= len(grid) or any(t.lower() in _MISSING for t in texts):
        return False
    if r and grid[r][0] not in ('', grid[r - 1][0]):
        return False
    ruled = _ruled(originals[r + 1]) or all(c.classes & {'ltx_border_b', 'ltx_border_bb'} for c in originals[r])
    if not ruled and (grid[r][0] or any(_numeric_cell(_text(c, numbers=False)) for c in originals[r + 1])):
        return False
    return all(counted_name(t) for t in texts if _numeric_cell(t))


def _header_rows(grid: list[list[str]], rows: list[tuple[_Node, str, int]],
                 originals: list[list[_Node]]) -> int:
    """thead와 열 th를 우선하고, 나머지는 첫 수치·결측 본문 전까지 머리로 본다.

    ltx_th_row는 본문 방법명에도 붙으므로 단독 근거로 쓰지 않는다.
    숫자만인 연도 머리는 thead/scope=col/ltx_th_column 또는 행 전체 th가 있어야
    보존된다. ltx_border_t/b가 있는 전폭 단일 셀은 머리 이후의 본문 그룹명으로
    본다(구분선이 없어도 전폭 그룹명은 동일). border만으로는 본문에도 붙어 오판한다.
    구조 없는 숫자 머리, 결측 표식 없는 전부 문자 본문, 머리 중 전폭 부제,
    잘못 지정된 thead는 오판할 수 있다. 본문 중간에 다시 나온 머리는 `_repeated_headers` 가 따로 찾는다.
    """
    count = 0
    for r, (_, section, _) in enumerate(rows):
        cells = originals[r]
        texts = [_text(c, numbers=False) for c in cells]
        explicit = bool(cells) and all(
            c.tag == 'th' and 'ltx_th_row' not in c.classes and c.attrs.get('scope') != 'row'
            or 'ltx_th_column' in c.classes or c.attrs.get('scope') in {'col', 'colgroup'}
            for c in cells)
        if section == 'thead' or explicit:
            count += 1
            continue
        if r and len(cells) == 1 and _span(cells[0], 'colspan', MAX_COLUMNS) == len(grid[r]):
            break
        # 첫 칸(모델 이름 또는 빈칸) + 나머지 전폭 한 칸 = 본문 구획 머리 — "Qwen3.5-35B-A3B | Single agent(9칸)"(2026-11-03, 2610.41378 표 1).
        # 머리로 세면 "Single agent" 가 모든 열 이름에 붙었다. 바로 아래가 수치 행일 때만 — 단위 표시 같은 진짜 머리 행("| Accuracy (%)")과 가른다.
        # 아래 행은 서식 변환한 글로 본다 — 원 alttext("43.33_{\\color…}")로 보면 수치 행을 못 알아봤다.
        # 첫 칸(바깥 이름)에 글이 있어야 한다 — "(빈칸) | Accuracy (%)(전폭)" 단위 행 바로 아래가 수치여도 그건 머리다.
        # 아래 행 첫 칸이 비었거나 같은 이름(세로 병합)이어야 한다 — 첫 칸이 방법 이름인 표("Method | Accuracy (%)" 아래 "Rival | 50.0")에서
        # 지표 머리를 본문으로 끊지 않게(Codex 검토 2026-11-03).
        if (r in _group_rows(grid, originals) and _text(cells[0], numbers=False) and r + 1 < len(rows)
                and any(_numeric_cell(_text(c)) for c in originals[r + 1])
                and grid[r + 1][0].strip() in ('', grid[r][0].strip())):
            break
        if any(_numeric_cell(t) or t.lower() in _MISSING for t in texts) and not (count == r and _counted_names(grid, originals, r)):
            break
        count += 1
    return count


def _safe_header_tables(table: _Node) -> bool:
    """LaTeXML 머리글·첫 열 라벨의 한 열 표만 펼쳐 결과 중첩 표와 구분한다.

    2026-10-07 로컬 3DThinkVLA의 2행×1열 머리글에서 재현했다. 입력·노드·깊이
    상한은 올리지 않으며 최대 4행·1열·추가 중첩 없음으로 제한한다.
    머리의 마지막 괄호 정수는 표본 수로, 본문 첫 열의 문자 시작 행은 방법 라벨로만 허용한다.
    """
    allowed: set[int] = set()
    grid, rows, originals = _grid(table)
    headers = _header_rows(grid, rows, originals)
    for row_index, row in enumerate(originals):
        for cell_index, cell in enumerate(row):
            label_cell = row_index >= headers and cell_index == 0 and grid[row_index][0] == _text(cell)
            if row_index >= headers and not label_cell:
                continue
            if not (rows[row_index][1] == 'thead' or 'ltx_td' in cell.classes
                    or 'ltx_th_column' in cell.classes or cell.attrs.get('scope') == 'col'):
                continue
            for inner in _descendants(cell, 'table', ('table',)):
                if ('ltx_tabular' not in inner.classes or not inner.closed
                        or next(_descendants(inner, 'table'), None) is not None):
                    return False
                inner_grid, _, _ = _grid(inner)
                if not inner_grid or len(inner_grid) > 4 or any(len(line) != 1 for line in inner_grid):
                    return False
                # 머리 단어 뒤의 괄호 정수는 표본 수다. 소수·백분율·단독 숫자 표는 여전히 거부한다.
                # 2026-10-13 로컬 재생에서 Lite / (22) 머리 때문에 주요 표 전체가 빠졌다.
                for index, line in enumerate(inner_grid):
                    # 본문 첫 칸의 문자 방법명은 여러 줄이어도 라벨이다. 숫자로 시작하면 결과 표일 수 있다.
                    if label_cell:
                        # 둘째 줄이 "(VA)" 처럼 괄호로 시작하는 이름도 라벨이다(2026-12-22, 2612.28978 표 3 이 이것으로 통째로 빠졌다).
                        if not re.match(r"\(?[A-Za-z]", line[0]):
                            return False
                        continue
                    # 글자가 든 괄호 속 수는 조건 이름이다("(CF=22, Pick-only)", 2026-12-22 2612.30380 표 10·11·14). 괄호 밖에 수가 남으면 여전히 거부한다.
                    if _NUMBER.search(re.sub(r"\([^()]*[A-Za-z][^()]*\)", "", line[0])) is None:
                        continue
                    if not (index == len(inner_grid) - 1 and index > 0
                            and re.fullmatch(r"\([1-9][0-9]*\)", line[0])
                            and any(re.search(r"[A-Za-z]", previous[0]) for previous in inner_grid[:index])):
                        return False
                allowed.add(id(inner))
    return all(id(inner) in allowed for inner in _descendants(table, 'table'))


def parse_tables(html: str) -> list[dict]:
    """figure.ltx_table 내부 표만 반환해 일반 레이아웃 표와 구별한다.

    UTF-8 5MiB, 표 128개, 표당 펼친 직사각형 1만 셀, 전체 10만 셀을 넘으면
    부분 성공으로 오인하지 않도록 빈 목록을 반환한다. 노드·깊이·행·열도 제한한다.
    잘못된 span, 겹친 셀, 행 그룹 밖 rowspan, 미완성/수치 중첩 table 역시 빈 목록이다.
    span/div의 LaTeXML 표 역할도 같은 상한·격자 규칙으로 읽는다. 문자 머리글·첫 열 라벨 중첩만 제한적으로 허용한다.
    한 figure의 여러 독립 table은 같은 figure id로 각각 반환한다. 없는 id는
    반환 순서 T1부터 부여한다. 머리 판정의 한계는 _header_rows에 명시한다.
    """
    if len(html) > MAX_INPUT_BYTES or len(html.encode('utf-8', errors='replace')) > MAX_INPUT_BYTES:
        return []
    parser = _Parser()
    try:
        parser.feed(html)
        parser.close()
        result = []
        total = 0
        for figure in _descendants(parser.root, 'figure'):
            if 'ltx_table' not in figure.classes:
                continue
            captions = list(_descendants(figure, 'figcaption', ('figure', 'table', 'figcaption')))
            caption = _text(captions[0]) if captions else ''
            for table in _descendants(figure, 'table', ('figure', 'table')):
                # 구조가 위험한 표 **하나**만 건너뛴다. 예전엔 페이지 전체를 버렸다 — 2026-10-07 실측 2608.01265 는 표 13개 중
                # S3.T1 하나의 머리 구조 때문에 0개가 됐다. 그 표를 빼도 다른 표의 셀 값·위치는 그대로라 부분 성공 오인이 아니다.
                # 자원 상한(노드·전체 셀·표 수)은 여전히 페이지 전체를 중단한다 — 그건 잘린 결과일 수 있다.
                try:
                    if not table.closed or not _safe_header_tables(table):
                        continue
                    merged: dict[tuple[int, int], tuple[int, int]] = {}
                    grid, rows, originals = _grid(table, merged)
                except _Limit:
                    continue
                if not grid or not grid[0]:
                    continue
                total += len(grid) * len(grid[0])
                if total > MAX_TOTAL_CELLS:
                    raise _Limit
                start, width = _header_rows(grid, rows, originals), len(grid[0])
                result.append({'id': figure.attrs.get('id') or f'T{len(result) + 1}',
                               'caption': caption, 'grid': grid, 'header_rows': start,
                               'group_rows': _group_rows(grid, originals),
                               'reheads': _repeated_headers(grid, originals, start),
                               'merged': merged,
                               # 맨 위 전폭 제목이 본문의 전폭 구획 행과 짝이면 열 이름이 아니라 첫 구획 이름이다("Fixed View (Stay)" … "Execute after
                               # View Search", 2612.34207 표 2) — 머리로 두면 뒤 구획의 값에도 앞 구획 이름이 붙는다.
                               'lead_block': start > 1 and _full_width(originals[0], width)
                                             and any(_full_width(originals[r], width) for r in range(start, len(grid)))})
        return result
    except _Limit:
        return []


def head_rows(table: dict, row: int | None = None) -> list[int]:
    """그 본문 행에 걸리는 머리 행 번호들. `row` 가 없으면 맨 위 머리. 본문 중간에 머리가 다시 나왔으면(`reheads`) 가장 가까운 앞의 것이 이긴다."""
    rows = list(range(1 if table.get('lead_block') else 0, table['header_rows']))
    again = {r for r in table.get('reheads') or () if row is not None and r < row}
    if not again:
        return rows
    last = first = max(again)
    while first - 1 in again:
        first -= 1
    group = list(range(first, last + 1))
    if len(group) == 1 and (level := _replaced_level(table['grid'], rows, last)) in rows[:-1]:
        # 윗단의 데이터셋 이름만 바뀌었다 — 옛 이름은 빼고, 아랫단(지표 이름)은 남긴다(잃으면 값을 못 붙인다)
        return [last if r == level else r for r in rows]
    # 다시 나온 머리보다 위 단은, 값 열 전체에 걸친 한 이름("Metrics")일 때만 이어받는다 — 열 묶음 이름("LIBERO | GR1")은 새 열과 짝이 맞는지 모른다.
    upper = [r for r in rows[:max(0, len(rows) - len(group))] if len({t for t in table['grid'][r][1:] if t}) == 1]
    if not upper and len(group) == 1 and _same_grouping(table['grid'], rows, last):
        upper = rows[:-1]
    return upper + group


def _same_grouping(grid: list[list[str]], rows: list[int], again: int) -> bool:
    """다시 나온 머리가 맨 위 머리의 **아랫단만** 되풀이한 것인가 — "(빈칸) | LIBERO-ID, SmolVLA(6칸) | …" 이 "Method | AUROC | TPR | …" 아래 단을
    대신한다(2026-12-25, 2612.16143 표 10~12). 윗단을 잃으면 여섯 열이 같은 이름이 되어 값을 어느 지표에도 못 붙인다.
    묶음이 갈리는 자리가 맨 위의 아랫단과 똑같고, 한 묶음 안의 열을 윗단만이 가를 때만 이어받는다 — 갈리는 자리가 다르면 새 열의 뜻을 모른다."""
    if len(rows) < 2 or grid[again][0] != grid[rows[-1]][0]:
        return False
    joined = lambda r: tuple(c for c in range(2, len(grid[r])) if grid[r][c] and grid[r][c] == grid[r][c - 1])
    merged = joined(again)
    return bool(merged) and merged == joined(rows[-1]) and all(
        any(grid[r][c] != grid[r][c - 1] for r in rows[:-1]) for c in merged)


def column_path(table: dict, col: int, row: int | None = None) -> list[str]:
    """병합 머리의 반복은 줄이되 서로 떨어진 같은 이름은 보존한다. `row` 를 주면 그 행에 걸리는 머리로(`head_rows`)."""
    grid = table['grid']
    if not grid or not 0 <= col < len(grid[0]):
        return []
    path = []
    for index in head_rows(table, row):
        text = grid[index][col]
        if text and (not path or path[-1] != text):
            path.append(text)
    return path


def row_label(table: dict, row: int) -> str:
    """첫 수치/결측 전의 왼쪽 문자 셀을 이어 데이터셋·백본·방법을 함께 보존한다.

    숫자가 포함된 이름·인용은 수치 셀과 다르므로 숫자로 시작할 때만 멈춘다.
    colspan 복제로 인접한 같은 라벨은 하나로 줄이고 빈 셀은 건너뛴다.
    숫자로 시작하는 방법명은 별도 의미 지식 없이 구별할 수 없다.
    """
    if not 0 <= row < len(table['grid']):
        return ''
    full, bare = _label_parts(table, row)
    if full == bare or not bare:
        return full
    # 설정 표시 열(✓/✗)은 그 행이 다른 행과 이름이 같을 때만 남긴다 — "SFT ✘ ✓" 는 열 이름 없이 읽을 수 없고(2026-10-19 카드),
    # 이름이 겹치는 절제 표("Ours ✓ ✗"·"Ours ✓ ✓")에서는 표시가 행을 가르는 유일한 단서다.
    return full if _bare_counts(table).get(bare, 0) > 1 else bare


_BARE_CACHE: list = [None, None, {}]


def _bare_counts(table: dict) -> dict[str, int]:
    """표시를 뺀 행 이름의 빈도. `find_cells` 가 행마다 `row_label` 을 불러 행마다 다시 세면 2,000행 표에서 약 400만 번이다(Codex 검토 P3) —
    마지막 표 하나를 기억한다. 격자 객체를 붙잡아 두므로 `is` 비교가 다른 표와 헷갈리지 않는다."""
    grid, start = table['grid'], table.get('header_rows', 0)
    if _BARE_CACHE[0] is not grid or _BARE_CACHE[1] != (start, len(grid)):
        counts: dict[str, int] = {}
        for r in range(start, len(grid)):
            bare = _label_parts(table, r)[1]
            counts[bare] = counts.get(bare, 0) + 1
        _BARE_CACHE[:] = [grid, (start, len(grid)), counts]
    return _BARE_CACHE[2]


_MARKS = frozenset({'✓', '✔', '✗', '✘', '×', '\\checkmark', '\\ding{51}', '\\ding{55}', '\\cmark', '\\xmark'})


def _label_parts(table: dict, row: int) -> tuple[str, str]:
    labels = []
    for text in table['grid'][row]:
        if _value_start(text):
            break
        # 병합 복제를 줄이는 같은 칸 합치기는 설정 표시에 쓰지 않는다 — "✓ ✓" 를 "✓" 로 줄이면 "✓ ✘" 행과 구별이 무너진다.
        if text and (not labels or labels[-1] != text or text in _MARKS):
            labels.append(text)
    return ' '.join(labels), ' '.join(t for t in labels if t not in _MARKS)


# 글자나 이름에 쓰는 TeX 기호(\\pi)로 시작하는 칸. 서식 명령(\\mathbf)으로 시작하는 칸은 값일 수 있다.
_NAME_START = re.compile(r'(?!\\(?:math|text|bm|boldsymbol|underline|color|bf))\\?[^\W\d_]')


def _shared_value(table: dict, row: int, col: int) -> bool:
    """여러 열에 걸쳐 병합된 수치 칸인가. 열 이름이 서로 다르면 어느 열의 값인지 모르니 버린다 — Accuracy ↑ 와 MAE ↓ 에 걸친 88 이 두 지표의 값으로
    각각 저장됐다(2026-12-28 Codex 검토 §306). 열 이름이 모두 같으면 한 값이므로 첫 열만 쓴다."""
    first, last = (table.get('merged') or {}).get((row, col), (col, col))
    if first == last:
        return False
    return col != first or len({tuple(column_path(table, c, row)) for c in range(first, last + 1)}) > 1


def find_cells(table: dict, row_pred: Callable[[str], bool],
               col_pred: Callable[[list[str]], bool]) -> list[dict]:
    """행·열 조건을 동시에 만족한 본문 교차 셀만 반환해 인접 수치 혼동을 막는다."""
    grid = table['grid']
    if not grid:
        return []
    again, columns, found = set(table.get('reheads') or ()), None, []
    for r in range(table['header_rows'], len(grid)):
        if r in again:
            columns = None                       # 여기서부터 열 이름이 바뀐다
            continue
        if columns is None:
            columns = [(c, column_path(table, c, r)) for c in range(len(grid[0]))]
            columns = [(c, path) for c, path in columns if col_pred(path)]
        label = row_label(table, r)
        if row_pred(label):
            # 행 이름을 이루는 칸은 값이 아니다 — 이름 속 숫자("\\pi_{0.5} + UGVS"·"DINOv2-G 1.1B")를 성적으로 읽으면 "성공률 0.5" 가 카드에 나간다
            # (2026-12-23, 첫 칸 머리가 벤치마크 이름인 2612.34207 표 2).
            values = next((c for c, text in enumerate(grid[r]) if _value_start(text)), len(grid[r]))
            for c, path in columns:
                text = grid[r][c]
                if c < values and _NAME_START.match(text):
                    continue
                value = cell_number(text)
                if value is not None and not _shared_value(table, r, c):
                    found.append({'row': r, 'col': c, 'row_label': label,
                                  'column_path': path.copy(), 'text': text, 'value': value})
    return found
