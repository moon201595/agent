"""⑨ 배달 — 공개 견본만으로 회차별 HWPX의 내용, 서식과 포장을 검증한다."""

from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_STORED, ZipFile

import pytest

from base_review_hwp import DEFAULT_TEMPLATE, build_hwpx


_HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
_HH = "{http://www.hancom.co.kr/hwpml/2011/head}"
_HA = "{http://www.hancom.co.kr/hwpml/2011/app}"
_OPF = "{http://www.idpf.org/2007/opf/}"
_SECTION = "Contents/section0.xml"


def _doc(paper_count: int, project_count: int) -> dict:
    papers = []
    flow = []
    overview = []
    for number in range(1, paper_count + 1):
        name = f"방법 {number}"
        metrics = {
            "venue": f"학회 {number}", "grade": f"등급 {number}",
            "citations": f"{number * 100} ({number * 10})", "mail_cites": str(number + 10),
            "stars": "★ " + str(number),
        }
        flow.append({
            "order": str(number), "paper": name, "role": f"역할 {number}",
            "improves": f"보완점 {number}",
        })
        overview.append({"paper": name, **metrics})
        papers.append({
            "heading": f"{number}. {name} — 부제",
            "one_line": f"한 줄 요약 {number}",
            "title": f'English "title" <{number}> & \'quote\'',
            "authors": f"저자 {number} & 공동 저자 {number}",
            "context": [f"배경 {number}-{j}" for j in range(2 + number % 3)],
            "mechanism": f"원리 {number}",
            "results": f"결과 {number}",
            "applications": f"적용 {number}",
            "lab_uses": [
                {
                    "project": f"공개 예시 과제 {number}-{j}",
                    "stage": f"적용할 곳 {number}-{j}",
                    "difference": f"차별점 {number}-{j}",
                }
                for j in range(1, project_count + 1)
            ],
        })
    return {
        "title": '기초 논문 리뷰 <견본> & "회의"',
        "selection_heading": f"Ⅰ. 기초 논문 {paper_count}편 선정 배경과 논리적 전개 흐름",
        "intro_lead": "비교 방법을 네 영역으로 나누었다.",
        "areas": [
            {"label": "기반 기술", "items": ["① 탐색", "② 비교", "③ 선택"], "sep": " → ", "current": 0},
            {"label": "평가 방법", "items": ["정확도", "시간", "비용"], "sep": " / ", "current": 1},
            {"label": "검토 대상", "items": ["표", "그림"], "sep": ", ", "current": 1},
            {"label": "응용 분야", "items": ["분류", "정리"], "sep": " · ", "current": -1},
        ],
        "intro": '방법 A < B & "검토"',
        "flow": flow,
        "overview_heading": f"기초 논문 {paper_count}편 한눈에 보기",
        "overview": overview,
        "notes": ["- 수치는 서식 확인용이다.", "- 인용 건수는 예시 값이다.", "- ★는 저장소 별 수를 표시한다."],
        "papers": papers,
    }


def _visible(element: ET.Element) -> str:
    return "".join(text.text or "" for text in element.iter(f"{_HP}t"))


def _row_values(table: ET.Element) -> list[list[str]]:
    return [[_visible(cell) for cell in row] for row in table.findall(f"{_HP}tr")]


def _runs(paragraph: ET.Element) -> list[tuple[str, str]]:
    return [(run.attrib["charPrIDRef"], _visible(run)) for run in paragraph.findall(f"{_HP}run")]


