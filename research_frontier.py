"""④⑤⑧⑨ 성능 동향 — 최종 후보 논문의 결과를 관측 DB 와 외부 근거까지 추적해 "어디까지 믿을 수 있는지"를 보인다(2026-09-30).

"SOTA 를 판정하는 에이전트"가 아니라 **"성능 주장을 외부 증거와 평가 조건까지 추적하는 에이전트"**다(사용자 방향). 흐름:
1. 모든 최종 후보(arXiv)에서 표 결과를 뽑아(`performance_results`) 관측 DB 에 쌓는다(`frontier_store`) — SOTA 라는 말이 없어도.
2. 이 논문 결과를 **다른 논문들의** 관측값과 견준다. 넘으면 외부 조사의 강한 트리거.
3. 프로필·날짜마다 최대 5편을 한 호출로 외부 조사(`external_evidence`, 전체 300초). 같은 (벤치마크, 지표)는 7일 캐시. 실패하면 "외부 비교 미완료"로 메일은 나간다.
4. 외부 신호(인용·공식 GitHub·HF)는 따로 모은다(`adoption_signals`) — 성능과 섞지 않는다.

외부 조사 우선순위: 기존 관측 최고를 넘은 결과 · 명시적 SOTA 주장 → 프로필 순위(메일 순서). 인용·별은 우선순위에 안 쓴다 — 새 논문은 당연히 적다.
메일 문구는 이 모듈이 고정한다. "현재 SOTA" 라고 쓰지 않는다. 조건이 다르면 수치·출처·다른 조건을 보이되 **우열을 계산하지 않는다**.
"""
from __future__ import annotations

from contextlib import closing

import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

MAX_EXTERNAL_PER_DAY = 5
CACHE_DAYS = 7
# DB 기록은 값 캐시일 뿐이다. 호출 예산은 DB·프로필·날짜 키로 별도로 센다(2026-10-07 사용자 결정).
_CALLED_ON: set[tuple[str, str, str]] = set()
_RESULTS: dict[tuple[str, str, str], dict] = {}     # (DB, 날, 논문) → 오늘 외부 조사 결과 — DB 표가 없어도 다음 프로필이 재사용
_SIGNALS: dict[tuple[str, str], dict] = {}          # (날, 논문) → 외부 신호 — 스냅숏 표가 없어도 프로필마다 다시 조회하지 않는다
# 외부 조사(300초)와 **별도로**, 표 HTML 받기·외부 신호 조회에 한 번 부를 때 쓰는 시간 상한. 넘으면 남은 논문은 그 조회를 건너뛴다
# (Codex 검토 2026-09-30: 논문 수 × 프로필 4개만큼 순차 조회가 쌓여 설정값 합산으로 16분 규모가 나왔다).
LOOKUP_BUDGET_S = 60.0
_GH_MENTION_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)", re.I)

_HTML_CACHE: dict[str, list[dict] | None] = {}
_HTML_RAW: dict[str, str] = {}      # 원 HTML — 비교 방법의 인용 링크를 따라가려고 둔다(`method_links`, 2026-10-13). 프로세스 안에서만 산다
METHOD_BUDGET_S = 30.0             # 비교 방법 원 논문·인기 지표 조회의 프로필당 상한(S2 초당 1회 — 7일 캐시가 채워지면 거의 안 쓴다, 프로필 4개면 최대 2분)


# 성능 결과를 못 낸 사유 기록. 테스트는 conftest 가 이 값을 임시 경로로 돌린다 — 기본값으로 두면 테스트가 운영 logs/ 에 쓴다
# (2026-10-07 실측: 테스트 실행만으로 196줄이 쌓였다).
STATUS_PATH = Path(__file__).parent / "logs" / "frontier_status.jsonl"


