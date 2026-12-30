"""⑨ 배달 — 새 메일 양식(2026-12-23 사용자 확정): 연구 동향 → 오늘의 요점 → 논문마다 그림·문제·방법·시험 조건·결과 표·비교·에이전트의 평가.

- 사용자가 정한 모양: 띠·둥근 모서리 없음, 구역은 모두 같은 연회색, 평가만 진회색, 표는 이 논문의 행만 칠함, 동향에서 달라진 문장만 굵게.
- 켜는 곳: `<data>/mail_brief/config.json` 의 `profiles`. 없으면 아무 일도 하지 않고 옛 양식이 나간다. 만들다 실패해도 옛 양식이 나간다(규칙 6).
- 자료를 만드는 것(`build` — 모델·네트워크)과 그리는 것(`render` — 결정적)을 가른다. 수신자마다 다른 것은 반응 버튼 주소뿐이라 만들기는 한 번이다.
- Gmail 은 약 102 KB 에서 본문을 자른다. `render` 가 크기를 재고 넘치면 덜 중요한 것부터 뺀다(`LEVELS`).
"""
from __future__ import annotations

import html as _html
import json
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import closing
from pathlib import Path

import arxiv_tables as at
import brief_cards as C

BUILD_BUDGET_S = 1200               # 논문 5편을 셋씩 — 보통 4분 안팎. 넘으면 된 것까지만 싣는다
WORKERS = 3
REVIEW_RESERVE_S = 180              # PDF 에서 그림 자리를 찾느라 평가를 못 쓰면 카드까지 잃는다
FINISH_RESERVE_S = 15               # 그림에 남은 시간을 다 쓰면 다 만든 카드가 마감에 못 들어온다(Codex 검토 2026-12-29)
LEAD_RESERVE_S = 120                # 논문 카드에 다 쓰지 않고 '오늘의 요점' 몫으로 남기는 시간
SCREEN_HEIGHT = 900                 # 그림 한 장이 차지하는 높이의 상한(px)
SIZE_LIMIT = 99_000                 # Gmail 잘림(약 102 KB) 아래로 여유를 둔다
_ARXIV_GAP_S = 3.0


def default_base() -> Path:
    import storage
    return storage.DATA_DIR / "mail_brief"