def test_package_and_escape(tmp_path: Path) -> None:
    """mimetype 압축·순서 변경, XML 깨짐, 이중 escape, 자리표시자 잔류를 잡는다."""
    doc = _doc(3, 1)
    doc["flow"][0]["improves"] = '오차 < 5 & "검증"'
    out = tmp_path / "review.hwpx"
    assert build_hwpx(doc, out) == out
    with ZipFile(out) as archive, ZipFile(DEFAULT_TEMPLATE) as template:
        first = archive.infolist()[0]
        assert (first.filename, first.compress_type) == ("mimetype", ZIP_STORED)
        assert archive.read(first) == b"application/hwp+zip"
        assert archive.testzip() is None
        assert archive.read("Contents/header.xml") == template.read("Contents/header.xml")
        raw = archive.read(_SECTION)
        section = ET.fromstring(raw)
        assert b"&lt;" in raw and b"&amp;" in raw
        assert _visible(section[0]) == doc["title"]
        assert doc["intro"] in [_visible(paragraph) for paragraph in section]
        flow = next(section.iter(f"{_HP}tbl"))
        assert _row_values(flow)[1][-1] == doc["flow"][0]["improves"]
        visible = [_visible(paragraph) for paragraph in section]
        for paper in doc["papers"]:
            assert f"원제: {paper['title']} " in visible
            assert f"저자: {paper['authors']}" in visible

        package = ET.fromstring(archive.read("Contents/content.hpf"))
        assert package.findtext(f"{_OPF}metadata/{_OPF}title") == doc["title"]
        for item in package.findall(f"{_OPF}manifest/{_OPF}item"):
            assert item.attrib["href"] in archive.namelist()
        settings = ET.fromstring(archive.read("settings.xml"))
        assert settings.find(f"{_HA}CaretPosition").attrib["paraIDRef"] == section[0].attrib["id"]
        assert all(b"{{" not in archive.read(item) for item in archive.infolist())
        assert section.find(f".//{_HP}linesegarray") is None


@pytest.mark.parametrize(
    ("paper_count", "project_count", "area_count", "note_count"),
    [(0, 0, 0, 0), (1, 0, 1, 1), (4, 2, 2, 2), (7, 1, 3, 3), (8, 3, 4, 0)],
)
def test_document_order_and_variable_counts(
    tmp_path: Path, paper_count: int, project_count: int, area_count: int, note_count: int,
) -> None:
    """입력 개수 대신 고정 개수를 쓰거나 빈 줄·머리행·문단 순서가 어긋나면 실패한다."""
    doc = _doc(paper_count, project_count)
    # 흐름 표와 개요 표는 각각 받은 행만 사용해야 한다.
    doc["flow"] = doc["flow"][:-1]
    if doc["overview"]:
        doc["overview"].insert(0, {**doc["overview"][0], "paper": "개요 전용 항목"})
    doc["areas"] = doc["areas"][:area_count]
    doc["notes"] = doc["notes"][:note_count]
    with ZipFile(build_hwpx(doc, tmp_path / "review.hwpx")) as archive:
        section = ET.fromstring(archive.read(_SECTION))

    expected = [
        doc["title"], "", doc["selection_heading"], doc["intro_lead"], "",
        *[f"- {area['label']}: " + area["sep"].join(area["items"]) for area in doc["areas"]],
        "", doc["intro"], "", "<표>", "", "", doc["overview_heading"], "<표>", *doc["notes"],
    ]
    for index, paper in enumerate(doc["papers"]):
        if index:
            expected.append("")
        expected.extend([
            paper["heading"], f"- {paper['one_line']}", "", f"원제: {paper['title']} ",
            f"저자: {paper['authors']}", "", "① 연구 배경 및 문제의식",
        ])
        for item in paper["context"]:
            expected.extend([f"• {item}", ""])
        expected.extend([
            "② 핵심 아이디어 및 주요 결과",
            f"• 작동 원리: {paper['mechanism']}", "",
            f"• 주요 결과: {paper['results']}", "",
            f"• 적용 분야: {paper['applications']}", "",
            "③ 우리 연구실 과제 활용 방안 및 차별성",
        ])
        for project_index, project in enumerate(paper["lab_uses"]):
            if project_index:
                expected.append("")
            expected.extend([
                f"• {project['project']}", f"– 적용 지점: {project['stage']}", "",
                f"– 기존 기법 대비 차별성: {project['difference']}",
            ])
    actual = [
        "<표>" if next(paragraph.iter(f"{_HP}tbl"), None) is not None else _visible(paragraph)
        for paragraph in section
    ]
    assert actual == expected

    flow, overview = section.iter(f"{_HP}tbl")
    assert _row_values(flow) == [
        ["순서", "논문", "핵심 역할", "선행 연구 보완사항"],
        *[[r["order"], r["paper"], r["role"], r["improves"]] for r in doc["flow"]],
    ]
    assert _row_values(overview) == [
        ["논문", "게재처", "정보과학회 등급", "인용 수 (영향력)", "메일 브리핑 논문 인용", "공식 코드 ★"],
        *[[r["paper"], r["venue"], r["grade"], r["citations"], r["mail_cites"], r["stars"]]
          for r in doc["overview"]],
    ]