def _status(path: Path | None, day: str, profile: str, aid: str, stage: str, reason: str) -> None:
    """부가 기록 실패가 배달을 막지 않게 별도로 처리한다."""
    import json
    try:
        path = path or STATUS_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"date": day, "profile": profile, "paper_id": aid,
                                     "stage": stage, "reason": reason}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _baselines(results: list[dict], main: dict, method: str = "", limit: int | None = 3) -> list[dict]:
    """같은 표·열의 명확한 다른 방법만 남겨 자기 변형과 섞이지 않게 한다.

    방법 이름이 `Foo` 면 `Foo-S`·`Foo-B` 같은 크기 변형은 추출 단계에서 own=False 가 될 수 있다 — 이름이 방법 이름으로 시작하면
    자기 변형으로 보고 뺀다(2026-10-07 Codex 독립 검토 P2-2). 애매하면 싣지 않는 쪽이다."""
    own_key = re.sub(r"[^0-9a-z]", "", method.casefold())
    table, _, cell = main["locator"].partition(":r")
    col = cell.partition("c")[2]
    parent = lambda m: m.rsplit(" / ", 1)[0] if " / " in m else ""     # 단일 머리 전치 표는 부모 경로가 없다(Codex 검토 P2 — 이름 전체를 비교해 다 버렸다)
    rows = [r for r in results if not r["own"] and r["locator"].partition(":r")[0] == table
            and (r["locator"].partition(":r")[2].partition("c")[0] == cell.partition("c")[0]
                 and parent(r["model"]) == parent(main["model"])
                 if main.get("orientation") == "transposed" else
                 r["locator"].partition(":r")[2].partition("c")[2] == col)
            # 같은 열이어도 행마다 벤치마크가 다른 표가 있다(Codex 검토 P1 — Dataset 열이 있는 표). 지표·벤치마크·구획까지 같아야 비교 대상이다.
            and r.get("bench_key") == main.get("bench_key") and r.get("metric_key") == main.get("metric_key")
            and r.get("block_id", "") == main.get("block_id", "")        # 다른 백본·설정 구획의 값과 섞지 않는다(2026-10-13 실측)
            and not re.search(r"(?i)\bours\b|\bproposed\b|\bw/|\bwithout\b", r["model"])
            and not (len(own_key) >= 2 and re.sub(r"[^0-9a-z]", "", r["model"].casefold()).startswith(own_key))]
    if main.get("direction") in ("higher", "lower"):
        rows = sorted(rows, key=lambda r: r["value"], reverse=main["direction"] == "higher")
    return rows if limit is None else rows[:limit]


def _own_siblings(results: list[dict], main: dict) -> list[dict]:
    """대표값과 같은 표·열·지표·구획의 **다른 이 논문 행**(방향대로 정렬). 2026-10-14 WARP-VLA 표 I 은 GR00T N1.7 + Ours 와 π0.5 + Ours 두 행이
    이 논문 결과였는데 카드는 첫 행 하나만 실었다."""
    table, _, cell = main["locator"].partition(":r")
    col = cell.partition("c")[2]
    rows = [r for r in results if r["own"] and r["locator"] != main["locator"] and r["locator"].partition(":r")[0] == table
            and r["locator"].partition(":r")[2].partition("c")[2] == col and r.get("orientation") == main.get("orientation")
            and r.get("bench_key") == main.get("bench_key") and r.get("metric_key") == main.get("metric_key")
            and r.get("block_id", "") == main.get("block_id", "") and r.get("direction") == main.get("direction")]
    return sorted(rows, key=lambda r: r["value"], reverse=main.get("direction") == "higher")


def _best_own(results: list[dict], main: dict) -> dict:
    """같은 열의 이 논문 행 중 가장 좋은 것을 대표값으로 — 첫 행이 대표면 "AnyCamVLA 보다 5.8 낮다" 만 남고, 같은 표의 더 좋은 자기 결과
    (π0.5 + Ours 78.3 — AnyCamVLA 보다 6.0 높다)가 가려진다(2026-10-14 사용자 메일). 저자가 문장으로 직접 말한 값(`author_value`)은 그대로 둔다."""
    if main.get("author_value") or main.get("direction") not in ("higher", "lower"):
        return main
    better = [r for r in _own_siblings(results, main)
              if (r["value"] > main["value"] if main["direction"] == "higher" else r["value"] < main["value"])]
    return better[0] if better else main


