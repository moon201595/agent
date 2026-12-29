"""④ 요약 — 새 메일 양식(2026-12-23)의 논문 카드: 표·문제·방법·평가·오늘의 요점. 숫자는 전부 Python 이 원문 표의 칸이나 문장에서 채운다.

왜 따로 만드나: 옛 카드는 요약 글을 그대로 실어 표와 비교를 볼 수 없었고, 요약 모델이 칸을 세다 밀린 값이 메일로 나갔다(2612.30271, 2026-12-22).
여기서는 모델이 표 칸의 **좌표**({T3.r1.c5})나 문장 번호({S0123:20})만 쓰고, 값은 `fill` 이 원문에서 옮긴다. 규칙에 어긋난 항목은 한 번 다시 쓰게 하고
그래도 어긋나면 그 항목만 뺀다(`prune`). 논문 한 편을 통째로 못 쓰면 메일은 그 자리에 옛 카드를 싣는다(CLAUDE.md 규칙 6).
엔진은 Claude Code 구독 CLI(도구 없음) — 추가 결제가 없다. 원문은 데이터로만 다룬다(규칙 4).
"""
from __future__ import annotations

import json
import math
import re
import shutil
import sqlite3
import tempfile
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import arxiv_tables as at
import arxiv_text
import ko_terms
import sentence_grounding as sg

VERSION = "brief-v3"
MODEL = "claude-sonnet-5-6"          # 시안 열 편을 만든 모델. 카드 28~53초 + 평가 24~40초(2026-12-23 실측)
CALL_TIMEOUT_S = 420
PROMPTS = Path(__file__).resolve().parent / "prompts"


class OutOfTime(RuntimeError):
    """메일을 기다리게 하지 않으려고 정한 마감을 넘겼다."""


def prompt(name: str) -> str:
    return (PROMPTS / f"brief_{name}_v1.md").read_text(encoding="utf-8")


def ask(prompt_text: str, data: str, schema: dict, deadline: float) -> dict:
    """구독 CLI 한 번. 도구·설정·세션 기록 없이, 빈 임시 폴더에서 돈다."""
    import agent_maintenance as am
    left = int(min(CALL_TIMEOUT_S, deadline - time.monotonic()))
    if left < 20:
        raise OutOfTime("남은 시간 없음")
    exe = shutil.which("claude", path=am._cli_env()["PATH"])
    if not exe:
        raise RuntimeError("claude CLI 없음")
    with tempfile.TemporaryDirectory(prefix="mail-brief-") as cwd:
        rc, out, _err = am._run([exe, "-p", ko_terms.PROMPT_RULE + "\n" + prompt_text, "--output-format", "json", "--json-schema", json.dumps(schema),
                                 "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence", "--model", MODEL], data, left, cwd)
    if rc:
        raise RuntimeError(f"claude 종료코드 {rc}")
    got = json.loads(out)
    if got.get("is_error") or not isinstance(got.get("structured_output"), dict):
        raise RuntimeError("claude 구조화 출력 없음")
    return got["structured_output"]


def ask_twice(prompt_text: str, data: dict, schema: dict, check, deadline: float):
    """한 번 받아 검사하고, 어긋난 것이 있으면 그 목록을 주고 한 번만 다시 쓰게 한다. (답, 검사 결과). check 의 마지막 값이 오류 목록이다."""
    raw = ask(prompt_text, json.dumps(data, ensure_ascii=False), schema, deadline)
    result = check(raw)
    if result[-1]:
        note = "\n\n[다시 쓰기] 아래 항목이 규칙에 어긋났다. 나머지는 그대로 두고 이것만 고쳐 전체 JSON 을 다시 내라.\n- " + "\n- ".join(result[-1][:20])
        try:
            second = ask(prompt_text + note, json.dumps({**data, "previous": raw}, ensure_ascii=False), schema, deadline)
        except Exception:  # noqa: BLE001 — 첫 답에서 쓸 수 있는 항목은 남긴다
            return raw, result
        again = check(second)
        if len(again[-1]) <= len(result[-1]):
            return second, again
    return raw, result


# ── 스키마 ────────────────────────────────────────────────────────────────────────────
S = {"type": "string"}


def arr(items, n=None): return {"type": "array", "items": items, **({"maxItems": n} if n else {})}
def obj(**props): return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
SCHEMA = obj(
    short_name=S, kind={"enum": ["방법", "벤치마크", "분석", "시스템"]}, headline=S, problem=obj(text=S, source=S), approach=obj(text=S, source=S), steps=arr(S, 4),
    setup=arr(obj(label=S, value=S, source=S), 5), testbed=S, headline_result=S,
    tables=arr(obj(table=S, title=S, rows=arr({"type": "integer"}, 7), cols=arr({"type": "integer"}, 6), own_rows=arr({"type": "integer"}),
                   better=arr({"enum": ["high", "low", "none"]}, 6), col_ko=arr(S, 6), compare={"enum": ["rows", "cols"]}, read=S), 2),
    findings=arr(obj(text=S, source=S), 3), caveats=arr(obj(text=S, source=S), 3), versus=arr(obj(name=S, what=S, diff=S, source=S), 4),
    earlier=arr(obj(id=S, relation={"enum": ["같은 문제 다른 방법", "같은 벤치마크", "이어받아 확장", "결과가 엇갈림"]}, sentence=S), 2), use=S)


# 모델에게는 짧은 상한을 주고, 받은 뒤에는 화면에 들어가는 만큼까지 받는다
LOOSE = json.loads(json.dumps(SCHEMA))
for _k, _n in (("rows", 9), ("cols", 8), ("better", 8), ("col_ko", 8)):
    LOOSE["properties"]["tables"]["items"]["properties"][_k]["maxItems"] = _n


def words(text: str) -> list[str]:
    return [w[:-1] if w.endswith("s") and len(w) > 4 else w for w in re.findall(r"[a-z][a-z0-9-]{2,}", (text or "").lower())]


def earlier_papers(db: Path, aid: str, title: str, abstract: str, profile: str, day: str, n: int = 8) -> list[dict]:
    """이 프로필이 그 전에 보낸 논문 중 제목·초록 낱말이 가까운 것. 모델은 이 안에서만 "앞서 보낸 논문" 을 고른다."""
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as con, con:
        rows = con.execute("""select i.paper_key, max(i.title), min(m.sent_at), max(p.abstract) from mail_issue_items i join mail_issues m on m.issue_id=i.issue_id
            left join papers p on p.arxiv_id=i.paper_key where m.profile_id=? and substr(m.sent_at,1,10) < ? and i.paper_key<>? group by i.paper_key""",
                           (profile, day, aid)).fetchall()
    docs = {r[0]: Counter(words(f"{r[1]} {r[1]} {r[3] or ''}")) for r in rows}
    df = Counter(w for d in docs.values() for w in d)

    def vec(c: Counter) -> dict[str, float]:
        return {w: (1 + math.log(k)) * math.log((len(docs) + 1) / (df.get(w, 0) + 1)) for w, k in c.items()}

    def cos(a: dict, b: dict) -> float:
        return sum(v * b.get(w, 0) for w, v in a.items()) / (math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values())) or 1)
    q = vec(Counter(words(f"{title} {title} {abstract}")))
    ranked = sorted(rows, key=lambda r: -cos(q, vec(docs[r[0]])))[:n]
    return [{"id": r[0], "title": r[1], "sent": r[2][:10], "abstract": (r[3] or "")[:900]} for r in ranked]


def load(aid: str, title: str, abstract: str, html: str) -> dict:
    sentences = sg.segment_sentences(arxiv_text.text_from_html(html))
    tables: dict[str, dict] = {}
    for t in at.parse_tables(html):
        if any(at.cell_number(c) is not None for row in t["grid"][t["header_rows"]:] for c in row):
            tables[f"T{len(tables) + 1}"] = t
    return {"id": aid, "title": title, "abstract": abstract or "", "sentences": sentences, "tables": tables}


def load_text(aid: str, title: str, abstract: str, text: str) -> dict:
    """HTML 이 없는 논문(학술지 PDF)을 저장된 본문 글로 읽는다. PDF 글에서는 표의 칸을 믿을 만하게 되살릴 수 없어 표 없이 간다."""
    return {"id": aid, "title": title, "abstract": abstract or "", "sentences": sg.segment_sentences(text), "tables": {}, "plain": True}