def test_empty_intro_lead_omits_area_block(tmp_path: Path) -> None:
    """소개 첫 문장이 비어도 영역 문단이나 앞뒤 빈 줄을 남기면 실패한다."""
    doc = _doc(1, 1)
    doc["intro_lead"] = ""
    with ZipFile(build_hwpx(doc, tmp_path / "review.hwpx")) as archive:
        section = ET.fromstring(archive.read(_SECTION))
    assert [_visible(p) for p in section[:5]] == [
        doc["title"], "", doc["selection_heading"], doc["intro"], "",
    ]
    assert section[5].find(f".//{_HP}tbl") is not None
    assert all(f"- {area['label']}:" not in _visible(section) for area in doc["areas"])


def test_table_coordinates_and_ids(tmp_path: Path) -> None:
    """행 수·높이·셀 주소를 갱신하지 않거나 복제한 문단·표·셀 목록의 ID를 재사용하면 실패한다."""
    doc = _doc(7, 2)
    with ZipFile(build_hwpx(doc, tmp_path / "review.hwpx")) as archive:
        section = ET.fromstring(archive.read(_SECTION))
    ids = [
        node.get("id") for node in section.iter()
        if node.tag in {f"{_HP}p", f"{_HP}tbl", f"{_HP}subList"}
    ]
    assert all(ids)
    assert len(set(ids)) == len(ids)

    tables = list(section.iter(f"{_HP}tbl"))
    for z_order, (table, count) in enumerate(zip(tables, [8, 8], strict=True)):
        rows = table.findall(f"{_HP}tr")
        assert len(rows) == count == int(table.attrib["rowCnt"])
        assert int(table.attrib["zOrder"]) == z_order
        row_heights = []
        for row_index, row in enumerate(rows):
            assert len(row) == int(table.attrib["colCnt"])
            heights = set()
            for col_index, cell in enumerate(row):
                address = cell.find(f"{_HP}cellAddr")
                assert address.attrib == {"rowAddr": str(row_index), "colAddr": str(col_index)}
                assert cell.attrib["header"] == ("1" if row_index == 0 else "0")
                heights.add(int(cell.find(f"{_HP}cellSz").attrib["height"]))
            assert len(heights) == 1
            row_heights.append(heights.pop())
        table_height = int(table.find(f"{_HP}sz").attrib["height"])
        assert table_height == sum(row_heights)


def test_area_emphasis(tmp_path: Path) -> None:
    """회차 항목의 위치를 고정하거나 선택 밖 항목·구분자까지 굵어지면 실패한다."""
    doc = _doc(1, 1)
    with ZipFile(build_hwpx(doc, tmp_path / "review.hwpx")) as archive:
        section = ET.fromstring(archive.read(_SECTION))
        header = ET.fromstring(archive.read("Contents/header.xml"))
    assert [_runs(p) for p in section[5:9]] == [
        [("25", "- "), ("10", "기반 기술:"), ("25", " "), ("10", "① 탐색"), ("25", " → ② 비교 → ③ 선택")],
        [("25", "- "), ("10", "평가 방법:"), ("25", " 정확도 / "), ("10", "시간"), ("25", " / 비용")],
        [("25", "- "), ("10", "검토 대상:"), ("25", " 표, "), ("10", "그림")],
        [("25", "- "), ("10", "응용 분야:"), ("25", " 분류 · 정리")],
    ]
    assert header.find(f".//{_HH}charPr[@id='10']/{_HH}bold") is not None
    assert header.find(f".//{_HH}charPr[@id='25']/{_HH}bold") is None


