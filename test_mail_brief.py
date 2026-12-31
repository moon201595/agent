"""새 메일 양식(2026-12-23) — 숫자는 원문에서만, 그림은 붙인 것만, 실패하면 옛 양식. 네트워크·모델 없이 돈다."""
import asyncio
import json
import re
import time
from pathlib import Path

import pytest

import brief_cards as C
import brief_figures as F
import brief_trends as T
import link_policy
import mail_brief as M
import scan_deliver

REAL_SHOOT = F._shoot                       # conftest 가 막기 전의 것 — 네트워크 없는 문서로만 부른다

TABLE = """<table class="ltx_tabular"><thead><tr><th>Method</th><th>Success (%)</th><th>Time (s)</th></tr></thead>
<tbody><tr><td>Base [3]</td><td>61.0</td><td>4.0</td></tr><tr><td>Ours</td><td>72.5</td><td>5.0</td></tr></tbody></table>"""
PAGE = f"""<html><head><link rel="stylesheet" href="/static/a.css"><link rel="stylesheet" href="https://evil.example/x.css"></head><body><nav>menu</nav><article>
<a id="license-tr" href="#">License: CC BY 4.0</a><p>Our method reaches 72.5 percent over 40 trials.</p>
<figure class="ltx_table" id="S1.T1"><figcaption>Table 1: Success rate (%)</figcaption>{TABLE}</figure>
<figure class="ltx_figure" id="S1.F1"><img src="1v1/a.png" onerror="x()"><script>bad()</script><figcaption>Figure 1: Overview with 3 stages.</figcaption></figure>
<figure class="ltx_figure" id="S1.F2"><figcaption>Figure 2: empty.</figcaption></figure></article></body></html>"""


@pytest.fixture
def doc():
    d = C.load("2612.00001", "Alpha: a method", "We reach 72.5 percent.", PAGE)
    assert list(d["tables"]) == ["T1"]
    return d


def card(**over):
    base = {"short_name": "Alpha", "kind": "방법", "headline": "성공률이 {T1.r2.c1}로 오른다", "problem": {"text": "문제다.", "source": "S0001"},
            "approach": {"text": "방법이다.", "source": "S0001"}, "steps": ["하나"], "setup": [{"label": "시험 횟수", "value": "{S0002:40}회", "source": "S0002"}],
            "testbed": "실제 로봇", "headline_result": "{T1.r2.c1}", "tables": [{"table": "T1", "title": "성공률(%)", "rows": [1, 2], "cols": [1, 2], "own_rows": [2],
            "better": ["high", "low"], "col_ko": ["성공률", "시간"], "compare": "rows", "read": "{T1.r2.c1-T1.r1.c1} 높다."}],
            "findings": [{"text": "뜻이 있다.", "source": "T1"}], "caveats": [{"text": "횟수가 적다.", "source": "S0002"}], "versus": [], "earlier": [], "use": "읽어 본다."}
    return {**base, **over}


def number_sentence(doc):
    return next(i for i, s in enumerate(doc["sentences"], 1) if "40 trials" in s)


def review(doc, **over):
    n = f"S{number_sentence(doc):04d}"
    p = {"point": "짧은 검증", "why": "이유다.", "source": n}
    return {"problem": ["안 된다.", "되는가?"], "problem_source": n, "method": [{"name": "핵심", "text": "이렇게 한다."}], "method_source": n,
            "good": [p, p], "unsure": [p, p], "verdict": "읽을 만하다.", "figure": {"id": "S1.F1", "text": "세 단계 구조"}, **over}


# ── 숫자 ──
def test_numbers_come_from_cells_and_sentences(doc):
    c = card()
    c["setup"][0].update(value=f"{{S{number_sentence(doc):04d}:40}}회", source=f"S{number_sentence(doc):04d}")
    out, _audit, errors = C.resolve(doc, c, [])
    assert errors == []
    assert "72.5%" in out["headline"] and "+11.5%p" in out["tables"][0]["read"] and out["setup"][0]["value"] == "40회"


@pytest.mark.parametrize("text", ["성공률이 99.9%다", "{T1.r9.c1}", "{S0001:77}"])
def test_made_up_number_is_an_error(doc, text):
    assert any(x.startswith("headline") for x in C.resolve(doc, card(headline=text), [])[2])


def test_review_rejects_unknown_figure_and_foreign_number(doc):
    figs = F.catalogue(PAGE)
    assert C.resolve_review(doc, review(doc), figs)[2] == []
    assert any("없는 그림" in x for x in C.resolve_review(doc, review(doc, figure={"id": "S9.F9", "text": ""}), figs)[2])
    out, _, errors = C.resolve_review(doc, review(doc, figure={"id": "S1.F1", "text": "성능 88.8 그래프"}), figs)
    assert errors and out["figure"]["text"] == ""


def test_prune_review_drops_only_the_bad_point_and_gives_up_when_a_side_is_empty(doc):
    out = C.resolve_review(doc, review(doc), F.catalogue(PAGE))[0]
    assert len(C.prune_review(out, ["good[0]: 근거 'x' 가 원문에 없다"])["good"]) == 1
    assert C.prune_review(out, ["good[0]: 근거 x", "good[1]: 근거 x"]) is None
    assert C.prune_review(out, ["problem: 숫자 3"]) is None


def test_lead_number_must_be_in_the_cited_card():
    views = {1: {"headline": "성공률 72.5%"}, 2: {"headline": "성공률 10%"}}
    line = {"point": "성공률이 오른다", "text": "72.5%다.", "papers": [1]}
    assert C.check_lead({"headline": "요점", "lines": [line, line]}, views) == []
    assert C.check_lead({"headline": "요점", "lines": [line, {**line, "papers": [2]}]}, views)


def test_polish_leaves_original_table_cells(doc):
    t = {"body": [{"cells": ["6/10 (60)"]}], "read": "6/10 (60)"}
    assert C.polish(t, doc) == {"body": [{"cells": ["6/10 (60)"]}], "read": "6/10"}


# ── 그림 ──
@pytest.mark.parametrize("label", ["图 1:", "圖 1:", "図 1:", "그림 1:", "Fig. 1.", "Abbildung 1:", "Figura 1:"])
def test_figure_label_in_other_languages(label):
    """영어 이름만 보면 실패한다 — 본문은 영어인데 번호가 "图 1" 인 논문이 그림 없이 나갔다(2612.46224, 2026-12-31)."""
    assert [(f["id"], f["number"]) for f in F.catalogue(PAGE.replace("Figure 1:", label))] == [("S1.F1", "1")]


def test_caption_without_figure_label_is_still_left_out():
    """번호 이름을 아무 낱말로나 넓히면 실패한다."""
    assert F.catalogue(PAGE.replace("Figure 1:", "Algorithm 1:")) == []


def test_figure_catalogue_and_document_are_sanitised():
    assert [f["id"] for f in F.catalogue(PAGE)] == ["S1.F1"] and F.license_of(PAGE) == "CC BY 4.0"
    page = F.document(PAGE, "S1.F1")
    assert "1v1/a.png" in page and "arxiv.org/static/a.css" in page
    for gone in ("evil.example", "onerror", "bad()", "Overview", "menu", "72.5"):
        assert gone not in page