def text_figures(text: str) -> list[dict]:
    """본문 글에 남은 그림 설명. 그림 파일은 없고 번호와 설명만 있다."""
    found: dict[str, str] = {}
    # "Fig 1 . 설명"(PLOS)과 번호만 있는 줄 "FIGURE 1" + 다음 줄 제목(Frontiers)도 받는다. "Figure 1 shows" 는 문장이다
    head = r"(?:Figure|FIGURE|Fig|FIG|Table|TABLE)\.?\s?\d"
    for m in re.finditer(r"(?m)^(?:Figure|FIGURE|Fig|FIG)\.?\s?(\d{1,2})(?:\s?[.:|—–](?!\d)\s*|\s*\n(?=[A-Z]))(?!" + head + r")(\S.*(?:\n(?!\s*\n|" + head + r").*){0,3})", text):
        caption = " ".join(m[2].split())[:500]
        # "Fig. 11. shows …" 는 본문이다 — 같은 번호의 진짜 설명이 뒤에 있으면 그것을 쓴다
        if m[1] not in found or re.match(r"[a-z]{2,}\b(?!-)", found[m[1]]) and not re.match(r"[a-z]{2,}\b(?!-)", caption):
            found[m[1]] = caption
    return [{"id": f"F{n}", "number": n, "caption": c, "text_heavy": False} for n, c in found.items()]


_SECTION_WORD = (r"Related|Background|Prelimin|Literature|Theor|Problem|Material|Method|Proposed|System|Approach|Framework|Overview|Implementation|Experiment|Evaluation|"
                 r"Result|Ablation|Discussion|Limitation|Conclusion|Future")


def plain_sections(sentences: list[str]) -> list[str]:
    """문장마다 속한 절 번호. PDF 글은 절 제목이 "3. Methods 3.1." 처럼 앞뒤 문장에 섞인다 — 지금 절 바로 다음에 올 번호만 절로 받아
    "2.5." 같은 수치나 목록 번호를 절로 읽지 않는다. 모르는 제목("2. Data collection")이면 절인지 목록인지 알 수 없어 다음 절까지 비운다 —
    틀린 절 번호보다 빈 칸이 낫다(Codex 검토 2026-12-29). 못 찾은 위치를 "초록"이라고 적지도 않는다."""
    top, sub, sure, out, jumped = 0, 0, True, [], set()
    for sent in sentences:
        if re.match(r"References\b", sent) and top:
            top, sub = -1, 0                                 # 참고문헌부터는 번호를 읽지 않는다
        for m in re.finditer(r"(?<![\w.])(\d{1,2})(?:\.(\d{1,2}))?\.(?=\s+[A-Z]|$)", sent) if top >= 0 else ():
            if re.search(r"(?:Table|Figure|Fig\.|Eq\.|Equation|Section|Algorithm|Step)\s*$", sent[:m.start()]):
                continue
            a, b, rest = int(m[1]), int(m[2] or 0), sent[m.end():]
            if b:
                # "threshold to 1.1." 의 수치와 가른다 — 소절 번호 앞에는 소문자 낱말이나 등호가 오지 않는다
                if (a, b) in ((top, sub + 1), (top + 1, 1)) and not re.search(r"(?:\b[a-z]\S*|[=<>≤≥≈±×])\s*$", sent[:m.start()]):
                    top, sub, sure = a, b, True
            elif a == top + 1 and re.match(r"\s+(?:Introduction|" + _SECTION_WORD + ")" if top else r"\s+Introduction|\s*$", rest) \
                    or not m.start() and top and top + 1 < a <= top + 3 and re.match(r"\s+(?:" + _SECTION_WORD + ")", rest):
                if a > top + 1:                              # 사이의 제목을 못 읽었다 — 앞 구간이 어디서 끝났는지 모른다
                    jumped.add(f"{top}.{sub}" if sub else str(top))
                top, sub, sure = a, 0, True
            elif a == top + 1 and top and not m.start():
                sure = False
        out.append("" if top <= 0 or not sure else f"{top}.{sub}" if sub else str(top))
    # 제목 모양이 다른 논문("2 Related Work", "II. METHOD")은 1절에서 멈춘 채 끝까지 간다. 한 절이 전체의 4분의 1을 넘으면 다음 제목을 놓친 것으로 본다
    size = Counter(out)
    good = {x for x in size if x and x not in jumped and size[x] * 4 <= max(len(out), 40)} if any(x and not x.startswith("1") for x in size) else set()
    return [x if x in good else "" for x in out]


def label_of(heads: list[str], cells: list[str]) -> tuple[str, str]:
    """행 이름(첫 글자 칸)과 나머지 속성 칸("Pretrain: Yes"). 첫 수치 앞까지만 본다."""
    left = []
    for head, text in zip(heads, cells):
        if at._numeric_cell(text) or text.lower() in at._MISSING:
            break
        if text and (head, text) not in left:
            left.append((head, text))
    if not left:
        return cells[0], ""
    return left[0][1], ", ".join(f"{h.split(' > ')[-1]}: {t}" if h else t for h, t in left[1:])


def catalogue(tables: dict) -> list[dict]:
    out = []
    for key, t in tables.items():
        parts: list[tuple[list[str], dict]] = []
        for row in arxiv_text.read_table(t):
            if not parts or parts[-1][0] != row.heads:
                parts.append((row.heads, {}))
            name, extra = label_of(row.heads, row.cells)
            parts[-1][1][f"r{row.index}"] = (f"({row.block}) " if row.block else "") + name + (f" [{extra}]" if extra else "")
        views = [{"cols": {f"c{c}": h for c, h in enumerate(heads)}, "rows": rows} for heads, rows in parts]
        info = {"table": key, "where": t["id"], "caption": arxiv_text._clean(t["caption"])[:400]}
        out.append({**info, **views[0]} if len(views) == 1 else {**info, "parts": views})
    return out


def payload(doc: dict, earlier: list[dict], cap: int = 170_000) -> str:
    """참고문헌은 자른다. 표의 행은 본문에 그대로 있어 값도 읽을 수 있다."""
    sents = doc["sentences"]
    cut = next((i for i, s in enumerate(sents) if i > len(sents) * 0.3 and re.match(r"(?i)^references\b", s)), None)
    lines = [f"[S{i:04d}] {s}" for i, s in enumerate(sents, 1)]
    appendix = next((i for i in range(cut or 0, len(sents)) if re.match(r"(?i)^(appendix|supplementary)\b|^A(ppendix)? [A-Z]", sents[i])), None) if cut else None
    body = lines[:cut] + (lines[appendix:] if appendix else []) if cut else lines
    text = "\n".join(body)
    return json.dumps({"title": doc["title"], "abstract": doc["abstract"], "tables": catalogue(doc["tables"]), "earlier": earlier, "paper": text[:cap]}, ensure_ascii=False)


CELL = r"((?:[A-Za-z]\w*\.)*[A-Za-z]*T\d+)\.r(\d+)\.c(\d+)"
SLOT = re.compile(r"\{([^{}]+)\}")


class Bad(ValueError):
    pass


def key_of(doc: dict, name: str) -> str:
    """표 이름 — 모델이 목록 번호(T3) 대신 논문의 자리 이름(Sx1.T2)을 쓰기도 한다. 하나로 정해질 때만 받는다."""
    if name in doc["tables"]:
        return name
    same = [k for k, t in doc["tables"].items() if t["id"] == name]
    return same[0] if len(same) == 1 else name


def cell(doc: dict, t: str, r: str, c: str) -> tuple[str, dict]:
    t = key_of(doc, t)
    table = doc["tables"].get(t)
    r, c = int(r), int(c)
    if table is None or not (table["header_rows"] <= r < len(table["grid"]) and 0 <= c < len(table["grid"][0])):
        raise Bad(f"없는 칸 {t}.r{r}.c{c}")
    text = arxiv_text._clean(table["grid"][r][c])
    if at.cell_number(text) is None and not re.search(r"\d", text):
        raise Bad(f"수치가 아닌 칸 {t}.r{r}.c{c} = {text!r}")
    row = next((x for x in arxiv_text.read_table(table) if x.index == r), None)
    if row is None:
        raise Bad(f"구획 이름 행 {t}.r{r}")
    name, extra = label_of(row.heads, row.cells)
    return text, {"cell": f"{t}.r{r}.c{c}", "where": table["id"], "block": row.block or "", "name": name, "row": " ".join(x for x in (f"({row.block})" if row.block else "", name, f"[{extra}]" if extra else "") if x),
                  "col": row.heads[c], "text": text}


def fmt(x: float, digits: int) -> str:
    return f"{x:.{digits}f}"