def _references(results: list[dict], main: dict, method: str, tables: list[dict], limit: int = 3) -> list[dict]:
    """같은 원문 표·같은 열·같은 지표의 **다른 구획**에서 고른 참고 결과 — 구획마다 가장 좋은 값 하나, 최대 `limit` 개.

    2026-10-13 HMA 표 2: 같은 구획(구성 모델 조합)에는 "Avg. of Single" 뿐이고, 단일 에이전트·오픈소스 에이전트 결과는 다른 구획에 있다.
    그런데 구획을 그냥 열면 POrchestra 처럼 백본마다 같은 방법을 다시 돌린 구획의 값이 다시 섞인다(§244). 그래서 **이 논문 행이 있는 구획은
    통째로 뺀다** — 이 논문의 다른 설정이다. 판단은 추출 결과가 아니라 **원본 표의 행 이름**으로 한다: 값이 결측이거나 지표를 못 읽은
    자기 행은 추출 결과에 없어서, 그것으로 판단하면 다른 백본 구획이 "자기 행 없음" 으로 보인다(외부 검토 지적). 이름이 애매하면(정규화한
    이름이 방법 이름을 포함) 자기 행으로 본다 — 참고 행을 줄이는 쪽이다.
    참고 결과는 `baselines`·`peers` 에 넣지 않는다 — 차이 문장·인용 수 비교·외부 조사 기준 집합은 같은 구획 규칙 그대로다."""
    import arxiv_tables
    import performance_results as pr
    if main.get("orientation") == "transposed" or not main.get("block_id"):
        return []
    table_ref, _, cell = main["locator"].partition(":r")
    try:
        table = tables[int(table_ref.rsplit("#", 1)[1])]
    except (IndexError, ValueError):
        return []
    own_key = re.sub(r"[^0-9a-z]", "", method.casefold())
    is_own = lambda label: pr.own_label(label, method) or (len(own_key) >= 2 and own_key in re.sub(r"[^0-9a-z]", "", label.casefold()))
    blocks = pr.row_blocks(table)
    own_blocks: set[str] = set()
    current, pending = "", False
    again = set(table.get("reheads") or ())                # 다시 나온 머리 행의 "Ours" 는 열 이름이다 — 자기 행으로 세면 뒤 구획이 참고에서 빠진다
    for row in range(table.get("header_rows") or 0, len(table.get("grid") or [])):
        if row in again:
            continue
        if row in blocks:
            current = blocks[row][0]
            if pending:
                own_blocks.add(current)
                pending = False
            if is_own(arxiv_tables.row_label(table, row)):
                own_blocks.add(current)
        elif is_own(arxiv_tables.row_label(table, row)):
            # `row_blocks` 가 경계로 본 행이다. 값이 모두 결측인 자기 행이면 그 구획의 본문 행이다 — 앞뒤 구획 모두 자기 구획으로 친다.
            # 이름만 있는 구획 머리("HMA (Ours)")면 뒤 구획만이다 — 앞 구획(HMA 표의 오픈소스 기준선)까지 빼면 참고 결과를 잃는다(2026-10-13 재생).
            # 빈 칸뿐인 행도 결측 자기 행일 수 있다 — 칸 전체를 같은 글로 채운 병합 머리만 머리로 본다(Codex 검토 P2: 빈 `<td>` 자기 행이 앞 구획 제외를 우회했다).
            first = table["grid"][row][0].strip()
            if not all(c.strip() == first for c in table["grid"][row][1:]):
                own_blocks.add(current)
            pending = True
    column = lambda ref: pr.column_id(table, *map(int, ref.split("c")))     # 다시 나온 머리 아래의 같은 번호 열은 다른 열이다
    best: dict[str, dict] = {}
    for r in results:
        if (r["own"] or r["locator"].partition(":r")[0] != table_ref or column(r["locator"].partition(":r")[2]) != column(cell)
                or r.get("bench_key") != main.get("bench_key") or r.get("metric_key") != main.get("metric_key")
                or r.get("block_id", "") in own_blocks                         # 대표값의 구획도 자기 행이 있어 여기서 빠진다
                or re.search(r"(?i)\bours\b|\bproposed\b|\bw/|\bwithout\b", r["model"])):
            continue
        block = r.get("block_id", "")
        held = best.get(block)
        if held is None or (r["value"] > held["value"] if main["direction"] == "higher" else r["value"] < held["value"]):
            best[block] = r
    return sorted(best.values(), key=lambda r: r["value"], reverse=main["direction"] == "higher")[:limit]


def _arxiv_tables(arxiv_id: str) -> list[dict] | None:
    """이 논문의 arXiv HTML 표. 프로세스 안에서 한 번만 받는다(여러 프로필에 같은 논문이 실린다).
    **받기 실패는 None, 받았는데 표가 없으면 빈 목록** — 둘을 가르지 않으면 정상 재추출의 빈 결과로 옛 관측을 못 지운다(Codex 최종 검토)."""
    if arxiv_id not in _HTML_CACHE:
        try:
            import arxiv_tables
            import external_evidence
            raw = external_evidence._fetch(f"https://arxiv.org/html/{arxiv_id}", external_evidence.FETCH_TIMEOUT_S)
            _HTML_CACHE[arxiv_id] = arxiv_tables.parse_tables(raw)
            _HTML_RAW[arxiv_id] = raw
        except Exception as error:  # noqa: BLE001 — HTML 판이 없는 논문이 많다(PDF 만 있는 경우)
            print(f"  [성능 동향] {arxiv_id} 표 받기 실패: {type(error).__name__}")
            _HTML_CACHE[arxiv_id] = None
    return _HTML_CACHE[arxiv_id]


def _paper_row(db: Path, arxiv_id: str) -> tuple[str, str, str, str]:
    """(원문/초록, 제목, 공개일, 출처). 짧은 원문도 원문이고 긴 초록도 초록이다."""
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as con, con:
            con.execute("PRAGMA query_only=ON")
            row = con.execute("SELECT text_path, abstract, title, published FROM papers WHERE arxiv_id=?", (arxiv_id,)).fetchone()
    except sqlite3.Error:
        return "", "", "", "abstract"
    if not row:
        return "", "", "", "abstract"
    text = ""
    if row[0]:
        try:
            text = Path(row[0]).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
    return text or (row[1] or ""), row[2] or "", (row[3] or "")[:10], "text" if text else "abstract"