@pytest.mark.parametrize("url", ["http://arxiv.org/a.png", "https://evil.example/a.png", "https://arxiv.org.evil.example/a", "https://arxiv.org:8443/a", "file:///etc/passwd"])
def test_figure_fetch_refuses_other_hosts(url, monkeypatch):
    monkeypatch.setattr(F, "_get", F._real_get)
    with pytest.raises(ValueError, match="허용 밖"):
        F._get(url, 5)


def _scaled(transform: str, inner: str) -> str:
    return (f'<html><head></head><body><figure class="ltx_figure" id="F1"><div class="ltx_transformed_outer" style="width:200px;height:60px;overflow:hidden">'
            f'<span class="ltx_transformed_inner" style="display:inline-block;transform:{transform} ;">{inner}</span></div></figure></body></html>')


def test_shrink_frame_is_released_but_flip_stays():
    """scalebox 틀을 그대로 두면 그림이 밀려 오른쪽·아래가 잘렸다(2612.36145 그림 1). 뒤집기는 그림의 뜻이라 둔다."""
    out = F.document(_scaled("translate(-71.5pt,23.1pt) scale(0.7,0.7)", "x"), "F1")
    assert "scale(0.7" not in out and "200px" not in out
    flipped = F.document(_scaled("translate(0pt,0pt) scale(-1,1)", "x"), "F1")
    assert "scale(-1,1)" in flipped and "200px" in flipped


def test_capture_contains_whole_scaled_figure_and_fits_text():
    """실제 브라우저로: 틀보다 큰 그림의 오른쪽 아래 끝이 찍히고, 상자보다 긴 글이 상자 안에 들어온다."""
    import io

    from PIL import Image
    if not F.CHROME_LIBS.exists():
        pytest.skip("브라우저 없음")
    svg = ('<svg width="700" height="300" viewBox="0 0 700 300"><rect x="0" y="0" width="20" height="20" fill="#ff0000"></rect><rect x="680" y="280" width="20" height="20" fill="#0000ff"></rect>'
           '<foreignobject x="100" y="100" width="200" height="14" overflow="visible" style="font-size:10pt"><span class="ltx_foreignobject_container"><span class="ltx_foreignobject_content" >'
           + "M" * 28 + '</span></span></foreignobject></svg>')
    doc = F.document(_scaled("translate(-71.5pt,23.1pt) scale(0.5,0.5)", svg), "F1")
    image = Image.open(io.BytesIO(REAL_SHOOT("https://arxiv.org/html/1", doc, "F1", time.monotonic() + 40))).convert("RGB")
    points = {name: [(x, y) for y in range(0, image.height, 4) for x in range(0, image.width, 4) if image.getpixel((x, y)) == colour]
              for name, colour in (("red", (255, 0, 0)), ("blue", (0, 0, 255)))}
    assert points["red"] and points["blue"]
    left, top = points["red"][0]
    assert points["blue"][-1][0] - left > 1350 and points["blue"][-1][1] - top > 550       # 2배 밀도에서 700×300 전체
    dark = [x for y in range(top + 180, top + 250, 2) for x in range(0, image.width, 2) if sum(image.getpixel((x, y))) < 200]
    assert dark and max(dark) - left <= (300 + 10) * 2                                      # 글이 상자 오른쪽 끝(300)을 넘지 않는다


def test_blank_capture_is_rejected():
    import io

    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buffer, "PNG")
    with pytest.raises(ValueError, match="빈 그림"):
        F.shrink(buffer.getvalue())


def test_only_open_licences_are_shareable():
    assert M._shareable("CC BY 4.0") and M._shareable("CC BY-NC-SA 4.0") and M._shareable("CC0 1.0")
    assert not any(map(M._shareable, ("", "arXiv.org perpetual non-exclusive license", "CC BY-NC-ND 4.0")))


# ── 동향 ──
def chain(*names, titles=("Alpha",)):
    steps = [{"date": f"2026-12-{i + 1:02d}", "name": n, "titles": list(titles), "body": ""} for i, n in enumerate(names)]
    return {"steps": steps, "days": len(steps), "papers": 1, "first": steps[0]["date"], "last": steps[-1]["date"], "name": names[-1]}


STATE = {"day": "2026-12-22", "trends": [{"title": "주제", "steps": [["2026-12-01", "가"], ["2026-12-02", "나"]], "paras": [["하나다.", "둘이다."], ["셋이다."]]}]}


def test_same_flow_reuses_text_without_a_model(monkeypatch):
    monkeypatch.setattr(C, "ask", lambda *a: pytest.fail("모델을 부르면 안 된다"))
    item = T.compose([chain("가", "나")], STATE, {}, time.monotonic() + 60)[0]
    assert item["body"] == "하나다. 둘이다.\n셋이다." and not any(item["new_steps"]) and not any(s["new"] for p in item["paras"] for s in p)


def test_grown_flow_marks_only_the_new_sentence(monkeypatch):
    monkeypatch.setattr(C, "ask", lambda *a: {"paragraphs": [[{"keep": 1, "text": ""}, {"keep": 2, "text": ""}], [{"keep": 3, "text": ""}, {"keep": 0, "text": "새 문장이다."}]]})
    item = T.compose([chain("가", "나", "다")], STATE, {}, time.monotonic() + 60)[0]
    assert [s["text"] for p in item["paras"] for s in p if s["new"]] == ["새 문장이다."] and item["new_steps"] == [False, False, True]


def test_rewriting_everything_falls_back_to_the_old_text(monkeypatch):
    monkeypatch.setattr(C, "ask", lambda *a: {"paragraphs": [[{"keep": 0, "text": "다 바꿨다."}]]})
    item = T.compose([chain("가", "나", "다")], STATE, {}, time.monotonic() + 60)[0]
    assert "하나다." in item["body"] and "바꿨다" not in item["body"] and item["new_steps"][-1]


@pytest.mark.parametrize("before, after, same", [
    ([("가", "나")], [("가", "나")], True),
    ([("가", "나", "다")], [("나", "다")], False),                       # 3주가 지난 흐름 하나가 빠짐
    ([("가", "나"), ("라", "마")], [("가", "나")], False),               # 주제 하나가 통째로 사라짐
])
def test_expired_flow_is_not_called_the_same_mail(monkeypatch, before, after, same):
    """더해진 것이 없어도 빠진 것이 있으면 "같음" 이 아니다(2026-12-30 — 1/4 메일을 미리 돌려 보니 주제가 사라진 날에도 "같음" 이었다)."""
    monkeypatch.setattr(C, "ask", lambda *a: pytest.fail("모델을 부르면 안 된다"))
    full = [chain(*names) for names in before]
    state = {"day": "2026-12-30", "trends": [{"title": c["name"], "steps": [[s["date"], s["name"]] for s in c["steps"]], "paras": [["글이다."]]} for c in full]}
    left = [{**c, "steps": [s for s in c["steps"] if s["name"] in names]} for c, names in zip(full, after)]
    items = T.compose(left, state, {}, time.monotonic() + 60)
    assert not any(any(t["new_steps"]) for t in items) and ("12/30 메일과 같음" in M._trends(items)) is same