def decimals(text: str) -> int:
    m = re.search(r"\d+(?:\.(\d+))?", text)
    return len(m[1] or "") if m else 0


_NOT_RATE = re.compile(r"(?i)quer|time|\bsec|\bms\b|\bhz\b|fps|latency|step|count|number|num\b|#|param|token|size|dist|error|\bNE\b|length|cost|memory|\bGB\b|flop|speed|epoch|episode|trial|seed")
_DELTA = re.compile(r"(?i)Δ|\bdelta\b|gain|improv|\bdiff|increase|\bpp\b")
_METRIC = re.compile(r"(?i)\b(?:SR|SPL|OS|OSR|CR|success|accuracy|acc|precision|recall|F1|m?AP|m?IoU|AUC|AUROC|PSNR|SSIM|hack|collision)\b")
_DOWN = re.compile(r"\s*(?:%p?|배)?\s*(?:만큼\s*|정도\s*)?(?:줄|감소|단축|낮|떨어|하락|절감|내려)")
_RELATIVE = re.compile(r"(?i)relative|ratio|speed-?up")
_NEXT = r"\s*(?:(?:[-–—~]|to|and)\s*[+\-−]?[\d.,]+\s*)?"
_POINTS = _NEXT + r"(?:%\s*[- ]?points?\b|%p\b|percentage[- ]points?|pp\b|p\.p\.)"
_BARE_POINTS = _NEXT + r"points?\b(?!\s+(?:per|from|of|sampled|clouds?)\b)"          # "100 points per cloud" 는 점의 개수다
_CHANGE = r"(?i)\b(?:by|gains?|differ\w*|deviations?|improv\w*|increas\w*|decreas\w*|drop\w*|rais\w*|rose|fell|declin\w*|reduc\w*|gap|advantage|higher|lower|within)\b[^;]{0,60}?"
_PERCENT = r"(?:\s*(?:[-–—~,/→±]|to|and|or|vs\.?)\s*[+\-−]?\d[\d.,]*)*\s*(?:\\?%|percent\b)"
_WANT = re.compile(r"(?P<sign>[+\-−]?)(?:약\s*|~|≈|[<>≤≥±×]\s*)?\d[\d,]*(?:\.\d+)?(?:\s*(?:[-–—~±]|→)\s*\d[\d,]*(?:\.\d+)?)?\s*(?P<unit>%p?|[^\d%]{0,12})")


def _unit(name: str) -> str:
    """열·행 이름의 괄호 속 단위 — "Energy (J)" 의 J. 아는 단위만 본다 — "(ours)"·"(unpruned)" 같은 설명을 단위로 읽으면 같은 지표끼리도 못 뺀다."""
    m = re.search(r"\((k?J|k?Wh?|m?s|sec|min|h|k?Hz|[KMGT]?i?B|[KMGT]|k?g|[cmk]?m|cm/s|m/s|°|deg|rad|N|fps|k?bps|tokens?|steps?)\)\s*[↑↓]?$", name.strip())
    return m[1] if m else ""


def _row_metric(info: dict) -> str:
    """행이나 구획의 이름이 지표일 때 그 지표. 방법 이름이면 빈 문자열."""
    for text in (info.get("block", ""), info.get("name", "")):
        if re.search(r"\(%\)|[↑↓]", text) or _unit(text):
            return re.sub(r"\s*\([^()]*\)|[↑↓]", "", text).strip().lower()
    m = _METRIC.match(info.get("name", ""))
    return m[0].lower() if m else ""


# 글에 적은 물리 단위와, 원문이 그 단위라고 볼 근거
_PHYSICAL = {"초": r"(?i)\bs\b|\d\s?s\b|\bsec|second|time|latency|duration", "ms": r"(?i)\bms\b|\dms\b|millisec|time|latency", "분": r"(?i)\bmin|\d\s?min|time|duration", "시간": r"(?i)\bh\b|\d\s?h\b|hour|\bhrs?\b|time|duration",
             "Hz": r"(?i)hz\b|frequency", "J": r"\bJ\b|(?i:joule|energy)", "GB": r"(?i)\bG(?:i)?B\b|\dGB\b|memory", "MB": r"(?i)\bM(?:i)?B\b|\dMB\b|memory", "kg": r"(?i)kg\b|kilogram", "cm": r"(?i)cm\b|centimet"}
_PHYSICAL_AT = re.compile(r"\s*(초(?![기점반록과])|ms\b|분(?![의류석포할야리산기해])|시간|Hz\b|J\b|GB\b|MB\b|kg\b|cm\b)")


def physical(want: str, after: str, evidence: str, where: str) -> None:
    """수에 붙인 물리 단위(초·Hz·J …)가 원문에 근거가 있는가. 횟수·개수처럼 우리말로 옮긴 세는 말은 보지 않는다."""
    m = re.search(r"\d" + _PHYSICAL_AT.pattern, want) or _PHYSICAL_AT.match(after)
    if m and not re.search(_PHYSICAL[m[1]], evidence):
        raise Bad(f"{where}: 원문에 {m[1]} 단위의 근거가 없다")


def comparable(a: str, ia: dict, b: str, ib: dict, doc: dict) -> bool:
    """두 칸을 빼거나 나눠도 되는가. 성공률에서 시간을 빼면(87.41 − 2.0초) 그럴듯한 수가 나온다 — 같은 지표임을 알 때만 계산한다."""
    if percent(a, ia, doc) != percent(b, ib, doc) or _unit(ia["row"]) != _unit(ib["row"]):
        return False
    if _row_metric(ia) != _row_metric(ib):                                 # 지표가 행인 표 — 열이 같은 "Ours" 여도 성공률에서 충돌률을 빼지 않는다
        return False
    x, y = (i["col"].split(" > ")[-1].strip(" ↑↓") for i in (ia, ib))
    x, y = (re.sub(r"\s*\(%\)", "", n).strip() for n in (x, y))
    if x == y:
        return True
    if any(_DELTA.search(n) or _RELATIVE.search(n) for n in (x, y)):       # 정확도에서 상대 개선율을 빼면 뜻이 없다
        return False
    kinds = [m[0].lower() for m in (_METRIC.search(n) for n in (x, y)) if m]
    if len(kinds) == 2 and kinds[0] != kinds[1]:
        return False
    if percent(a, ia, doc):
        return True
    return not any(_unit(n) or _NOT_RATE.search(n) for n in (x, y))        # 방법이 열인 표는 열 이름이 달라도 같은 지표다


def percent(text: str, info: dict, doc: dict) -> bool:
    """% 를 붙여도 되는 칸인가. 표 제목의 "(%)" 는 그 표의 모든 열을 뜻하지 않는다 — 평균 질의 횟수 4.86 에 % 가 붙었다(2612.34207 표 2, 2026-12-23).
    제목에만 % 가 있으면 횟수·시간 같은 열과 기호 하나뿐인 열(Q̄)은 빼고, 0~100 을 벗어나는 값이 있는 열도 뺀다. 모르면 붙이지 않는다."""
    if "%" in text or "%" in info["col"] or "(%)" in info["row"]:
        return True
    table = doc["tables"][info["cell"].split(".")[0]]
    name = info["col"].split(" > ")[-1].strip(" ↑↓")
    if _unit(name) or _DELTA.search(name) or _RELATIVE.search(name):      # "Energy (J)" 처럼 제 단위가 있거나, 차이인지 비율인지 모르는 열
        return False
    if not re.search(r"%|(?i:percent)", table["caption"]) or _NOT_RATE.search(name) or not re.search(r"[A-Za-z]{2}|π_?0", name):
        return False
    c = int(info["cell"].rsplit(".c", 1)[1])
    values = [at.cell_number(row[c]) for row in table["grid"][table["header_rows"]:]]
    return all(0 <= v <= 100 for v in values if v is not None)


_RATE = r"(?i)success|\bSR\b|accuracy|\brates?\b"


def rates(info: dict, doc: dict) -> bool:
    """표에 % 표시가 없어도 성공률 표인가 — 제목이나 열이 비율이라고 말하고 그 열의 값이 모두 0~100 이며 1 을 넘는 값이 있을 때."""
    table, name = doc["tables"][info["cell"].split(".")[0]], info["col"].split(" > ")[-1]
    if not re.search(_RATE, table["caption"] + " " + info["col"]) or _unit(name) or _NOT_RATE.search(name) or _DELTA.search(name) or _RELATIVE.search(name):
        return False
    c = int(info["cell"].rsplit(".c", 1)[1])
    values = [v for v in (at.cell_number(row[c]) for row in table["grid"][table["header_rows"]:]) if v is not None]
    return bool(values) and all(0 <= v <= 100 for v in values) and max(values) > 1