def load_config(base: Path) -> dict | None:
    """설정이 없거나 모양이 틀리면 None — 옛 양식으로 나간다."""
    try:
        cfg = json.loads((base / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict) or cfg.get("enabled") is not True or not isinstance(cfg.get("profiles"), list):
        return None
    if cfg.get("figures", "cc") not in ("all", "cc", "none"):
        return None
    return cfg


def enabled(profile_id: str, base: Path | None = None) -> bool:
    cfg = load_config(base or default_base())
    return bool(cfg) and profile_id in cfg["profiles"]


# ── 만들기 ────────────────────────────────────────────────────────────────────────────
def _shareable(license_text: str) -> bool:
    """변경·재배포를 허락하는 CC 표기만. 확인하지 못한 것은 아니라고 본다."""
    return bool(re.match(r"(?i)CC\s?(?:BY|0|Zero)", license_text)) and "-ND" not in license_text.upper()


class _Gate:
    """arXiv 요청 사이를 띄운다 — 논문 여러 편을 함께 만들어도 받기는 하나씩."""
    def __init__(self) -> None:
        self.lock, self.last = threading.Lock(), 0.0

    def __enter__(self) -> None:
        self.lock.acquire()
        time.sleep(max(0.0, _ARXIV_GAP_S - (time.monotonic() - self.last)))

    def __exit__(self, *exc) -> None:
        self.last = time.monotonic()
        self.lock.release()


def _stored(db: Path, aid: str) -> tuple[str, Path | None]:
    """③ 이 받아 둔 (본문 글, PDF). 없으면 빈 글과 None."""
    try:
        with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as con, con:
            row = con.execute("select text_path, pdf_path from papers where arxiv_id=?", (aid,)).fetchone() or ("", "")
        pdf = Path(row[1]) if row[1] else None
        return Path(row[0]).read_text(encoding="utf-8") if row[0] else "", pdf if pdf and pdf.is_file() else None
    except (OSError, ValueError, sqlite3.Error):
        return "", None


def _pdf_spots(pdf: Path | None, aid: str, deadline: float) -> dict[str, dict]:
    """PDF 의 그림 자리(그림만 또는 그 쪽 전체). PDF 를 못 열면 빈 목록 — 그림은 링크로 간다."""
    left = min(60.0, deadline - time.monotonic() - REVIEW_RESERVE_S)
    if pdf is None or left < 5:
        return {}
    try:
        import pdf_figures
        return pdf_figures.locate(pdf, left)
    except Exception as error:  # noqa: BLE001 — 샌드박스가 없거나 깨진 PDF 여도 글은 나간다
        print(f"  [새 양식] {aid} PDF 그림 자리 못 찾음(링크로): {type(error).__name__}")
        return {}


def _one(db: Path, base: Path, profile_id: str, paper: dict, day: str, figures: str, gate: _Gate, deadline: float) -> dict | None:
    import brief_figures as F
    aid = str(paper.get("arxiv_id") or "")
    arxiv = bool(re.fullmatch(r"\d{4}\.\d{4,5}", aid))
    if not arxiv and not re.fullmatch(r"pdf-[0-9a-f]{6,40}", aid):      # 초록만 있는 논문은 읽을 본문이 없다 — 간이 카드(`_bare`)로 간다
        return None
    store = base / "papers" / profile_id / f"{aid}.json"
    try:
        saved = json.loads(store.read_text(encoding="utf-8"))
        if saved.get("version") == C.VERSION and saved.get("figures") == figures:
            return saved
    except (OSError, ValueError):
        pass
    page, doc, text, pdf = "", None, "", None
    if arxiv:
        try:
            with gate:
                if time.monotonic() >= deadline:             # 기다리는 사이 마감이 지났으면 새로 시작하지 않는다
                    raise C.OutOfTime("마감")
                page = F.page(aid)
            doc = C.load(aid, paper.get("title") or "", paper.get("abstract") or "", page)
        except C.OutOfTime:
            raise
        except Exception as error:  # noqa: BLE001 — HTML 판이 없는 arXiv 논문도 있다. 받아 둔 본문 글로 읽는다
            print(f"  [새 양식] {aid} HTML 못 받음(저장된 본문으로): {type(error).__name__}")
    if doc is None or len(doc["sentences"]) < 40:            # 학술지 논문은 처음부터 이 길이다(2026-12-29: 다섯 편 중 한 편만 옛 카드로 나갔다)
        page, (text, pdf) = "", _stored(db, aid)
        doc = C.load_text(aid, paper.get("title") or "", paper.get("abstract") or "", text)
    if len(doc["sentences"]) < 40:
        raise ValueError("본문이 짧다")
    card, log = C.make_card(doc, C.earlier_papers(db, aid, doc["title"], doc["abstract"], profile_id, day), deadline)
    if card is None:
        print(f"  [새 양식] {aid} 카드 못 만듦: {' / '.join(map(str, log.get('fatal') or log['errors']))[:200]}")
        return None
    catalogue = [] if figures == "none" else F.catalogue(page) if page else C.text_figures(text)
    spots = _pdf_spots(pdf, aid, deadline) if catalogue and not page and figures == "all" else {}
    clean = {n for n, s in spots.items() if not s["whole"]}  # 그림만 자를 수 있는 것이 있으면 그 안에서 고르고, 없으면 쪽 전체를 줄여 싣는다
    catalogue = [f for f in catalogue if f["number"] in clean] or [f for f in catalogue if f["number"] in spots] or catalogue
    # 글자를 SVG 로 얹은 그림은 글이 겹쳐 보인다. 피하라고 적어 줘도 모델이 골랐다(2612.33811 그림 1, 2026-12-23) — 모델에게 보여 주지 않는다.
    # 그런 그림뿐인 논문은 그림 없이 간다: 2612.33911 그림 1 은 arXiv 변환이 글자 자리를 잃어 마름모 속 글이 밖으로 나왔다(글꼴을 바꿔도 같음)
    catalogue = [f for f in catalogue if not f["text_heavy"]]
    review, review_log = C.make_review(doc, card, catalogue, deadline)
    licence, figure = F.license_of(page) if page else "", None
    pick = (review or {}).pop("figure", None)
    if pick and pick["number"] in spots and (left := deadline - time.monotonic() - FINISH_RESERVE_S) >= 5:
        try:
            import pdf_figures
            shot = pdf_figures.capture(pdf, spots[pick["number"]], base / "img" / f"{aid}_{pick['id']}.jpg", min(60.0, left))
            figure = {**shot, "number": pick["number"], "text": pick["text"], "id": pick["id"]}
        except Exception as error:  # noqa: BLE001
            print(f"  [새 양식] {aid} PDF 그림 {pick['id']} 실패(링크로): {type(error).__name__}")
    if pick and page and (figures == "all" or _shareable(licence)):
        try:
            with gate:
                left = deadline - time.monotonic() - FINISH_RESERVE_S
                if left < 5:
                    raise C.OutOfTime("마감")
                shot = F.capture(aid, page, pick["id"], base / "img" / f"{aid}_{pick['id']}.jpg", min(90.0, left))
            figure = {**shot, "number": pick["number"], "text": pick["text"], "id": pick["id"]}
        except Exception as error:  # noqa: BLE001 — 그림이 없어도 글은 나간다
            print(f"  [새 양식] {aid} 그림 {pick['id']} 실패(그림 없이): {type(error).__name__}")
    if pick and not figure:
        figure = {"id": pick["id"], "number": pick["number"], "text": pick["text"], "file": None}
    out = {"version": C.VERSION, "figures": figures, "id": aid, "plain": not page, "title": doc["title"], "license": licence, "card": C.polish(card, doc),
           "review": C.polish(review, doc) if review else None, "figure": figure, "log": {"card": log, "review": review_log}}
    if review:                                              # 평가까지 된 것만 다시 쓴다 — 반쪽은 다음 실행이 새로 만든다
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


def build(db: Path, profile_id: str, papers: list[dict], day: str, base: Path | None = None, figures: str | None = None, budget_s: float = BUILD_BUDGET_S) -> dict | None:
    """그날 메일의 새 양식 자료. 한 편도 못 만들면 None(옛 양식). 모델과 네트워크를 쓴다 — 이벤트 루프 밖(스레드)에서 부른다."""
    base = base or default_base()
    figures = figures or (load_config(base) or {}).get("figures", "cc")
    deadline, gate = time.monotonic() + budget_s, _Gate()
    cards_by = deadline - min(LEAD_RESERVE_S, budget_s / 5)

    def job(paper: dict) -> dict | None:
        try:
            return _one(db, base, profile_id, paper, day, figures, gate, cards_by)
        except Exception as error:  # noqa: BLE001 — 한 편의 실패는 그 편만 간이 카드로
            print(f"  [새 양식] {paper.get('arxiv_id')} 실패(간이 카드로): {type(error).__name__}")
            return None
    # 마감이 되면 끝난 것만 갖고 나간다. `with` 로 묶으면 도는 작업이 끝날 때까지 기다려 발송이 밀린다(Codex 검토 2026-12-23). 남은 작업은
    # 저마다 가진 시간 상한(모델 호출·받기·캡처)에서 끝나고, 그 결과는 쓰지 않는다.
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    jobs = [pool.submit(job, p) for p in papers]
    done, late = wait(jobs, timeout=max(0.0, cards_by - time.monotonic()))
    pool.shutdown(wait=False, cancel_futures=True)
    if late:
        print(f"  [새 양식] 마감에 못 끝낸 논문 {len(late)}편(간이 카드로)")
    entries = {n: j.result() for n, j in enumerate(jobs, 1) if j in done and j.result()}
    if not entries:
        return None
    lead = None
    try:
        lead = C.make_lead({n: x["card"] for n, x in entries.items()}, deadline)
    except Exception as error:  # noqa: BLE001
        print(f"  [새 양식] 오늘의 요점 실패(생략): {type(error).__name__}")
    with closing(sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)) as con, con:
        for x in entries.values():
            row = con.execute("select tier, url from code_ladder where arxiv_id=?", (x["id"],)).fetchone()
            x["code"] = list(row) if row else None
    print(f"  [새 양식] {len(entries)}/{len(papers)}편, 그림 {sum(1 for x in entries.values() if (x['figure'] or {}).get('file'))}장")
    return {"entries": entries, "lead": lead, "day": day, "image_dir": str(base / "img")}


