"""구현 현황 한 장(index.html) 생성 — 그림(diagram.html)의 자리와 목록(content.json)을 한 화면으로 묶는다.

왜 둘을 합치나: 그림만 보면 무엇이 되는지 모르고, 목록만 보면 어디에 붙는 기능인지 모른다. 상자와 카드에 같은 번호를 쓰고 서로 눌러 오간다.
왜 그림을 다시 그리나: Archify 화면은 확대 · 검색용이라 글씨가 작다. 상자 자리와 화살표 길만 가져와 큰 글씨로 다시 그린다(원본은 diagram.html).

이 파일은 저장소마다 같은 사본을 둔다. 저장소 내용은 content.json 과 diagram.json 에만 적는다. 표준 라이브러리만 쓴다.

    python3 docs/overview/build.py                       # index.html 다시 만들기
    python3 docs/overview/build.py --check               # 저장본이 지금 내용과 같은지만 본다(다르면 종료 코드 1)
    python3 docs/overview/build.py --out <파일> --standalone [--home <파일>] [--detail <파일>]   # 저장소 밖으로 내보낼 사본
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
# 세 과제가 같이 쓰는 여섯 단계. 상자마다 어느 단계인지 content.json 의 steps 에 적고, 과제를 견주는 표가 이것으로 줄을 맞춘다
STEPS = ("입력", "상황 정리", "판단", "검사", "실행", "기록 · 되먹임")
FINDING = {"이상 없음": "ok", "고침": "done", "고치는 중": "done", "남음": "left", "운영 문제": "left", "확인 못 함": "none"}


def text(s: str) -> str:
    """문장 하나 → HTML. `**…**` 는 아직 안 된 것을 눈에 띄게 하는 데만 쓴다."""
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escape(s, quote=False))


def drawing(html: str) -> ET.Element:
    """Archify 화면에서 그림 하나를 떼어 낸다. 안에 작은 svg 가 더 있어 여닫는 짝을 센다."""
    start = html.index('<svg viewBox="')
    depth, pos = 0, start
    for m in re.finditer(r"<svg\b|</svg>", html[start:]):
        depth += 1 if m.group() == "<svg" else -1
        if depth == 0:
            pos = start + m.end()
            break
    # 화면 안에 박힌 svg 는 이름공간 표시가 없다. 표시가 붙는 판이 나와도 태그 이름이 같도록 지우고 읽는다.
    return ET.fromstring(re.sub(r'\sxmlns="[^"]*"', "", html[start:pos]))


def _num(e: ET.Element, *names: str) -> list[float]:
    return [float(e.get(n, "0")) for n in names]


def figure(root: ET.Element, blocks: dict[str, dict]) -> tuple[str, list[str]]:
    """그림의 자리 정보 → 큰 글씨 SVG. 돌려주는 둘째 값은 그림에 있는 상자 id 목록."""
    frames, halos, edges, labels, nodes, ids = [], [], [], [], [], []
    rects: list[list[float]] = []
    tags: list[str] = []
    named: list[str] = []
    xs: list[float] = []
    ys: list[float] = []

    def span(x: float, y: float, w: float, h: float) -> None:
        xs.extend((x, x + w))
        ys.extend((y, y + h))

    for r in root.iter("rect"):
        if "c-region" in (r.get("class") or "") or "c-security-group" in (r.get("class") or ""):
            rects.append(_num(r, "x", "y", "width", "height"))
    for g in root.iter("g"):
        if g.get("data-graph-role") == "structural-frame-label":
            named.append(g.get("data-composition-frame-label", ""))
    for (x, y, w, h), name in zip(rects, named, strict=True):
        span(x, y - 9, w, h + 9)
        wide = sum(11.4 if ch >= "가" else 4.5 for ch in name) + 20  # 글자 폭의 어림값. 넓게 잡으면 옆 화살표를 가린다
        frames.append(f'<rect class="frame" x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="12"/>')
        tags.append(f'<rect class="frame-b" x="{x + 12:g}" y="{y - 10:g}" width="{wide:g}" height="20" rx="10"/>'
                    f'<text class="frame-t" x="{x + 12 + wide / 2:g}" y="{y + 4:g}">{escape(name)}</text>')
    for p in root.iter("path"):
        if not p.get("data-edge-from"):
            continue
        kind = (p.get("class") or "a-default").split()[0].removeprefix("a-")
        d = p.get("d", "")
        halos.append(f'<path class="halo" d="{d}"/>')
        edges.append(f'<path class="edge e-{kind}" d="{d}" marker-end="url(#m-{kind})"/>')
        nums = [float(v) for v in re.findall(r"-?\d+(?:\.\d+)?", p.get("data-composition-points", ""))]
        xs.extend(nums[0::2])
        ys.extend(nums[1::2])
    for g in root.iter("g"):
        if g.get("data-node-id"):
            continue
        rect, label = g.find("rect"), g.find("text")
        if rect is None or label is None or not (label.get("class") or "").startswith("t-edge-"):
            continue
        kind = label.get("class", "").split()[0].removeprefix("t-edge-")
        x, y, w, h = _num(rect, "x", "y", "width", "height")
        labels.append(f'<rect class="lb" x="{x - 1.5:g}" y="{y - 1:g}" width="{w + 3:g}" height="{h + 2:g}" rx="8"/>'
                      f'<text class="lt e-{kind}" x="{x + w / 2:g}" y="{y + h / 2 + 3.6:g}">{escape(label.text or "")}</text>')
    for g in root.iter("g"):
        nid = g.get("data-node-id")
        if not nid:
            continue
        ids.append(nid)
        x, y, w, h = _num(g.find("rect"), "x", "y", "width", "height")
        span(x - 8, y - 8, w + 8, h + 8)
        kind = g.get("data-node-kind", "external")
        label = re.sub(r"^\d+\s+", "", g.get("data-node-label", ""))
        sub, tag = g.get("data-node-sublabel") or "", g.get("data-node-tag") or ""
        lines = [(label, "nt")] + ([(sub, "ns")] if sub else []) + ([(tag, "ng")] if tag else [])
        top = y + h / 2 + {1: 5, 2: -4, 3: -11.5}[len(lines)]
        body = "".join(f'<text class="{c}" x="{x + w / 2:g}" y="{top + i * 18:g}">{escape(t)}</text>' for i, (t, c) in enumerate(lines))
        box = f'<rect class="box" x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="9"/>{body}'
        if nid in blocks:
            no = blocks[nid]["no"]
            box += f'<circle class="no" cx="{x + 5:g}" cy="{y + 5:g}" r="11.5"/><text class="no-t" x="{x + 5:g}" y="{y + 9.2:g}">{no}</text>'
            nodes.append(f'<a id="fig-{nid}" class="node k-{kind}" href="#{nid}" aria-label="{no}번 {escape(label)} 목록으로 이동">{box}</a>')
        else:
            nodes.append(f'<g id="fig-{nid}" class="node k-{kind}">{box}</g>')
    x0, y0 = min(xs) - 8, min(ys) - 8
    w, h = max(xs) - x0 + 10, max(ys) - y0 + 10
    markers = "".join(f'<marker id="m-{k}" markerUnits="userSpaceOnUse" markerWidth="13" markerHeight="10" refX="12" refY="5" orient="auto"><path class="mk e-{k}" d="M0 0 13 5 0 10z"/></marker>'
                      for k in ("default", "emphasis", "dashed", "security"))
    svg = (f'<svg class="map" viewBox="{x0:g} {y0:g} {w:g} {h:g}" role="img" aria-label="구조도"><defs>{markers}</defs>'
           + "".join(frames + halos + edges + tags + labels + nodes) + "</svg>")
    return svg, ids


def items(rows: list) -> str:
    out = []
    for r in rows:
        if isinstance(r, str):
            out.append(f"<li>{text(r)}</li>")
        else:
            out.append(f"<li>{text(r['t'])}<ul>{''.join(f'<li>{text(s)}</li>' for s in r['sub'])}</ul></li>")
    return "<ul>" + "".join(out) + "</ul>"


def problems(content: dict, ids: list[str]) -> list[str]:
    """그림과 목록이 어긋난 곳. 한쪽만 고치면 번호가 다른 기능을 가리키게 된다."""
    out = []
    blocks = content["blocks"]
    listed = [b["id"] for b in blocks]
    out += [f"그림에 없는 목록 상자: {i}" for i in listed if i not in ids]
    out += [f"목록에 없는 그림 상자: {i}" for i in ids if re.fullmatch(r"b\d+", i) and i not in listed]
    out += [f"번호가 순서와 다름: {b['id']} → {b['no']}" for n, b in enumerate(blocks, 1) if b["no"] != n]
    out += [f"모르는 단계: {b['id']} {s}" for b in blocks for s in b["steps"] if s not in STEPS]
    known = {x["kind"] for x in content["legend"]}
    out += [f"색 설명이 없는 상자: {b['id']} {b['kind']}" for b in blocks if b["kind"] not in known]
    return out


def page(content: dict, diagram: dict, viewer: str, *, standalone: bool = False, home: str = "", detail: str = "") -> str:
    blocks = {b["id"]: b for b in content["blocks"]}
    svg, ids = figure(drawing(viewer), blocks)
    bad = problems(content, ids)
    kinds = {c["id"]: c["type"] for c in diagram["components"]}
    bad += [f"그림과 목록의 색이 다름: {i} {kinds.get(i)} / {b['kind']}" for i, b in blocks.items() if kinds.get(i) != b["kind"]]
    if bad:
        raise SystemExit("\n".join(bad))
    status = {x["kind"]: x["label"] for x in content["legend"]}
    c = content
    stats = "".join(f'<div class="stat {s.get("tone", "")}"><b>{escape(s["value"])}</b><span>{escape(s["label"])}</span></div>' for s in c["stats"])
    legend = "".join(f'<span class="chip k-{x["kind"]}"><i></i>{escape(x["label"])}<small>{escape(x["note"])}</small></span>' for x in c["legend"])
    gist = "".join(f'<section class="gist {g["tone"]}"><h3>{escape(g["title"])}</h3>{items(g["items"])}</section>' for g in c["gist"])
    cards = []
    for b in c["blocks"]:
        files = "".join(f"<li>{escape(m)}</li>" if standalone else f'<li><a href="../../{escape(m)}">{escape(m)}</a></li>' for m in b["modules"])
        badge = f'<span class="badge">{escape(b["badge"])}</span>' if b.get("badge") else ""
        cards.append(
            f'<article id="{b["id"]}" class="card k-{b["kind"]}"><header><a class="num" href="#fig-{b["id"]}" title="그림에서 보기">{b["no"]}</a>'
            f'<h3>{escape(b["title"])}</h3>{badge}<span class="state">{escape(status[b["kind"]])}</span></header>{items(b["items"])}'
            f'<details><summary>코드 파일 {len(b["modules"])}개</summary><ul class="files">{files}</ul></details></article>')
    todo = "".join(f'<tr><td>{text(t["what"])}</td><td>{text(t["wait"])}</td></tr>' for t in c["todo"])
    finds = "".join(
        f'<li><span class="f f-{FINDING[f["state"]]}">{escape(f["state"])}</span><div>{text(f["text"])}'
        + (f'<small>{escape(f["where"])}</small>' if f.get("where") else "") + "</div></li>" for f in c["findings"])
    links = [("diagram.html", "움직이는 그림", "상자를 누르면 설명과 근거 코드 위치")]
    if standalone:
        links += [(detail, "상세 구조도", next((m["note"] for m in c["more"] if m["label"] == "상세 구조도"), ""))] if detail else []
    else:
        links += [(m["href"], m["label"], m["note"]) for m in c["more"]]
    more = "".join(f'<a class="go" href="{escape(h)}"><b>{escape(n)}</b><span>{escape(note)}</span></a>' for h, n, note in links)
    back = f'<a class="home" href="{escape(home)}">세 과제 한눈에</a>' if home else ""
    hands = "".join(f"<li>{text(t['what'])}<code>{escape(t['cmd'])}</code></li>" for t in c["try"])
    shared = "".join(f"<li>{escape(m)}</li>" for m in c["shared_modules"])
    shared = f'<details><summary>번호 없는 공용 파일 {len(c["shared_modules"])}개</summary><ul class="files">{shared}</ul></details>' if shared else ""
    hands = f'<article class="card k-external hands"><header><h3>직접 돌려 보기</h3></header><ul>{hands}</ul>{shared}</article>'
    rev = diagram["meta"]["repository"]["revision"][:7]
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(c["title"])} · 구현 현황</title><style>:root{{--accent:{c["accent"]}}}{CSS}</style></head><body>
<nav><h1>{escape(c["title"])}</h1><p>{escape(c["role"])}</p><a href="#list">구현 목록</a><a href="#todo">남은 일</a><a href="#check">코드 점검</a>{back}</nav>
<main>
<section class="panel" id="map"><div class="bar"><h2>전체 구조</h2><div class="legend">{legend}</div></div>{svg}
<p class="hint">상자를 누르면 같은 번호의 구현 목록으로 이동 · 초록 굵은 선은 주 흐름, 보라 점선은 되돌아가는 흐름</p></section>
<div class="stats">{stats}</div>
<div class="gists">{gist}</div>
<h2 id="list" class="sec">구현 목록 <small>번호는 그림의 상자와 동일</small></h2>
<div class="cards">{"".join(cards)}{hands}</div>
<div class="two"><section class="panel" id="todo"><h2>남은 일</h2><table><thead><tr><th>할 일</th><th>기다리는 것</th></tr></thead><tbody>{todo}</tbody></table></section>
<section class="panel" id="check"><h2>코드 점검 결과 <small>{escape(c["as_of"])}</small></h2><ul class="finds">{finds}</ul></section></div>
<div class="more">{more}</div>
<a class="up" href="#map">그림으로</a>
<footer>{escape(c["as_of"])} 기준 · 그림의 근거 코드 {rev} · 그림 배치 Archify</footer>
</main></body></html>
"""