def test_commit_round_trip_and_bootstrap_from_plain_mail(tmp_path):
    items = T.compose([chain("가", "나")], STATE, {}, time.monotonic() + 60)
    T.commit(tmp_path, "team_robot", items, "2026-12-23")
    again = T.previous(tmp_path, "team_robot")
    assert again["day"] == "2026-12-23" and again["trends"][0]["paras"] == STATE["trends"][0]["paras"]
    mail = "■ 연구 동향 (최근 3주)\n\n   ▸ 주제\n     2일 · 논문 1편 · 12/01 ~ 12/02\n     하나다. 둘이다.\n     경과: 12/01 가\n\n■ 오늘"
    assert T.from_digest(mail, [chain("가", "나")], "2026-12-22")["trends"][0]["paras"] == [["하나다.", "둘이다."]]
    assert T.from_digest(mail, [chain("가"), chain("나")], "2026-12-22") is None


# ── 그리기·발송 ──
@pytest.fixture
def brief(doc, tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"jpeg")
    n = number_sentence(doc)
    c = card()
    c["setup"][0].update(value=f"{{S{n:04d}:40}}회", source=f"S{n:04d}")
    out = C.resolve(doc, c, [])[0]
    r = C.resolve_review(doc, review(doc), F.catalogue(PAGE))[0]
    r.pop("figure")
    entry = {"id": "2612.00001", "title": doc["title"], "license": "CC BY 4.0", "card": C.polish(out, doc), "review": C.polish(r, doc),
             "figure": {"file": "a.jpg", "number": "1", "text": "세 단계 구조", "id": "S1.F1"}, "code": None}
    return {"entries": {1: entry}, "lead": {"headline": "요점 제목", "lines": [{"point": "결론", "text": "사실이다.", "papers": [1]}]}, "day": "2026-12-23", "image_dir": str(tmp_path)}


@pytest.fixture
def result(brief):
    return {"papers": [{"arxiv_id": "2612.00001", "title": "Alpha: a method", "abstract": "x"}], "candidates_found": 9, "_brief": brief,
            "title_only_papers": [{"arxiv_id": "2612.00002", "title": "Beta"}], "citation_audit": {"story": {"side_signals": [{"paper": 2, "note": "무엇을 한다. (초록 기준, 결과 미확인)"}]}},
            "research_trends": T.compose([chain("가", "나", "다")], {**STATE, "trends": [{**STATE["trends"][0], "paras": []}]}, {}, time.monotonic() + 60)}


def test_render_follows_the_agreed_look(result, brief):
    page, images = M.render(result, "로봇", brief)
    assert images == {"fig-2612-00001": b"jpeg"} and 'src="cid:fig-2612-00001"' in page
    assert "border-radius" not in page and "border-left" not in page and page.count("<div") == page.count("</div>")
    assert page.index("연구 동향 (최근 3주)") < page.index("오늘의 요점") < page.index("에이전트의 평가") < page.index("그 밖의 논문")
    assert page.count(f'bgcolor="{M.ROW}"') == 1 and "이 논문" in page and "<b>72.5</b>" in page and "<b>4.0</b>" in page
    assert "무엇을 한다." in page and "초록 기준, 결과 미확인" not in page and "<b>12/03</b>" in page and "<b>다</b>" in page


def test_oversize_mail_is_trimmed_before_sending(result, brief, monkeypatch):
    full = len(M.render(result, "로봇", brief)[0].encode())
    brief["entries"][1]["card"]["findings"] = [{"text": "가" * 300, "source": "T1", "cite": "표 1"}] * 3
    monkeypatch.setattr(M, "SIZE_LIMIT", full + 1500)
    assert len(M.render(result, "로봇", brief)[0].encode()) <= full + 1500


def test_model_text_is_escaped(result, brief):
    brief["entries"][1]["card"]["headline"] = "<script>x</script>"
    assert "<script>" not in M.render(result, "로봇", brief)[0]


def test_failure_falls_back_to_the_old_format(result, monkeypatch):
    monkeypatch.setattr(scan_deliver.digest, "generate_digest_html", lambda *a: "OLD")
    monkeypatch.setattr(M, "render", lambda *a: 1 / 0)
    assert scan_deliver.mail_html(result, "로봇") == ("OLD", {})
    assert scan_deliver.mail_html({"papers": [1]}, "로봇") == ("OLD", {})


def test_off_unless_configured(tmp_path):
    assert not M.enabled("team_robot", tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"enabled": True, "profiles": ["team_robot"], "figures": "cc"}))
    assert M.enabled("team_robot", tmp_path) and not M.enabled("team_agent", tmp_path)
    (tmp_path / "config.json").write_text(json.dumps({"enabled": True, "profiles": ["team_robot"], "figures": "everything"}))
    assert not M.enabled("team_robot", tmp_path)