def test_heading_page_breaks_and_emphasis(tmp_path: Path) -> None:
    """첫 논문의 쪽 나눔을 빼거나 제목 제어·원제·본문·주석·항목명 서식을 바꾸면 실패한다."""
    doc = _doc(4, 2)
    with ZipFile(build_hwpx(doc, tmp_path / "review.hwpx")) as archive:
        section = ET.fromstring(archive.read(_SECTION))
        header = ET.fromstring(archive.read("Contents/header.xml"))
    layout_run, title_run = section[0].findall(f"{_HP}run")
    for owner, path, tag in (
        (layout_run, f"{_HP}secPr", f"{_HP}secPr"),
        (layout_run, f"{_HP}ctrl/{_HP}colPr", f"{_HP}colPr"),
        (title_run, f"{_HP}ctrl/{_HP}pageNum", f"{_HP}pageNum"),
    ):
        assert owner.find(path) is not None
        assert len(list(section.iter(tag))) == 1
    assert section.find(f".//{_HP}fieldBegin") is None
    assert section.find(f".//{_HP}fieldEnd") is None
    paragraphs = {_visible(paragraph): paragraph for paragraph in section}
    assert [_visible(paragraph) for paragraph in section if paragraph.attrib["pageBreak"] == "1"] == [
        paper["heading"] for paper in doc["papers"]
    ]
    for index, paper in enumerate(doc["papers"]):
        heading = paragraphs[paper["heading"]]
        assert _runs(heading) == [("31", paper["heading"])]
        previous = section[list(section).index(heading) - 1]
        if index:
            assert _runs(previous) == [("16", "")]
        else:
            assert _visible(previous) == doc["notes"][-1]

    for index, note in enumerate(doc["notes"]):
        paragraph = paragraphs[note]
        assert paragraph.attrib["paraPrIDRef"] == ("5" if index == 0 else "1")
        assert _runs(paragraph) == [("17", note)]

    assert _runs(paragraphs[doc["selection_heading"]]) == [("30", doc["selection_heading"])]
    assert _runs(paragraphs[doc["intro_lead"]]) == [("25", doc["intro_lead"])]
    assert _runs(paragraphs[doc["intro"]]) == [("25", doc["intro"])]
    assert _runs(paragraphs[doc["overview_heading"]]) == [("15", doc["overview_heading"])]

    for heading in ("① 연구 배경 및 문제의식", "② 핵심 아이디어 및 주요 결과", "③ 우리 연구실 과제 활용 방안 및 차별성"):
        assert paragraphs[heading].attrib["paraPrIDRef"] == "4"
        assert _runs(paragraphs[heading]) == [("15", heading)]
    paper = doc["papers"][0]
    project = paper["lab_uses"][0]
    assert _runs(paragraphs[f"- {paper['one_line']}"]) == [("20", "- " + paper["one_line"])]
    assert _runs(paragraphs[f"원제: {paper['title']} "]) == [
        ("21", "원제: "), ("27", paper["title"]), ("21", " "),
    ]
    assert _runs(paragraphs[f"저자: {paper['authors']}"]) == [("21", "저자: "), ("28", paper["authors"])]
    context = "• " + paper["context"][0]
    assert paragraphs[context].attrib["paraPrIDRef"] == "6"
    assert _runs(paragraphs[context]) == [("14", context)]
    assert _runs(paragraphs[f"• {project['project']}"]) == [("14", "• "), ("18", project["project"])]
    for prefix, label, value, para_style in (
        ("• ", "작동 원리:", paper["mechanism"], "6"),
        ("• ", "주요 결과:", paper["results"], "6"),
        ("• ", "적용 분야:", paper["applications"], "6"),
        ("– ", "적용 지점:", project["stage"], "7"),
        ("– ", "기존 기법 대비 차별성:", project["difference"], "7"),
    ):
        paragraph = paragraphs[f"{prefix}{label} {value}"]
        assert paragraph.attrib["paraPrIDRef"] == para_style
        assert _runs(paragraph) == [("14", prefix), ("18", label), ("14", " " + value)]
    assert header.find(f".//{_HH}charPr[@id='18']/{_HH}bold") is not None
    assert header.find(f".//{_HH}charPr[@id='14']/{_HH}bold") is None
    assert header.find(f".//{_HH}charPr[@id='27']/{_HH}italic") is not None


