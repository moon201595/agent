"""③ 본문 확보 — HTML 판이 없는 논문(학술지)의 그림. 받아 둔 PDF 에서 그림이 놓인 자리를 찾아 그 부분만 화면처럼 그린다. LLM 미사용.

PDF 는 신뢰하지 않는 입력이고 그리는 엔진(PDFium)은 네이티브 코드다(규칙 4). 그래서 이 파일을 bwrap 샌드박스 안에서 따로 실행한다 — 네트워크·홈·저장소가
보이지 않고, 읽을 수 있는 것은 시스템 라이브러리와 그 PDF 하나다. 메모리·시간·출력 크기 상한이 있다. 샌드박스가 없으면 격리 없이 돌지 않고 그림 없이 간다(규칙 6).

자리 찾기: 그림 설명("Figure 1.") 바로 위에서 본문 문단·다른 설명·쪽 머리글에 닿기 전까지. 범위가 불확실하면 포기하지 않고 **그 쪽 전체를 줄여서** 싣는다
(그림은 전체가 보이게 2026-12-24, "포기는 안돼, 전체적인 이미지 사이즈를 줄이면 되지" 2026-12-29 사용자 결정).
"""
from __future__ import annotations

import json
import math
import re
import struct
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

MAX_PAGES, MAX_OBJECTS = 60, 60_000
MAX_PDF_BYTES, MAX_OUT_BYTES, MAX_SPOTS_BYTES = 80_000_000, 40_000_000, 100_000
MEMORY_BYTES, CPU_S = 2_000_000_000, 60
MAX_PARTS = 12                      # 이보다 많은 쪽에 이어진 그림은 일부만 싣지 않고 링크로 둔다
PAGE_HEIGHT = 1700                  # 쪽 전체로 싣는 그림은 글자가 작다 — 저장은 크게 하고 메일에서 줄여 놓는다
PIXELS = 2000                       # 자른 그림의 폭. 저장할 때 `brief_figures.shrink` 가 메일 크기로 줄인다
_SITE = Path(sysconfig.get_paths()["purelib"])
_PACKAGES = ("pypdfium2", "pypdfium2_raw", "pypdfium2_cfg", "pypdfium2_cfg.py", "PIL", "pillow.libs")


# ── 부르는 쪽 ─────────────────────────────────────────────────────────────────────────
def _command(pdf: Path, args: list[str]) -> list[str]:
    # 상한은 샌드박스 밖에서 건다 — 안쪽 코드가 장악돼도 풀 수 없다. 출력은 파일이라 크기 상한(fsize)이 먹는다
    cmd = ["prlimit", f"--as={MEMORY_BYTES}", f"--cpu={CPU_S}", f"--fsize={MAX_OUT_BYTES}", "--core=0", "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--ro-bind", "/usr", "/usr"]
    for name in ("lib", "lib64", "bin"):                     # 배포판에 따라 /usr 안을 가리키는 링크다
        cmd += ["--symlink", f"usr/{name}", f"/{name}"]
    for name in _PACKAGES:
        if (_SITE / name).exists():
            cmd += ["--ro-bind", str(_SITE / name), f"/site/{name}"]
    return cmd + ["--ro-bind", str(Path(__file__).resolve()), "/site/worker.py", "--ro-bind", str(Path(pdf).resolve()), "/in.pdf", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
                  "--chdir", "/tmp", "/usr/bin/" + Path(sys.executable).resolve().name, "-I", "/site/worker.py", *args]


def _run(pdf: Path, args: list[str], timeout: float) -> bytes:
    if Path(pdf).stat().st_size > MAX_PDF_BYTES:
        raise ValueError("PDF 가 너무 큼")
    with tempfile.TemporaryFile() as out:
        done = subprocess.run(_command(pdf, args), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL, timeout=timeout, check=False)
        out.seek(0)
        data = out.read(MAX_OUT_BYTES + 1)
    if done.returncode or not data or len(data) > MAX_OUT_BYTES:
        raise ValueError(f"PDF 그림 실패({done.returncode})")
    return data