CSS = """
*{box-sizing:border-box}html{scroll-behavior:smooth;color-scheme:light}
body{margin:0;background:#e9f0f5;color:#14202e;font:17.5px/1.62 "Pretendard","Malgun Gothic","맑은 고딕","NanumGothic","Apple SD Gothic Neo",sans-serif;word-break:keep-all;overflow-wrap:break-word}
a{color:inherit}a:focus-visible,summary:focus-visible{outline:3px solid #2563eb;outline-offset:3px;border-radius:6px}
nav{position:sticky;top:0;z-index:5;display:flex;gap:22px;align-items:center;padding:9px 28px;background:#fffffff2;border-bottom:3px solid var(--accent);white-space:nowrap}
nav h1{font-size:22px;line-height:1.4;letter-spacing:-.4px;color:var(--accent)}nav p{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;font-size:17px;color:#33465a}
nav a{text-decoration:none;color:#33465a;font-size:16.5px;font-weight:600;padding:3px 0}nav a:hover{color:var(--accent);text-decoration:underline}nav .home{color:#fff;background:var(--accent);border-radius:999px;padding:4px 16px}nav .home:hover{color:#fff;filter:brightness(1.12)}
main{max-width:1670px;margin:0 auto;padding:12px 20px 48px}
h1,h2,h3,p{margin:0}h2{font-size:25px;letter-spacing:-.3px}h2 small{font-size:16.5px;font-weight:500;color:#526274;margin-left:8px}
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin-top:16px}.stat{display:flex;align-items:center;gap:16px;padding:12px 22px;border-radius:14px;background:#fff;box-shadow:0 1px 3px #0f253a1f}.stat b{font-size:30px;line-height:1.2;white-space:nowrap;color:var(--accent)}.stat span{font-size:16.5px;line-height:1.4;color:#33465a}
.stat.warn{background:#fff0f2}.stat.warn b{color:#be123c}.stat.ok{background:#e7f7f0}.stat.ok b{color:#047857}
.panel{background:#fff;border-radius:16px;padding:16px 24px;margin-top:16px;box-shadow:0 1px 3px #0f253a1f;scroll-margin-top:62px}
#map{margin-top:0;padding:10px 18px 8px}.bar{display:flex;gap:26px;align-items:center;flex-wrap:wrap;margin:0 6px 2px}.legend{display:flex;gap:6px 24px;flex-wrap:wrap}
.chip{display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:16.5px}.chip i{width:26px;height:17px;border-radius:5px;border:2px solid var(--k);background:var(--f)}.chip small{font-size:15px;font-weight:400;color:#526274}
.hint{font-size:16px;line-height:1.5;color:#526274;text-align:center}
.k-backend{--k:#059669;--d:#047857;--f:#e2f6ed}.k-frontend{--k:#0891b2;--d:#0e7490;--f:#e0f5fa}.k-cloud{--k:#d97706;--d:#b45309;--f:#fff3d9}.k-security{--k:#e11d48;--d:#be123c;--f:#ffe8ec}.k-external{--k:#64748b;--d:#475569;--f:#eceff3}
.map{display:block;width:100%;height:calc(100vh - 160px);min-height:660px;max-height:1000px;font-family:inherit}
.map text{text-anchor:middle}.map .frame{fill:#f6f8fb;stroke:#b9c7d4;stroke-width:1.2}.map .frame-b{fill:#fff;stroke:#b9c7d4;stroke-width:1.2}.map .frame-t{font-size:11.4px;font-weight:700;fill:#475569}
.halo{fill:none;stroke:#fff;stroke-width:6}.edge{fill:none;stroke:var(--e);stroke-width:1.7}.e-default{--e:#64748b}.e-emphasis{--e:#059669}.e-dashed{--e:#6d4fc2}.e-security{--e:#b43b57}.edge.e-emphasis{stroke-width:2.2}.edge.e-dashed{stroke-dasharray:5 3.5}.mk{fill:var(--e)}
.lb{fill:#fff;stroke:#d5dee7;stroke-width:.8}.lt{font-size:10.9px;font-weight:600;fill:var(--e)}
.node .box{fill:var(--f);stroke:var(--k);stroke-width:1.6}.nt{font-size:15.2px;font-weight:700;fill:#14202e}.ns{font-size:11.6px;fill:#33465a}.ng{font-size:10.8px;font-weight:700;fill:var(--d)}
.no{fill:var(--d);stroke:#fff;stroke-width:1.6}.no-t{font-size:12px;font-weight:700;fill:#fff}
a.node{cursor:pointer;text-decoration:none}a.node:hover .box,a.node:focus-visible .box{stroke-width:3.2}a.node:focus-visible{outline:none}a.node:target .box{stroke-width:4.2}
.gists{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px;margin-top:16px}.gist{background:#fff;border-radius:16px;padding:15px 24px;border-top:6px solid var(--g);box-shadow:0 1px 3px #0f253a1f}.gist h3{font-size:20px;color:var(--g)}.gist.ok{--g:#047857}.gist.info{--g:#0e7490}.gist.warn{--g:#be123c}
.sec{margin:30px 4px 0;scroll-margin-top:70px}.up{position:fixed;right:22px;bottom:20px;z-index:4;background:#14202e;color:#fff;text-decoration:none;font-size:17px;font-weight:700;border-radius:999px;padding:9px 20px;box-shadow:0 3px 12px #0f253a55}.up:hover{background:var(--accent)}
.cards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-top:12px}
.card{background:#fff;border-radius:16px;padding:16px 24px 12px;border-left:8px solid var(--k);box-shadow:0 1px 3px #0f253a1f;scroll-margin-top:74px;display:flex;flex-direction:column}
.card:target{box-shadow:0 0 0 4px var(--k),0 6px 22px #0f253a33}
.card header{display:flex;align-items:center;gap:12px}.card h3{font-size:21.5px;letter-spacing:-.3px}.num{flex:none;width:36px;height:36px;border-radius:50%;background:var(--d);color:#fff;font-weight:700;font-size:18px;display:grid;place-items:center;text-decoration:none}.num:hover{box-shadow:0 0 0 4px var(--f)}
.state{margin-left:auto;font-size:15.5px;font-weight:700;color:var(--d);background:var(--f);border-radius:999px;padding:3px 13px;white-space:nowrap}.badge{font-size:15px;font-weight:700;color:#5b21b6;background:#efe9fd;border-radius:999px;padding:3px 12px}.badge+.state{margin-left:0}.card h3+.badge{margin-left:auto}
ul{margin:8px 0 0;padding-left:22px}li{margin:3px 0}li::marker{color:#7b8da0}li ul{margin:1px 0 4px;list-style:"– ";padding-left:18px;font-size:16.5px;color:#3d5064}strong{color:#be123c}
details{margin-top:auto;padding-top:10px;font-size:15.5px;color:#526274}summary{cursor:pointer;padding:3px 0;width:max-content}summary:hover{color:var(--d);text-decoration:underline}.files{columns:2;font-family:"D2Coding",Consolas,monospace;font-size:15px;word-break:break-all}
.hands{background:#f7f9fb}.hands code{display:block;margin:4px 0 8px;padding:7px 12px;border-radius:8px;background:#e3e9ef;font:15px/1.5 "D2Coding",Consolas,monospace;word-break:normal;overflow-wrap:anywhere}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}table{width:100%;border-collapse:collapse;margin-top:8px}th{text-align:left;font-size:16px;color:#526274;border-bottom:2px solid #cfdae4;padding:6px 8px}td{border-bottom:1px solid #e2e9ef;padding:9px 8px;vertical-align:top}td:first-child{font-weight:600;width:52%}
.finds{list-style:none;padding:0}.finds li{display:grid;grid-template-columns:96px 1fr;gap:12px;padding:8px 0;border-bottom:1px solid #e2e9ef;margin:0}.finds small{display:block;font-size:15px;color:#526274;font-family:"D2Coding",Consolas,monospace}
.f{justify-self:start;align-self:start;font-size:15px;font-weight:700;border-radius:999px;padding:2px 11px;white-space:nowrap}.f-ok{background:#e2f6ed;color:#047857}.f-done{background:#e0f5fa;color:#0e7490}.f-left{background:#fff3d9;color:#9a4508}.f-none{background:#eceff3;color:#475569}
.more{display:flex;gap:16px;margin-top:16px;flex-wrap:wrap}.go{flex:1 1 300px;background:var(--accent);color:#fff;border-radius:14px;padding:13px 22px;text-decoration:none}.go b{display:block;font-size:19px}.go span{font-size:16px;opacity:.95}.go:hover{filter:brightness(1.1)}
footer{margin-top:18px;font-size:15.5px;color:#526274;text-align:center}
@media(max-width:1100px){.cards,.gists,.two{grid-template-columns:1fr}.stats{grid-template-columns:repeat(2,minmax(0,1fr))}.map{min-width:960px;height:auto}#map{overflow-x:auto}nav{flex-wrap:wrap}nav p{flex-basis:100%;order:9;white-space:normal}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="구현 현황 한 장 생성")
    ap.add_argument("--out", type=Path, default=HERE / "index.html")
    ap.add_argument("--check", action="store_true", help="저장본이 지금 내용과 같은지만 본다")
    ap.add_argument("--standalone", action="store_true", help="저장소 밖 사본 — 저장소 안 파일로 가는 링크를 뺀다")
    ap.add_argument("--home", default="", help="세 작업을 묶는 첫 화면 링크(사본용)")
    ap.add_argument("--detail", default="", help="상세 구조도 링크(사본용)")
    a = ap.parse_args()
    content = json.loads((HERE / "content.json").read_text(encoding="utf-8"))
    diagram = json.loads((HERE / "diagram.json").read_text(encoding="utf-8"))
    out = page(content, diagram, (HERE / "diagram.html").read_text(encoding="utf-8"), standalone=a.standalone, home=a.home, detail=a.detail)
    if a.check:
        same = a.out.is_file() and a.out.read_text(encoding="utf-8") == out
        print("같음" if same else f"다름 — python3 {Path(__file__).name} 로 다시 만든다")
        return 0 if same else 1
    a.out.write_text(out, encoding="utf-8")
    print(a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
