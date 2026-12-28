"""③ 본문 확보 — arXiv HTML(LaTeXML)을 글로 바꾼다. 수식은 한 번만, 표는 한 행을 한 줄로 쓴다. 네트워크·LLM 미사용.

2026-12-22 실측(2612.30271 CHARM 표 3): 예전 추출은 `<math>` 안의 표시용 숫자와 TeX 주석(annotation)을 둘 다 꺼내 "12.0 12.0 5.3 5.3 14.7 14.7" 로
썼고, 표를 칸마다 줄바꿈한 뒤 문장 분리가 공백을 합쳐 행·열이 사라졌다. ④ 요약이 칸을 세다 밀려 17개 정책의 위험 과제 값을 모두 틀리게 읽었는데
⑤ 는 "그 숫자가 그 문장(600자 덩어리)에 있다"만 보므로 54/55 로 통과했다. 저장 본문 775편 중 72편에서 소수의 30% 이상이 겹쳐 있었다.

그래서 표의 한 행을 `⟦표 S4.T3 | Policy: VoxPoser | … TSR: 12.0⟧` 한 덩어리로 쓴다 — 칸마다 열 이름이 붙어 모델이 칸을 셀 필요가 없고, 문장 번호
(`sentence_grounding`)도 행마다 하나씩 붙는다. 표 해석은 `arxiv_tables` 하나가 맡고, 그 규칙이 위험하다고 건너뛴 표는 예전처럼 글자만 남긴다.
"""
from __future__ import annotations

import logging
import re
from typing import NamedTuple

import arxiv_tables
import sentence_grounding

# 본문이 아닌 것들. 남겨두면 네비게이션·각주의 숫자가 원문 텍스트를 오염시켜 ⑤ 대조에서 없는 숫자를 통과시킨다.
DROP_TAGS = ["script", "style", "nav", "header", "footer", "noscript"]

# 뜻이 하나뿐인 기호만 바꾼다 — 열 이름의 "TSR \uparrow" 가 사람과 모델에게 같은 글자로 보이게. 그 밖의 TeX 는 그대로 둔다.
_SYMBOLS = {
    "uparrow": "↑", "downarrow": "↓", "rightarrow": "→", "to": "→", "leftarrow": "←", "times": "×", "pm": "±", "mp": "∓", "approx": "≈", "sim": "~",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "checkmark": "✓", "cmark": "✓", "xmark": "✗", "dagger": "†", "ddagger": "‡", "ast": "*",
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "Delta": "Δ", "epsilon": "ε", "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ", "sigma": "σ",
    "tau": "τ", "theta": "θ", "infty": "∞", "cdot": "·", "in": "∈",
}
_MARK = "\u0003"         # 벗긴 서식의 자리 — "\\pm\\text{SD}" 를 그냥 벗기면 "\\pmSD" 라는 없는 명령이 된다
_ACCENTS = {"bar": "\u0304", "overline": "\u0304", "hat": "\u0302", "widehat": "\u0302", "tilde": "\u0303", "widetilde": "\u0303"}
_SYMBOL_RE = re.compile(r"\\([A-Za-z]+)(?![A-Za-z])\s*")
_SCRIPT_RE = re.compile(r"([_^])\{([^{}\\]*)\}")
_WRAP_RE = re.compile(r"\\(?:mathbf|boldsymbol|bm|textbf|underline|mathit|mathrm|textit|textrm|text|mathsf|texttt|mathcal|operatorname)\s*\{([^{}]*)\}")


