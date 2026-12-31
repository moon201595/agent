"""③ 본문 확보 — 메일에 실을 논문 그림. arXiv HTML 의 그림을 **화면에 보이는 모습으로** 캡처한다. LLM 미사용.

파일을 그대로 쓰지 않는 이유(2026-12-23 실측, 2612.33811 그림 8): 파일은 위아래로 뒤집혀 저장돼 있고 페이지의 SVG 변환이 바로 세운다 — 파일만
가져온 시안이 거꾸로 나갔다. 여러 장을 겹쳐 놓은 그림과 `<object>` SVG(2612.34118 그림 1)도 파일 하나로는 그 그림이 아니다.

원문은 신뢰하지 않는 입력이다(규칙 4): 스크립트를 지우고 그 그림만 남긴 문서를 자바스크립트를 끈 브라우저에 띄우고, 브라우저는 네트워크에
직접 나가지 못한다 — 모든 요청을 가로채 Python 이 arXiv 호스트에서만, 크기·시간 상한 안에서 받아 넘긴다. 실패하면 그림 없이 간다(규칙 6).
"""
from __future__ import annotations

import io
import os
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

HOSTS = ("arxiv.org", "static.arxiv.org")
MAX_BYTES, MAX_REQUESTS = 12_000_000, 40
WIDTH, MAX_HEIGHT = 1200, 1100               # 저장 픽셀. 메일 폭 920px 에 놓인다 — 글자가 읽히는 만큼만 크게
JPEG_TARGET = 260_000
CHROME_LIBS = Path.home() / ".local/lib/playwright-deps/extracted/usr/lib/x86_64-linux-gnu"      # sudo 없이 받은 nss 등(WSL)
FONT_FIT = 0.9                                # 논문 글꼴 대비 대체 글꼴의 크기
_DROP = ("script", "iframe", "embed", "form", "link", "meta", "base", "audio", "video", "style")


def _get(url: str, timeout: float) -> tuple[bytes, str]:
    """arXiv 호스트만, 홉마다 다시 검사, 크기 상한. (내용, content-type)."""
    import httpx
    deadline = time.monotonic() + timeout
    with httpx.Client(follow_redirects=False, headers={"User-Agent": "research-reader/1.0"}) as client:
        for _ in range(4):
            parts = urlparse(url)
            if parts.scheme != "https" or (parts.hostname or "").lower() not in HOSTS or parts.port not in (None, 443):
                raise ValueError("허용 밖 주소")
            with client.stream("GET", url, timeout=max(1.0, deadline - time.monotonic())) as resp:
                if 300 <= resp.status_code < 400 and resp.headers.get("location"):
                    url = urljoin(url, resp.headers["location"])
                    continue
                resp.raise_for_status()
                body = b""
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > MAX_BYTES or time.monotonic() > deadline:
                        raise ValueError("크기·시간 상한")
                return body, resp.headers.get("content-type", "application/octet-stream")
    raise ValueError("리다이렉트 상한")


def page(arxiv_id: str, timeout: float = 40) -> str:
    return _get(f"https://arxiv.org/html/{arxiv_id}", timeout)[0].decode("utf-8", errors="replace")


def _soup(html: str):
    from bs4 import BeautifulSoup
    return BeautifulSoup(html, "lxml")


# 본문이 영어여도 저자가 쓴 LaTeX 언어 설정에 따라 번호만 "图 1" 로 나온다 — "Fig" 만 보다가 그림 91개짜리 논문이 그림 없이 나갔다(2612.46224, 2026-12-31).
_FIGURE_LABEL = re.compile(r"(?i)(?:fig(?:ure|ura|\.)?|abb(?:ildung|\.)|图|圖|図|그림)\s*([A-Z]?\.?\d+)")


def catalogue(html: str) -> list[dict]:
    """그림 목록 [{id, number, caption}]. 그림 안에 볼 것(img·svg·object)이 있는 가장 바깥 figure 만."""
    out = []
    for fig in _soup(html).select("figure.ltx_figure[id]"):
        if fig.find_parent("figure") or not fig.find(["img", "svg", "object"]):
            continue
        caps = [c for c in fig.find_all("figcaption") if c.find_parent("figure") is fig] or fig.find_all("figcaption")
        caption = " ".join(caps[-1].get_text(" ", strip=True).split()) if caps else ""
        m = _FIGURE_LABEL.match(caption)
        if m and re.fullmatch(r"[\w.]+", fig["id"]):
            # 글자를 SVG 로 얹은 그림은 대체 글꼴 때문에 글이 조금 겹칠 수 있다 — 고를 때 뒤로 미루게 알려 준다
            out.append({"id": fig["id"], "number": m[1], "caption": caption[:700], "text_heavy": len(fig.find_all("foreignobject")) > 14})
    return out[:24]