def _main_results(own: list[dict], claims: list[dict]) -> list[dict]:
    """메일에 보일 이 논문 결과 — 주장한 벤치마크를 먼저, 벤치마크마다 하나(평균 열 우선), 최대 2개."""
    import performance_results as pr
    claimed = list(dict.fromkeys(pr.norm_key(b) for c in claims for b in c.get("benchmarks") or []))

    def order(r: dict) -> tuple:
        # 주장 문장에 나온 벤치마크 순서 → 평균 열 → 표 순서·열 순서(왼쪽이 주 지표인 경우가 많다). 실측(2026-09-30): 문자열 정렬이던 때
        # FIVE-VLA 의 주 결과(Bench2Drive DS)를 두고 Fail2Drive 일반화 열(67.0)을 골랐다.
        tbl, _, cell = r["locator"].partition(":r")
        row, _, col = cell.partition("c")
        # 평균 열을 앞세우지 않는다 — 범주별 열은 추출 단계에서 이미 평균만 남고, 앞세우면 뒤쪽 보조 표(능력별 평균)가 주 결과를 밀어낸다
        # (2026-09-30 실측: FIVE-VLA 가 Bench2Drive DS 90.95 대신 "DS / Ability / Mean 78.75" 를 골랐다).
        tno = int(tbl.rsplit("#", 1)[1]) if "#" in tbl else 0
        # 전치 표는 같은 표 안의 평균 행을 과제 행보다 앞세운다. 표 순서는 바꾸지 않는다.
        task_row = r.get("orientation") == "transposed" and not pr._MEAN_RE.search(r["metric"].rsplit(" / ", 1)[-1])
        # 저자가 문장에서 지표 이름과 함께 직접 말한 값(성능 결과의 author_value)을 그 벤치마크의 대표값으로 앞세운다 — 2026-10-13 HMA 는
        # 전체 75과제 78.2 대신 왼쪽 부분집합 열(Lite 22과제 84.8)이 대표값이었다.
        return (claimed.index(r["bench_key"]) if r["bench_key"] in claimed else len(claimed), not r.get("author_value"), tno,
                bool(task_row), int(col or 0),
                bool(re.search(r"(?i)\bw/|\bw/o|\bwithout|\bablation|\bvariant", r.get("model", ""))), int(row or 0))
    seen: set[str] = set()
    ranked = sorted(own, key=order)
    out = []
    for r in ranked:
        if r["bench_key"] in seen:
            continue
        seen.add(r["bench_key"])
        out.append(r)
        if len(out) >= 2:
            break
    return out