def tex_plain(alt: str) -> str:
    """수식의 alttext 를 짧은 글로. 수치 하나면 수치로("95\\%" → "95%"), 기호·서식만 있으면 글자로("\\pi_{0.5}" → "π0.5"),
    모르는 명령이 하나라도 남으면 TeX 원문을 돌려준다 — 반만 바꾼 수식은 뜻이 달라질 수 있다."""
    alt = " ".join((alt or "").split())
    number = arxiv_tables.math_number_text(alt)
    if number is not None:
        return number
    alt = alt.replace("{,}", ",")                    # "1{,}000" 은 1,000 이다 — 두면 ⑤ 가 1000 을 못 찾는다
    alt = re.sub(r"(?<=\d)\\[,;](?=\d{3}(?!\d))", ",", alt)   # "1\,000" 도 1,000(Codex 검토 2026-12-23)
    out = alt.replace("\\{", "\u0001").replace("\\}", "\u0002")           # 글자로 쓴 중괄호("K\in\{1,2\}")는 묶음이 아니다
    for _ in range(3):
        # "95{\pm}7" → "95\pm 7" — 안쪽 묶음이 남으면 굵게를 못 걷는다. 명령 뒤의 묶음(\bm{\pm})은 그 명령의 것이라 두고 아래에서 함께 걷는다.
        out = re.sub(r"(?<![A-Za-z])\{[\s" + _MARK + r"]*(\\[A-Za-z]+)[\s" + _MARK + r"]*\}", r"\1 ", out)
        out = _WRAP_RE.sub(_MARK + r"\1" + _MARK, out)
    out = re.sub(r"\\(bar|overline|hat|widehat|tilde|widetilde)\s*\{([A-Za-z])\}", lambda m: m[2] + _ACCENTS[m[1]], out)
    out = re.sub(r"\\[,;:! ]|~", " ", out).replace("\\%", "%").replace("\\&", "&").replace("\\#", "#")
    # 기호 뒤 띄어쓰기는 TeX 에서 뜻이 없지만, 칸 글에서는 수식 밖의 낱말 사이다("N1.5\dagger + UGVS") — 연산 기호가 이어질 때만 남긴다.
    out = _SYMBOL_RE.sub(lambda m: _SYMBOLS.get(m[1], m[0]) + (" " if m[1] in _SYMBOLS and m[0][-1] == " " and out[m.end():m.end() + 1] in ("+", "(", "-", "/", "[") else ""), out)
    out = out.replace(_MARK, "")
    # 첨자는 이름에만 붙인다. 지수(10^{-3})를 붙이면 10-3, 수치의 아래첨자(5_{10})를 붙이면 510 이 되어 다른 수가 된다 — 그때는 표시를 남긴다.
    out = re.sub(r"\^\{?\\circ\}?", "°", out)
    # 첨자 뒤에 숫자가 바로 이어지면("10^{2}3", "x_{1}2") 붙였을 때 다른 수가 된다 — 그 수식은 원문 그대로 둔다(Codex 검토 2026-12-23).
    if any(m.end() < len(out) and out[m.end()].isdigit() for m in _SCRIPT_RE.finditer(out)):
        return alt
    out = _SCRIPT_RE.sub(lambda m: m[2] if m[1] == "_" and not (m.start() and out[m.start() - 1].isdigit()) else m[1] + m[2], out)
    out = " ".join(out.split())
    return alt if "\\" in out or "{" in out or "}" in out else out.replace("\u0001", "{").replace("\u0002", "}")


def _clean(text: str) -> str:
    """칸 글자에서 행 표시와 칸 구분에 쓰는 글자를 뺀다 — 논문이 쓴 "|"·"⟦" 가 행 경계를 깨지 않게."""
    if "\\" in text or "{" in text:            # 표 칸의 "1{,}000" 은 역슬래시가 없다(Codex 검토 2026-12-23)
        text = tex_plain(text)
    return " ".join(text.replace("⟦", "[[").replace("⟧", "]]").replace("|", "/").split())


def _is_value(text: str) -> bool:
    """값 칸인가. 이름 속 숫자("VisA-12 (2,162 test images)")·숫자로 시작하는 이름("12 held-out tasks")은 값이 아니다."""
    return bool(text) and arxiv_tables._value_like(text) and not arxiv_tables.counted_name(text)


def _only_text(row: list[str]) -> str:
    """빈칸을 빼면 같은 글 하나뿐인 행의 그 글 — 구획 이름 후보. 수치 행은 빈 문자열."""
    filled = [text for text in row if text]
    named = list(dict.fromkeys(filled))
    # 병합 칸은 격자에 복제되므로 같은 글이 두 칸 이상이다. 한 칸만 찬 행("B | (빈칸)")은 값이 빠진 방법 행일 수 있다(Codex 검토 2026-12-23).
    return named[0] if len(named) == 1 and len(filled) >= 2 and not _is_value(named[0]) else ""


_DIRECTION_RE = re.compile("[↑↓]")


def _lone_first(row: list[str]) -> str:
    """첫 칸에만 글이 있는 행의 그 글("Never lifted ↓ | (빈칸)…"). 값이 빠진 방법 행과 모양이 같아 이것만으로 구획이라 하지 않는다(`read_table`)."""
    return row[0] if row and row[0] and not any(row[1:]) and not _is_value(row[0]) else ""


class Row(NamedTuple):
    """표 본문의 한 행. `heads` 가 행마다 있는 이유: 본문 중간에 머리가 다시 나오면 그 뒤 행의 열 이름이 바뀐다(`arxiv_tables._repeated_headers`)."""
    index: int          # 격자 행 번호
    block: str          # 구획 이름("Modular Policies")
    heads: list[str]    # 이 행에 걸리는 열 이름들
    cells: list[str]