def license_of(html: str) -> str:
    """arXiv 페이지 머리의 라이선스 표기("CC BY 4.0"). 없으면 빈 문자열 — 확인하지 못했다는 뜻이지 자유롭다는 뜻이 아니다."""
    tag = _soup(html).find(id="license-tr")
    return re.sub(r"(?i)^license:\s*", "", " ".join(tag.get_text(" ", strip=True).split()))[:60] if tag else ""


def _unscale(fig) -> None:
    """LaTeX 의 scalebox·resizebox 틀(고정 크기 + translate·scale)을 풀어 그림을 제 크기로 둔다.

    이동량은 안쪽 내용의 원래 폭을 전제로 계산돼 있어, 폭이 틀에 맞춰 줄면 그림이 밀려 오른쪽·아래가 잘렸다(2612.36145 그림 1, 2026-12-24 메일).
    크기는 저장할 때 다시 맞추므로 축소 틀은 필요 없다. 뒤집기(음수 배율)·회전은 그림의 뜻이라 둔다."""
    for inner in fig.select(".ltx_transformed_inner"):
        outer = inner.parent
        m = re.search(r"(?<![-\w])transform:\s*translate\([^()]*\)\s*scale\(\s*([\d.]+)\s*,\s*([\d.]+)\s*\)\s*(?:;|$)", inner.get("style") or "")
        if not m or m[1] != m[2] or float(m[1]) <= 0 or "ltx_transformed_outer" not in (outer.get("class") or []):
            continue
        inner["style"] = "transform:none"
        outer["style"] = "width:max-content;height:auto;overflow:visible"


def document(html: str, figure_id: str) -> str | None:
    """원래 페이지에서 그 그림만 보이게 한 문서. 스크립트·바깥 문서·이벤트 속성은 뺀다. 캡션은 우리말 설명이 대신하므로 뺀다.

    그림 조각만 떼어 새 문서에 넣으면 바깥 요소가 정하는 글자 크기를 잃어 SVG 속 글이 겹쳤다(2612.33811 그림 1) — 조상 요소는 그대로 둔다."""
    soup = _soup(html)
    fig = soup.find("figure", id=figure_id)
    if fig is None or soup.head is None or soup.body is None:
        return None
    styles = [urljoin("https://arxiv.org/", t.get("href") or "") for t in soup.find_all("link", rel="stylesheet")]
    for tag in fig.find_all("figcaption"):
        if tag.find_parent("figure") is fig:
            tag.decompose()
    # 그림 전체 크기로 자르는 틀은 푼다 — 대체 글꼴의 높이가 조금 달라 맨 윗줄 글이 반쯤 잘렸다(2612.33811 그림 8). 안쪽 틀(사진 자르기)은 둔다.
    for svg in fig.find_all("svg"):
        whole = {c["id"] for c in svg.find_all("clippath", id=True) if c.path and (m := re.fullmatch(r"M 0 0 h ([\d.]+) v ([\d.]+) h -[\d.]+ Z", c.path.get("d", "").strip()))
                 and [m[1], m[2]] == [svg.get("width"), svg.get("height")]}
        for g in svg.find_all("g", attrs={"clip-path": True}):
            if re.sub(r"^url\(#|\)$", "", g["clip-path"]) in whole:
                del g["clip-path"]
    _unscale(fig)
    # 글 상자의 폭·기준선은 em 으로 적혀 있다. 상자의 em 은 논문 값(1pt = 100/72.27 SVG 단위)으로 두고 대체 글꼴이 더 넓은 만큼은 안쪽 글만 줄인다 —
    # 상자째 줄이면 안에 든 사진까지 작아졌다(2612.37753 그림 10).
    for box in fig.find_all("foreignobject"):
        style = box.get("style") or ""
        m = re.search(r"(?<![-\w])font-size:\s*([\d.]+)pt", style)
        size = f"font-size:{float(m[1]) * 100 / 72.27:.2f}px" if m else "font-size:13.84px"
        box["style"] = style.replace(m[0], size) if m else f"{style.rstrip(';')};{size}".lstrip(";")
        if content := box.select_one(".ltx_foreignobject_content"):
            content["style"] = f"font-size:{FONT_FIT * 100:.0f}%"
    keep = {id(fig), *(id(x) for x in fig.parents)}
    for parent in list(fig.parents):                         # 그림의 조상만 남기고 형제는 지운다
        if parent is soup or parent.name == "html":
            continue
        for child in list(parent.children):
            if id(child) not in keep:
                child.extract()
    for tag in soup.find_all(_DROP):
        tag.decompose()
    for tag in soup.find_all(True):
        for name in [a for a in tag.attrs if a.lower().startswith("on") or a.lower() == "srcdoc"]:
            del tag.attrs[name]
    soup.head.clear()
    for href in styles:
        if (urlparse(href).hostname or "") in HOSTS:
            soup.head.append(soup.new_tag("link", rel="stylesheet", href=href))
    style = soup.new_tag("style")
    style.string = ("html,body{background:#fff!important;color:#000!important}"
                    f"figure[id='{figure_id}']{{background:#fff!important;margin:0!important;padding:48px!important}}")
    # 그림 속 글(SVG foreignObject)은 논문 글꼴의 폭에 맞춰 놓였다. 여기 있는 대체 글꼴은 더 넓어 줄이 바뀌며 옆 글과 겹친다 — 설치된 것 중 폭이 가장 좁은 글꼴로, 줄바꿈 없이 그린다.
    style.string += "svg{overflow:visible!important}svg foreignObject,svg foreignObject *{line-height:1.2!important;margin:0!important}svg foreignObject,svg foreignObject *{white-space:nowrap!important;font-family:NanumBarunGothic,'Ubuntu Sans',sans-serif!important}"
    soup.head.append(style)
    soup.html["data-theme"] = "light"
    return str(soup)