def analyze(db: Path, papers: list[dict], *, tables_of: Callable[[str], list[dict]] | None = None,
            run_external: Callable[[list[dict]], dict] | None = None, signals_of: Callable[[str], dict] | None = None,
            methods_of: Callable[[str, list[dict]], None] | None = None,
            profile_id: str = "", status_path: Path | None = None,
            now: datetime | None = None, clock: Callable[[], float] | None = None) -> None:
    """papers 에 `_frontier`·`_signals` 를 붙인다. 어떤 실패도 예외로 올리지 않는다(메일은 나가야 한다)."""
    import time
    import frontier_store
    import performance_results as pr
    clock = clock or time.monotonic
    lookup_deadline = clock() + LOOKUP_BUDGET_S
    given = tables_of
    now = now or datetime.now(timezone.utc)
    day = now.date().isoformat()
    status_path = status_path or STATUS_PATH

    def status(aid: str, stage: str, reason: str) -> None:
        _status(status_path, day, profile_id, aid, stage, reason)

    def get_tables(aid: str) -> list[dict] | None:
        if given is not None:
            return given(aid)
        if aid not in _HTML_CACHE and clock() > lookup_deadline:
            status(aid, "lookup", "예산 소진")
            return None                                             # 조회 예산이 끝났다 — 확인 못 함(빈 결과와 다르다)
        return _arxiv_tables(aid)
    candidates: list[tuple[tuple, dict, dict]] = []
    texts: dict[str, str] = {}
    for order, paper in enumerate(papers):
        aid = paper.get("arxiv_id") or ""
        if not aid or aid.startswith("pdf-") or paper.get("source") in ("crossref", "doi"):
            status(aid, "extract", "비arXiv")
            # arXiv 밖 논문(DOI·합성 ID)은 HTML 표가 없어 표 분석을 **지원하지 않는다** — 조용히 빼지 않고 그 상태를 적는다(Codex 최종 검토).
            # 원문·초록이 있으면 문장 근거(원문 주장 표시)만 본다.
            try:
                text, title, _pub, src = _paper_row(db, aid) if aid else ("", "", "", "abstract")
                text = text or paper.get("abstract") or ""
                claims = paper.get("_sota_claims") or []
                paper["_frontier"] = {"main": [], "claims": claims, "external": None, "unsupported": "non_arxiv",
                                      "sentences": pr.performance_evidence(text, claims, src, pr.method_name(title or paper.get("title")))}
            except Exception as error:  # noqa: BLE001
                print(f"  [성능 동향] {aid or 'DOI 논문'} 생략: {type(error).__name__}")
            continue
        try:
            text, title, published, src = _paper_row(db, aid)
            texts[aid] = text
            claims = paper.get("_sota_claims") or []
            method = pr.method_name(title or paper.get("title"), paper.get("abstract") or text[:6000])
            benches = pr.benchmark_candidates(text, claims)
            try:
                tables = get_tables(aid) if benches else []
            except Exception:
                tables = None
            results = pr.table_results(tables, method=method, benchmarks=benches, context=text) if tables else []
            try:
                if tables is not None:                          # 받았다면(빈 결과 포함) 그 논문 관측을 이번 추출로 바꾼다. 받기 실패면 그대로 둔다
                    frontier_store.record(db, aid, results, published, now)
            except Exception as error:  # noqa: BLE001 — migrate 전 운영 DB 등. 비교만 못 한다
                print(f"  [성능 동향] 관측 저장 생략: {type(error).__name__}")
            # 대표 결과는 방향(높을수록·낮을수록)을 아는 열만이다 — 방향 모르는 열(파라미터 수·시간 등)이 카드의 대표 결과가 되면 안 된다.
            main = _main_results([r for r in results if r["own"] and r["direction"]], claims)
            reason = ("벤치마크 후보 없음" if not benches else "HTML 확보 실패" if tables is None else
                      "표 0" if not tables else "추출 0" if not results else
                      "자기 행 인식 0" if not any(r["own"] for r in results) else "방향 미상" if not main else "")
            if reason:
                status(aid, "extract", reason)
            main = [_best_own(results, r) for r in main]
            for r in main:
                r["own_rows"] = _own_siblings(results, r)
            for r in main:
                # 카드 표는 성능 상위 3개, 인기 지표는 같은 표·열·구획의 비교 방법 전체에서 고른다(가장 많이 인용된 방법이 상위 3개 밖일 수 있다).
                r["peers"] = _baselines(results, r, method, limit=None)
                r["baselines"] = r["peers"][:3]
                r["references"] = _references(results, r, method, tables or [])
            for r in main:
                r["compare"] = frontier_store.compare(db, aid, r)
            fr = {"main": main, "claims": claims, "external": None,
                  "comparison_methods": [r for r in results if not r["own"] and not re.search(r"(?i)\bours\b|\bproposed\b|\bw/|\bwithout\b", r["model"])],
                  "sentences": [] if main else pr.performance_evidence(text, claims, src, method)}
            paper["_frontier"] = fr
            if main:
                trigger = any(r["compare"]["status"] == "above_observed" for r in main) or bool(claims)
                candidates.append(((not trigger, order), paper, main[0]))
        except Exception as error:  # noqa: BLE001
            status(aid, "extract", type(error).__name__)
            print(f"  [성능 동향] {aid} 생략: {type(error).__name__}")
    # 외부 조사(호출당 300초 상한)는 조회 예산에서 뺀다 — 둘은 별개 상한이다(Codex 최종 검토: 외부 조사가 조회 예산을 다 먹은 뒤
    # S2 batch 를 새로 불렀다). 외부 조사 전 남은 조회 시간을 그 뒤로 옮긴다.
    left = lookup_deadline - clock()
    try:
        _external(db, candidates, day, run_external, texts, profile_id=profile_id, status_path=status_path)
    except Exception as error:
        for _, paper, _ in candidates:
            paper["_frontier"]["external"] = {"status": "incomplete", "reason": type(error).__name__}
            status(paper["arxiv_id"], "external", "에이전트 실패: " + type(error).__name__)
    lookup_deadline = clock() + left                     # 이미 다 썼으면(음수) 마감은 지난 것이다
    ids = [p.get("arxiv_id") for p in papers if p.get("arxiv_id") and not p["arxiv_id"].startswith("pdf-")]
    todo = [a for a in ids if (day, a) not in _SIGNALS]
    prefetched: dict = {}
    if signals_of is None and todo and clock() < lookup_deadline:
        try:
            import adoption_signals
            # 캐시(프로세스·당일 스냅숏)에 없는 것만 S2 batch 로 한 번에 — 편마다 부르면 초당 1회 한도에 걸린다(실측 2026-09-30)
            todo = [a for a in todo if not adoption_signals._cached(db, a, day)]
            prefetched = adoption_signals.scholarly_batch(todo) if todo else {}
        except Exception as error:  # noqa: BLE001
            print(f"  [외부 신호] 인용 일괄 조회 실패: {type(error).__name__}")
    for aid in ids:
        paper = next(p for p in papers if p.get("arxiv_id") == aid)
        if (day, aid) in _SIGNALS:
            paper["_signals"] = _SIGNALS[(day, aid)]
            continue
        if signals_of is None and clock() >= lookup_deadline:
            continue                                                # 조회 예산이 끝났다 — 외부 신호 없이 간다
        try:
            import adoption_signals
            if signals_of is None:
                adoption_signals._DEADLINE = time.monotonic() + max(0.0, lookup_deadline - clock())   # 요청마다 남은 시간만 준다
            sig = (signals_of or (lambda a: adoption_signals.collect(db, a, now=now, scholarly_data=prefetched.get(a))))(aid)
            paper["_signals"] = sig
            if signals_of is None:
                _SIGNALS[(day, aid)] = sig
        except Exception as error:  # noqa: BLE001
            print(f"  [외부 신호] {aid} 생략: {type(error).__name__}")
        finally:
            try:
                import adoption_signals
                adoption_signals._DEADLINE = None
            except Exception:  # noqa: BLE001
                pass
    # 비교 방법의 원 논문·인기 지표(2026-10-13) — 리더보드 대신 "많이 쓰이는 방법" 을 가리킨다. 원 HTML 이 있는 논문만(인용 링크를 따라간다).
    method_deadline = clock() + METHOD_BUDGET_S
    for paper in papers:
        main = (paper.get("_frontier") or {}).get("main") or []
        aid = paper.get("arxiv_id") or ""
        if not main or clock() >= method_deadline:
            continue
        try:
            if methods_of is not None:
                methods_of(aid, main)
            elif aid in _HTML_RAW:
                import method_links
                method_links.annotate(_HTML_RAW[aid], main, now=now, deadline=method_deadline, clock=clock)
        except Exception as error:  # noqa: BLE001 — 부가 정보다
            print(f"  [성능 동향] 비교 방법 인기 지표 생략: {type(error).__name__}")