def read_table(table: dict) -> list[Row]:
    """본문 행들. 구획 이름 행과 다시 나온 머리 행 자체는 빠진다. 본문 글과 표를 옮겨 싣는 쪽이 같은 이름을 쓰게 한다."""
    grid, start = table["grid"], table["header_rows"]
    block, head_end = _clean(_only_text(grid[0])) if table.get("lead_block") else "", start
    blanks = [not text for text in grid[start - 1]] if start > 1 else []
    # 머리 마지막 줄이 본문의 구획 행과 같은 모양이면 첫 구획 이름이다 — "(빈칸) | VLAs" 가 머리로 세어져 뒤의 "VLMs" 행들에도 "> VLAs" 가 붙었다
    # (2612.30082 표 4). 본문에 같은 모양이 없으면 "(빈칸) | Accuracy (%)" 같은 단위 행이라 머리로 둔다(`arxiv_tables._header_rows`).
    if blanks and _only_text(grid[start - 1]) and any(_only_text(row) and [not text for text in row] == blanks for row in grid[start:]):
        block, head_end = _clean(_only_text(grid[start - 1])), start - 1
    # 첫 칸에만 글이 있는 행은 두 경우에만 구획 이름이다(가진 원문 60여 편에서 그런 행은 이 둘뿐이었다, 2026-12-23).
    # ① 머리 마지막 줄도 같은 모양 — "Full-scan" 아래 "Cascading"(2612.34253 표 2). ② 머리 첫 칸과 그 행이 둘 다 좋은 방향을 단다 —
    # "Success (%) ↑" 아래 "Never lifted ↓"(2612.34118 표 1). 이때 머리 첫 칸은 열 이름이 아니라 첫 구획 이름이다: 두면 파지 실패율 0 이
    # "Success (%) ↑: HATSUNE | …: 0" 으로 읽힌다.
    lone = {i for i in range(start, len(grid)) if _lone_first(grid[i])} if start and not table.get("lead_block") else set()
    corner_names_block = False
    if lone and start > 1 and _lone_first(grid[start - 1]):
        block, head_end = _clean(grid[start - 1][0]), start - 1
    elif lone:
        lone = {i for i in lone if _DIRECTION_RE.search(_clean(grid[i][0]))} if _DIRECTION_RE.search(_clean(grid[start - 1][0])) else set()
        if lone:
            block, corner_names_block = _clean(grid[start - 1][0]), True
    groups, again = set(table.get("group_rows") or []), set(table.get("reheads") or [])
    if block and head_end == start - 1 and blanks:
        # 머리 마지막 줄을 첫 구획 이름으로 뗐으면, 같은 모양으로 다시 나온 이름도 구획이다 — 머리로 두면 구획은 "Atlas" 로 남고 지표 이름은 "Nova" 로
        # 바뀌어 "구획: Atlas | Star | Nova: 88" 이 된다(2026-12-28 Codex 재검토).
        again -= {i for i in again if _only_text(grid[i]) and [not text for text in grid[i]] == blanks}
    named = {**table, "header_rows": head_end, "reheads": sorted(again)}
    heads: list[str] = []
    rows = []
    for index in range(start, len(grid)):
        if index in again:
            heads = []
            continue
        if not heads:
            heads = [" > ".join(filter(None, map(_clean, arxiv_tables.column_path(named, col, index)))) for col in range(len(grid[0]))]
            if corner_names_block:
                heads[0] = ""
        if _only_text(grid[index]) or index in lone:
            block = _clean(_only_text(grid[index]) or grid[index][0])
            continue
        cells = [_clean(text) for text in grid[index]]
        if index in groups and not any(map(_is_value, cells)):
            block = " / ".join(dict.fromkeys(text for text in cells if text))
            continue
        rows.append(Row(index, block, heads, cells))
    return rows


def table_rows(table: dict, name: str) -> list[str]:
    """표 하나를 행 줄로. 칸은 "열 이름: 값", 전폭 구획 행("Modular Policies")은 뒤따르는 행마다 구획 이름으로 붙인다.

    수치가 없는 표(프롬프트 상자·저자 배치)는 빈 목록 — 글 그대로가 읽기 낫다."""
    grid, start = table["grid"], table["header_rows"]
    if len(grid[0]) < 2 or not any(arxiv_tables.cell_number(text) is not None for row in grid[start:] for text in row):
        return []
    # 머리 칸에 수치가 있으면 머리 판정이 데이터 행을 삼켰을 수 있다("Learning rate | 2.5e-4" 가 열 이름이 된 2612.30082 표 1, Codex 검토).
    # 열 이름을 잘못 붙이느니 칸 순서만 남긴다(호출자가 빈 목록이면 `_plain_rows` 로 간다).
    if any(arxiv_tables._numeric_cell(text) and not arxiv_tables.counted_name(text) for row in grid[:start] for text in map(_clean, row)):
        return []
    out = []
    merged = table.get("merged") or {}
    for index, block, heads, cells in read_table(table):
        parts = [f"구획: {block}"] if block else []
        previous = None
        for col, text in enumerate(cells):
            # 가로로 합친 칸은 격자에 복제돼 있다 — 열 이름까지 같을 때만 줄인다. 값만 같은 이웃 칸(0.0 | 0.0)은 서로 다른 측정이다.
            if not text or (heads[col], text) == previous:
                continue
            previous = (heads[col], text)
            first, last = merged.get((index, col), (col, col))
            names = list(dict.fromkeys(filter(None, heads[first:last + 1])))
            if len(names) > 1:
                # 서로 다른 열에 걸쳐 병합된 값은 한 번만, 걸친 열 이름을 모두 적는다 — 열마다 되풀이하면 Accuracy 와 MAE 가 같은 값이 된다(Codex 재검토)
                if col == first:
                    parts.append(f"{' + '.join(names)} (병합된 칸): {text}")
                continue
            parts.append(f"{heads[col]}: {text}" if heads[col] else text)
        if parts:
            out.append(sentence_grounding.TABLE_ROW_OPEN + " | ".join([name, *parts]) + sentence_grounding.TABLE_ROW_CLOSE)
    return out