def locate(pdf: Path, timeout: float = 60) -> dict[str, dict]:
    """{그림 번호: {parts: [[쪽, 상자 네 값], ...], whole}}. whole 이면 그림만 가르지 못해 쪽 전체다. 여러 쪽에 이어진 그림은 parts 가 여럿이다."""
    raw = _run(pdf, ["locate"], timeout)
    if len(raw) > MAX_SPOTS_BYTES:
        raise ValueError("자리 목록이 너무 큼")
    data = json.loads(raw)
    out = {}
    for number, spot in data.items() if isinstance(data, dict) else ():
        parts = spot.get("parts") if isinstance(spot, dict) else None
        if re.fullmatch(r"\d{1,2}", str(number)) and isinstance(parts, list) and 0 < len(parts) <= MAX_PARTS and all(isinstance(p, list) and len(p) == 5 and _valid(p[0], p[1:]) for p in parts):
            out[str(number)] = {"parts": parts, "whole": spot.get("whole") is True}
    return out


def _valid(page, box) -> bool:
    """샌드박스에서 나온 값도 믿지 않는다 — 쪽 번호의 범위, 유한한 좌표, 좌우·위아래의 순서."""
    return (type(page) is int and 0 <= page < MAX_PAGES and isinstance(box, list) and len(box) == 4 and all(type(v) in (int, float) and math.isfinite(v) and 0 <= v < 20_000 for v in box)
            and box[0] < box[2] and box[1] < box[3])


def capture(pdf: Path, spot: dict, dest: Path, timeout: float = 60) -> dict:
    """그 자리를 그려 dest(JPEG)에 쓴다. {file, width, height}. 실패는 예외로 — 부르는 쪽이 링크로 간다."""
    from brief_figures import MAX_HEIGHT, shrink
    png = _run(pdf, ["draw", *(str(p[0]) if k == 0 else f"{p[k]:.2f}" for p in spot["parts"] for k in range(5))], timeout)
    # 푸는 일은 샌드박스 밖이다 — 압축된 크기는 작아도 풀면 큰 그림을 풀기 전에 거른다(Codex 검토 2026-12-29)
    if png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR" or len(png) < 24:
        raise ValueError("PNG 가 아님")
    wide, high = struct.unpack(">II", png[16:24])
    if not (0 < wide <= PIXELS + 10 and 0 < high <= 2 * PIXELS + 10):
        raise ValueError("그림이 너무 큼")
    data, width, height = shrink(png, PAGE_HEIGHT if spot["whole"] or len(spot["parts"]) > 1 else MAX_HEIGHT)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return {"file": dest.name, "width": width, "height": height, "whole": spot["whole"]}


# ── 자리 찾기(순수 계산 — 좌표는 왼쪽 위가 0) ─────────────────────────────────────────
_FIG = r"(?:F\s?ig\s?u\s?r\s?e|FIG\s?U\s?R\s?E|Fig|FIG)\s?\.?\s?"          # 글자 사이가 벌어진 PDF("Figur e 1.")가 있다
# "Figure 1. …", "Fig 1 . …", 번호만 있는 줄("FIGURE 1"). "Figure 1.2" 와 문장("Fig 1 shows")은 아니다
_CAPTION = re.compile(_FIG + r"(\d{1,2})(?:\s?[.:|—–](?!\d)|\s(?=[A-Z(])|\s?$)")
_ANY_CAPTION = re.compile(r"(?:" + _FIG + r"|(?:T\s?able|TABLE|Algorithm)\s?)[A-Z]?\.?\d{1,2}\b")


def _over(a: list[float], b: list[float]) -> float:
    """가로로 겹치는 폭."""
    return min(a[2], b[2]) - max(a[0], b[0])


def _ruled(marks: list[list[float]]) -> list[list[float]]:
    """네 개의 선으로 두른 테두리. 선이 아주 많은 쪽(촘촘한 눈금)에서는 긴 것만 견준다 — 조합이 세제곱으로 는다(Codex 검토 2026-12-29)."""
    flat = sorted({tuple(m) for m in marks if m[3] - m[1] < 3 and m[2] - m[0] > 100}, key=lambda m: m[0] - m[2])[:120]
    tall = sorted({tuple(m) for m in marks if m[2] - m[0] < 3 and m[3] - m[1] > 40}, key=lambda m: m[1] - m[3])[:120]
    return [[a[0], a[1], a[2], b[3]] for a in flat for b in flat if b[1] - a[1] > 40 and abs(a[0] - b[0]) < 3 and abs(a[2] - b[2]) < 3
            and all(any(abs(t[0] - x) < 4 and t[1] < a[1] + 4 and t[3] > b[1] - 4 for t in tall) for x in (a[0], a[2]))]


