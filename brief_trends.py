"""⑨ 연구 동향 — 새 메일 양식의 "연구 동향(최근 3주)": 지난 메일의 글을 이어받아 바뀐 문장만 고치고, 무엇이 새 문장인지 Python 이 안다.

왜(2026-12-23 실측): `trend_chains.narrate` 는 재료가 같아도 날마다 새로 쓴다. 로봇 프로필의 12/21·22·23 은 이어진 흐름이 똑같은데 제목부터
달랐다 — 그대로 어제와 견주면 전부 '달라진 문장' 이 되어, 사용자가 원한 "달라진 부분만 굵게" 가 뜻을 잃는다. 그래서
(1) 흐름이 그대로면 모델을 부르지 않고 지난 글을 쓰고, (2) 늘었으면 모델이 지난 문장을 번호로 남기거나 새 문장을 쓰게 하며,
(3) 처음 나온 주제만 `trend_chains.narrate` 로 새로 쓴다. 지난 글은 **실제로 보낸 뒤에만** 바꾼다(`commit`) — 못 보낸 날의 글과 견주면 안 된다.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import brief_cards as C
import ko_terms

SCHEMA = C.obj(paragraphs=C.arr(C.arr(C.obj(keep={"type": "integer"}, text=C.S))))
HEADING = "■ 연구 동향 (최근 3주)"


def _keys(chain: dict) -> set[tuple[str, str]]:
    return {(s["date"], s["name"]) for s in chain["steps"]}


def _sentences(paragraph: str) -> list[str]:
    return [s for s in re.split(r"(?<=다\.)\s+", paragraph.strip()) if s]


# ── 지난 글 ───────────────────────────────────────────────────────────────────────────
def _path(base: Path, profile_id: str) -> Path:
    if not re.fullmatch(r"[\w-]+", profile_id):
        raise ValueError("프로필 이름")
    return base / "trends" / f"{profile_id}.json"


def from_digest(digest_text: str, chains: list[dict], day: str) -> dict | None:
    """저장해 둔 메일 평문에서 지난 글을 되살린다 — 양식을 바꾼 첫날에도 달라진 곳만 굵게 하려고. 주제 수가 그날 흐름과 다르면 믿지 않는다."""
    m = re.search(re.escape(HEADING) + r"(.*?)(?=\n■|\n─{20,}|$)", digest_text or "", re.S)
    if not m:
        return None
    found: list[dict] = []
    for line in (x.strip() for x in m[1].split("\n")):
        if line.startswith("▸ "):
            found.append({"title": line[2:].strip(), "paras": []})
        elif line and found and not re.match(r"\d+일 · 논문|경과: ", line):
            found[-1]["paras"].append(_sentences(line))
    if not found or len(found) != len(chains):
        return None
    return {"day": day, "trends": [{**t, "steps": sorted(map(list, _keys(c)))} for t, c in zip(found, chains)]}


def previous(base: Path, profile_id: str) -> dict | None:
    try:
        state = json.loads(_path(base, profile_id).read_text(encoding="utf-8"))
        return state if isinstance(state.get("trends"), list) and state.get("day") else None
    except (OSError, ValueError, AttributeError):
        return None


def commit(base: Path, profile_id: str, items: list[dict], day: str) -> None:
    """이 글을 받은 사람이 있을 때만 부른다. 다음 메일의 '굵은 글씨' 기준이 된다."""
    path = _path(base, profile_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    state = {"day": day, "trends": [{"title": t["title"], "steps": [list(s) for s in t["steps"]], "paras": [[x["text"] for x in p] for p in t["paras"]]} for t in items]}
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ── 이어 쓰기 ─────────────────────────────────────────────────────────────────────────
def _same(text: str) -> str:
    return re.sub(r"[\s.,·'\"“”‘’]", "", ko_terms.spell(text))     # 발송 직전 표기 교정만 다른 문장은 같은 문장이다


def merge(old: dict, chain: dict, deadline: float) -> list[list[dict]]:
    """지난 글(old)에 새로 더해진 흐름을 반영한다. 문단마다 [{text, new}]."""
    before = {tuple(s) for s in old["steps"]}
    added = [s for s in chain["steps"] if (s["date"], s["name"]) not in before]
    kept_as_is = [[{"text": s, "new": False} for s in p] for p in old["paras"]]
    if not added or not old["paras"]:
        return kept_as_is
    flat, view = {}, []
    for p in old["paras"]:
        view.append([])
        for s in p:
            flat[len(flat) + 1] = s
            view[-1].append({"n": len(flat), "text": s})

    def flow(s: dict) -> dict:
        return {"date": s["date"], "flow": s["name"], "papers": s["titles"], "note": s["body"][:600]}
    titles = " / ".join(t for s in chain["steps"] for t in s["titles"])
    data = {"title": old["title"], "previous": view, "steps": [flow(s) for s in chain["steps"] if s not in added], "added": [flow(s) for s in added]}

    def check(out: dict) -> tuple[list[str]]:
        import trend_report
        errors = C.shape(out, SCHEMA)
        if errors:
            return (errors,)
        kept = [x["keep"] for p in out["paragraphs"] for x in p if x["keep"]]
        fresh = [x["text"] for p in out["paragraphs"] for x in p if not x["keep"]]
        if any(k not in flat for k in kept) or kept != sorted(set(kept)):
            errors.append(f"번호가 틀렸거나 순서가 바뀌었다: {kept}")
        if len(kept) < len(flat) * .6:
            errors.append(f"지난 문장 {len(flat)}개 중 {len(kept)}개만 남았다 — 필요한 곳만 고친다")
        known = {_same(s) for s in flat.values()}
        if fresh and all(_same(s) in known for s in fresh):
            errors.append("새 문장이 지난 문장과 같다 — 남기는 문장은 번호(keep)로 적는다")
        if not 1 <= len(fresh) <= 4 or not all(s.strip() for s in fresh):
            errors.append(f"새 문장 {len(fresh)}개")
        errors += [f"제목에 없는 숫자: {s}" for s in fresh if trend_report.ungrounded_numbers(s, titles)]
        return (errors,)
    out, (errors,) = C.ask_twice(C.prompt("trend"), data, SCHEMA, check, deadline)
    if errors:
        raise ValueError("이어 쓰기 규칙 위반")
    # 지난 문장을 번호 대신 그대로 옮겨 적으면 새 문장이 아니다 — 굵게 하지 않고, 번호로도 남겼으면 하나만 둔다(Codex 검토 2026-12-23).
    kept, known = {_same(flat[x["keep"]]) for p in out["paragraphs"] for x in p if x["keep"]}, {_same(s) for s in flat.values()}
    paras = [[{"text": flat[x["keep"]], "new": False} if x["keep"] else {"text": x["text"].strip(), "new": _same(x["text"]) not in known}
              for x in p if x["keep"] or _same(x["text"]) not in kept] for p in out["paragraphs"]]
    return [p for p in paras if p]


def match(state: dict | None, chains: list[dict]) -> list[dict | None]:
    """주제마다 지난 글. 흐름을 하나라도 함께 가진 것 중 가장 많이 겹치는 것이고, 지난 글 하나는 한 주제에만 준다."""
    rest = [t for t in (state or {}).get("trends") or [] if any(t.get("paras") or [])]      # 서술에 실패해 글이 빈 주제는 이어받을 것이 없다 — 새로 쓴다
    out: list[dict | None] = []
    for c in chains:
        best = max(rest, key=lambda t: len(_keys(c) & {tuple(s) for s in t["steps"]}), default=None)
        if best is not None and _keys(c) & {tuple(s) for s in best["steps"]}:
            rest.remove(best)
            out.append(best)
        else:
            out.append(None)
    return out


def compose(chains: list[dict], state: dict | None, written: dict[int, dict], deadline: float) -> list[dict]:
    """메일에 싣는 모양. written 은 처음 나온 주제에 새로 쓴 글({순번: {title, body}}). 이어 쓰기가 실패하면 지난 글을 그대로 두고 경과만 굵게 한다."""
    out = []
    # 3주가 지나 빠진 흐름·주제도 달라진 것이다. 더해진 것만 보면 주제가 사라진 날에도 "지난 메일과 같음" 이 된다(2026-12-30, 1/4 를 미리 돌려 확인).
    same = sorted(sorted(_keys(c)) for c in chains) == sorted(sorted({tuple(s) for s in t["steps"]}) for t in (state or {}).get("trends") or [])
    for i, (c, old) in enumerate(zip(chains, match(state, chains))):
        if old:
            try:
                paras = merge(old, c, deadline)
            except Exception as error:  # noqa: BLE001 — 동향 한 줄이 메일을 막지 않는다(규칙 6)
                print(f"  [연구 동향] 이어 쓰기 실패(지난 글 유지): {type(error).__name__}")
                paras = [[{"text": s, "new": False} for s in p] for p in old["paras"]]
            title, before = old["title"], {tuple(s) for s in old["steps"]}
        else:
            new = written.get(i) or {}
            title, before = new.get("title") or c["name"], set()
            paras = [[{"text": s, "new": True} for s in _sentences(p)] for p in (new.get("body") or "").split("\n") if p.strip()]
        steps = [(s["date"], s["name"]) for s in c["steps"]]
        out.append({"title": title, "body": "\n".join(" ".join(x["text"] for x in p) for p in paras), "days": c["days"], "papers": c["papers"], "first": c["first"],
                    "last": c["last"], "steps": steps, "paras": paras, "new_steps": [s not in before for s in steps], "base_day": (state or {}).get("day", ""), "same": same})
    return out


async def update(client, chains: list[dict], state: dict | None, topics: str, deadline: float) -> list[dict]:
    import asyncio

    import trend_chains
    fresh = [i for i, old in enumerate(match(state, chains)) if old is None]
    told = await trend_chains.narrate(client, [chains[i] for i in fresh], topics) if fresh else []
    return await asyncio.to_thread(compose, chains, state, dict(zip(fresh, told)), deadline)