MAX_CSS = 6000
# arXiv 변환이 글자 크기 명령(\\footnotesize 등)을 잃어도 글 상자의 원래 폭·높이는 남는다 — 넘치는 글이 있으면 그 상자에 맞는 비율로 그림 속 글을 함께 줄인다.
# 한 그림 안의 글자 크기가 제각각이 되지 않게 비율은 하나만 쓰고, 읽히지 않을 만큼(0.65 미만)은 줄이지 않는다.
_FIT_TEXT = """fig => { let fit = 1; const boxes = [...fig.querySelectorAll('svg foreignObject .ltx_foreignobject_content')];
for (const box of boxes) { const b = box.closest('foreignObject').getBoundingClientRect(), t = document.createRange();
  if (!box.textContent.trim() || b.width < 4 || b.height < 4) continue;
  const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT); let l = 1e9, u = 1e9, r = -1e9, d = -1e9;
  while (walk.nextNode()) { if (!walk.currentNode.data.trim()) continue; t.selectNodeContents(walk.currentNode);
    for (const q of t.getClientRects()) { if (!q.width) continue; l = Math.min(l, q.left); u = Math.min(u, q.top); r = Math.max(r, q.right); d = Math.max(d, q.bottom); } }
  if (r > l) fit = Math.min(fit, b.width * 1.03 / (r - l), b.height * 1.08 / (d - u)); }
fit = Math.max(0.65, fit);
if (fit < 1) { const sizes = boxes.map(x => parseFloat(getComputedStyle(x).fontSize)); boxes.forEach((x, i) => x.style.fontSize = sizes[i] * fit + 'px'); }
return fit; }"""
_EXTENT = """fig => { let b = fig.getBoundingClientRect(), r = [b.left, b.top, b.right, b.bottom];
for (const el of fig.querySelectorAll('*')) { b = el.getBoundingClientRect(); if (!b.width || !b.height) continue;
  r = [Math.min(r[0], b.left), Math.min(r[1], b.top), Math.max(r[2], b.right), Math.max(r[3], b.bottom)]; }
return [Math.max(0, r[0] + scrollX), Math.max(0, r[1] + scrollY), r[2] + scrollX, r[3] + scrollY]; }"""