def _external(db: Path, candidates: list, day: str, run_external: Callable | None, texts: dict[str, str] | None = None, *,
              profile_id: str = "", status_path: Path | None = None) -> None:
    """프로필·날짜마다 최대 5편을 한 에이전트 호출로 조사한다. 오늘 이미 본 논문·7일 안에 본 (벤치마크, 지표)는 재사용한다."""
    import external_evidence
    import frontier_store
    done_today = {e["paper_id"]: e for e in frontier_store.external_today(db, day)}
    done_today.update({aid: res for (database, d, aid), res in _RESULTS.items() if d == day and database == str(db.resolve())})
    since = (date.fromisoformat(day) - timedelta(days=CACHE_DAYS)).isoformat()
    fresh: list[tuple[dict, dict]] = []
    for _key, paper, main in sorted(candidates, key=lambda c: c[0]):
        aid = paper["arxiv_id"]
        if aid in done_today:
            paper["_frontier"]["external"] = done_today[aid]
            continue
        cached = frontier_store.external_recent(db, main["bench_key"], main["metric_key"], since)
        if cached:
            # 다른 논문 기준으로 한 조사다 — **출처·셀 값만** 재사용하고 조건 판정(같다·다르다)은 버린다. 조건은 대상 논문마다 다르다
            # (Codex 재현: A 의 "동일 조건"이 B 로 복사돼 B 가 "관측 범위 내 최고"가 됐다).
            comps = [{**c, "same_conditions": False, "differences": [], "unverified_differences": 0, "matched_conditions": [],
                      "same_task": False, "task_note": "", "task_not_checked": True, "conditions_not_checked": True} for c in cached.get("competitors") or []]
            paper["_frontier"]["external"] = {**cached, "competitors": comps, "cached_from": cached.get("paper_id")}
            continue
        fresh.append((paper, main))
    if not fresh:
        return
    call_key = (str(db.resolve()), profile_id, day)
    if call_key in _CALLED_ON:
        slots = 0                                                 # 이 프로필의 오늘 호출은 이미 했다 — 호출당 300초
    else:
        slots = MAX_EXTERNAL_PER_DAY
    chosen, skipped = fresh[:slots], fresh[slots:]
    for paper, _main in skipped:
        paper["_frontier"]["external"] = {"status": "not_selected"}
        _status(status_path, day, profile_id, paper["arxiv_id"], "external", "외부 미선정·예산 소진")
    if not chosen:
        return
    _CALLED_ON.add(call_key)
    texts = texts or {}
    # 대상 원문은 에이전트에 주지 않는다(프롬프트는 제목·벤치마크·값만). Python 검증이 쓴다 — 조건 인용 대조, 원문이 가리킨 GitHub 저장소.
    targets = [{"paper_id": p["arxiv_id"], "title": p.get("title") or "", "method": "", "benchmark": m["benchmark"],
                "metric": m["metric"], "metric_key": m["metric_key"], "value": m["text"], "direction": m["direction"],
                "existing_methods": list(dict.fromkeys(r["model"] for r in p["_frontier"].get("comparison_methods", m.get("baselines", [])))),
                "source_text": texts.get(p["arxiv_id"], ""),
                "repo_mentions": {x.lower().rstrip(".").removesuffix(".git") for x in _GH_MENTION_RE.findall(texts.get(p["arxiv_id"], ""))}}
               for p, m in chosen]
    try:
        results = (run_external or external_evidence.check)(targets)
    except Exception as error:  # noqa: BLE001
        results = {t["paper_id"]: {"status": "incomplete", "reason": type(error).__name__, "competitors": []} for t in targets}
    for paper, main in chosen:
        res = results.get(paper["arxiv_id"]) or {"status": "incomplete", "reason": "응답 없음", "competitors": []}
        paper["_frontier"]["external"] = res
        _RESULTS[(str(db.resolve()), day, paper["arxiv_id"])] = res
        if res.get("status") == "incomplete":
            _status(status_path, day, profile_id, paper["arxiv_id"], "external", "외부 비교 미완료: " + str(res.get("reason") or "에이전트 실패"))
            for competitor in res.get("competitors") or []:
                if competitor.get("status") == "table_failed":
                    _status(status_path, day, profile_id, paper["arxiv_id"], "external", competitor["reason"])
        elif not any(c.get("status") == "verified" for c in res.get("competitors") or []):
            reasons = [str(c.get("reason") or c.get("status") or "미확인") for c in res.get("competitors") or []]
            _status(status_path, day, profile_id, paper["arxiv_id"], "external",
                    "외부 셀 확인 0: " + (" / ".join(reasons) if reasons else "비교 후보 없음"))
        try:
            frontier_store.save_external(db, paper["arxiv_id"], day, main["bench_key"], main["metric_key"], res["status"], res)
        except Exception as error:  # noqa: BLE001
            print(f"  [성능 동향] 외부 조사 저장 생략: {type(error).__name__}")