def test_one_bad_paper_does_not_lose_the_others(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "t.db"
    with sqlite3.connect(db) as con:
        con.execute("create table code_ladder (arxiv_id text, tier text, url text)")
    con.close()

    def one(_db, _base, _pid, paper, *a):
        if paper["arxiv_id"] == "bad":
            raise RuntimeError
        return {"id": paper["arxiv_id"], "card": {}, "figure": None}
    monkeypatch.setattr(M, "_one", one)
    monkeypatch.setattr(C, "make_lead", lambda *a: None)
    made = M.build(db, "p", [{"arxiv_id": "bad"}, {"arxiv_id": "ok"}], "2026-12-23", tmp_path, "all")
    assert list(made["entries"]) == [2]
    assert M.build(db, "p", [{"arxiv_id": "bad"}], "2026-12-23", tmp_path, "all") is None


def test_audit_keeps_only_attached_images():
    html = '<img src="cid:fig-1" alt="a"><img src="cid:other"><img src="https://evil.example/p.gif"><img data-x="1" src="cid:fig-1" onload="x()">'
    out = link_policy.audit_html(html, lambda u: None, frozenset({"fig-1"}))[0]
    assert out.count("<img") == 2 and "evil" not in out and "other" not in out and "onload" not in out
    assert "<img" not in link_policy.audit_html(html, lambda u: None)[0]


def test_images_are_attached_inline():
    import email_delivery
    msg = email_delivery.build_message("t", "s", "a@x.com", ["b@x.com"], '<img src="cid:fig-1">', {"fig-1": b"\xff\xd8", "unused": b"\xff\xd8"})
    parts = [p for p in msg.walk() if p.get_content_maintype() == "image"]
    assert [p["Content-ID"] for p in parts] == ["<fig-1>"] and parts[0].get_content_disposition() == "inline"
    assert msg.get_content_type() == "multipart/alternative"


def test_trend_baseline_moves_only_after_a_real_delivery(tmp_path, monkeypatch):
    import email_delivery
    import mail_ledger
    import research_profile
    saved = []
    monkeypatch.setattr(mail_ledger, "already_sent_today", lambda *a: False)
    monkeypatch.setattr(mail_ledger, "record_issue", lambda *a: None)
    monkeypatch.setattr(research_profile, "get_recipients", lambda *a: ["a@x.com"])
    monkeypatch.setattr(research_profile, "get_profile", lambda *a: {"name": "로봇"})
    monkeypatch.setattr(T, "commit", lambda *a: saved.append(a[1]))
    monkeypatch.setattr(scan_deliver, "mail_html", lambda *a: ("H", {}))
    monkeypatch.setattr(scan_deliver.digest, "generate_digest", lambda *a: "T")
    sent = {"papers": [], "_trend_day": "2026-12-23", "research_trends": []}

    def fail(*a, **k):
        raise OSError
    monkeypatch.setattr(email_delivery, "send_digest_email", fail)
    scan_deliver._deliver(tmp_path / "x.db", "team_robot", sent, "")
    assert saved == []
    monkeypatch.setattr(email_delivery, "send_digest_email", lambda *a, **k: None)
    scan_deliver._deliver(tmp_path / "x.db", "team_robot", sent, "")
    assert saved == ["team_robot"]


# ── 단위(2026-12-23: 질의 횟수에 %, 포인트 차이에 % 가 붙었다) ──
UNITS = """<html><body><p>UGVS improves success by 13.76 to 44.08 percentage points and is 12% faster.</p><figure class="ltx_table" id="S1.T1">
<figcaption>Table 1: Success rates (%). Q is the mean query count.</figcaption><table class="ltx_tabular"><thead><tr><th>Method</th><th>All</th><th>Δ</th><th>Q̄</th><th>Time (s)</th></tr></thead>
<tbody><tr><td>Stay</td><td>62.55</td><td>—</td><td>0.00</td><td>1.0</td></tr><tr><td>Ours</td><td>87.41</td><td>+24.86</td><td>6.76</td><td>2.0</td></tr></tbody></table></figure></body></html>"""


@pytest.mark.parametrize("slot, want", [("{T1.r2.c1}", "87.41%"), ("{T1.r2.c2}", "+24.86%p"), ("{T1.r2.c2}%", "+24.86%p"), ("{T1.r2.c3}회", "6.76회"), ("{T1.r2.c4}초", "2.0초"),
                                        ("{T1.r2.c1-T1.r1.c1}", "+24.86%p"), ("{S1:44.08}%", "44.08%p"), ("{S1:13.76}", "13.76%p"), ("{S1:12}%", "12%")])
def test_units_follow_the_source(slot, want):
    d = C.load("2612.00003", "T", "", UNITS)
    n = next(i for i, s in enumerate(d["sentences"], 1) if "44.08" in s)
    assert C.fill(d, slot.replace("S1:", f"S{n:04d}:"), []) == want


# ── Codex 검토에서 재현된 결함(2026-12-23) ──
def _units(sentence="", rows="", heads="<th>Method</th><th>All</th><th>Energy (J)</th><th>Relative improvement (%)</th><th>Time (s)</th>"):
    rows = rows or "<tr><td>Stay</td><td>100</td><td>5.10</td><td>0%</td><td>1.0</td></tr><tr><td>Ours</td><td>75</td><td>6.76</td><td>-25%</td><td>2.0</td></tr>"
    page = f"""<html><body><p>{sentence or 'Nothing.'}</p><figure class="ltx_table" id="S1.T1"><figcaption>Table 1: Success rates (%).</figcaption>
<table class="ltx_tabular"><thead><tr>{heads}</tr></thead><tbody>{rows}</tbody></table></figure></body></html>"""
    return C.load("2612.00004", "T", "", page)


@pytest.mark.parametrize("sentence, slot", [("Result was 72.5%.", "{S:72}%"), ("It ran 40 trials.", "{S:40~99%}"), ("It took 40 trials.", "{S:40}%"),
                                            ("It rose 12.5%.", "{S:-12.5%}"), ("It ran 40 trials.", "{S:40 trials and 50}"),
                                            ("Accuracy was 12%.", "{S:12}%p"), ("Accuracy fell by 12%.", "{S:12%p}"), ("It took 40 trials.", "{S:40배}"), ("It took 40 trials.", "{S:40}배"),
                                            ("We ran 40 trials and reached 99%.", "{S:40~99%}"), ("The score was -12%.", "{S:12%}")])
def test_slot_must_match_the_whole_quote(sentence, slot):
    with pytest.raises(C.Bad):
        C.fill(_units(sentence), slot.replace("S:", "S0001:"), [])


@pytest.mark.parametrize("sentence, slot, want", [("We sample 100 points per cloud.", "{S:100}개", "100개"), ("It improves success by 5 points.", "{S:5}", "5%p"),
                                                  ("Rates were 8.75 to 9.06%.", "{S:8.75–9.06%}", "8.75–9.06%"), ("It drops to 1,839 episodes.", "{S:1,839}개", "1,839개"),
                                                  ("It fell from 62.5 to 41%.", "{S:62.5}%", "62.5%"), ("Rates differ by 2 points on average and success by 3.", "{S:3}%p", "3%p"),
                                                  ("The full model has a paired gain of 14.58 points.", "{S:14.58}%", "14.58%p"), ("SR increases by 7.07 - 13.76 points.", "{S:7.07}", "7.07%p"),
                                                  ("Accuracy decreased by 10-20%.", "{S:10-20%} 감소", "10-20% 감소"), ("The score was -12%.", "{S:-12%} 감소", "12% 감소"), ("The change is -12%.", "{S:12%} 감소", "12% 감소"),
                                                  ("The point cloud size increased by 100 points.", "{S:100}개", "100개"), ("It is 2.5x faster.", "{S:2.5}배", "2.5배")])
def test_slot_accepts_what_the_source_says(sentence, slot, want):
    assert C.fill(_units(sentence), slot.replace("S:", "S0001:"), []) == want


@pytest.mark.parametrize("slot, want", [("{T1.r2.c2}", "6.76"), ("{T1.r2.c2}%", "6.76"), ("{T1.r2.c3}", "-25%"), ("{T1.r2.c4}%", "2.0"), ("{T1.r2.c1}", "75%")])
def test_units_do_not_spread_across_columns(slot, want):
    assert C.fill(_units(), slot, []) == want


@pytest.mark.parametrize("slot, want", [("{S:2.0}%", "2.0"), ("{S:6.76}%", "6.76"), ("{S:75%}", "75%"), ("{S:75}%", "75%"), ("{S:75}", "75")])
def test_table_rows_as_sentences_follow_the_same_units(slot, want):
    d = _units()
    n = next(i for i, s in enumerate(d["sentences"], 1) if s.startswith("⟦표") and "6.76" in s)
    assert C.fill(d, slot.replace("S:", f"S{n:04d}:"), []) == want


@pytest.mark.parametrize("slot", ["{T1.r2.c1-T1.r2.c4}", "{T1.r2.c2/T1.r2.c4}", "{T1.r2.c1-T1.r2.c3}"])
def test_different_metrics_are_not_combined(slot):
    with pytest.raises(C.Bad, match="다른 칸"):
        C.fill(_units(), slot, [])


@pytest.mark.parametrize("text, bad", [("12.5% 올랐다", []), ("+12.5%p 올랐다", ["+12.5%p"]), ("−12.5%", ["−12.5%"]), ("9% 올랐다", ["9%"]), ("6개 과제", []), ("7개 과제", ["7"]),
                                       ("8.75%에서", []), ("14%p 높다", []), ("π0.5와 GR00T N1.6", []),
                                       ("3초 걸렸다", ["3초"]), ("1초 걸렸다", ["1초"]), ("약 .5% 상승", ["0.5%"])])
def test_lead_keeps_sign_and_unit(text, bad):
    assert C.ungrounded(text, "12.5% 올랐다. 여섯 과제. 세계 최고. 8.75–9.06% 범위. DSRL보다 +14%p~63%p 높음", 1) == bad


def test_build_returns_at_the_deadline(tmp_path, monkeypatch):
    import sqlite3
    import threading
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("create table code_ladder (arxiv_id text, tier text, url text)")
    con.close()
    release, started = threading.Event(), []

    def one(_db, _base, _pid, paper, *a):
        started.append(paper["arxiv_id"])
        if paper["arxiv_id"] != "fast":
            release.wait(20)
        return {"id": paper["arxiv_id"], "card": {}, "figure": None}
    monkeypatch.setattr(M, "_one", one)
    monkeypatch.setattr(C, "make_lead", lambda *a: None)
    t0 = time.monotonic()
    try:
        made = M.build(db, "p", [{"arxiv_id": x} for x in ("fast", "a", "b", "c", "d")], "2026-12-23", tmp_path, "all", budget_s=0.5)
    finally:
        release.set()
    assert time.monotonic() - t0 < 5 and list(made["entries"]) == [1] and "d" not in started


def test_broken_new_module_does_not_block_the_old_mail(monkeypatch):
    import sys

    import run_profile_scan
    monkeypatch.setitem(sys.modules, "mail_brief", None)      # import 하면 ImportError
    monkeypatch.setattr(scan_deliver.digest, "generate_digest_html", lambda *a: "OLD")
    assert scan_deliver.mail_html({"papers": [1]}, "로봇") == ("OLD", {}) == scan_deliver.mail_html({"papers": [1], "_brief": {"entries": {}}}, "로봇")
    assert run_profile_scan._brief_on("team_robot") is False


def test_first_baseline_needs_a_delivered_mail(tmp_path, monkeypatch):
    import sqlite3

    import research_profile
    import run_profile_scan
    db = tmp_path / "t.db"
    con = sqlite3.connect(db)
    con.execute("create table mail_issues (profile_id text, sent_at text, recipients_sent integer)")
    monkeypatch.setattr(research_profile, "get_latest_digest", lambda *a: ("글", "2026-12-21T20:40:00+00:00"))
    con.executemany("insert into mail_issues values (?,?,?)", [("p", "2026-12-21T20:43:00+00:00", 0), ("p", "2026-12-20T20:43:00+00:00", 5), ("q", "2026-12-21T20:43:00+00:00", 5)])
    con.commit()
    assert run_profile_scan._delivered_digest(db, "p") is None
    con.execute("insert into mail_issues values ('p','2026-12-21T20:44:00+00:00',5)")
    con.commit()
    con.close()
    assert run_profile_scan._delivered_digest(db, "p") == ("글", "2026-12-22")


def test_copied_old_sentence_is_not_bold(monkeypatch):
    monkeypatch.setattr(C, "ask", lambda *a: {"paragraphs": [[{"keep": 1, "text": ""}, {"keep": 2, "text": ""}], [{"keep": 0, "text": "셋이다."}, {"keep": 0, "text": "하나다."}, {"keep": 0, "text": "넷이다."}]]})
    item = T.compose([chain("가", "나", "다")], STATE, {}, time.monotonic() + 60)[0]
    assert item["body"] == "하나다. 둘이다.\n셋이다. 넷이다." and [s["text"] for p in item["paras"] for s in p if s["new"]] == ["넷이다."]


def test_block_arrow_does_not_rank_uncomparable_columns():
    row = lambda name, *v: {"label": name, "extra": "", "block": "Success ↑", "cells": list(v), "own": False}   # noqa: E731
    assert M.best_cells({"head": ["Trials", "Accuracy"], "better": ["none", "high"], "compare": "rows", "body": [row("A", "20", "80"), row("B", "10", "90")]}) == {(1, 1)}


def test_picture_wide_clip_is_removed_but_inner_clip_stays():
    page = ('<html><head></head><body><figure class="ltx_figure" id="F1"><svg width="100" height="50"><clippath id="a"><path d="M 0 0 h 100 v 50 h -100 Z"></path></clippath>'
            '<clippath id="b"><path d="M 5 5 h 20 v 20 h -20 Z"></path></clippath><g clip-path="url(#a)"><g clip-path="url(#b)">x</g></g></svg></figure></body></html>')
    out = F.document(page, "F1")
    assert "url(#a)" not in out and "url(#b)" in out


def test_paper_detail_is_a_closed_toggle_and_figure_stays_visible(result, brief):
    page = M.render(result, "로봇", brief)[0]
    card = page[page.index('id="p1"'):]
    shown, inside = card[:card.index("<details")], card[card.index("<details"):card.index("</details>")]
    assert "<details open" not in page and page.count("<details") == page.count("</details>") == len(brief["entries"])
    assert "cid:" in shown and "cid:" not in inside
    assert all(x in inside and x not in shown for x in ("시험 조건", "에이전트의 평가"))


@pytest.mark.parametrize("testbed, want", [("실제 환경의 웹 에이전트 40개 과제", ""), ("실물 로봇 UR7e 와 시뮬레이션", "시뮬레이션과 실제 로봇"), ("Franka 로봇 실물 실험", "실제 로봇"), ("LoCoMo 벤치마크", "")])
def test_agent_papers_are_not_labelled_as_real_robots(testbed, want):
    assert M._environment(testbed) == want


def test_table_labels_are_readable():
    assert M.e(r"LightMem{}_{\text{ICLR}}") == "LightMem (ICLR)" and M.e("`uniq` <b>") == "uniq &lt;b&gt;"
    row = {"label": "Concurrency", "extra": "", "block": "", "cells": ["16"], "own": False}
    t = {"head": ["Targets"], "better": ["none"], "col_ko": ["대상"], "compare": "rows", "n_rows": 2, "n_cols": 1, "read": "읽을 점이다.", "title": "표", "where": "S1.T1",
         "body": [{**row, "extra": "Proof form: " + "long words " * 12}, {**row, "label": "Tools", "extra": "Zep"}]}
    page = M._table(t, "X")
    assert "long words" not in page and "Zep" in page


# ── 3차 검토(2026-12-23) ──
@pytest.mark.parametrize("slot, want", [("{T1.r2.c3:25%}", "-25%"), ("{T1.r2.c2:~6.76%}", "6.76"), ("{T1.r2.c4}초", "2.0초"), ("{T1.r2.c1:75}", "75%")])
def test_told_value_never_overrides_the_cell(slot, want):
    assert C.fill(_units(), slot, []) == want


@pytest.mark.parametrize("sentence, slot", [("The success rate was 10–20%.", "{S:-20%}"), ("Accuracy was 10 to 20%.", "{S:10±20%}"), ("A score of − 12%.", "{S:12%}"), ("It took 40 trials.", "{S:40초}"),
                                            ("It took 40 trials.", "{S:40}초"), ("It improved by 2 points over 40 trials.", "{S:40}%p")])
def test_signs_ranges_and_physical_units_need_evidence(sentence, slot):
    with pytest.raises(C.Bad):
        C.fill(_units(sentence), slot.replace("S:", "S0001:"), [])


@pytest.mark.parametrize("slot", ["{T1.r2.c3}배", "{T1.r2.c1}초"])
def test_cell_units_need_evidence(slot):
    with pytest.raises(C.Bad):
        C.fill(_units(), slot, [])


def test_metrics_in_rows_are_not_combined():
    d = _units(heads="<th>Metric</th><th>Base</th><th>Ours</th>", rows="<tr><td>Success (%)</td><td>75</td><td>85</td></tr><tr><td>Collision (%)</td><td>10</td><td>15</td></tr>")
    with pytest.raises(C.Bad, match="다른 칸"):
        C.fill(d, "{T1.r1.c2-T1.r2.c2}", [])
    assert C.fill(d, "{T1.r1.c2-T1.r1.c1}", []) == "+10%p"


def test_lead_checks_time_units_and_attached_numbers():
    assert C.ungrounded("40초 걸렸다", "40회") == ["40초"] and C.ungrounded("SR99.5% 달성", "40회") == ["99.5%"]
    assert C.ungrounded("1.2초로 줄었다", "질의당 1.2초") == []


@pytest.mark.parametrize("testbed", ["자체 실험 없는 문헌 분석(실제 로봇·시뮬레이션 연구를 인용)", "실제 로봇 미실시"])
def test_cited_or_missing_experiments_are_not_shown_as_done(testbed):
    assert M._environment(testbed) == ""


def test_popular_papers_sit_once_between_trends_and_points(result, brief):
    """같은 논문이 안내 칸과 본 칸에 두 번 나왔다(2026-12-30 사용자 지적). 연구 동향 바로 아래 한 번만 싣는다."""
    result["hot_papers"] = {"items": [{"arxiv_id": "2612.00001", "title": "OneFlow: Fast", "upvotes": 93, "day": "2026-12-24", "line": "한 줄", "repo": None}]}
    page = M.render(result, "로봇", brief)[0]
    assert page.count("이번 주 인기 논문") == page.count("OneFlow: Fast") == 1
    assert page.index("연구 동향 (최근 3주)") < page.index("이번 주 인기 논문") < page.index("오늘의 요점") < page.index('id="p1"')


def test_trend_steps_are_one_line_per_day():
    """경과는 날짜마다 한 줄, 화살표 없이, 달라진 날만 굵게(2026-12-30 사용자 결정)."""
    trend = {"title": "주제", "days": 3, "papers": 3, "first": "2026-12-22", "last": "2026-12-28", "base_day": "2026-12-27", "paras": [],
             "steps": [["2026-12-22", "가 <b>"], ["2026-12-23", "나"], ["2026-12-28", "다"]], "new_steps": [False, False, True]}
    rows = re.findall(r"<tr.*?</tr>", M._trends([trend]))
    assert [re.sub(r"<[^>]+>", "", r) for r in rows] == ["12/22가 &lt;b&gt;", "12/23나", "12/28다"]
    assert ["<b>" in r for r in rows] == [False, False, True]


def test_no_needless_notes(result, brief):
    """당연한 말은 적지 않는다(2026-12-30 사용자 요청). 라이선스 표시는 남긴다."""
    page = M.render(result, "로봇", brief)[0]
    assert "화면 캡처" not in page and "읽고 판단한 의견" not in page and "굵은 글씨" not in page and "에이전트의 평가</b>" in page and "CC BY 4.0" in page


def test_no_links_that_jump_inside_the_mail(result, brief):
    """Dooray 에서 메일 안 이동 링크를 누르면 Dooray 첫 화면으로 나간다(2026-12-30 사용자 확인)."""
    result["hot_papers"] = {"items": [{"arxiv_id": "2612.00001", "title": "OneFlow", "upvotes": 93, "day": "2026-12-24"}]}
    page = M.render(result, "로봇", brief)[0]
    assert 'href="#' not in page and "[1]" in page


def test_url_is_not_edited():
    assert "a`b" in M.url_attr("https://github.com/o/r/tree/a`b")


def test_empty_trend_is_written_again():
    old = T.compose([chain("가", "나")], None, {}, time.monotonic() + 60)[0]
    assert old["paras"] == [] and T.match({"trends": [old]}, [chain("가", "나", "다")]) == [None]


def test_brief_prompts_do_not_ask_for_translated_terms():
    """2026-12-23 사용자: 용어를 번역하지 말 것. 새 양식 프롬프트가 다시 "우리말로 되는 낱말은 영어로 남기지 않는다" 고 시키거나 직역한 말을 본보기로 들면 실패한다."""
    for name in ("card", "lead", "review", "trend"):
        text = C.prompt(name)
        assert "번역하지 않" in text and "영어로 남기지 않는다" not in text, name
        assert not re.search(r"→ (심사 모델|보상 해킹|절제 실험|단일 스킬)|VLA, 정책", text), name


def test_term_fix_alone_does_not_make_a_trend_sentence_new():
    """지난 메일의 "정책" 이 오늘 "policy" 로만 바뀐 문장을 새 문장(굵은 글씨)으로 세면 실패한다."""
    import brief_trends
    assert brief_trends._same("정책을 다시 학습했다.") == brief_trends._same("policy를 다시 학습했다.")
    assert brief_trends._same("정책을 다시 학습했다.") != brief_trends._same("policy를 버렸다.")
    assert brief_trends._same("로봇 policy(시뮬레이션)를 평가했다.") != brief_trends._same("로봇 policy(실제 로봇)를 평가했다.")


def test_tidy_drops_a_repeated_percent_unit():
    """채운 값 뒤에 모델이 붙인 "(%)" 가 남으면 실패한다(2612.33834: "9.38–14.38%(%)로 갈리고")."""
    assert C.tidy("성공률은 9.38–14.38%(%)로 갈리고") == "성공률은 9.38–14.38%로 갈리고"
    assert C.tidy("성공률(%)은 14.38이다") == "성공률(%)은 14.38이다"


# ── 한 통 안에서는 모든 카드가 같은 모양이다(2026-12-29 사용자 지적: 학술지 논문만 옛 카드로 나갔다) ──
def _filler(word: str, n: int = 7) -> list[str]:
    return [f"{word} sentence {w} is here." for w in "abcdefghij"[:n]]


JOURNAL = "\n".join(["1. Introduction Robots need small models.", *_filler("Background"), "2. Methods 2.1.", "Calibration We calibrate each block with 40 samples.", "See Table 3.", "The rate is 2.5.",
                     *_filler("Method", 4), "2.2. Decoding We decode.", *_filler("Decoding"), "3. Results We win.", *_filler("Result"), "4. Discussion We discuss.", *_filler("Discussion"),
                     "References 1.", "5. Black, K. A paper.", "", "Figure 1. Overview of the pipeline."])


def test_plain_text_sections_follow_the_expected_number_only():
    doc = C.load_text("pdf-0123456789", "T", "", JOURNAL)
    at_ = lambda word: C.section_of(doc, "S%04d" % (1 + next(i for i, s in enumerate(doc["sentences"]) if word in s)))      # noqa: E731
    assert (at_("Robots"), at_("40 samples"), at_("rate is 2.5"), at_("decode"), at_("We win"), at_("Black")) == ("1절", "2.1절", "2.1절", "2.2절", "3절", "")
    assert [f["number"] for f in C.text_figures(JOURNAL)] == ["1"]
    assert C.section_of(C.load_text("pdf-0", "T", "", "No headings at all. Another one."), "S0001") == ""      # 모르는 위치를 "초록"이라고 적지 않는다


@pytest.mark.parametrize("aid, html_fails", [("pdf-0123456789", False), ("2612.00009", True)])
def test_paper_without_html_gets_a_card_from_the_stored_text(tmp_path, monkeypatch, aid, html_fails):
    import sqlite3
    import brief_figures
    (tmp_path / "t.txt").write_text(JOURNAL, encoding="utf-8")
    with sqlite3.connect(tmp_path / "t.db") as con:
        con.execute("create table papers (arxiv_id text, text_path text, pdf_path text)")
        con.execute("insert into papers values (?,?,?)", (aid, str(tmp_path / "t.txt"), str(tmp_path / "missing.pdf")))
    con.close()
    seen = {}

    def no_page(_aid):
        assert html_fails, "학술지 논문을 arXiv 에서 찾지 않는다"
        raise OSError
    monkeypatch.setattr(brief_figures, "page", no_page)
    monkeypatch.setattr(M, "_ARXIV_GAP_S", 0)
    monkeypatch.setattr(C, "earlier_papers", lambda *a: [])
    monkeypatch.setattr(C, "make_card", lambda doc, earlier, deadline: (seen.update(doc=doc) or {"headline": "결론"}, {"errors": []}))
    monkeypatch.setattr(C, "make_review", lambda doc, c, figures, deadline: ({"verdict": "총평", "figure": {**figures[0], "text": "구조"}}, {}))
    out = M._one(tmp_path / "t.db", tmp_path, "team_robot", {"arxiv_id": aid, "title": "T"}, "2026-12-29", "all", M._Gate(), time.monotonic() + 60)
    assert out["plain"] and out["figure"] == {"id": "F1", "number": "1", "text": "구조", "file": None} and seen["doc"]["tables"] == {}


def _journal_run(tmp_path, monkeypatch, spots, capture, figures="all", left=600):
    """본문 글에 그림 1·2 의 설명이 있고 PDF 에서 spots 의 그림만 자를 수 있는 학술지 논문."""
    import sqlite3
    import pdf_figures
    (tmp_path / "t.txt").write_text(JOURNAL + "\n\nFigure 2. Results by task.", encoding="utf-8")
    (tmp_path / "t.pdf").write_bytes(b"%PDF")
    with sqlite3.connect(tmp_path / "t.db") as con:
        con.execute("create table papers (arxiv_id text, text_path text, pdf_path text)")
        con.execute("insert into papers values ('pdf-0123456789',?,?)", (str(tmp_path / "t.txt"), str(tmp_path / "t.pdf")))
    con.close()
    offered = []
    monkeypatch.setattr(pdf_figures, "locate", spots)
    monkeypatch.setattr(pdf_figures, "capture", capture)
    monkeypatch.setattr(C, "earlier_papers", lambda *a: [])
    monkeypatch.setattr(C, "make_card", lambda *a: ({"headline": "결론"}, {"errors": []}))
    monkeypatch.setattr(C, "make_review", lambda doc, c, figs, deadline: (offered.extend(f["number"] for f in figs) or {"verdict": "총평", "figure": {**figs[0], "text": "구조"}}, {}))
    out = M._one(tmp_path / "t.db", tmp_path, "team_robot", {"arxiv_id": "pdf-0123456789", "title": "T"}, "2026-12-29", figures, M._Gate(), time.monotonic() + left)
    return out["figure"], offered


def test_journal_figure_is_cut_from_the_pdf(tmp_path, monkeypatch):
    """그림만 자를 수 있는 것이 있으면 그 안에서 고르게 한다. 쪽 전체는 그런 그림이 하나도 없을 때다."""
    def capture(pdf, spot, dest, timeout):
        assert spot["parts"] == [[3, 0, 0, 9, 9]] and pdf.name == "t.pdf"
        return {"file": dest.name, "width": 1200, "height": 700}
    figure, offered = _journal_run(tmp_path, monkeypatch, lambda *a: {"1": {"parts": [[1, 0, 0, 9, 9]], "whole": True}, "2": {"parts": [[3, 0, 0, 9, 9]], "whole": False}}, capture)
    assert offered == ["2"] and figure["file"] == "pdf-0123456789_F2.jpg" and figure["number"] == "2"


@pytest.mark.parametrize("spots, capture", [
    (lambda *a: 1 / 0, None), (lambda *a: {}, None), (lambda *a: {"1": {"parts": [[0, 0, 0, 1, 1]], "whole": False}}, lambda *a: 1 / 0)])
def test_pdf_failure_falls_back_to_the_link(tmp_path, monkeypatch, spots, capture):
    figure, offered = _journal_run(tmp_path, monkeypatch, spots, capture)
    assert figure["file"] is None and figure["number"] == "1" and offered[0] == "1"


def test_pdf_figure_needs_the_all_setting(tmp_path, monkeypatch):
    """`cc` 설정에서는 라이선스를 확인하지 못한 그림을 붙이지 않는다. 자리도 찾지 않는다 — 시간만 쓴다."""
    figure, _ = _journal_run(tmp_path, monkeypatch, lambda *a: pytest.fail("찾으면 안 된다"), lambda *a: pytest.fail("붙이면 안 된다"), figures="cc")
    assert figure["file"] is None


def test_pdf_search_leaves_time_for_the_review(tmp_path, monkeypatch):
    """남은 시간이 평가 몫뿐이면 그림 자리를 찾지 않는다 — 평가를 못 쓰면 만든 카드까지 잃는다."""
    seen = []
    _journal_run(tmp_path, monkeypatch, lambda pdf, left: seen.append(left) or {}, None, left=M.REVIEW_RESERVE_S + 30)
    assert len(seen) == 1 and seen[0] <= 30
    (tmp_path / "b").mkdir()
    figure, _ = _journal_run(tmp_path / "b", monkeypatch, lambda *a: pytest.fail("시간이 없다"), None, left=M.REVIEW_RESERVE_S)
    assert figure["file"] is None


def test_figure_capture_leaves_time_to_hand_over_the_card(tmp_path, monkeypatch):
    """남은 시간을 그림이 다 쓰면 다 만든 카드까지 마감에 못 들어온다(Codex 재현 2026-12-29)."""
    monkeypatch.setattr(M, "REVIEW_RESERVE_S", 0)
    seen, spots = [], lambda *a: {"1": {"parts": [[0, 0, 0, 1, 1]], "whole": False}}
    shot = {"file": "p.jpg", "width": 9, "height": 9, "whole": False}
    _journal_run(tmp_path, monkeypatch, spots, lambda pdf, s, dest, left: seen.append(left) or shot, left=40)
    assert len(seen) == 1 and seen[0] <= 40 - M.FINISH_RESERVE_S
    (tmp_path / "b").mkdir()
    figure, _ = _journal_run(tmp_path / "b", monkeypatch, spots, lambda *a: pytest.fail("시간이 없다"), left=M.FINISH_RESERVE_S + 4)
    assert figure["file"] is None


def test_text_figures_keep_number_and_caption_together():
    """번호만 있는 줄이 다음 그림의 설명을 가져가거나, 본문 문장이 설명을 밀어냈다(Codex 재현 2026-12-29)."""
    def read(text):
        return {f["number"]: f["caption"] for f in C.text_figures(text)}
    assert read("Fig. 3.\nFigure 4. Results") == {"4": "Results"}
    assert read("FIGURE 1\nFigure 2. B") == {"2": "B"}
    assert read("Fig. 11. shows a graph\n\nFig. 11. Actual result") == {"11": "Actual result"}
    assert read("Fig. 5. shows a graph") == {"5": "shows a graph"}


def test_whole_page_is_used_when_nothing_can_be_cut(tmp_path, monkeypatch):
    """링크로 돌리지 않고 쪽 전체를 싣는다(2026-12-29 사용자 결정)."""
    shot = {"file": "p.jpg", "width": 1100, "height": 1700, "whole": True}
    figure, offered = _journal_run(tmp_path, monkeypatch, lambda *a: {"2": {"parts": [[1, 0, 0, 9, 9]], "whole": True}}, lambda *a: shot)
    assert offered == ["2"] and figure["file"] == "p.jpg" and figure["whole"]


def test_tall_figure_is_narrowed_to_fit_the_screen():
    """긴 그림은 폭을 줄여 전체가 한 화면에 든다. 넓은 그림은 그대로다."""
    figure = {"id": "F1", "number": "1", "text": "구조", "file": "a.jpg", "width": 1100, "height": 1700, "whole": True}
    entry = {"id": "pdf-0123456789", "license": "", "plain": True, "figure": figure}
    page = M._figure(entry, {})
    assert 'width="582"' in page and "max-width:582px" in page and "그림 1이 있는 쪽 전체" in page
    assert 'width="920"' in M._figure({**entry, "figure": {**figure, "height": 700, "whole": False}}, {})


def test_journal_image_is_embedded(result, brief, tmp_path):
    entry = json.loads(json.dumps(brief["entries"][1]))
    entry.update(id="pdf-0123456789", plain=True, license="", figure={"id": "F1", "number": "1", "text": "구조", "file": "a.jpg"})
    brief["entries"][2] = entry
    result["papers"].append({"arxiv_id": "pdf-0123456789", "doi": "10.3390/x1", "title": "Journal"})
    page, images = M.render(result, "로봇", brief)
    assert 'src="cid:fig-pdf-0123456789"' in page and "fig-pdf-0123456789" in images and "원문에서 보기" not in page


def same_look(page: str, n: int) -> None:
    card_ = page[page.index(f'<div id="p{n}"'):]
    assert card_.startswith(f'<div id="p{n}" style="background:#FFF;border:1px solid {M.EDGE};margin:0 0 26px;"><div style="background:{M.NAVY};')
    assert "ph-card" not in page and "border-radius" not in page and page.count("<div") == page.count("</div>")


def test_unsure_positions_are_left_blank():
    """수치를 소절로 읽거나, 모르는 제목의 절을 앞 절로 적지 않는다(Codex 검토)."""
    lines = ["1. Introduction We start.", "We set the threshold to 1.1.", "Then we stop.", "2. Data collection We record logs.", "Logs are long.", "3. Results We win.", "3.1. Speed It is fast."]
    assert C.plain_sections(lines) == ["", "", "", "", "", "3", "3.1"]


def test_sections_that_never_close_are_left_blank():
    """제목 모양이 다르면 1절에서 멈춘다. 본문 전체를 1절이라고 적지 않는다."""
    body = [f"Sentence {w}." for w in "abcdefghijklmnopqrstuvwxyz"]
    assert set(C.plain_sections(["1. Introduction We start.", *body, "2 Related Work Others.", *body])) == {""}
    skipped = C.plain_sections(["1. Introduction We start.", *body, "2. Methods 2.1.", *body, "2.2. Loss We sum.", *body, "4. Results We win.", *body])
    assert skipped[26:30] == ["1", "2.1", "2.1", "2.1"] and "2.2" not in skipped and skipped[-1] == "4"


def test_captions_do_not_merge():
    figs = C.text_figures("Figure 1. First plot.\nFigure 2. Second plot with 89% accuracy.\nTable 1. Rows.")
    assert [(f["number"], f["caption"]) for f in figs] == [("1", "First plot."), ("2", "Second plot with 89% accuracy.")]


def test_warnings_survive_in_both_cards(result, brief, monkeypatch):
    d = scan_deliver.digest
    monkeypatch.setattr(d, "injection_label", lambda aid: "[본문 지시문 의심]")
    monkeypatch.setattr(d, "coverage_label", lambda aid: "[원문 40%]")
    monkeypatch.setattr(d, "_paper_repro_label", lambda paper: "[✗ 재현 실패]")
    monkeypatch.setattr(d, "summary_sections", lambda aid: {"one_liner": "한 줄", "overview": [], "method": [], "setup": [], "results": [], "limits": "", "author_limits": ""})
    result["papers"].append({"arxiv_id": "2612.00003", "title": "Failed card", "deep_status": "ok"})
    page = M.render(result, "로봇", brief)[0]
    assert page.count("[본문 지시문 의심]") == 2 and page.count("[원문 40%]") == page.count("[✗ 재현 실패]") == 1


def test_journal_card_links_to_the_publisher(result, brief):
    entry = json.loads(json.dumps(brief["entries"][1]))
    entry.update(id="pdf-0123456789", plain=True, figure={"id": "F1", "number": "1", "text": "구조", "file": None})
    entry["card"]["earlier"] = [{"id": "doi:10.1/old", "title": "Old", "sent": "2026-12-01", "relation": "같은 문제 다른 방법", "sentence": "문장"}]
    brief["entries"][2] = entry
    result["papers"].append({"arxiv_id": "pdf-0123456789", "doi": "10.3390/x1", "title": "Journal"})
    page = M.render(result, "로봇", brief)[0]
    same_look(page, 2)
    assert "arxiv.org/abs/pdf-" not in page and "arxiv.org/html/pdf-" not in page and "arxiv.org/abs/doi" not in page
    assert page.count("https://doi.org/10.3390/x1") == 2 and "https://doi.org/10.1/old" in page


@pytest.mark.parametrize("paper, wants", [
    ({"arxiv_id": None, "doi": "10.1145/1", "title": "Abstract <only>", "title_ko": "초록 논문 (RAG)", "deep_status": "abstract_only", "plain_ko": "쉬운 설명", "abstract_brief": "- 무엇을 하려 했는가: 목표\n- 어떻게 했는가: 방법"},
     ["초록만 읽음", "초록 논문 (RAG)</div>", "쉬운 설명", "<b>어떻게 했는가</b><br>방법", "Abstract &lt;only&gt;", "https://doi.org/10.1145/1"]),
    ({"arxiv_id": "2612.00003", "title": "Failed card", "deep_status": "ok", "abstract": "Plain abstract."}, ["본문 요약 없음", "Failed card", "https://arxiv.org/abs/2612.00003"]),
    ({"title": "Nothing"}, ["본문과 초록 미확보"])])
def test_paper_without_a_card_keeps_the_same_frame(result, brief, monkeypatch, paper, wants):
    monkeypatch.setattr(scan_deliver.digest, "summary_sections", lambda aid: {})
    result["papers"].append(paper)
    page = M.render(result, "로봇", brief)[0]
    same_look(page, 2)
    assert all(w in page for w in wants), [w for w in wants if w not in page]


def test_summary_is_used_when_the_card_failed(result, brief, monkeypatch):
    monkeypatch.setattr(scan_deliver.digest, "summary_sections", lambda aid: {"one_liner": "한 줄", "overview": ["개요 문장"], "method": ["방법 문장"], "setup": [], "results": ["결과 문장"], "limits": "한계", "author_limits": ""})
    result["papers"].append({"arxiv_id": "2612.00003", "title": "Failed card", "deep_status": "ok"})
    page = M.render(result, "로봇", brief)[0]
    same_look(page, 2)
    assert "본문 요약" in page and "상세 펼쳐보기 · 개요 · 방법 · 결과 · 주의할 점" in page and "초록만 읽음</div>" not in page