def _shoot(url: str, doc: str, figure_id: str, deadline: float) -> bytes:
    from playwright.sync_api import sync_playwright
    count, failed = [0], []

    def serve(route) -> None:
        request = route.request
        if request.url == url:
            return route.fulfill(status=200, content_type="text/html; charset=utf-8", body=doc)
        count[0] += 1
        try:
            if count[0] > MAX_REQUESTS or request.method != "GET":
                raise ValueError("요청 상한")
            body, kind = _get(request.url, min(25.0, max(1.0, deadline - time.monotonic())))
            route.fulfill(status=200, content_type=kind, body=body)
        except Exception:  # noqa: BLE001 — 글꼴·CSS 는 없어도 된다. 그림이 빠졌으면 아래에서 버린다
            if request.resource_type in ("image", "object", "document", "other") or re.search(r"(?i)\.(png|jpe?g|svg|gif|webp)$", request.url):
                failed.append(request.url)
            route.abort()
    env = {**{k: v for k, v in os.environ.items() if k in ("HOME", "PATH", "LANG")}, "LD_LIBRARY_PATH": str(CHROME_LIBS)}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(env=env)
        try:
            context = browser.new_context(java_script_enabled=False, viewport={"width": 1280, "height": 900}, device_scale_factor=2, service_workers="block")
            context.route("**/*", serve)
            tab = context.new_page()
            left = max(1.0, deadline - time.monotonic()) * 1000
            tab.goto(url, wait_until="load", timeout=left)
            if failed:
                raise ValueError("그림 파일을 받지 못함")
            # 요소 상자가 아니라 안에 그려진 것 전부의 범위로 찍는다 — 상자 밖으로 나온 부분이 잘리지 않게. 남는 흰 여백은 shrink 가 자른다
            figure = tab.locator(f"figure[id='{figure_id}']")
            figure.evaluate(_FIT_TEXT, timeout=max(1.0, deadline - time.monotonic()) * 1000)
            x, y, right, bottom = figure.evaluate(_EXTENT, timeout=max(1.0, deadline - time.monotonic()) * 1000)
            if right - x > MAX_CSS or bottom - y > MAX_CSS:
                raise ValueError("그림이 너무 큼")
            clip = {"x": x, "y": y, "width": right - x, "height": bottom - y}
            for last in (False, True):                       # "Unable to capture screenshot" 가 드물게 난다(2026-12-24, 다시 찍으면 됨)
                try:
                    return tab.screenshot(type="png", full_page=True, clip=clip, timeout=max(1.0, deadline - time.monotonic()) * 1000)
                except Exception:  # noqa: BLE001
                    if last:
                        raise
        finally:
            browser.close()


def shrink(png: bytes, max_height: int = MAX_HEIGHT) -> tuple[bytes, int, int]:
    """둘레의 흰 여백을 잘라 JPEG 로. (내용, 폭, 높이). 거의 빈 그림이면 ValueError."""
    from PIL import Image, ImageChops
    image = Image.open(io.BytesIO(png)).convert("RGB")
    bounds = ImageChops.difference(image, Image.new("RGB", image.size, "white")).point(lambda v: 255 if v > 12 else 0).getbbox()
    if not bounds or bounds[2] - bounds[0] < 200 or bounds[3] - bounds[1] < 80:
        raise ValueError("빈 그림")
    pad = 12
    image = image.crop((max(0, bounds[0] - pad), max(0, bounds[1] - pad), min(image.width, bounds[2] + pad), min(image.height, bounds[3] + pad)))
    ratio = min(1.0, WIDTH / image.width, max_height / image.height)
    if ratio < 1:
        image = image.resize((round(image.width * ratio), round(image.height * ratio)), Image.LANCZOS)
    data = b""
    for quality in (88, 80, 70, 60):
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality, optimize=True, progressive=True)
        data = buffer.getvalue()
        if len(data) <= JPEG_TARGET:
            break
    return data, image.width, image.height


def capture(arxiv_id: str, html: str, figure_id: str, dest: Path, timeout: float = 90) -> dict:
    """그림을 화면 그대로 캡처해 dest(JPEG)에 쓴다. {file, width, height}. 실패는 예외로 — 부르는 쪽이 그림 없이 간다."""
    doc = document(html, figure_id)
    if doc is None:
        raise ValueError("그림 없음")
    # 그림 주소는 "2612.33811v1/x.png" 꼴의 상대 경로다 — 원래 페이지와 같은 주소에 띄워야 맞게 풀린다
    data, width, height = shrink(_shoot(f"https://arxiv.org/html/{arxiv_id}", doc, figure_id, time.monotonic() + timeout))
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return {"file": dest.name, "width": width, "height": height}