def test_public_template_contains_only_specimens() -> None:
    """원본 글자·작성자 정보·미리보기·링크 유출이나 표 견본의 행 중복을 잡는다."""
    with ZipFile(DEFAULT_TEMPLATE) as archive:
        assert archive.testzip() is None
        assert archive.read("Preview/PrvText.txt") == b""
        assert set(archive.namelist()) == {
            "mimetype", "version.xml", "Contents/header.xml", _SECTION, "Contents/content.hpf",
            "settings.xml", "META-INF/container.rdf", "META-INF/container.xml",
            "META-INF/manifest.xml", "Preview/PrvText.txt",
        }
        for item in archive.infolist():
            contents = archive.read(item).lower()
            leaked = [
                marker for marker in ("이차전지", "OLT", "ReAct", "Agentic", "Princeton")
                if any(marker.lower().encode(encoding) in contents
                       for encoding in ("utf-8", "utf-16-le", "utf-16-be"))
            ]
            assert not leaked, item.filename

        section = ET.fromstring(archive.read(_SECTION))
        texts = [node.text for node in section.iter() if node.text and node.text.strip()]
        assert texts and all(re.fullmatch(r"\{\{[a-z_]+\}\}", text) for text in texts)
        assert section.find(f".//{_HP}fieldBegin") is None
        assert section.find(f".//{_HP}fieldEnd") is None
        tables = list(section.iter(f"{_HP}tbl"))
        assert [(int(table.attrib["colCnt"]), len(table.findall(f"{_HP}tr"))) for table in tables] == [
            (4, 2), (6, 2),
        ]
        package = ET.fromstring(archive.read("Contents/content.hpf"))
        metadata = package.find(f"{_OPF}metadata")
        assert [(item.tag, item.text) for item in metadata] == [
            (f"{_OPF}title", "{{title}}"), (f"{_OPF}language", "ko"),
        ]


def test_control_characters_never_break_the_xml(tmp_path: Path) -> None:
    """JSON 이 담을 수 있는 제어 문자(\\u0001 등)가 본문·영역·제목에 들어와도 section0.xml·content.hpf 가 파싱돼야 한다 —
    압축만 되고 한글이 못 여는 파일이 outbox 에 남으면 다음 실행이 다시 만들지 않는다(Codex 검토 2026-12-09)."""
    doc = _doc(1, 1)
    doc["title"] = "제목\u0001"
    doc["papers"][0]["context"][0] = "배경\u0001\u000b 문장"
    doc["areas"][0]["items"][0] = "항목\u001f\ud800"                          # 단독 서로게이트도(Codex 2차 검토)
    out = build_hwpx(doc, tmp_path / "ctrl.hwpx")
    with ZipFile(out) as archive:
        section = ET.fromstring(archive.read(_SECTION))
        ET.fromstring(archive.read("Contents/content.hpf"))
    assert any("배경 문장" in _visible(p) for p in section) and _visible(section[0]) == "제목"


def test_single_paper_doc_drops_the_selection_section(tmp_path: Path) -> None:
    """한 편 리뷰(선정 제목·소개·흐름 표가 빈 문서)에 빈 제목이나 머리글만 남은 흐름 표를 실으면 실패한다 — 표는 한눈에 보기 하나뿐이어야 한다.
    여러 편 문서에서 흐름 표를 빠뜨려도 실패한다."""
    doc = _doc(1, 1)
    full = build_hwpx(doc, tmp_path / "full.hwpx")
    with ZipFile(full) as archive:
        assert len(list(ET.fromstring(archive.read(_SECTION)).iter(f"{_HP}tbl"))) == 2
    doc.update(selection_heading=None, intro_lead="", areas=[], intro=None, flow=None)
    out = build_hwpx(doc, tmp_path / "single.hwpx")
    with ZipFile(out) as archive:
        section = ET.fromstring(archive.read(_SECTION))
    tables = list(section.iter(f"{_HP}tbl"))
    assert len(tables) == 1 and _row_values(tables[0])[0][0] == "논문"
    visible = [_visible(p) for p in section]
    assert visible[:3] == [doc["title"], "", ""] and visible[3] == doc["overview_heading"]     # 제목·빈 줄·표 앞 빈 줄 다음이 바로 한눈에 보기
    assert not any(v.startswith("Ⅰ.") for v in visible)