def _head(table: dict, r: int, c: int) -> str:
    row = next((x for x in arxiv_text.read_table(table) if x.index == r), None)
    return row.heads[c] if row else ""


def points(value: str, info: dict, doc: dict) -> bool:
    """두 비율의 차이(%p)를 적은 칸인가. 열 이름이나 부호가 차이를 말하고, 표 제목이 pp 라고 하거나 같은 행의 값과 표 안 다른 값의 차이로 확인될 때만."""
    if not (_DELTA.search(info["col"].split(" > ")[-1]) or re.match(r"[+−-]", value)) or _RELATIVE.search(info["col"]):
        return False
    table = doc["tables"][info["cell"].split(".")[0]]
    if re.search(r"(?i)\bpp\b|percentage points?|%p", table["caption"] + " " + info["col"]):
        return True
    if "%" not in table["caption"] + info["col"] or "%" in value:            # 원문이 % 라고 적은 변화는 상대 변화일 수 있다 — 그대로 옮긴다
        return False
    r, c = (int(x) for x in re.search(r"\.r(\d+)\.c(\d+)$", info["cell"]).groups())
    size = abs(at.cell_number(value) or 0)
    grid = table["grid"][table["header_rows"]:]
    for k in range(len(table["grid"][0])):
        raw = arxiv_text._clean(table["grid"][r][k])
        same = {**info, "cell": f"{info['cell'].split('.')[0]}.r{r}.c{k}", "col": _head(table, r, k)}
        here = at.cell_number(raw) if k != c and percent(raw, same, doc) else None
        if here is not None and any(v is not None and v != here and abs(abs(here - v) - size) < 0.011 for v in (at.cell_number(row[k]) for row in grid)):
            return True
    return False


def in_points(sentence: str, number: str) -> bool:
    """그 문장이 이 수를 '포인트'(두 비율의 차이)로 적었는가 — "by 13.76 to 44.08 percentage points"."""
    num = re.search(r"\d[\d,]*(?:\.\d+)?", number)
    if not num:
        return False
    here = r"(?<![\d.])" + re.escape(num[0]) + r"(?![\d.]*\d)"
    if re.search(r"(?i)" + here + _POINTS, sentence):
        return True
    if re.search(r"(?i)point[- ]?clouds?|\b3D points|key-?points|way-?points", sentence):       # 점의 개수일 수 있다
        return False
    return bool(re.search(_CHANGE + here + _BARE_POINTS, sentence))


def row_cells(doc: dict, sent: str, number: str) -> list[dict]:
    """표의 행을 글로 옮긴 문장(⟦표 …⟧)에서 그 수가 든 원본 칸들. 칸을 직접 가리킨 자리표와 같은 단위 판정을 받게 한다."""
    head = re.match(r"⟦표 ([\w.]+)", sent)
    key = next((k for k, t in doc["tables"].items() if head and t["id"] == head[1].rstrip(".")), None)
    if key is None:
        return []
    parts, out = [x.strip() for x in sent.strip("⟦⟧ ").split("|")][1:], []          # "열 이름: 값" 의 목록
    for r, row in enumerate(doc["tables"][key]["grid"]):
        cells = [arxiv_text._clean(c) for c in row]
        if r < doc["tables"][key]["header_rows"] or not any(cells) or not all(any(x == c or x.endswith(": " + c) for x in parts) for c in cells if c):
            continue
        for c, text in enumerate(cells):
            if re.search(r"(?<![\d.])" + re.escape(number) + r"(?!\.?\d)", text.replace(",", "")):
                try:
                    out.append(cell(doc, key, str(r), str(c))[1])
                except Bad:
                    pass
    return out