# ---------------------------------------------------------------- 메일 문구 — 판정이 아니라 근거 수준

def _better(a: float, b: float, direction: str, metric: str = "") -> bool | None:
    """척도를 맞춘 뒤 견준다. 비율 지표만 0~1 ↔ % 로 맞추고(실측 Group3AD 0.751 vs 87.2), 맞출 수 없으면 None — 견주지 않는다."""
    import external_evidence
    if direction not in ("higher", "lower"):
        return None
    pair = external_evidence.comparable_values(a, b, metric)
    if pair is None or pair[0] == pair[1]:
        return None
    return pair[0] > pair[1] if direction == "higher" else pair[0] < pair[1]


def _verified(fr: dict) -> list[dict]:
    ext = fr.get("external") or {}
    import paper_observations
    return [c for c in ext.get("competitors") or [] if paper_observations.external_visible(c)]


def _same(c: dict) -> bool:
    return bool(c.get("same_conditions")) and not c.get("differences") and not c.get("unverified_differences")


def status_label(fr: dict) -> str:
    main = (fr.get("main") or [None])[0]
    prefix = "성능 선도 주장 · " if fr.get("claims") else ""
    if not main:
        return (prefix or "") + "원문 문장의 성능 주장" if fr.get("sentences") else ""
    ext = fr.get("external") or {}
    verified = _verified(fr)
    same = [c for c in verified if _same(c)]
    if same:
        return prefix + "동일 조건 외부 비교 가능"
    if verified:
        return prefix + "외부 경쟁 결과 확인 · 조건 차이로 직접 비교 안 함"
    if ext.get("status") == "incomplete":
        return prefix + "외부 비교 미완료"
    if ext.get("status") == "done":
        return prefix + "외부 경쟁 결과를 원문 표에서 확인하지 못함"
    if main["compare"]["status"] == "above_observed":
        return prefix + "성능 결과 보고 · 외부 검증 대상"
    return prefix + "성능 결과 보고"


def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").removeprefix("www.")