def _plain_rows(tag, name: str) -> list[str]:
    """`arxiv_tables` 가 구조가 위험하다고 건너뛴 표 — 열 이름을 붙이지 않고 인쇄된 칸 순서만 지킨다. 칸마다 줄을 바꾸면 행 경계까지 잃는다."""
    out = []
    for row in tag.select(".ltx_tr"):
        if row.find_parent(class_="ltx_tabular") is not tag:
            continue
        cells = [_clean(arxiv_tables.plain_text(str(cell))) for cell in row.select(".ltx_td, .ltx_th") if cell.find_parent(class_="ltx_tr") is row]
        if any(cells):
            out.append(sentence_grounding.TABLE_ROW_OPEN + " | ".join([name, *cells]) + sentence_grounding.TABLE_ROW_CLOSE)
    return out if any(re.search(r"\d", line.partition("|")[2]) for line in out) else []


def _locator(tag) -> str:
    """표 자리 이름 — 가장 가까운 figure 의 id("S4.T3"), 없으면 표 자신의 id."""
    figure = tag.find_parent("figure")
    return (figure.get("id") if figure is not None else "") or tag.get("id") or "이름 없음"


def _replace_tables(root) -> None:
    from bs4 import NavigableString
    for tag in root.select(".ltx_tabular"):
        if tag.decomposed or tag.find_parent(class_="ltx_tabular") is not None:
            continue
        # 표마다 따로 읽힌다 — 한 표의 구조가 위험해 건너뛰어도 다른 표와 짝이 어긋나지 않는다.
        try:
            parsed = arxiv_tables.parse_tables(f'<figure class="ltx_table" id="t">{tag}</figure>')
            rows = table_rows(parsed[0], _locator(tag)) if len(parsed) == 1 else []
            # 열 이름을 행마다 되풀이하므로 긴 머리 × 많은 행이면 글이 수십 배로 는다(Codex 검토: 49KB → 3MB). 그때는 칸 순서만.
            if not rows or sum(map(len, rows)) > max(20_000, 8 * len(tag.get_text())):
                rows = _plain_rows(tag, _locator(tag))
        except Exception as exc:  # noqa: BLE001 — 한 표의 실패가 뒤 표의 정리를 막지 않게
            logging.getLogger(__name__).warning("[본문] 표 정리 실패(%s) — 그 표는 글 그대로", type(exc).__name__)
            continue
        if rows:
            tag.replace_with(NavigableString("\n".join(rows)))


def _replace_math(root) -> None:
    from bs4 import NavigableString
    for tag in root.find_all("math"):
        if tag.decomposed:
            continue
        alt = tag.get("alttext")
        if not alt:
            for note in tag.find_all(["annotation", "annotation-xml"]):
                note.decompose()
            alt = tag.get_text(" ", strip=True)
        tag.replace_with(NavigableString(tex_plain(alt)))


def text_from_html(html: str) -> str:
    """본문 글. 표·수식 정리가 실패하면 그 단계만 건너뛴다 — 본문을 못 얻어 요약이 통째로 빠지는 것보다 낫다(CLAUDE.md 6)."""
    from bs4 import BeautifulSoup  # 지연 임포트: 서버 기동 속도 유지

    # lxml 을 쓰지 않는다 — 의존성을 늘릴 만큼 이득이 크지 않다
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(DROP_TAGS):
        tag.decompose()
    root = soup.find("article") or soup.body or soup
    for step in (_replace_tables, _replace_math):
        try:
            step(root)
        except Exception as exc:  # noqa: BLE001 — 정리 실패가 본문 확보를 막지 않는다
            logging.getLogger(__name__).warning("[본문] %s 실패(%s) — 그 단계 없이 진행", step.__name__, type(exc).__name__)
    return root.get_text("\n", strip=True)