# ── 그리기 ────────────────────────────────────────────────────────────────────────────
INK, SUB, ACC = "#17212B", "#51606E", "#1B5E9E"
BG, NAVY, SKY, GRAY, DARK, ROW, RULE, EDGE = "#E3E8ED", "#1D3F63", "#D6E6F5", "#F0F2F4", "#434A52", "#D9E9F8", "#D3D9DF", "#B9C7D4"
GOOD, WEAK, SUM, SOFT, DIM, SPLIT = "#9FE0B6", "#FFCF7A", "#A9D3FA", "#E4E8EC", "#B4BCC5", "#68717B"      # 진회색 위 글자색과 가르는 선(대비 4.7 이상)
FONT = "font-family:Pretendard,'Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;"
SMALL_TABLE = 20                    # 두 번째 표는 칸이 이보다 적을 때만
# 크기가 넘칠 때 단계마다 빼는 것. 표 하나·문제·방법·평가는 끝까지 남긴다
LEVELS = ({"tables": 2, "findings": 3, "versus": 3, "earlier": 2}, {"tables": 1, "findings": 2, "versus": 3, "earlier": 2},
          {"tables": 1, "findings": 2, "versus": 2, "earlier": 1}, {"tables": 1, "findings": 1, "versus": 1, "earlier": 1, "notes": False})


def e(text) -> str:
    """메일에 싣는 글. 표 이름에 남은 LaTeX 첨자("LightMem{}_{\\text{ICLR}}")와 백틱은 읽는 글로 바꾼다."""
    text = re.sub(r"(?:\{\})?[_^]\{\\(?:text|textrm|mathrm|textbf)\{([^{}]*)\}\}", r" (\1)", str(text)).replace("`", "")
    return _html.escape(text, quote=True)


def url_attr(url: str) -> str:
    """주소는 글처럼 다듬지 않는다 — 백틱 하나만 빠져도 다른 주소다."""
    return _html.escape(str(url), quote=True)


def _md(day: str) -> str:
    return day[5:].replace("-", "/")


def _cite(text: str) -> str:
    return f" ({e(text)})" if text else ""


def _ul(items: list[str]) -> str:
    return items[0] if len(items) == 1 else '<ul style="margin:0;padding-left:20px;">' + "".join(f'<li style="margin:0 0 4px;">{x}</li>' for x in items) + "</ul>"


def _box(label: str, body: str) -> str:
    return f'<div style="background:{GRAY};padding:14px 18px 16px;margin:14px 0 0;"><b style="font-size:20px;">{e(label)}</b>{body}</div>'


def _num(text: str) -> float | None:
    return at.cell_number(text)


def _clean_label(text: str, own: bool, short: str) -> str:
    """행 이름에서 인용 표시를 떼고, "Ours" 는 이 논문의 이름으로 바꾼다."""
    text = re.sub(r"\s*\((?:[A-Z][^()]*?et al\.?,? ?\d{4}[a-z]?|Community, \d{4})\)|\s*\[\s*\d+(?:\s*,\s*\d+)*\s*\]", "", text).strip()
    return re.sub(r"^(?:\+\s*)?ours\b", lambda _m: short, text, flags=re.I) if own else text


def _way(t: dict, j: int, block: str) -> str:
    """좋은 방향. 구획 이름에 화살표가 있으면 그것이 이긴다 — "Success (%) ↑" 와 "Never lifted ↓" 가 한 표에 있다(2612.34118 표 1)."""
    if t["better"][j] == "none":                             # 시행 횟수처럼 견줄 값이 아닌 열은 구획 화살표를 따르지 않는다
        return "none"
    return "high" if "↑" in block else "low" if "↓" in block else t["better"][j]


def best_cells(t: dict) -> set[tuple[int, int]]:
    """굵게 할 칸 (행, 열). 무엇끼리 견주는 표인지에 따라 다르다.
    - 방법이 행이면 열마다, 방법이 열이면(2612.30380 표 14) 행마다 가장 좋은 값이다 — 거꾸로 하면 과제끼리 견준 꼴이 된다.
    - 같은 방법이 여러 구획에 되풀이되면 구획은 시험 조건이라 구획 안에서만 견주고, 방법 갈래 이름(VLAs/VLMs)이면 전체에서 견준다."""
    n, body = len(t["head"]), t["body"]
    if t.get("compare") == "cols":
        lines = [[(i, j) for j in range(n) if t["better"][j] != "none"] for i in range(len(body))]
    else:
        labels: dict[str, set[str]] = {}
        for r in body:
            labels.setdefault(r["label"] + r["extra"], set()).add(r["block"])
        split = any(len(b) > 1 for b in labels.values()) or any(re.search("[↑↓]", r["block"]) for r in body)
        groups = list(dict.fromkeys(r["block"] for r in body)) if split else [None]
        lines = [[(i, j) for i, r in enumerate(body) if g is None or r["block"] == g] for g in groups for j in range(n)]
    out: set[tuple[int, int]] = set()
    for line in lines:
        vals = [(_num(body[i]["cells"][j]), i, j) for i, j in line if _num(body[i]["cells"][j]) is not None]
        side = _way(t, vals[0][2], body[vals[0][1]]["block"]) if len(vals) > 1 else "none"
        if side == "none":
            continue
        top = (max if side == "high" else min)(v for v, _, _ in vals)
        hit = {(i, j) for v, i, j in vals if v == top}
        out |= hit if len(hit) < len(vals) else set()
    return out