def block_lines(fr: dict) -> list[tuple[str, str]]:
    """[(글, 링크 URL 또는 "")]. 첫 줄은 상태 라벨. 비어 있으면 성능 동향을 싣지 않는다."""
    label = status_label(fr)
    if not label:
        return []
    lines: list[tuple[str, str]] = [(label, "")]
    main = (fr.get("main") or [None])[0]
    if not main:
        s = fr["sentences"][0]
        where = f" [S{s['index']:04d}]" if s.get("index") else " (초록)"
        lines.append((f"원문 주장: “{s['sentence']}”{where} — 표 구조가 없어 수치 비교는 하지 않음", ""))
        if fr.get("unsupported") == "non_arxiv":
            lines.append(("arXiv 밖 논문 — 표 분석·외부 비교는 지원하지 않음", ""))
        return lines
    for r in fr["main"]:
        lines.append((f"이 논문: {r['benchmark']} · {r['metric']} {r['text']} (원문 표 {r['model']} 행)", ""))
    verified = _verified(fr)
    for c in verified:
        import paper_observations
        lines.append(paper_observations.external_line(c))
    if verified and not all(_same(c) for c in verified):
        lines.append(("→ 평가 조건이 달라 직접적인 우열 판정은 하지 않음", ""))
    ext = fr.get("external") or {}
    unchecked = [c for c in ext.get("competitors") or [] if c.get("status") in ("no_structure", "not_found", "fetch_failed", "table_failed", "unofficial_repo")]
    if unchecked:
        hosts = ", ".join(dict.fromkeys(_host(c.get("source_url") or "") for c in unchecked))
        lines.append((f"표에서 수치를 확인하지 못한 경쟁 후보 {len(unchecked)}건({hosts}) — 수치는 싣지 않음", ""))
    if ext.get("unverified_sources"):
        lines.append((f"미확인 외부 출처 {ext['unverified_sources']}건 — 판정에 쓰지 않음", ""))
    if ext.get("status") == "incomplete":
        lines.append(("외부 비교 미완료 — 논문 자체 결과만 표시", ""))
    if ext.get("cached_from"):
        lines.append((f"외부 경쟁 결과는 {ext.get('checked_on')} 같은 벤치마크 조사 재사용", ""))
    return lines


def _same_scale(main: dict, best: dict) -> bool:
    """두 값이 같은 척도(0~1 비율 대 0~100 백분율)로 보일 때만 대소를 말한다. 관측 비교는 1 이하 값을 비율로 보고 ×100 해서,
    "0.8%" 를 80 으로 읽어 70% 보다 높다고 했다(Codex 검토 2026-11-19 재현) — 척도를 모르면 고른 이유를 쓰지 않는다."""
    a, b = main.get("value"), best.get("value")
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (a, b)):
        return False
    if "%" in str(main.get("text") or "") and abs(a) <= 1:
        return False                    # 명시 % 인데 1 이하 — 비율로 바뀌어 비교됐을 수 있다
    return (abs(a) <= 1) == (abs(b) <= 1)


def reading_point(paper: dict) -> str:
    """`고른 이유` — 성능 근거가 실제로 있을 때만 쓴다. 칭찬·추천·점수 금지(사용자 결정 2026-09-30). Python 템플릿이라 LLM 이 쓰지 않는다.
    2026-11-19 사용자: "고른 이유는 타당한 이유가 있을 때만 — 관심 키워드에 해당 같은 건 쓰지 말라". 키워드는 바로 아래 칩이 이미 말하고,
    "외부 비교는 마치지 못함"·"본문을 확보하지 못함" 같은 확인 상태는 고른 이유가 아니라 성능 비교 상자·상세 분석의 몫이다. 그래서 남는 것은
    ① 평가 조건을 출처로 대조한 외부 결과가 있다 ② 외부 확인 전이지만 우리가 모아 둔 같은 벤치마크·지표 값보다 앞선다(조건 미확인을 밝힌다) 둘뿐이다.
    이 문장은 반응 가중치 학습 입력이 아니다 — `feedback_weights` 는 사용자 클릭만 읽는다."""
    import paper_observations
    fr = paper.get("_frontier") or {}
    main = (fr.get("main") or [None])[0]
    if not main:
        return ""
    head = paper_observations.latex_display(f"{main['benchmark']}에서 {main['metric']} ") + f"{paper_observations.row_value(main)}를 보고"
    verified = _verified(fr)
    if verified:
        # 카드 비교 상자와 같은 판정(Codex 검토 P2: 카드는 "조건이 같다" 고, 읽을 포인트는 "일부만 기록" 이라고 달리 말했다).
        if all(_same(c) for c in verified) and any(paper_observations.conditions_verified(c) for c in verified):
            return head + "했고, 평가 조건 4가지를 출처 인용으로 대조한 외부 결과가 있음."
        return ""          # 조건이 다르거나 일부만 대조됨 — 이유가 아니라 주의 사항이고, 비교 상자가 이미 말한다
    if main["compare"]["status"] == "above_observed" and _same_scale(main, (main["compare"].get("best") or {})):
        word = "낮음" if main.get("direction") == "lower" else "높음"
        return head + f"했고, 지금까지 모은 같은 벤치마크·지표 값보다 {word}(평가 조건 미확인)."
    return ""
