"""⑨ 배달 — 새 메일 양식을 실제 발송 경로로 **한 사람에게만** 시험한다(2026-12-23 사용자 승인). 운영 DB·발송 장부·동향 기준은 바꾸지 않는다.

이미 나간 회차(issue_id)의 논문으로 자료를 다시 모아 그린다. 받는 주소는 그 프로필에 등록된 주소여야 한다 — 오타 하나로 바깥에 나가지 않게.
반응 버튼은 진짜와 같은 모양·길이지만 토큰을 임시 DB 에만 적으므로 눌러도 반응으로 쌓이지 않는다(가져오기가 모르는 토큰을 버린다).

    .venv/bin/python scripts/send_brief_test.py build <issue_id 앞부분> [--trend-db <백업 DB>]     # 자료만(모델 호출)
    .venv/bin/python scripts/send_brief_test.py send  <issue_id 앞부분> <주소>                    # 저장한 자료로 한 통
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import brief_trends                 # noqa: E402
import mail_brief                   # noqa: E402
import research_profile             # noqa: E402
import storage                      # noqa: E402
import trend_chains                 # noqa: E402
from time_policy import KST         # noqa: E402

BASE = mail_brief.default_base()


def _uri(db: Path) -> str:
    return Path(db).resolve().as_uri() + "?mode=ro"


def issue(prefix: str) -> tuple[dict, dict]:
    """(회차, 그날 메일과 같은 모양의 result). 제목만 실은 논문은 그날 서술이 남긴 순서와 제목으로 되살린다."""
    with closing(sqlite3.connect(_uri(storage.DB_PATH), uri=True)) as con, con:
        con.row_factory = sqlite3.Row
        head = dict(con.execute("select * from mail_issues where issue_id like ? order by sent_at limit 1", (prefix + "%",)).fetchone())
        day = datetime.fromisoformat(head["sent_at"]).astimezone(KST).date().isoformat()
        papers = []
        for row in con.execute("select paper_key, title from mail_issue_items where issue_id=? order by position", (head["issue_id"],)):
            found = con.execute("select arxiv_id, title, abstract from papers where arxiv_id=?", (row["paper_key"],)).fetchone()
            papers.append(dict(found) if found else {"title": row["title"]})
        told = con.execute("select audit_json, papers_seen from profile_narratives where profile_id=? and kind='daily' and reader_date=? order by created_at desc limit 1",
                           (head["profile_id"], day)).fetchone()
    story = (json.loads(told["audit_json"]) if told else {}).get("story") or {}
    result = {"papers": papers, "citation_audit": {"story": story}, "candidates_found": 0, "title_only_papers": []}
    return {**head, "day": day}, result


async def build(prefix: str, trend_db: str, title_only: list[dict], counts: dict, keys: list[int]) -> Path:
    head, result = issue(prefix)
    result["title_only_papers"] = title_only
    where = {old: len(result["papers"]) + i for i, old in enumerate(keys, 1)}      # 저장된 평문에 이름이 남은 것만 되살렸으므로 번호를 다시 맞춘다
    story = result["citation_audit"]["story"]
    story["side_signals"] = [{**s, "paper": where[s["paper"]]} for s in story.get("side_signals") or [] if s["paper"] in where]
    result.update(counts)
    t0, deadline = time.time(), time.monotonic() + 1200
    made = asyncio.create_task(asyncio.to_thread(mail_brief.build, storage.DB_PATH, head["profile_id"], result["papers"], head["day"], BASE, "all"))
    chains = trend_chains.load(storage.DB_PATH, head["profile_id"], head["day"])
    state = None
    if trend_db:
        with closing(sqlite3.connect(_uri(Path(trend_db)), uri=True)) as con, con:
            con.row_factory = sqlite3.Row
            last = con.execute("select last_digest, last_digest_at from profiles where profile_id=?", (head["profile_id"],)).fetchone()
        base_day = datetime.fromisoformat(last["last_digest_at"]).astimezone(KST).date().isoformat()
        state = brief_trends.from_digest(last["last_digest"], trend_chains.load(storage.DB_PATH, head["profile_id"], base_day), base_day)
    result["research_trends"] = await brief_trends.update(None, chains, state, "", deadline)
    result["_brief"] = await made
    dest = BASE / "test" / f"{head['profile_id']}_{head['day']}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"head": {k: head[k] for k in ("issue_id", "profile_id", "day")}, "result": result}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(dest, round(time.time() - t0), "초")
    return dest


def load(prefix: str) -> tuple[dict, dict]:
    head, _ = issue(prefix)
    saved = json.loads((BASE / "test" / f"{head['profile_id']}_{head['day']}.json").read_text(encoding="utf-8"))
    result = saved["result"]
    result["_brief"]["entries"] = {int(k): v for k, v in result["_brief"]["entries"].items()}
    for t in result["research_trends"]:
        t["steps"] = [tuple(s) for s in t["steps"]]
    return saved["head"], result


def with_buttons(head: dict, result: dict, address: str) -> dict:
    import feedback_links
    os.environ["PAPER_HARNESS_APPLY_DDL"] = "1"             # 아래 임시 DB 에만 쓴다
    with tempfile.TemporaryDirectory() as folder:
        links = feedback_links.issue_links(Path(folder) / "t.db", head["profile_id"], feedback_links.new_issue_id(head["profile_id"]), address, result["papers"])
    return {**result, "papers": [dict(p, _feedback_links=links.get(research_profile.paper_key(p))) for p in result["papers"]]}


def send(prefix: str, address: str) -> None:
    import email_delivery
    import scan_deliver
    head, result = load(prefix)
    if address not in research_profile.get_recipients(storage.DB_PATH, head["profile_id"]):
        raise SystemExit("그 프로필에 등록된 주소가 아니다")
    name = research_profile.get_profile(storage.DB_PATH, head["profile_id"])["name"]
    page, images = scan_deliver.mail_html(with_buttons(head, result, address), name)
    if not images:
        raise SystemExit("새 양식으로 그리지 못했다")
    text = "새 메일 양식 시험 발송입니다. HTML 로 보세요."
    email_delivery.send_digest_email(text, f"[시험] {scan_deliver.mail_subject(name, datetime.fromisoformat(head['day']).replace(tzinfo=KST))}", [address], page, images=images)
    print(f"전송 수락 1명 · 본문 {len(page.encode()):,} B · 그림 {len(images)}장 {sum(map(len, images.values())):,} B")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("what", choices=("build", "send"))
    parser.add_argument("issue")
    parser.add_argument("address", nargs="?")
    parser.add_argument("--trend-db", default="")
    parser.add_argument("--extra", default="", help="제목만 실은 논문·후보 수 JSON")
    a = parser.parse_args()
    if a.what == "build":
        extra = json.loads(Path(a.extra).read_text(encoding="utf-8")) if a.extra else {}
        asyncio.run(build(a.issue, a.trend_db, extra.get("title_only_papers") or [], extra.get("counts") or {}, extra.get("keys") or []))
    else:
        send(a.issue, a.address)