def _sentence(text: str) -> bool:
    """"Fig. 11. shows a grouped bar graph" — 설명처럼 시작하는 본문이다. 같은 번호의 진짜 설명이 있으면 그쪽을 믿는다."""
    return bool(re.match(_CAPTION.pattern + r"\s*[a-z]{2,}\b(?!-)", text))


def _same(text: str) -> str:
    return re.sub(r"\W+|\d+", "", text).lower()


def _chain(queue: list, retry: list):
    """queue 를 다 돌고, 도는 동안 retry 에 쌓인 것을 한 번 더 돈다."""
    yield from queue
    yield from list(retry)


def running_heads(pages: list[list[dict]], heights: list[float]) -> set[str]:
    """여러 쪽의 맨 위 **같은 높이**에 되풀이되는 줄(학술지 이름·권호). 숫자는 빼고 견준다. 그림 속 "Input"·"Conv" 도 되풀이되므로 짧은 말은 세 쪽부터 센다.
    같은 모양의 그림 두 장이 열 이름을 되풀이하기도 한다(b8fe34a40a 그림 5) — 머리글이면 적어도 넷 중 한 쪽에 있다."""
    least = 0.25 * len(pages)
    seen: dict[str, list[float]] = {}
    for lines, height in zip(pages, heights):
        for key, top in {_same(ln["text"]): ln["box"][1] for ln in lines if ln["box"][3] < 0.14 * height}.items():
            if len(key) >= 3:
                seen.setdefault(key, []).append(top)
    return {key for key, tops in seen.items() if any(sum(abs(t - u) < 3 for u in tops) >= max(least, 2 if len(key) >= 8 else 3) for t in tops)}


def running_marks(pages: list[list[list[float]]], heights: list[float]) -> set[tuple]:
    """쪽마다 맨 위 같은 자리에 되풀이되는 로고·띠."""
    count: dict[tuple, int] = {}
    for marks, height in zip(pages, heights):
        for key in {tuple(round(v) for v in m) for m in marks if m[3] < 0.14 * height}:
            count[key] = count.get(key, 0) + 1
    return {key for key, n in count.items() if n >= max(3, 0.25 * len(pages))}


def captions_above(pages: list[tuple]) -> bool:
    """설명이 그림 위에 붙는 학술지(JMIR)인가. 이런 논문에서 설명 위를 자르면 **앞 그림**이 나온다. 한쪽에만 그림이 있는 설명으로 센다.
    간격이 넓은 학술지도 있어 100 까지 본다. 반반이면 위에 붙는 것으로 본다 — 틀려도 쪽 전체가 실릴 뿐이다."""
    ups = downs = 0
    for lines, marks, width, height in pages:
        pictures = [m for m in marks if 0.01 * width * height < (m[2] - m[0]) * (m[3] - m[1]) < 0.8 * width * height]
        for ln in lines:
            if _CAPTION.match(ln["text"]):
                box = ln["box"]
                up = any(_over(p, box) > 0 and -3 < box[1] - p[3] < 100 for p in pictures)
                down = any(_over(p, box) > 0 and -3 < p[1] - box[3] < 100 for p in pictures)
                ups, downs = ups + (up and not down), downs + (down and not up)
    return downs > 0 and downs >= ups