def _table(t: dict, short: str) -> str:
    """원문 표 발췌. 줄무늬 없이 선만 긋고, 이 논문의 행만 칠한다. 읽을 결론을 표 위에 둔다."""
    n, tops, across = len(t["head"]), best_cells(t), t.get("compare") == "cols"
    eng = [re.sub(r"\s*[↑↓]\s*$", "", h.split(" > ")[-1]) for h in t["head"]]
    by_block = any(re.search("[↑↓]", r["block"]) for r in t["body"])
    lows, highs = ([], []) if by_block else ([j for j in range(n) if t["better"][j] == "low"], [j for j in range(n) if t["better"][j] == "high"])
    head = '<th scope="col" align="left" width="30%">방법·조건</th>'
    for j in range(n):
        gloss = t["col_ko"][j].strip()
        sub = eng[j] if gloss and gloss != eng[j] and (eng.count(eng[j]) == 1 or len(set(eng)) == 1 and n == 1) else ""
        head += (f'<th scope="col" align="right">{e(gloss or eng[j])}{" ↓" if j in lows and highs else ""}'
                 + (f'<br><span style="font-weight:normal;color:{SUB};">{e(sub)}</span>' if sub else "") + "</th>")
    line, rows, block = f"border-bottom:1px solid {RULE};", [], None
    for i, r in enumerate(t["body"]):
        if r["block"] != block:
            block = r["block"]
            if block:
                rows.append(f'<tr style="{line}"><td colspan="{n + 1}" style="font-weight:700;color:{SUB};">{e(block)}</td></tr>')
        extra = re.sub(r"^(?:Configuration|Method|Model|Setting): ", "", r["extra"])
        shown = [x for x in extra.split(", ") if x and not any(x.endswith(f": {v}") for v in r["cells"])]
        shown = shown if len(", ".join(shown)) <= 60 else []      # 행마다 붙는 설명문은 좁은 첫 칸을 열 줄로 늘린다(2612.33911 표 1)    # 고른 열에 이미 있는 속성은 되풀이하지 않는다
        label = e(_clean_label(r["label"], r["own"], short)) + (f' <span style="font-weight:normal;color:{SUB};">{e(", ".join(shown))}</span>' if shown else "")
        cells = f'<th scope="row" align="left"{"" if r["own"] else " style=" + chr(34) + "font-weight:normal" + chr(34)}>{label}' + (f'<br><span style="color:{ACC};">이 논문</span>' if r["own"] else "") + "</th>"
        cells += "".join(f"<td nowrap>{f'<b>{e(v)}</b>' if (i, j) in tops else e(v)}</td>" for j, v in enumerate(r["cells"]))
        rows.append(f'<tr align="right" valign="top" style="{line}"{f" bgcolor={chr(34)}{ROW}{chr(34)}" if r["own"] else ""}>{cells}</tr>')
    picked = [] if len(t["body"]) == t["n_rows"] else [f"{t['n_rows']}행 중 {len(t['body'])}행"]
    numeric = sum(1 for j in range(n) if any(_num(r["cells"][j]) is not None for r in t["body"]))
    if t["n_cols"] > numeric:
        picked.append(f"수치 열 {t['n_cols']}개 중 {numeric}개")
    note = [f"원문 {C.table_no(t['where'])}" + (f"에서 {', '.join(picked)} 발췌" if picked else " 전체")]
    if tops:
        names = [r["label"] + r["extra"] for r in t["body"]]
        scope = "행마다" if across else "구획·열마다" if by_block or len(set(names)) < len(names) else "열마다"
        note.append(f"굵은 값은 {'이 발췌에서 ' if picked else ''}{scope} 가장 좋은 값")
    note.append("구획 이름의 ↑ 는 높을수록, ↓ 는 낮을수록 좋음" if by_block else "↓ 표시 열은 낮을수록 좋음" if lows and highs else "낮을수록 좋음" if lows else "높을수록 좋음" if highs else "")
    m = re.match(r"(.+?(?:다|음|함)(?:\([^()]*\))?\.)\s+(.+)$", t["read"], re.S)
    lead, rest = (m[1], m[2]) if m else (t["read"], "")
    return (f'<div style="margin:10px 0 22px;"><div style="font-size:18px;font-weight:700;line-height:1.5;">{e(lead)}</div>' + (f'<div style="margin-top:2px;">{e(rest)}</div>' if rest else "")
            + f'<div style="color:{SUB};margin:8px 0 4px;">{e(t["title"])}</div><div style="overflow-x:auto;"><table cellpadding="8" bgcolor="#FFFFFF" cellspacing="0" style="border-collapse:collapse;width:100%;'
            f'{"min-width:600px;" if n >= 4 else ""}overflow-wrap:break-word;font-size:16px;line-height:1.5;"><thead><tr valign="bottom" style="border-top:2px solid {INK};border-bottom:1px solid {INK};">{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            f'<div style="color:{SUB};margin-top:6px;">{e(" · ".join(x for x in note if x))}</div></div>')


_NOT_DONE = r"없|않|안 함|못|미검증|미실시|미수행|예정|계획|인용"


def _environment(testbed: str) -> str:
    """직접 한 실험의 환경만. 인용한 연구의 로봇이나 하지 않은 실험을 한 것처럼 적지 않는다(2612.33998 서베이에 "실제 로봇" 이 붙었다) — 불분명하면 비운다."""
    if re.search(r"(?:자체|직접)[^.,]*(?:실험|평가)[^.,]*(?:없|않)|실험 없|문헌|서베이|개념 (?:분석|틀)", testbed):
        return ""
    parts = [x for x in re.split(r"[.,;·+()]|(?:이고|이며|지만)\s", testbed)]

    def did(pattern: str) -> bool:
        return any(re.search(pattern, x) and not re.search(_NOT_DONE, x) for x in parts)
    real = did(r"실제 로봇|실물 로봇|실로봇|로봇.*(?:실물|실제 환경)|(?:실물|실제 환경).*로봇")
    sim = did(r"시뮬|모의|LIBERO|RoboCasa|ManiSkill|VLN|Gibson")
    return "시뮬레이션과 실제 로봇" if real and sim else "실제 로봇" if real else "시뮬레이션" if sim else ""


def _code(code: list | None) -> str:
    import link_policy
    label = {"official": "공식 코드", "author": "저자 관련 코드", "third_party": "공개 코드(공식 여부 미확인)"}.get(code[0]) if code else None
    url = link_policy.safe_link(code[1] or "") if label else None
    return f'<a href="{url_attr(url)}" style="color:#FFF;">{label}</a>' if url else "공개 코드 없음"


def _key_link(key: str) -> str:
    """발송 기록의 논문 열쇠 → 주소. 학술지 논문은 arXiv 번호가 아니라 `doi:` 로 적힌다."""
    return f"https://arxiv.org/abs/{key}" if re.fullmatch(r"\d{4}\.\d{4,5}", key) else f"https://doi.org/{key[4:]}" if key.startswith("doi:") else ""


def _a(url: str, text: str, color: str) -> str:
    return f'<a href="{url_attr(url)}" style="color:{color};">{e(text)}</a>' if url else e(text)


def _figure(x: dict, images: dict, link: str = "") -> str:
    f = x["figure"]
    if not f:
        return ""
    source = f"논문 그림 {f['number']}" + ("이 있는 쪽 전체" if f.get("whole") else "")
    if not f.get("file"):
        where = link if x.get("plain") else f'https://arxiv.org/html/{x["id"]}#{f["id"]}'
        return f'<div style="margin-top:12px;">{_a(where, f"{source} 원문에서 보기" if where else source, ACC)}{f"<br>{e(f['text'])}" if x.get("plain") and f["text"] else ""}</div>'
    cid = f"fig-{x['id'].replace('.', '-')}"
    images[cid] = f["file"]
    text = f["text"].rstrip(".")
    credit = source + (f"({x['license']})" if x["license"].upper().startswith("CC") else "")
    # 세로로 긴 그림은 폭을 줄여 한 화면에 전체가 들어오게 한다(2026-12-29 사용자 결정 "전체적인 이미지 사이즈를 줄이면 되지")
    wide = min(920, round(SCREEN_HEIGHT * f["width"] / f["height"])) if f.get("width") and f.get("height") else 920
    return (f'<img src="cid:{cid}" width="{wide}" alt="{e((text or source)[:60])}" style="display:block;width:100%;max-width:{wide}px;height:auto;margin:14px 0 4px;">'
            f'<div style="color:{SUB};">{e(f"{text}. {credit}" if text else credit)}</div>')


def _results(x: dict, level: dict) -> str:
    """표 → 해석. 평가가 이미 같은 근거로 말한 해석은 뺀다(하나는 남긴다). 싣지 않은 두 번째 표는 읽은 결론만 한 줄로 남긴다."""
    c, two = x["card"], x["card"]["tables"][:2]
    shown = [t for k, t in enumerate(two) if k == 0 or level["tables"] > 1 and len(t["body"]) * len(t["head"]) < SMALL_TABLE]
    body = "".join(_table(t, c["short_name"]) for t in shown) or (f'<div style="margin-top:6px;"><b>{e(c["headline_result"])}</b></div>' if c["headline_result"] else "")

    def ids(source: str) -> set[str]:
        return set(re.findall(r"S\d+", source))
    said = set().union(*(ids(p["source"]) for p in x["review"]["good"] + x["review"]["unsure"])) if x["review"] else set()
    fresh = ([f for f in c["findings"] if not ids(f["source"]) & said] or c["findings"][:1])[:level["findings"]]
    lines = [f'{e(t["read"])} ({e(C.table_no(t["where"]))})' for t in two if t not in shown] + [e(f["text"]) + _cite(f["cite"]) for f in fresh]
    return _box("결과", body + f'<div style="margin-top:12px;">{_ul(lines)}</div>')


def _related(c: dict, level: dict) -> str:
    rows = [f'<b>{e(v["name"])}</b> <span style="color:{SUB};">{e(v["what"].rstrip("."))}</span><br>{e(v["diff"])}{_cite(v["cite"])}' for v in c["versus"][:level["versus"]]]
    body = f'<div style="margin-top:4px;">{_ul(rows)}</div>' if rows else ""
    if c["earlier"]:
        old = [f'{_a(_key_link(p["id"]), (p["title"] or p["id"]).split(":")[0], ACC)} '
               f'<span style="color:{SUB};">{_md(p["sent"])} 메일 · {e(p["relation"])}</span><br>{e(p["sentence"])}' for p in c["earlier"][:level["earlier"]]]
        body += f'<div style="margin-top:12px;"><b>앞서 보낸 논문</b></div>{_ul(old)}'
    return _box("비교한 방법", body) if body else ""


def _verdict(r: dict) -> str:
    """진회색 상자 하나. 제목은 색으로(좋은 점 연초록, 애매한 점 연노랑, 총평 연파랑), 본문은 옅은 회색, 근거 위치는 더 흐리게. 문단 사이에는 선."""
    def half(label: str, tint: str, rows: list[dict]) -> str:
        items = "".join(f'<div style="border-top:1px solid {SPLIT};margin-top:12px;padding-top:10px;"><b style="color:{tint};">{e(p["point"].rstrip("."))}</b><br>{e(p["why"])}'
                        + (f'<span style="color:{DIM};">{_cite(p["cite"])}</span>' if p["cite"] else "") + "</div>" for p in rows)
        return f'<div style="display:inline-block;width:100%;max-width:424px;vertical-align:top;font-size:16px;margin:14px 18px 0 0;"><b style="font-size:19px;color:{tint};">{label}</b>{items}</div>'
    return (f'<div style="background:{DARK};color:{SOFT};padding:16px 18px 18px;margin:14px 0 0;"><b style="font-size:19px;color:#FFF;">에이전트의 평가</b>'
            f'<div style="font-size:0;">{half("좋은 점", GOOD, r["good"])}{half("애매한 점", WEAK, r["unsure"])}</div>'
            f'<div style="border-top:2px solid {DIM};margin-top:20px;padding-top:12px;"><b style="font-size:19px;color:{SUM};">총평</b><br>{e(r["verdict"])}</div></div>')


def _buttons(paper: dict) -> str:
    links = paper.get("_feedback_links") or {}
    if not links:
        return ""
    import feedback_links
    style = f"display:inline-block;padding:9px 16px;margin:0 8px 6px 0;border:1px solid #C9D3DC;color:{INK};text-decoration:none;"
    return '<div style="margin-top:18px;">' + "".join(f'<a href="{url_attr(links[a])}" style="{style}">{e(label)}</a>' for a, label in feedback_links.ACTIONS if links.get(a)) + "</div>"


def _warnings(paper: dict) -> str:
    """철회·정정 이력과 본문 속 모델 대상 지시문 경고. 옛 카드에 있던 것이 새 카드에서 빠지지 않게 한다(Codex 검토 2026-12-29)."""
    import digest
    return " ".join(w for w in (digest._paper_retraction_label(paper), digest.injection_label(str(paper.get("arxiv_id") or ""))) if w)


def _paper(n: int, paper: dict, x: dict, level: dict, images: dict) -> str:
    import digest
    c, r = x["card"], x["review"]
    facts = " · ".join(v for v in (e(c["kind"]), e(_environment(c["testbed"])), _code(x.get("code"))) if v)
    warn, link = _warnings(paper), digest.paper_link(paper)
    who = "" if x["title"].lower().startswith(c["short_name"].lower()) else f"<b>{e(c['short_name'])}</b> "
    head = (f'<div style="background:{NAVY};color:#FFF;padding:16px 20px 18px;"><div style="color:{SKY};"><b style="color:#FFF;">{n}</b> · {facts}</div>'
            + (f'<div style="color:#FFCF7A;font-weight:700;">{e(warn)}</div>' if warn else "")
            + f'<div style="font-size:22px;font-weight:700;line-height:1.45;margin:4px 0 6px;">{e(c["headline"].rstrip("."))}</div>{who}{_a(link, x["title"], SKY)}</div>')
    # 토글(사용자 결정 2026-09-05·09-10, 12/23 재확인): 제목·두세 줄 요약·그림은 늘 보이고 나머지는 접는다. 접기를 지원하지 않는 메일(Gmail 등)에서는 모두 펼쳐져 보인다.
    intro = f'<div>{e(c["problem"]["text"])}</div><div style="margin-top:8px;">{e(c["approach"]["text"])}{_cite(c["approach"]["cite"])}</div>' + _figure(x, images, link)
    body = ""

    def step(k: int, inner: str) -> str:
        return f'<div style="{f"border-top:1px solid {RULE};margin-top:10px;" if k > 1 else ""}padding-top:8px;">{inner}</div>'
    if r:
        *before, ask = r["problem"]
        body += _box("문제", (f'<div style="margin-top:4px;">{e(" ".join(before))}</div>' if before else "") + f'<div style="margin-top:8px;"><b>{e(ask)}</b>{_cite(r["problem_cite"])}</div>')
        body += _box("방법", "".join(step(k, f'<b>{k}. {e(m["name"])}</b><br>{e(m["text"])}{_cite(r["method_cite"]) if k == len(r["method"]) else ""}') for k, m in enumerate(r["method"], 1)))
    elif c["steps"]:                                         # 자세한 읽기를 못 만든 날 — 카드의 작동 순서로 대신한다
        body += _box("방법", "".join(step(k, f"{k}. {e(s)}") for k, s in enumerate(c["steps"], 1)))
    if c["setup"]:
        rows = "".join(f'<tr valign="top" style="border-bottom:1px solid {RULE};"><th scope="row" align="left" width="24%">{e(s["label"])}</th><td>{e(s["value"])}</td></tr>' for s in c["setup"])
        body += _box("시험 조건", f'<table cellpadding="8" cellspacing="0" width="100%" bgcolor="#FFFFFF" style="border-collapse:collapse;font-size:16px;line-height:1.6;margin-top:8px;border-top:2px solid {INK};">{rows}</table>')
    body += _results(x, level) + _related(c, level)
    if r:
        body += _verdict(r)
    elif c["caveats"]:
        body += _box("주의할 점", f'<div style="margin-top:4px;">{_ul([e(v["text"]) + _cite(v["cite"]) for v in c["caveats"]])}</div>')
    return _frame(n, head, intro + _more(body, bool(r)) + _buttons(paper))


def _more(body: str, verdict: bool = False) -> str:
    return (f'<details style="margin:14px 0 0;"><summary style="background:{SKY};color:{NAVY};font-weight:700;padding:12px 18px;cursor:pointer;">상세 펼쳐보기 · {" · ".join(re.findall(r'<b style="font-size:20px;">([^<]+)</b>', body) + (["에이전트의 평가"] if verdict else []))}</summary>{body}</details>'
            if body else "")


def _frame(n: int, head: str, body: str) -> str:
    return f'<div id="p{n}" style="background:#FFF;border:1px solid {EDGE};margin:0 0 26px;">{head}<div style="padding:16px 18px 18px;">{body}</div></div>'


def _bare(n: int, paper: dict) -> str:
    """새 카드를 못 만든 논문(본문을 못 구했거나 모델·시간이 모자란 편). 가진 정리만 싣되 틀은 같다 —
    옛 카드를 끼워 넣어 한 통에 두 모양이 섞였다(2026-12-29 사용자 지적). 읽은 범위는 머리에 적는다."""
    import digest
    import title_ko
    short = str(paper.get("deep_status") or "") == "abstract_only"
    sections = {} if short else digest.summary_sections(str(paper.get("arxiv_id") or ""))
    gist = digest._one_line_gist(paper, sections)
    repro = digest._paper_repro_label({**paper, "arxiv_id": str(paper.get("arxiv_id") or "?")})      # 초록만 있는 학술지 논문은 번호가 None 이다
    warn = " ".join(w for w in (_warnings(paper), digest.coverage_label(str(paper.get("arxiv_id") or "")) if sections else "", repro if "✗" in repro else "") if w)
    depth = "본문 요약" if sections else "초록만 읽음" if short and paper.get("abstract_brief") else "본문 요약 없음"      # 요약을 못 불러온 것을 초록만 읽은 것으로 적지 않는다
    title, korean = " ".join(str(paper.get("title") or "(제목 없음)").split()), title_ko.label(paper)
    big = korean or gist or title
    head = (f'<div style="background:{NAVY};color:#FFF;padding:16px 20px 18px;"><div style="color:{SKY};"><b style="color:#FFF;">{n}</b> · {depth}</div>'
            + (f'<div style="color:#FFCF7A;font-weight:700;">{e(warn)}</div>' if warn else "")
            + f'<div style="font-size:22px;font-weight:700;line-height:1.45;margin:4px 0 6px;">{e(big.rstrip("."))}</div>{_a(digest.paper_link(paper), title, SKY)}</div>')
    easy = " ".join(str(paper.get("plain_ko") or "").split())
    intro = "".join(f'<div style="{"margin-top:8px;" if k else ""}">{e(x)}</div>' for k, x in enumerate(dict.fromkeys(x for x in (easy, gist if gist != big else "") if x)))

    def rows(items: list[str]) -> str:
        out = []
        for item in items:
            label, sep, rest = item.partition(":")
            out.append(f"<b>{e(label)}</b><br>{e(rest.strip())}" if sep and rest.strip() and len(label) <= 24 else e(item))
        return f'<div style="margin-top:4px;">{_ul(out)}</div>'
    brief = [x for x in (digest._plain(digest._BULLET_RE.sub("", ln.strip())) for ln in str(paper.get("abstract_brief") or "").splitlines()) if x]
    parts = [("개요", sections.get("overview")), ("방법", sections.get("method")), ("시험 조건", sections.get("setup")), ("결과", sections.get("results")),
             ("주의할 점", [x for x in (sections.get("author_limits"), sections.get("limits")) if x])] if sections else [("초록 정리", brief)]
    body = "".join(_box(name, rows([digest._plain(x) for x in items])) for name, items in parts if items)
    if not intro and not body:
        intro = f'<div>{e(digest._html_excerpt(paper))}</div>' if paper.get("abstract") else '<div>본문과 초록 미확보</div>'
    return _frame(n, head, intro + _more(body) + _buttons(paper))



def _trends(items: list[dict]) -> str:
    """지난 메일과 달라진 문장·날짜만 굵게. 더해진 것도 빠진 것도 없는 날만 "같음" 이라고 적는다."""
    out, any_new, base = "", False, next((t["base_day"] for t in items if t.get("base_day")), "")
    for t in items:
        body = ""
        for p in t["paras"]:
            any_new |= any(s["new"] for s in p)
            body += f'<div style="margin-top:6px;">{" ".join(f"<b>{e(s["text"])}</b>" if s["new"] and base else e(s["text"]) for s in p)}</div>'
        any_new |= any(t["new_steps"])
        steps = ""                                           # 날짜마다 한 줄, 화살표 없이(2026-12-30 사용자 결정)
        for (d, name), new in zip(t["steps"], t["new_steps"]):
            day, text = _md(d), e(name)
            if new and base:
                day, text = f"<b>{day}</b>", f"<b>{text}</b>"
            steps += f'<tr valign="top"><td style="padding-right:14px;white-space:nowrap;">{day}</td><td>{text}</td></tr>'
        out += (f'<div style="border-top:1px solid {RULE};margin-top:14px;padding-top:12px;"><b style="font-size:18.5px;"><span style="color:{ACC};">{e(t["title"])}</span> {t["days"]}일 · 논문 {t["papers"]}편 · {_md(t["first"])}~{_md(t["last"])}</b>'
                f'{body}<div style="margin-top:8px;color:{SUB};">경과<table role="presentation" cellpadding="0" cellspacing="0" style="font-size:16px;line-height:1.7;color:{SUB};">{steps}</table></div></div>')
    note = f"{_md(base)} 메일과 같음" if base and not any_new and all(t.get("same") for t in items) else ""
    return _box("연구 동향 (최근 3주)", (f' <span style="color:{SUB};">{note}</span>' if note else "") + out)


def _top(result: dict, name: str, day: str, brief: dict) -> str:
    """머리 상자: 연구 동향 → 이번 주 인기 논문 → 오늘의 요점(2026-12-30 사용자 결정). 메일 안에서 옮겨 가는 링크(#)는 쓰지 않는다 —
    Dooray 에서 누르면 그 자리가 아니라 Dooray 첫 화면으로 나간다."""
    import digest
    lead, trends = brief["lead"], [t for t in result.get("research_trends") or [] if "paras" in t]
    outage = digest.source_outage_line(result)
    rows = ""
    for k, x in enumerate((lead or {}).get("lines") or [], 1):
        refs = f'<b style="color:{SUB};">{" ".join(f"[{n}]" for n in x["papers"])}</b>'
        rows += f'<div style="{f"border-top:1px solid {RULE};margin-top:10px;" if k > 1 else ""}padding-top:8px;"><b>{k}. {e(x["point"].rstrip("."))}</b><br>{e(x["text"])} {refs}</div>'
    body = (f'<div style="color:#B00020;font-weight:700;margin-top:12px;">{e(outage)}</div>' if outage else "") + (_trends(trends) if trends else "") + _hot(result) + (_box("오늘의 요점", rows) if rows else "")
    return (f'<div style="background:#FFF;border:1px solid {EDGE};margin:0 0 26px;"><div style="background:{NAVY};color:#FFF;padding:18px 20px;"><div style="color:{SKY};">{e(name)} 연구 브리핑 · {e(day)}</div>'
            f'<div style="font-size:26px;font-weight:700;line-height:1.4;">{e((lead or {}).get("headline") or "오늘의 논문 " + str(len(result.get("papers") or [])) + "편")}</div></div>'
            + (f'<div style="padding:4px 18px 18px;">{body}</div>' if body else "") + "</div>")


def _white(title: str, body: str, note: str = "") -> str:
    head = f'<div style="font-size:20px;font-weight:700;margin:0 0 10px;">{e(title)}' + (f' <span style="font-size:16px;font-weight:400;color:{SUB};">{e(note)}</span>' if note else "") + "</div>"
    return f'<div style="background:#FFF;border:1px solid {EDGE};padding:18px 20px;margin:0 0 18px;">{head}{body}</div>'


def _others(result: dict, level: dict) -> str:
    """제목만 싣는 논문. 한 줄 설명은 그날 서술이 이미 쓴 '주변 신호'를 쓰고, 없으면 한국어 제목이다."""
    import digest
    import title_ko
    rows, first = result.get("title_only_papers") or [], len(result.get("papers") or [])
    story = ((result.get("citation_audit") or {}).get("story") or {})
    notes = {s["paper"]: re.sub(r"\s*\((?:초록|제목)[^()]*\)\s*$", "", s["note"]) for s in story.get("side_signals") or [] if isinstance(s, dict) and s.get("note")}
    items = ""
    for k, p in enumerate(rows, first + 1):
        url, title = digest.paper_link(p), e(" ".join(str(p.get("title") or "").split()))
        said = notes.get(k, "") if level.get("notes", True) else ""
        text = said or title_ko.label(p)
        items += f'<li style="margin:0 0 6px;">' + (f'<a href="{url_attr(url)}" style="color:{ACC};">{title}</a>' if url else title) + (f"<br>{e(text)}" if text else "") + "</li>"
    return _white("그 밖의 논문", f'<ul style="margin:0;padding-left:20px;">{items}</ul>', "초록만 읽음") if items else ""


def _hot(result: dict) -> str:
    """이번 주 인기 논문 칸. 그리다 실패하면 칸 없이 나간다."""
    if not result.get("hot_papers"):
        return ""
    try:
        import hot_papers
        return hot_papers.section(result["hot_papers"])
    except Exception as error:  # noqa: BLE001 — 부가 칸이 메일을 막지 않는다(규칙 6)
        print(f"  [인기 논문] 그리기 실패(칸 없이): {type(error).__name__}")
        return ""


def _more_sections(result: dict, day: str) -> str:
    """참고 자료·검색 기준 겹침·주간 브리프(`mail_weekly`, 2026-12-29). 그리다 실패하면 옛 양식의 구역을 싣는다 — 논문 카드까지 옛 양식으로 떨어지지 않게."""
    try:
        import mail_weekly
        return mail_weekly.sections(result, day)
    except Exception as error:  # noqa: BLE001 — 부가 구역이 메일을 막지 않는다(규칙 6)
        print(f"  [새 양식] 주간·부가 구역 그리기 실패(옛 모양으로): {type(error).__name__}")
        return _old_sections(result)


def _old_sections(result: dict) -> str:
    """옛 양식의 그리기 함수를 그대로 부르고 둥근 모서리만 없앤다. 위가 실패했을 때만 쓴다."""
    import digest
    parts = [digest.research_assets_html(result.get("research_assets") or []), digest.daily_links_html(digest._daily_links_texts(result))]
    weekly = digest._window_html(result) + digest._external_scout_html(result) + digest._profile_changes_html(result)
    parts += [digest._weekly_banner_html() + weekly if weekly else "", digest._profile_update_html(result)]
    return "".join(f'<div style="background:#FFF;border:1px solid {EDGE};padding:4px 20px 18px;margin:0 0 18px;">{re.sub(r"border-radius:[^;\"]+;?", "", p)}</div>' for p in parts if p)


def _page(result: dict, name: str, brief: dict, level: dict) -> tuple[str, dict[str, str]]:
    import digest
    images: dict[str, str] = {}
    body = _top(result, name, brief["day"], brief)
    for n, paper in enumerate(result.get("papers") or [], 1):
        x = brief["entries"].get(n)
        body += _paper(n, paper, x, level, images) if x else _bare(n, paper)
    body += _others(result, level) + _more_sections(result, brief["day"])
    filtered = digest._filtered_line(result)
    stats = f"검토한 후보 {result.get('candidates_found', 0):,}편" + (f" · {filtered}" if filtered else "")
    page = (f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>{e(name)} {_md(brief["day"])}</title></head><body bgcolor="{BG}" style="margin:0;padding:0;background:{BG};">'
            f'<div style="background:{BG};"><div style="max-width:960px;margin:0 auto;padding:18px 12px;{FONT}font-size:16px;line-height:1.7;color:{INK};word-break:keep-all;overflow-wrap:anywhere;">{body}'
            f'<div style="color:#43525F;padding:4px 6px;">{e(stats)}<br>표와 문장의 수치는 프로그램이 원문 표의 칸이나 문장에서 옮겨 적는다. 에이전트의 평가와 앞서 보낸 논문과의 관계는 원문에 없는 해석이다. '
            '괄호는 근거가 있는 절과 표. 그림의 저작권은 각 논문 저자에게 있다.</div></div></div></body></html>')
    return page, images


def render(result: dict, name: str, brief: dict) -> tuple[str, dict[str, bytes]]:
    """(HTML, {cid: JPEG}). 크기가 넘치면 단계마다 덜 중요한 것을 뺀다. 주간 절이 길어 끝까지 넘치면 그대로 보내고 로그에 남긴다."""
    page, images = "", {}
    for level in LEVELS:
        page, images = _page(result, name, brief, level)
        if len(page.encode()) <= SIZE_LIMIT:
            break
    else:
        print(f"  [새 양식] 본문 {len(page.encode()):,} B — Gmail 이 끝을 접을 수 있다")
    folder = Path(brief["image_dir"])
    return page, {cid: (folder / file).read_bytes() for cid, file in images.items()}


def usable(result: dict) -> bool:
    return bool((result.get("_brief") or {}).get("entries")) and bool(result.get("papers"))