def quote(sent: str, want: str, unit: str, where: str, doc: dict | None = None, after: str = "") -> str:
    """문장에서 옮긴 수. 자리표 안에 적은 것은 숫자·부호·단위까지 모두 그 문장에 있어야 한다 — 첫 숫자만 보면 "40~99%" 의 99 가 지나간다."""
    m = _WANT.fullmatch(want)
    if not m:
        raise Bad(f"{where}: {want!r} 는 수 하나(또는 범위 하나)가 아니다")
    text = sent.replace(",", "")
    numbers = [n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", want)]
    for n in numbers:
        if not re.search(r"(?<![\d.])" + re.escape(n) + r"(?!\.?\d)", text):
            raise Bad(f"{where} 문장에 {n!r} 가 없다")
    cells = row_cells(doc, sent, numbers[-1]) if doc and text.startswith("⟦표") else []
    physical(want, unit + after, " ".join(f"{i['col']} {i['row']}" for i in cells) or text, where)
    if len(numbers) == 2 and not re.search(r"(?<![\d.])" + re.escape(numbers[0]) + r"\s*(?:\\?%|percent)?\s*" + (r"(?:±|\\pm)" if "±" in want else r"(?:[-–—~→/]|to|and)") + r"\s*[+\-−]?" + re.escape(numbers[1]) + r"(?!\.?\d)", text):
        raise Bad(f"{where} 문장에서 {numbers[0]} 과 {numbers[1]} 은 이어진 범위가 아니다")
    minus = r"(?<![\w%])(?<![\d%]\s)[-−]\s?" + re.escape(numbers[0]) + r"(?!\.?\d)"
    if not m["sign"] and re.search(minus, text) and not re.search(r"(?<![\d.\-−])(?<![-−]\s)" + re.escape(numbers[0]) + r"(?!\.?\d)", text) and not _DOWN.match(after):
        raise Bad(f"{where} 문장의 {numbers[0]} 은 음수다 — 부호까지 옮긴다")
    if "배" in want + unit and not re.search(r"(?<![\d.])" + re.escape(numbers[-1]) + r"\s*(?:×|x\b|X\b|\\times|times\b|-?\s?fold)", text):
        raise Bad(f"{where} 문장은 {numbers[-1]} 을 배수로 적지 않았다")
    if m["sign"] and not re.search(r"(?<![\d%])(?<![\d%]\s)" + ("[-−–]" if m["sign"] != "+" else r"\+") + r"\s*" + re.escape(numbers[0]) + r"(?!\.?\d)", text):
        raise Bad(f"{where} 문장의 {numbers[0]} 에는 {m['sign']} 부호가 없다")
    if in_points(text, numbers[-1]) or "%p" in want + unit and re.search(_CHANGE + r"\d" + _BARE_POINTS, text) and re.search(r"\b(?:by|and|of)\s+" + re.escape(numbers[-1]) + r"(?!\.?\d)", text):
        # 원문이 포인트라고 적은 수를 % 로 옮기면 다른 뜻이 된다. 뒤 조건은 "by 2 points … and success by 3" 처럼 단위를 한 번만 적은 문장이다
        return re.sub(r"\s*(?:%p?|점|포인트)$", "", want) + "%p"
    if text.startswith("⟦표"):                                # 표의 행을 글로 옮긴 문장 — 원본 칸의 단위를 따르고, 칸을 못 정하면 수만 옮긴다
        bare = re.sub(r"\s*%p?$", "", want)
        found = row_cells(doc, sent, numbers[-1]) if doc else []
        sure = found and all(percent(i["text"], i, doc) or rates(i, doc) for i in found)
        return bare + ("%" if sure and "%" in want + unit and "%p" not in want + unit else "")
    if "%p" in want + unit:
        raise Bad(f"{where} 문장은 {numbers[-1]} 을 포인트로 적지 않았다")
    if "%" in want + unit and not re.search(r"(?i)(?<![\d.])" + re.escape(numbers[-1]) + _PERCENT, text):
        raise Bad(f"{where} 문장은 {numbers[-1]} 을 % 로 적지 않았다")
    return want


def to_points(text: str, number: str) -> str:
    """글 속의 "13.76%" 를 "13.76%p" 로."""
    num = re.search(r"\d[\d,]*(?:\.\d+)?", number)
    return re.sub(r"(?<![\d.])" + re.escape(num[0]) + r"\s*%(?!p)", num[0] + "%p", text) if num else text


def fill(doc: dict, text: str, audit: list) -> str:
    def one(m: re.Match) -> str:
        body = m[1].strip()
        s = re.fullmatch(r"S(\d+)\s*:\s*(.+)", body)
        if s:
            i, want = int(s[1]), s[2].strip()
            if not 1 <= i <= len(doc["sentences"]):
                raise Bad(f"없는 문장 {body}")
            sent = doc["sentences"][i - 1]
            want = quote(sent, want, (m[2] or "").strip(), f"S{i:04d}", doc, m.string[m.end():])
            audit.append({"slot": body, "value": want, "sentence": sent[:260]})
            return want
        d = re.fullmatch(CELL + r"\s*([-−/])\s*" + CELL, body)
        if d:
            a, ia = cell(doc, *d.group(1, 2, 3)); b, ib = cell(doc, *d.group(5, 6, 7))
            x, y = at.cell_number(a), at.cell_number(b)
            if x is None or y is None:
                raise Bad(f"계산할 수 없는 칸 {body}")
            if not comparable(a, ia, b, ib, doc):
                raise Bad(f"지표나 단위가 다른 칸끼리 계산했다 {body} ({ia['col']} / {ib['col']})")
            if d[4] == "/":
                if not y:
                    raise Bad(f"0 으로 나눔 {body}")
                out = f"{fmt(x / y, 1)}배"
            else:
                diff, n = x - y, max(decimals(a), decimals(b))
                out = f"{'+' if diff > 0 else '−' if diff < 0 else ''}{fmt(abs(diff), n)}" + ("%p" if percent(a, ia, doc) else "")
            audit.append({"slot": body, "value": out, "a": ia, "b": ib})
            return out
        told = re.fullmatch(CELL + r"\s*:\s*(.+)", body)
        if told:                                             # 값을 덧붙여 썼으면 칸 값과 같을 때만 받는다
            text, info = cell(doc, *told.groups()[:3])
            digits = [re.sub(r"[^\d.]", "", x) for x in (text, told[4])]
            single = len(text) <= 28 and re.fullmatch(r"[^\d]*\d[\d.,]*[^\d]*", text) and digits[0] == digits[1]     # 수가 하나뿐인 칸은 부호·단위까지 칸의 것으로 쓴다
            if not single and re.sub(r"[\s%]", "", text) != re.sub(r"[\s%]", "", told[4]):
                num = re.fullmatch(r"~?(\d[\d,]*(?:\.\d+)?)\s*%?", told[4])
                if at.cell_number(told[4]) is None or not num or not re.search(r"(?<![\d.])" + re.escape(num[1].replace(",", "")) + r"(?![\d.]*\d)", text.replace(",", "")):
                    raise Bad(f"칸 값은 {text[:60]!r} 인데 {told[4]!r} 라고 썼다")
                physical(told[4], m.string[m.end():], f"{info['col']} {info['row']} {text}", body)
                value = quote(text, re.sub(r"\s*%$", "", told[4]), "", body)
                if "%p" not in value and (re.search(re.escape(num[1]) + r"\s*%", text) or percent(text, info, doc)):
                    value += "%"
                audit.append({"slot": body, "value": value, **info})
                return value
            body = body.split(":")[0].strip()
        c = re.fullmatch(CELL, body)
        if not c:
            raise Bad(f"모르는 자리표 {{{body}}}")
        value, info = cell(doc, *c.groups())
        if len(value) > 28:
            raise Bad(f"{body} 는 글이 긴 칸이다({value[:50]!r}) — 쓰려는 수를 {{{body}:값}} 으로 적어라")
        physical("", (m[2] or "") + m.string[m.end():], f"{info['col']} {info['row']} {value} {doc['tables'][info['cell'].split('.')[0]]['caption']}", body)
        value = re.sub(r"\s*\([^)]*\)$", "", value) if re.match(r"[\d.]+\s*\(", value) else value
        if points(value, info, doc):
            value = value.replace("%", "").strip() + "%p"
        elif "%" not in value and percent(value, info, doc) and re.fullmatch(r"[+\-−]?[\d.]+(?:\s*[±–—-]\s*[\d.]+)?", value):
            value += "%"
        audit.append({"slot": body, "value": value, **info})
        return value
    def with_unit(m: re.Match) -> str:
        value, unit = one(m), m[2] or ""
        s = re.match(r"\s*S(\d+)", m[1])
        if s and doc["sentences"][int(s[1]) - 1].startswith("⟦표"):          # 단위는 quote 가 원본 칸을 보고 이미 정했다
            return value
        if not s and unit.strip() == "배":
            if value.endswith("배"):
                return value
            t = re.match(r"\s*" + CELL, m[1])
            if not (t and re.match(r"[\d.]", value) and "%" not in value and (re.search(r"[×xX]", value) or re.search(r"(?i)speed-?up|ratio|×", cell(doc, *t.groups())[1]["col"]))):
                raise Bad(f"{m[1]} 칸은 배수가 아니다")
            return re.sub(r"\s*[×xX]$", "", value) + "배"
        if not s:                                            # 표의 칸은 단위를 Python 이 안다 — 모델이 붙인 %(시간 2.0 뒤의 %)는 비율 표가 확실할 때만 받는다
            t = re.match(r"\s*" + CELL, m[1])
            rate = unit.strip() == "%" and not value.rstrip().endswith("%") and t and "/" not in m[1] and rates(cell(doc, *t.groups())[1], doc)
            return value + ("%" if rate and re.fullmatch(r"[\d.]+(?:\s*[±–—-]\s*[\d.]+)?", value) else "")
        return value + ("" if value.rstrip().endswith(("%", "%p", "배")) else unit)      # 모델이 자리표 뒤에 % 를 한 번 더 쓴 경우("59.33%%")
    out = re.sub(r"\{([^{}]+)\}(\s*(?:%p?|배(?!치|경|포|열|터|송|선)))?", with_unit, text)
    # 감소를 말하는 동사 앞의 음수 부호는 이중 부정이다 — "−62.2% 줄었다"
    return re.sub(r"(?<![\d%p])(?<![\d%p]\s)[-−](?=\d[\d.,]*\s*(?:%p?|배)?\s*(?:만큼\s*|정도\s*)?(?:줄|감소|단축|낮|떨어|하락|절감))", "", out)



def stray(doc: dict, text: str, also: str = "") -> list[str]:
    """자리표 밖에 직접 쓴 숫자. 원문에 같은 꼴로 나오는 이름(π0.5, N1.6, LIBERO-10)과 한 자리 정수는 봐준다."""
    source = " ".join([doc["title"], doc["abstract"], *doc["sentences"]])
    bare = SLOT.sub(" ", text)
    given = set(re.findall(r"\d[\d.]*", also.replace(",", "")))
    out = []
    for m in re.finditer(r"[A-Za-zπ_\-.]*\d[\d.,]*[A-Za-z]*(?:-\d+)?", bare):
        tok = m[0].strip(".,-")
        if re.fullmatch(r"\d", tok) or tok.replace(",", "") in given:
            continue
        if re.search(r"[A-Za-zπ]", tok) and tok in source:
            continue
        after, before = bare[m.end():m.end() + 2], bare[max(0, m.start() - 1):m.start()]
        if after.startswith("절") or (before == "=" and f"={tok}" in source):     # 절 번호, 이름 속 설정값(CF=22)
            continue
        lead = bare[max(0, m.start() - 24):m.start()].split()
        if lead and f"{lead[-1]} {tok}" in source and re.search(r"[A-Za-z]", lead[-1]):   # "RoboTwin 2.0", "GR00T N1.7"
            continue
        out.append(tok)
    return out


TEXTS = ("headline", "headline_result", "use", "testbed")


def resolve(doc: dict, card: dict, earlier: list[dict]) -> tuple[dict, list, list[str]]:
    audit, errors = [], []
    def bound(tok: str, src: str) -> bool:
        """자리표 없이 쓴 숫자라도 그 항목이 근거로 댄 문장(근거 칸이 없는 항목은 초록)에 같은 수가 있으면 {S번호:값} 과 같은 뜻이다 — 근거를 남기고 받는다."""
        places = [doc["sentences"][int(n) - 1] for n in re.findall(r"S(\d+)", src) if 1 <= int(n) <= len(doc["sentences"])] if src else [doc["abstract"] or ""]
        num = re.search(r"\d[\d,]*(?:\.\d+)?", tok)
        hit = next((x for x in places if num and re.search(r"(?<![\d.])" + re.escape(num[0].replace(",", "")) + r"(?![\d.]*\d)", x.replace(",", ""))), None)
        if hit:
            audit.append({"slot": "(파이썬이 묶음)", "value": tok, "sentence": hit[:260], "sentence_full": hit})
        return hit is not None
    def go(text: str, where: str, also: str = "", src: str = "") -> str:
        for tok in stray(doc, text, also):
            if not bound(tok, src):
                errors.append(f"{where}: 숫자 {tok!r} 를 자리표 없이 썼다")
            elif in_points(audit[-1]["sentence_full"], tok):
                text = to_points(text, tok)
        try:
            before = len(audit); out = fill(doc, text, audit)
            for a in audit[before:]:
                a["in"] = where; a["text_out"] = out
            return out
        except Bad as e:
            errors.append(f"{where}: {e}")
            return text
    out = json.loads(json.dumps(card))
    for k in TEXTS:
        out[k] = go(card[k], k)
    if not SLOT.search(card["headline_result"]) and not re.search(r"\d", card["headline_result"]):
        errors.append("headline_result: 자리표가 없다")
    def cited(src: str, where: str) -> None:
        refs = [(n, "") if n else ("", key_of(doc, t)) for n, t in re.findall(r"\bS(\d+)\b(?!\.)|((?:[A-Za-z]\w*\.)*[A-Za-z]*T\d+)", src)]
        if not refs or any((n and not 1 <= int(n) <= len(doc["sentences"])) or (t and t not in doc["tables"]) for n, t in refs):
            errors.append(f"{where}: 근거 번호 {src!r} 를 찾을 수 없다")
    out["steps"] = [go(x, f"steps[{i}]") for i, x in enumerate(card["steps"])]
    for k in ("problem", "approach"):
        out[k]["text"] = go(card[k]["text"], k, src=card[k]["source"]); cited(card[k]["source"], k)
    for i, x in enumerate(out["findings"]):
        x["text"] = go(x["text"], f"findings[{i}]", src=x["source"]); cited(x["source"], f"findings[{i}]")
    for k in ("setup", "caveats", "versus"):
        for i, x in enumerate(out[k]):
            cited(x["source"], f"{k}[{i}]")
    for i, x in enumerate(out["setup"]):
        x["value"] = go(x["value"], f"setup[{i}]", src=x["source"])
    for i, x in enumerate(out["caveats"]):
        x["text"] = go(x["text"], f"caveats[{i}]", src=x["source"])
    for i, x in enumerate(out["versus"]):
        x["what"] = go(x["what"], f"versus[{i}].what", src=x["source"]); x["diff"] = go(x["diff"], f"versus[{i}].diff", src=x["source"])
        if x["name"].casefold() not in " ".join(doc["sentences"]).casefold():
            errors.append(f"versus[{i}]: {x['name']!r} 가 원문에 없다")
    ids = {e["id"] for e in earlier}
    for i, x in enumerate(out["earlier"]):
        if x["id"] not in ids:
            errors.append(f"earlier[{i}]: 후보에 없는 논문 {x['id']}")
    for i, t in enumerate(out["tables"]):
        t["table"] = key_of(doc, t["table"])
        table = doc["tables"].get(t["table"])
        if table is None:
            errors.append(f"tables[{i}]: 없는 표 {t['table']}"); continue
        grid, start = table["grid"], table["header_rows"]
        bad = [r for r in t["rows"] if not start <= r < len(grid)] + [c for c in t["cols"] if not 0 <= c < len(grid[0])]
        if bad or len(t["better"]) != len(t["cols"]) or len(t["col_ko"]) != len(t["cols"]) or not set(t["own_rows"]) <= set(t["rows"]):
            errors.append(f"tables[{i}]: 행·열 번호 또는 better/col_ko 개수가 맞지 않다 {bad}"); continue
        t["read"] = go(t["read"], f"tables[{i}].read"); t["title"] = go(t["title"], f"tables[{i}].title", arxiv_text._clean(table["caption"]))
        t["where"], t["caption"] = table["id"], arxiv_text._clean(table["caption"])
        body = arxiv_text.read_table(table)
        by = {row.index: row for row in body}
        names = [c for c in t["cols"] if all(r in by and at.cell_number(by[r].cells[c]) is None and not re.search(r"\d\s*/\s*\d", by[r].cells[c]) for r in t["rows"])]
        if names and len(names) < len(t["cols"]):            # 행 이름 열을 값 열로 고른 것 — 이름은 왼쪽에 이미 있다
            left = [i2 for i2, c in enumerate(t["cols"]) if c not in names]
            for k in ("cols", "better", "col_ko"):
                t[k] = [t[k][i2] for i2 in left]
        if not t["rows"] or any(r not in by for r in t["rows"]):
            errors.append(f"tables[{i}]: 구획 이름 행을 골랐거나 행이 없다"); continue
        heads = by[t["rows"][0]].heads
        if any([by[r].heads[c] for c in t["cols"]] != [heads[c] for c in t["cols"]] for r in t["rows"]):
            errors.append(f"tables[{i}]: 열 이름이 서로 다른 묶음(parts)의 행을 한 표에 섞었다"); continue
        t["head"], t["n_rows"], t["n_cols"] = [heads[c] for c in t["cols"]], len(body), sum(1 for c in range(len(heads)) if any(at.cell_number(x.cells[c]) is not None for x in body))
        t["body"] = []
        for r in sorted(set(t["rows"])):                     # 순서는 원문대로
            row = by[r]
            name, extra = label_of(row.heads, row.cells)
            t["body"].append({"label": re.sub(r"\s*\[\d+(?:\s*,\s*\d+)*\]", "", name).strip() or name, "extra": extra, "block": row.block, "own": r in t["own_rows"], "cells": [row.cells[c] for c in t["cols"]]})
    return out, audit, errors


def shape(value, schema: dict, where: str = "카드") -> list[str]:
    """JSON 스키마 검사(이 카드에 쓰는 만큼만). 무료 Gemini 는 스키마를 강제하지 않아 목록 자리에 글을 넣기도 한다(2612.33834)."""
    if "enum" in schema:
        return [] if value in schema["enum"] else [f"{where}: {value!r} 는 {schema['enum']} 중 하나가 아니다"]
    kind = {"string": str, "integer": int, "array": list, "object": dict}[schema["type"]]
    if not isinstance(value, kind) or isinstance(value, bool):
        return [f"{where}: {schema['type']} 이어야 하는데 {type(value).__name__} 이다"]
    if kind is list:
        long = [f"{where}: {len(value)}개 — 최대 {schema['maxItems']}개"] if len(value) > schema.get("maxItems", 99) else []
        return long + [e for i, x in enumerate(value) for e in shape(x, schema["items"], f"{where}[{i}]")]
    if kind is dict:
        missing = [f"{where}: {k} 가 없다" for k in schema["required"] if k not in value]
        return missing + [e for k, sub in schema["properties"].items() if k in value for e in shape(value[k], sub, k if where == "카드" else f"{where}.{k}")]
    return []


LISTS = ("steps", "setup", "findings", "caveats", "versus", "earlier", "tables")


MAX_ROWS, MAX_COLS = 9, 8


def trim(doc: dict, card: dict) -> dict:
    """넘치는 표를 화면에 들어갈 크기로 줄인다. 이 논문의 행과 열마다 가장 좋은 행은 남긴다 — 빼면 지는 칸이 숨는다. 원래 고른 순서로 앞에서부터 채운다."""
    out = json.loads(json.dumps(card))
    for t in out["tables"] if isinstance(out.get("tables"), list) else []:
        if not (isinstance(t, dict) and all(isinstance(t.get(k), list) for k in ("rows", "cols", "better", "col_ko", "own_rows"))):
            continue
        for k in ("cols", "better", "col_ko"):
            t[k] = t[k][:MAX_COLS]
        table = doc["tables"].get(key_of(doc, str(t.get("table"))))
        if table is None or len(t["rows"]) <= MAX_ROWS:
            continue
        grid, keep = table["grid"], [r for r in t["rows"] if r in t["own_rows"]]
        for c, way in zip(t["cols"], t["better"]):
            cells = [(at.cell_number(grid[r][c]), r) for r in t["rows"] if isinstance(r, int) and r < len(grid) and isinstance(c, int) and c < len(grid[0])]
            cells = [x for x in cells if x[0] is not None]
            if cells and way != "none":
                keep.append((max if way == "high" else min)(cells)[1])
        keep = list(dict.fromkeys(keep))
        keep += [r for r in t["rows"] if r not in keep][:max(0, MAX_ROWS - len(keep))]
        t["rows"] = [r for r in t["rows"] if r in keep]
        t["own_rows"] = [r for r in t["own_rows"] if r in keep]
    return out


def prune(card: dict, errors: list[str], tables: dict) -> tuple[dict, list[str], list[str]]:
    """끝까지 규칙에 어긋난 항목만 뺀다 — (남은 카드, 뺀 항목, 카드를 통째로 못 쓰게 하는 오류). 한 줄 때문에 논문 한 편을 잃지 않게 한다."""
    drop: dict[str, set[int]] = {}
    fatal = []
    for e in errors:
        m = re.match(r"(\w+)\[(\d+)\]", e)
        if m and m[1] in LISTS:
            drop.setdefault(m[1], set()).add(int(m[2]))
        else:
            fatal.append(e)
    out = json.loads(json.dumps(card))
    for k, idx in drop.items():
        out[k] = [x for i, x in enumerate(out[k]) if i not in idx]
    if tables and not out["tables"]:                    # 원문에 수치 표가 없는 논문(그림으로만 보고한 2612.33811)은 표 없이 간다
        fatal.append("tables: 쓸 수 있는 표가 없다")
    if not out["findings"]:
        fatal.append("findings: 남은 항목이 없다")
    return out, sorted(f"{k}[{i}]" for k, idx in drop.items() for i in idx), fatal


# ── 문제·방법·평가 ─────────────────────────────────────────────────────────────────────
POINT = obj(point=S, why=S, source=S)
REVIEW = obj(problem=arr(S, 4), problem_source=S, method=arr(obj(name=S, text=S), 4), method_source=S, good=arr(POINT, 3), unsure=arr(POINT, 3), verdict=S,
             figure=obj(id=S, text=S))


def resolve_review(doc: dict, raw: dict, figures: list[dict]) -> tuple[dict, list, list[str]]:
    errors, audit = shape(raw, REVIEW), []
    if errors:
        return raw, audit, errors

    def go(text: str, where: str, src: str) -> str:
        places = [doc["sentences"][int(n) - 1] for n in re.findall(r"S(\d+)", src) if 1 <= int(n) <= len(doc["sentences"])]
        for tok in stray(doc, text):
            num = re.search(r"\d[\d,]*(?:\.\d+)?", tok)
            hit = next((x for x in places if num and re.search(r"(?<![\d.])" + re.escape(num[0].replace(",", "")) + r"(?![\d.]*\d)", x.replace(",", ""))), None)
            if hit:
                audit.append({"slot": "(파이썬이 묶음)", "value": tok, "sentence": hit[:260]})
                if in_points(hit, tok):
                    text = to_points(text, tok)
            else:
                errors.append(f"{where}: 숫자 {tok} 를 자리표 없이 썼고 근거 문장에도 없다")
        try:
            return fill(doc, text, audit)
        except Bad as exc:
            errors.append(f"{where}: {exc}")
            return text

    def cited(src: str, where: str) -> None:
        ok = [n for n in re.findall(r"S(\d+)", src) if 1 <= int(n) <= len(doc["sentences"])] or [t for t in re.findall(r"[A-Za-z0-9.]*T\d+", src) if key_of(doc, t) in doc["tables"]]
        if not ok:
            errors.append(f"{where}: 근거 {src!r} 가 원문에 없다")

    ps, ms = raw["problem_source"], raw["method_source"]
    cited(ps, "problem"); cited(ms, "method")
    out = {"problem": [go(x, "problem", ps) for x in raw["problem"]], "problem_source": ps, "method_source": ms,
           "method": [{"name": m["name"], "text": go(m["text"], f"method[{i}]", ms)} for i, m in enumerate(raw["method"])]}
    for k in ("good", "unsure"):
        out[k] = []
        for i, x in enumerate(raw[k]):
            cited(x["source"], f"{k}[{i}]")
            if re.search(r"다\.?$", x["point"].strip()):
                errors.append(f"{k}[{i}]: point 를 명사형으로 끝낸다 — {x['point']}")
            out[k].append({"point": go(x["point"], f"{k}[{i}]", x["source"]), "why": go(x["why"], f"{k}[{i}]", x["source"]), "source": x["source"]})
        if len(raw[k]) < 2:
            errors.append(f"{k}: 2개 이상")
    out["verdict"] = go(raw["verdict"], "verdict", " ".join(x["source"] for x in raw["good"] + raw["unsure"]) + ps + ms)
    pick = next((f for f in figures if f["id"] == raw["figure"]["id"]), None)
    text = raw["figure"]["text"].strip()
    if raw["figure"]["id"] and not pick:
        errors.append(f"figure: 목록에 없는 그림 {raw['figure']['id']!r}")
    if pick and stray(doc, text, pick["caption"]):
        errors.append(f"figure: 그림 설명에 caption 에 없는 숫자 {stray(doc, text, pick['caption'])}")
        text = ""
    out["figure"] = {**pick, "text": text} if pick else None
    return out, audit, errors


def prune_review(out: dict, errors: list[str]) -> dict | None:
    """어긋난 좋은 점·애매한 점만 뺀다. 문제·방법·총평이 어긋났거나 한쪽 평가가 비면 평가를 통째로 싣지 않는다."""
    drop: dict[str, set[int]] = {}
    for err in errors:
        m = re.match(r"(good|unsure)\[(\d+)\]", err)
        if m:
            if "명사형" not in err:                     # 말끝 하나로 근거 있는 평가를 버리지 않는다
                drop.setdefault(m[1], set()).add(int(m[2]))
        elif not re.match(r"(figure|good|unsure):", err):
            return None
    out = {**out, **{k: [x for i, x in enumerate(out[k]) if i not in drop.get(k, set())] for k in ("good", "unsure")}}
    return out if out["good"] and out["unsure"] else None


# ── 근거 위치·표기 ─────────────────────────────────────────────────────────────────────
def table_no(where: str) -> str:
    m = re.search(r"T(\d+)$", where)
    return ("부록 " if where.startswith("A") else "") + f"표 {m[1] if m else where}"


def section_of(doc: dict, src: str) -> str:
    """근거 S번호·표 번호 → "5.2절"·"표 1". 절 제목 줄("5.2 Results", "IV-B Setup")을 거꾸로 찾는다."""
    out: list[str] = []
    for n, t in re.findall(r"\bS(\d+)\b(?!\.)|((?:[A-Za-z]\w*\.)*[A-Za-z]*T\d+)", src):
        if t:
            table = doc["tables"].get(key_of(doc, t))
            if table is None:
                continue
            label = table_no(table["id"])
        elif doc.get("plain"):
            if "sections" not in doc:
                doc["sections"] = plain_sections(doc["sentences"])
            sec = doc["sections"][min(int(n), len(doc["sections"])) - 1]
            if not sec:
                continue
            label = f"{sec}절"
        else:
            label = "초록"
            for k in range(min(int(n), len(doc["sentences"])) - 1, -1, -1):
                sent = doc["sentences"][k]
                h = re.match(r"^(\d{1,2}(?:\.\d+)*|[A-Z](?:\.\d+)+|(?:VIII|VII|VI|IV|IX|III|II|I|V|X)(?:-[A-Z])?)\s+[A-Z][a-z]", sent)
                if h and not sent.startswith("I "):
                    # 절 제목이 첫 문장과 붙어 나온다("5.2 Main Results 5.2.1 Comparison …") — 안쪽 번호가 있으면 그것을 쓴다
                    inner = [x for x in re.findall(r"\b(\d+(?:\.\d+){1,3}|[A-Z](?:\.\d+)+)\s+[A-Z]", sent[:160]) if x.startswith(h[1])]
                    sec = inner[-1] if inner else h[1]
                    label = ("부록 " if re.match(r"[A-Z]\.", sec) else "") + f"{sec}절"
                    break
        if label not in out:
            out.append(label)
    return ", ".join(out[:2])


def tidy(text: str) -> str:
    """모델 문장의 자잘한 표기: "+11%p 높다" → "11%p 높다"(방향은 뒷말이 말한다), "56.44%으로" → "56.44%로", "6/10 (60)" → "6/10"."""
    text = re.sub(r"(?<![\w.])\+(\d[\d.]*(?:%p|%|점)?)(?=\s*(?:높|낮|많|적|크|작|올|오[르른]|늘|줄|회복|상승|개선|향상|되찾|뛰))", r"\1", text)
    text = re.sub(r"%p\s*(?:퍼센트\s*)?(?:포인트|점)", "%p", text.replace("%으로", "%로"))
    text = re.sub(r"(%p?)\s?\(%p?\)", r"\1", text)          # 채운 값에 이미 단위가 있는데 모델이 "(%)" 를 또 붙인다(2612.33834: "14.38%(%)")
    return re.sub(r"(\d+/\d+) \(\d+\)", r"\1", text)


_VERBATIM = {"body", "head", "caption", "where", "id", "title_en", "source", "table"}        # 원문 표의 칸은 손대지 않는다


def polish(value, doc: dict):
    """문장만 다듬고, 근거 번호 옆에 사람이 찾아갈 절·표 이름을 붙인다. 원문을 다시 열지 않고도 메일을 그릴 수 있게 한다."""
    if isinstance(value, dict):
        out = {k: v if k in _VERBATIM else polish(v, doc) for k, v in value.items()}
        for k in [k for k in value if k == "source" or k.endswith("_source")]:
            out["cite" if k == "source" else k.replace("_source", "_cite")] = section_of(doc, value[k])
        return out
    if isinstance(value, list):
        return [polish(x, doc) for x in value]
    return tidy(value) if isinstance(value, str) else value


# ── 한 편 ─────────────────────────────────────────────────────────────────────────────
_CARD_FOR_REVIEW = ("short_name", "kind", "headline", "problem", "approach", "steps", "setup", "headline_result", "findings", "caveats", "versus", "use")


def make_card(doc: dict, earlier: list[dict], deadline: float) -> tuple[dict | None, dict]:
    def check(raw: dict):
        raw = trim(doc, raw)
        wrong = shape(raw, LOOSE)
        return (raw, [], True, wrong) if wrong else (*resolve(doc, raw, earlier)[:2], False, resolve(doc, raw, earlier)[2])
    raw_card, (out, audit, misshapen, errors) = ask_twice(prompt("card"), json.loads(payload(doc, earlier)), SCHEMA, check, deadline)
    log = {"errors": errors, "numbers": len(audit), "raw": raw_card, "earlier": earlier}
    if misshapen:
        return None, log
    if errors:
        out, log["pruned"], fatal = prune(out, errors, doc["tables"])
        # 한 구절짜리 항목(활용 의견 등)의 오류로 표까지 버리지 않는다 — 메일에 싣지 않는 칸은 비운다
        fatal = [x for x in fatal if not re.match(r"(use|headline_result|testbed):", x)]
        for k in ("use", "headline_result", "testbed"):
            if any(x.startswith(k + ":") for x in errors):
                out[k] = ""
        if fatal:
            return None, {**log, "fatal": fatal}
    known = {x["id"]: x for x in earlier}
    for x in out["earlier"]:
        x.update({k: known[x["id"]][k] for k in ("title", "sent")})
    return out, log


def make_review(doc: dict, card: dict, figures: list[dict], deadline: float) -> tuple[dict | None, dict]:
    data = {**json.loads(payload(doc, [])), "figures": [{"id": f["id"], "caption": f["caption"], "text_heavy": f["text_heavy"]} for f in figures], "card": {k: card[k] for k in _CARD_FOR_REVIEW}}

    def check(raw: dict):
        return resolve_review(doc, raw, figures)
    raw, (out, audit, errors) = ask_twice(prompt("review"), data, REVIEW, check, deadline)
    if shape(raw, REVIEW):
        return None, {"errors": errors}
    return prune_review(out, errors), {"errors": errors, "numbers": len(audit), "raw": raw}


# ── 오늘의 요점 ───────────────────────────────────────────────────────────────────────
LEAD = obj(headline=S, lines=arr(obj(point=S, text=S, papers=arr({"type": "integer"}, 3)), 3))
_NUM = re.compile(r"(?<![A-Za-zπ\d.\-_])[+\-−]?(?:\d[\d,]*(?:\.\d+)?|\.\d+)")
_COUNTER = r"\s?(?:개|번|가지|과제|편|명|대(?!비)|종|차례|단계|프레임|시드|태스크|회|곳|쌍|층)"
_KO_DIGIT = dict(zip("123456789", (r"한|하나", r"두|둘", r"세|셋", r"네|넷", "다섯", "여섯", "일곱", "여덟", "아홉")))


def quantities(text: str) -> list[tuple[str, str, str, str]]:
    """(부호, 수, 단위 %·%p·배, 바로 뒤의 글). 범위와 ± 의 앞 수는 뒤 수의 단위를 이어받는다 — "8.75–9.06%" 의 8.75 도 % 다."""
    text = re.sub(r"(?<=\d)(\s*%p?)?\s*[-–—~±→]\s*(?=\d)", r"\1 ~ ", text)
    text = re.sub(r"(?<=[A-Za-z])(?=\d[\d.]*\s*%)", " ", text)              # "SR99.5%" — 이름 속 숫자가 아니라 값이다
    found = [(m, re.match(r"\s*(%p|%|배|초(?![기점반록과])|ms\b|분(?![의류석포할야리산기해])|시간|Hz\b|J\b|GB\b|MB\b)?", text[m.end():])) for m in _NUM.finditer(text)]
    out: list[tuple[str, str, str, str]] = []
    for i in range(len(found) - 1, -1, -1):
        m, unit = found[i]
        u = unit[1] or ""
        if not u and out and text[m.end():].startswith(" ~ "):
            u = out[-1][2]
        sign = m[0][0].replace("-", "−") if m[0][0] in "+-−" else ""
        n = m[0].lstrip("+-−").replace(",", "")
        out.append((sign, "0" + n if n.startswith(".") else n, u, text[m.end():m.end() + 6]))
    return out[::-1]


def ungrounded(text: str, card: str, papers: int = 0) -> list[str]:
    """요점의 숫자 가운데 카드에 같은 부호·단위로 없는 것. 부호나 단위를 생략하는 것은 되지만 새로 붙이거나 바꾸는 것은 안 된다."""
    have, out = quantities(card), []
    for sign, n, unit, after in quantities(text):
        if any(n == b and sign in ("", a) and unit in ("", u) for a, b, u, _ in have):
            continue
        # "여섯 과제" 를 "6개 과제" 로 옮긴 것과 "논문 2편" 만 봐준다
        if not sign and not unit and n in _KO_DIGIT and (after.startswith("편") and int(n) == papers or re.match(_COUNTER, after) and re.search(rf"(?<![가-힣])(?:{_KO_DIGIT[n]}){_COUNTER}", card)):
            continue
        out.append(sign + n + unit)
    return out


def lead_view(n: int, c: dict) -> dict:
    return {"n": n, "name": c["short_name"], "kind": c["kind"], "headline": c["headline"], "problem": c["problem"]["text"], "approach": c["approach"]["text"],
            "testbed": c["testbed"], "headline_result": c["headline_result"], "table_reads": [t["read"] for t in c["tables"]],
            "findings": [x["text"] for x in c["findings"]], "caveats": [x["text"] for x in c["caveats"]]}


def check_lead(out: dict, views: dict[int, dict]) -> list[str]:
    """요점의 숫자는 그 줄이 부른 논문의 카드에 있는 것만 통과한다."""
    errors = shape(out, LEAD)
    if errors:
        return errors
    want = min(3, len(views))
    if len(out["lines"]) != 3 and len(out["lines"]) != want:
        errors.append(f"{len(out['lines'])}줄이다 — 정확히 {want}줄")
    for i, x in enumerate(out["lines"]):
        if not x["papers"] or any(p not in views for p in x["papers"]):
            errors.append(f"lines[{i}]: 논문 번호 {x['papers']}")
            continue
        for v in ungrounded(f"{x['point']} {x['text']}", json.dumps([{k: v for k, v in views[p].items() if k != "n"} for p in x["papers"]], ensure_ascii=False), len(x["papers"])):
            errors.append(f"lines[{i}]: 숫자 {v} 가 논문 {x['papers']} 의 카드에 그 부호·단위로 없다")
        if re.search(r"(제안|소개|발표|공개)했다|(나왔|등장했)다|다룬다", x["point"]):
            errors.append(f"lines[{i}]: 결론이 아니라 소개다 — {x['point']}")
    if _NUM.search(out["headline"]):
        errors.append("headline: 숫자를 빼라")
    return errors


def make_lead(cards: dict[int, dict], deadline: float) -> dict | None:
    views = {n: lead_view(n, c) for n, c in cards.items()}
    raw, (errors,) = ask_twice(prompt("lead"), {"cards": list(views.values())}, LEAD, lambda out: (check_lead(out, views),), deadline)
    if shape(raw, LEAD):
        return None
    bad = {int(m[1]) for m in (re.match(r"lines\[(\d+)\]", x) for x in errors) if m}
    lines = [x for i, x in enumerate(raw["lines"]) if i not in bad]
    return {"headline": "" if _NUM.search(raw["headline"]) else raw["headline"], "lines": [{**x, "point": tidy(x["point"]), "text": tidy(x["text"])} for x in lines]} if lines else None