def find_spots(lines: list[dict], marks: list[list[float]], width: float, height: float, heads: set[str] = frozenset()) -> dict[str, list[float]]:
    """한 쪽의 {그림 번호: 상자}. 그림의 범위가 불확실한 번호는 뺀다 — 부르는 쪽이 쪽 전체로 싣는다. lines 는 글줄 {box, text}, marks 는 사진·선·면의 상자, heads 는 쪽 머리글."""
    out: dict[str, list[float]] = {}
    head = max((ln["box"][3] for ln in lines if ln["box"][3] < 0.14 * height and _same(ln["text"]) in heads), default=0.0)
    marks = [m for m in marks if (m[2] - m[0]) * (m[3] - m[1]) < 0.8 * width * height and m[2] > 0 and m[0] < width
             and not (head and m[1] <= head + 6 and m[3] < head + 24)]       # 머리글의 줄과 띠
    pictures = [m for m in marks if m[3] - m[1] > 4 and m[2] - m[0] > 4]
    sizes = sorted(ln["box"][3] - ln["box"][1] for ln in lines if len(ln["text"]) > 40)
    body = sizes[len(sizes) // 2] if sizes else 10.0

    def prose(ln: dict) -> bool:
        """본문 문단의 줄인가. 그림 속 글은 짧거나 띄엄띄엄하다."""
        text, box = ln["text"], ln["box"]
        letters = sum(c.isalpha() for c in text)
        return len(text) >= 38 and letters > 0.6 * len(text) and len(text.split()) >= 5 and box[2] - box[0] > 0.25 * width and box[3] - box[1] < 1.6 * body

    def column_name(ln: dict) -> bool:
        """그림 여러 장 위에 한 줄로 놓인 열 이름("Noiseless 30dB 20dB")인가. 표의 행은 그림과 짝이 안 맞는다."""
        row = [w["box"] for w in lines if abs(w["box"][1] - ln["box"][1]) < 0.5 * body]
        under = {tuple(p) for b in row for p in pictures if p[0] <= (b[0] + b[2]) / 2 <= p[2] and p[2] - p[0] < 0.3 * width and -1 < p[1] - b[3] < 2.5 * body}
        return len(under) >= 2 and len(under) >= len(row)

    boxed = _ruled(marks)
    # 문단의 마지막 줄은 짧아서 본문으로 안 보인다 — 본문 바로 아래에 붙은 같은 크기의 줄도 본문이다
    paragraph = [prose(ln) for ln in lines]
    for _ in range(2):
        for k, ln in enumerate(lines):
            size = ln["box"][3] - ln["box"][1]
            paragraph[k] = paragraph[k] or any(
                paragraph[j] and -1 < ln["box"][1] - up["box"][3] < 0.9 * body and _over(ln["box"], up["box"]) > 0 and 0.75 * body < size < 1.3 * body
                and not column_name(ln)
                for j, up in enumerate(lines[max(0, k - 11):k + 12], max(0, k - 11)))
    margins = [ln["box"][0] for ln, yes in zip(lines, paragraph) if yes and len(ln["text"]) > 38]

    def title(box: list[float], text: str) -> bool:
        """그림 위에 놓인 절 제목·출처 줄. 본문 크기 이상이고 본문의 왼쪽 끝에 맞춰 있다. "(a)" 는 그림의 것이다."""
        return box[3] - box[1] > 0.9 * body and any(abs(box[0] - x) < 3 for x in margins) and sum(c.isalpha() for c in text) >= 4 and not text.startswith("(")

    def reach(box: list[float]) -> float:
        """그림에서 이만큼 떨어진 글까지 그림의 글로 본다. 세로로 쓴 이름은 조금 더 떨어져 있다."""
        return (3.5 if box[3] - box[1] > 2 * (box[2] - box[0]) else 2) * body

    retry: list[tuple[int, list[float]]] = []
    queue = [(k, None) for k in range(len(lines))]
    for k, wider in _chain(queue, retry):
        ln = lines[k]
        m = _CAPTION.match(ln["text"])
        if not m or len(_CAPTION.findall(ln["text"])) > 1:   # 두 단의 설명이 한 줄로 이어졌으면 어느 그림인지 모른다
            continue
        if _sentence(ln["text"]) and any((o := _CAPTION.match(w["text"])) and o[1] == m[1] and not _sentence(w["text"]) for w in lines):
            continue
        cap = list(ln["box"])
        for nxt in lines[k + 1:k + 12]:                      # 설명의 나머지 줄 — 설명 전체의 폭으로 어느 단인지 안다
            if nxt["box"][1] - cap[3] > 0.9 * body or nxt["box"][1] < cap[1] - 1 or _over(cap, nxt["box"]) < 0 or _ANY_CAPTION.match(nxt["text"]):
                break
            cap = [min(cap[0], nxt["box"][0]), cap[1], max(cap[2], nxt["box"][2]), max(cap[3], nxt["box"][3])]
        above = [p for p in pictures if p[3] <= cap[1] + 3]
        near = sorted((p for p in above if _over(p, cap) > 0), key=lambda p: -p[3])
        if not near or cap[1] - near[0][3] > 5 * body:       # 바로 위에 그림이 없다(설명이 위에 붙는 학술지이거나 글뿐)
            continue
        # 그림과 설명을 함께 두른 테두리가 있으면(Frontiers) 그 안의 것이 전부 그림이다
        frames = sorted((f for f in [*marks, *boxed] if f[0] < cap[0] and f[2] > cap[2] and f[1] < near[0][1] and f[3] > cap[3] - 1), key=lambda f: (f[2] - f[0]) * (f[3] - f[1]))
        if frames:
            f = frames[0]
            if not any(yes and w["box"][0] >= f[0] - 1 and w["box"][2] <= f[2] + 1 and w["box"][1] >= f[1] - 1 and w["box"][3] <= cap[1] + 1 for w, yes in zip(lines, paragraph)):
                out[m[1]] = [f[0] + 1.5, f[1] + 1.5, f[2] - 1.5, cap[1] - 0.5]       # 흰 여백은 shrink 가 자른다
                continue
        # 막는 줄: 그림 위에 있는 본문·다른 설명. 가로로 겹치는 것만
        span = wider or [min([cap[0], *(p[0] for p in near[:1])]), 0, max([cap[2], *(p[2] for p in near[:1])]), 0]
        for _ in range(6):                                   # 그림이 넓어지면 막는 줄도 다시 본다
            walls = [(w["box"][3], w["text"]) for w, text_line in zip(lines, paragraph) if w["box"][3] <= cap[1] and _over(w["box"], span) > 0
                     and (_ANY_CAPTION.match(w["text"]) or text_line and not any(p[0] <= w["box"][0] and p[1] <= w["box"][1] and p[2] >= w["box"][2] and p[3] >= w["box"][3] for p in above))]
            top, wall = max([(head, ""), *walls])
            inside = [p for p in above if p[1] >= top - 2 and _over(p, span) > 0]
            wide = [min([span[0], *(p[0] for p in inside)]), 0, max([span[2], *(p[2] for p in inside)]), 0]
            if wide == span:
                break
            span = wide
        cut = [p for p in above if p[1] < top - 2 < p[3] - 6 and _over(p, span) > 2]
        if not inside or cut or re.match(r"(?i)table|algorithm", wall):       # 표 제목은 표 위에 있다 — 그 아래에 표가 끼어 있다
            continue
        art = [min(p[0] for p in inside), min(p[1] for p in inside), max(p[2] for p in inside), max(p[3] for p in inside)]
        # 그림에 딸린 글(축 이름·범례·(a)). 막는 줄 아래, 그림과 맞닿은 것만 — 쪽 머리글은 떨어져 있다
        texts = [t["box"] for t in lines if top - 1 <= t["box"][1] and t["box"][3] <= cap[1] + 1 and _over(t["box"], span) > 0
                 and not (t["box"][3] <= art[1] + 2 and title(t["box"], t["text"]))]
        # 양 끝에 붙은 짧은 글(화살표 끝의 "x"·"y")과 세로로 쓴 이름은 그림의 폭 밖에 있다. 옆 단의 본문은 길다. 맞닿은 것만 아래에서 고른다
        side = [span[0] - 6 * body, 0, span[2] + 6 * body, 0]
        texts += [t["box"] for t, text_line in zip(lines, paragraph) if (len(t["text"]) <= 12 or t["box"][3] - t["box"][1] > 2 * (t["box"][2] - t["box"][0])) and not text_line and t["box"] not in texts and _over(t["box"], side) > 0
                  and art[1] - 1.5 * body <= t["box"][1] and t["box"][3] <= art[3] + 2 and not title(t["box"], t["text"])]
        drawn = art                                          # 글을 더하기 전, 사진·선만의 범위
        for _ in range(8):
            grown = [t for t in texts if t[1] < art[3] + 2.2 * body and t[3] > art[1] - 2.2 * body and _over(t, [art[0] - reach(t), 0, art[2] + reach(t), 0]) > 0]
            wide = [min([art[0], *(t[0] for t in grown)]), min([art[1], *(t[1] for t in grown)]), max([art[2], *(t[2] for t in grown)]), max([art[3], *(t[3] for t in grown)])]
            if wide == art:
                break
            art = wide
        # 같은 높이에 떨어져 있는 패널. 제 설명이 따로 있지 않으면 이 그림의 일부일 수 있다 — 한쪽만 싣지 않는다(Codex 검토 2026-12-29)
        # 넓힌 뒤에는 그 폭의 글까지 다시 모아야 하므로 처음부터 다시 돈다
        beside = [p for p in pictures if p not in inside and _over(p, art) <= 2 and min(p[3], art[3]) - max(p[1], art[1]) > 0.5 * (p[3] - p[1]) and p[3] - p[1] > 1.2 * body]
        others = [w["box"] for w in lines if w is not ln and _ANY_CAPTION.match(w["text"])]

        def owned(p: list[float]) -> bool:
            """다른 설명의 것인가 — 그 설명과 가로로 겹치거나, 나란한 단에서 비슷한 높이의 설명이 같은 쪽에 있다(조각난 그림은 짧은 설명과 안 겹친다)."""
            return any(_over(w, p) > 0 and p[3] - 3 <= w[1] < p[3] + 8 * body or abs(w[1] - cap[1]) < 8 * body and (w[0] >= art[2] - 2 and p[0] >= art[2] - 2 or w[2] <= art[0] + 2 and p[2] <= art[0] + 2) for w in others)
        loose = [p for p in beside if not owned(p)]
        if loose:
            if not wider and all(p in above for p in loose):     # 설명보다 아래까지 내려온 패널은 상자 하나로 못 담는다
                retry.append((k, [min(span[0], *(p[0] for p in loose)), 0, max(span[2], *(p[2] for p in loose)), 0]))
            continue
        for rule in marks:                                   # 그림 안의 표·축의 가로줄이 옆으로 더 나가 있으면 거기까지
            if art[1] + 2 < rule[1] and rule[3] < art[3] - 2 and _over(rule, art) > 0 and (rule[0] < art[0] or rule[2] > art[2]):
                art = [min(art[0], rule[0]), art[1], max(art[2], rule[2]), art[3]]
        # 바로 위가 표다 — 표의 행이 딸려 온다
        tables = [w["box"] for w in lines if re.match(r"(?i)t\s?able|algorithm", w["text"]) and _ANY_CAPTION.match(w["text"]) and _over(w["box"], art) > 0 and w["box"][3] <= art[1] + body]
        if tables and art[1] - max(t[3] for t in tables) < 3 * body:
            continue
        # 사진의 빈 위쪽에 앞 문단이 겹쳐 놓인 쪽이 있다. 문단은 바깥의 본문에서 이어져 들어온다 — 그 아래부터 그림이다
        start = art[1]
        for t, text_line in zip(lines, paragraph):
            box = t["box"]
            if _over(box, art) > 0 and box[1] < start + 0.9 * body and box[3] > start + 0.5 and box[3] < art[1] + 0.35 * (art[3] - art[1]) and (text_line or title(box, t["text"])):
                start = box[3] + 0.5
        floor = start if start > art[1] else top + 0.5         # 잘라 낸 문단의 끝 글자가 여백으로 다시 들어오지 않게
        art = [art[0], start, art[2], art[3]]
        # 경계에 걸친 글은 그림의 글이면 넣고, 본문이면 범위를 잘못 잡은 것이다
        crossing = [(t["box"], yes) for t, yes in zip(lines, paragraph) if t is not ln and min(t["box"][2], art[2]) - max(t["box"][0], art[0]) > 3 and min(t["box"][3], art[3]) - max(t["box"][1], art[1]) > 3
                    and (t["box"][0] < art[0] - 3 or t["box"][2] > art[2] + 3 or t["box"][1] < art[1] - 3 or t["box"][3] > art[3] + 3)]
        if any(yes for _, yes in crossing):
            continue
        for box, _ in crossing:
            art = [min(art[0], box[0]), min(art[1], box[1]), max(art[2], box[2]), max(art[3], min(box[3], cap[1] - 1))]
        # 넓힌 범위에 본문이 들어왔다(옆 단의 글)
        if any(yes and w["box"][0] >= art[0] - 2 and w["box"][2] <= art[2] + 2 and w["box"][1] >= art[1] and w["box"][3] <= art[3] and wider for w, yes in zip(lines, paragraph)):
            continue
        if art[2] - art[0] < 0.12 * width or art[3] - art[1] < 0.06 * height:
            continue
        pad = 3.0
        out[m[1]] = [max(0.0, art[0] - pad), max(0.0, min(art[1], max(art[1] - pad, floor))), min(width, art[2] + pad), min(cap[1] - 0.5, art[3] + pad)]
    return out


def choose(pages: list[tuple], heads: set[str]) -> dict[str, dict]:
    """논문 전체의 {그림 번호: {parts, whole}}. 그림만 가르지 못한 번호는 설명이 있는 쪽 전체다."""
    exact: dict[str, list[list]] = {}
    seen: dict[str, list[tuple[bool, bool, int, bool]]] = {}
    turned = [marks is None for _, marks, _, _ in pages]         # 돌려 놓은 쪽은 무엇이 어디 있는지 모른다
    pages = [(lines, marks or [], width, height) for lines, marks, width, height in pages]
    pictured = [odd or any((m[2] - m[0]) * (m[3] - m[1]) > 0.02 * width * height for m in marks) for odd, (_, marks, width, height) in zip(turned, pages)]
    logos = running_marks([p[1] for p in pages], [p[3] for p in pages])
    # 쪽 맨 위에 놓인 그림 테두리의 윗변도 여러 쪽에 되풀이된다 — 로고로 보고 빼면 테두리가 사라진다(68c24a2959 그림 1)
    tops = [{round(f[1]) for f in _ruled(marks)} for _, marks, _, _ in pages]
    pages = [(lines, [m for m in marks if tuple(round(v) for v in m) not in logos or m[3] - m[1] < 3 and round(m[1]) in top], width, height) for (lines, marks, width, height), top in zip(pages, tops)]
    above = captions_above(pages)
    real = {(m[1], n) for n, p in enumerate(pages) for ln in p[0] if (m := _CAPTION.match(ln["text"])) and not _sentence(ln["text"])}
    known = {number for number, _ in real}
    for n, (lines, marks, width, height) in enumerate(pages):
        boxes = {} if above else find_spots(lines, marks, width, height, heads)
        for number, box in boxes.items():
            if (number, n) in real or number not in known:
                exact.setdefault(number, []).append([n, *box])
        for ln in lines:
            for number in _CAPTION.findall(ln["text"]) if _CAPTION.match(ln["text"]) else ():
                # 설명만 다음 쪽 맨 위로 넘어간 그림은 앞 쪽에 있다. 본문의 "Figure 1. Using …" 도 줄 첫머리에 올 수 있어 그림이 놓인 쪽을 먼저 고른다
                box = ln["box"]
                over = not above and number not in boxes and not turned[n] and n > 0 and pictured[n - 1] and box[3] < 0.2 * height and not any(m[3] <= box[1] + 3 and m[3] - m[1] > 20 for m in marks)
                at = n - 1 if over else n
                seen.setdefault(number, []).append((_sentence(ln["text"]), not pictured[at], at, bool(re.search(r"\bCont(?:\.|inued|\b)", ln["text"][:40]))))
    out: dict[str, dict] = {}
    for number, places in seen.items():
        numbers = sorted({p[2] for p in places})
        if any(p[3] for p in places) and len(numbers) > 1:      # "Figure 9. Cont." — 이어진 쪽을 모두 싣는다
            by_page = {p[0]: p for p in exact.get(number, [])}
            if len(numbers) > MAX_PARTS:
                continue
            parts = [by_page.get(n) or [n, 0, 0, pages[n][2], pages[n][3]] for n in numbers]
            out[number] = {"parts": parts, "whole": any(n not in by_page for n in numbers)}
        elif number in exact:
            out[number] = {"parts": exact[number][:1], "whole": False}
        else:
            n = min(places)[2]
            out[number] = {"parts": [[n, 0, 0, pages[n][2], pages[n][3]]], "whole": True}
    return out


# ── 샌드박스 안 ───────────────────────────────────────────────────────────────────────
def _page_items(page) -> tuple[list[dict], list[list[float]] | None]:
    """(글줄, 사진·선·면). 좌표를 **보이는 영역**의 왼쪽 위 기준으로 바꾼다 — 원점이 0 이 아닌 쪽에서 그림이 잘렸다(Codex 검토 2026-12-29).
    돌려 놓은 쪽은 좌표가 어긋나므로 글줄과 None 을 준다(그 쪽의 그림은 쪽 전체로 싣는다)."""
    import pypdfium2.raw as raw
    x0, y0, x1, height = page.get_bbox()
    turned = page.get_rotation() or abs(x1 - x0 - page.get_width()) > 1 or abs(height - y0 - page.get_height()) > 1
    text = page.get_textpage()
    lines: list[dict] = []
    for i in range(min(text.count_rects(), 6000)):
        left, bottom, right, up = text.get_rect(i)
        part = text.get_text_bounded(left, bottom, right, up).replace("\r\n", " ").strip()
        if not part:
            continue
        box, last = [left - x0, height - up, right - x0, height - bottom], lines[-1]["box"] if lines else None
        # 같은 줄의 조각(굵은 "Figure 1." 과 뒷말)을 잇는다
        if last and min(box[3], last[3]) - max(box[1], last[1]) > 0.5 * min(box[3] - box[1], last[3] - last[1]) and -2 < box[0] - last[2] < 1.2 * (last[3] - last[1]):
            lines[-1] = {"text": lines[-1]["text"] + " " + part, "box": [min(last[0], box[0]), min(last[1], box[1]), max(last[2], box[2]), max(last[3], box[3])]}
        else:
            lines.append({"text": part, "box": box})
    if turned:
        return lines, None
    rows: dict[int, list[list[float]]] = {}                  # 높이로 나눠 둔다 — 글자마다 모든 줄을 훑지 않게
    for ln in lines:
        for y in range(int(ln["box"][1] - 2) // 20, int(ln["box"][3] + 2) // 20 + 1):
            rows.setdefault(y, []).append(ln["box"])
    for k, obj in enumerate(page.get_objects(filter=(raw.FPDF_PAGEOBJ_TEXT,), max_depth=4)):
        if k > 3000:
            break
        left, bottom, right, up = obj.get_bounds()           # 글자로 안 읽히는 글(글꼴에 문자 표가 없다)도 그림의 이름표다 — 자리만 남긴다
        x, y = (left + right) / 2 - x0, height - (bottom + up) / 2
        if obj.level == 0 and right - left > 1 and up - bottom > 1 and not any(b[0] - 2 <= x <= b[2] + 2 and b[1] - 2 <= y <= b[3] + 2 for b in rows.get(int(y) // 20, ())):
            lines.append({"text": "", "box": [left - x0, height - up, right - x0, height - bottom]})
    marks = []
    kinds = (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_PATH, raw.FPDF_PAGEOBJ_SHADING, raw.FPDF_PAGEOBJ_FORM)
    skip, inside = 99, []                                    # 쪽 전체를 감싼 묶음(Form)은 풀어서 안을 본다. 그대로 두면 그림이 하나도 안 보인다(IJRASET)
    for k, obj in enumerate(page.get_objects(filter=kinds, max_depth=4)):
        if k > MAX_OBJECTS:
            raise ValueError("그림 요소가 너무 많음")
        if obj.level > skip:
            continue
        skip, inside = 99, [f for f in inside if f[0] < obj.level]
        left, bottom, right, up = obj.get_bounds()
        if inside:                                           # 묶음 밖으로 나간 부분은 안 보인다
            clip = inside[-1][1]
            left, bottom, right, up = max(left, clip[0]), max(bottom, clip[1]), min(right, clip[2]), min(up, clip[3])
            if left > right or bottom > up:
                continue
        if obj.type == raw.FPDF_PAGEOBJ_FORM:
            plain = all(abs(a - b) < 0.001 for a, b in zip(obj.get_matrix().get(), (1, 0, 0, 1, 0, 0)))
            if plain and (right - left) * (up - bottom) > 0.4 * (x1 - x0) * (height - y0):
                inside.append((obj.level, (left, bottom, right, up)))
                continue
            skip = obj.level
        marks.append([left - x0, height - up, right - x0, height - bottom])
    return lines, marks


def _worker(argv: list[str]) -> None:
    import io
    sys.path.insert(0, "/site")
    import pypdfium2
    pdf = pypdfium2.PdfDocument("/in.pdf")
    if argv[0] == "locate":
        pages = [(*_page_items(page), page.get_width(), page.get_height()) for page in (pdf[n] for n in range(min(len(pdf), MAX_PAGES)))]
        sys.stdout.write(json.dumps(choose(pages, running_heads([p[0] for p in pages], [p[3] for p in pages]))))
        return
    images = []
    for at in range(1, len(argv), 5):
        page, box = pdf[int(argv[at])], [float(v) for v in argv[at + 1:at + 5]]
        width, height = page.get_width(), page.get_height()
        scale = min(6.0, PIXELS / max(1.0, box[2] - box[0]), 2 * PIXELS / max(1.0, box[3] - box[1]))
        images.append(page.render(scale=scale, crop=(box[0], max(0.0, height - box[3]), max(0.0, width - box[2]), box[1])).to_pil().convert("RGB"))
    image = images[0]
    if len(images) > 1:                                      # 여러 쪽에 이어진 그림은 위아래로 잇고, 전체가 상한에 들게 줄인다
        from PIL import Image
        image = Image.new("RGB", (max(i.width for i in images), sum(i.height for i in images)), "white")
        top = 0
        for part in images:
            image.paste(part, ((image.width - part.width) // 2, top))
            top += part.height
        image.thumbnail((PIXELS, 2 * PIXELS))
    out = io.BytesIO()
    image.save(out, "PNG")
    sys.stdout.buffer.write(out.getvalue())


if __name__ == "__main__":
    _worker(sys.argv[1:])
