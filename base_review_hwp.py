"""⑨ 배달 — 기초 논문 리뷰를 2026-12-09 확정 서식으로 만들어 저장한다."""

from __future__ import annotations

import re
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


DEFAULT_TEMPLATE = Path(__file__).resolve().parent / "reference/base_review_template.hwpx"
_SECTION = "Contents/section0.xml"
_PACKAGE = "Contents/content.hpf"
_SETTINGS = "settings.xml"
_PREVIEW = "Preview/PrvText.txt"
_STYLE_PARTS = (
    "version.xml", "Contents/header.xml", "META-INF/container.rdf",
    "META-INF/container.xml", "META-INF/manifest.xml",
)

_NAMESPACES = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
    "hc": "http://www.hancom.co.kr/hwpml/2011/core",
    "ha": "http://www.hancom.co.kr/hwpml/2011/app",
    "opf": "http://www.idpf.org/2007/opf/",
}
for _prefix, _uri in _NAMESPACES.items():
    ET.register_namespace(_prefix, _uri)
_HP = f"{{{_NAMESPACES['hp']}}}"
_HA = f"{{{_NAMESPACES['ha']}}}"
_OPF = f"{{{_NAMESPACES['opf']}}}"

# 원본의 최상위 문단 번호(0부터 시작)와 서식 run에 대응하는 자리표시자다.
_SAMPLES = {
    "title": (0, ("title",)),
    "title_gap": (1, ()),
    "selection_heading": (2, ("selection_heading",)),
    "intro_lead": (3, ("intro_lead",)),
    "intro_gap": (4, ()),
    "area": (5, ("dash", "label")),
    "intro": (8, ("intro",)),
    "table_gap": (9, ()),
    "flow": (10, ()),
    "overview_gap": (12, ()),
    "overview_heading": (13, ("overview_heading",)),
    "overview": (14, ()),
    "first_note": (15, ("note",)),
    "note": (16, ("note",)),
    "paper_heading": (29, ("paper_heading",)),
    "one_line": (30, ("one_line",)),
    "one_line_gap": (31, ()),
    "original_title": (32, ("label", "original_title", "tail")),
    "authors": (33, ("label", "authors")),
    "authors_gap": (34, ()),
    "context_heading": (35, ("context_heading",)),
    "context": (36, ("context",)),
    "bullet_gap": (37, ()),
    "ideas_heading": (44, ("ideas_heading",)),
    "mechanism": (45, ("bullet", "label", "mechanism")),
    "results": (47, ("bullet", "label", "results")),
    "applications": (49, ("bullet", "label", "applications")),
    "lab_heading": (51, ("lab_heading",)),
    "project": (52, ("bullet", "project")),
    "stage": (53, ("dash", "label", "stage")),
    "project_gap": (54, ()),
    "difference": (55, ("dash", "label", "difference")),
    "paper_gap": (61, ()),
}
_COLUMNS = {
    "flow": {"order": "순서", "paper": "논문", "role": "핵심 역할", "improves": "선행 연구 보완사항"},
    "overview": {
        "paper": "논문", "venue": "게재처", "grade": "정보과학회 등급",
        "citations": "인용 수 (영향력)", "mail_cites": "메일 브리핑 논문 인용",
        "stars": "공식 코드 ★",
    },
}


def _xml(element: ET.Element) -> bytes:
    return ET.tostring(element, encoding="utf-8", xml_declaration=True)


def _write_package(source: ZipFile, out: Path, section: ET.Element, title: str) -> Path:
    package = ET.fromstring(source.read(_PACKAGE))
    metadata = package.find(f"{_OPF}metadata")
    metadata.clear()
    ET.SubElement(metadata, f"{_OPF}title").text = _clean(title)
    ET.SubElement(metadata, f"{_OPF}language").text = "ko"

    settings = ET.fromstring(source.read(_SETTINGS))
    settings.find(f"{_HA}CaretPosition").set("paraIDRef", section[0].attrib["id"])

    # 알려진 서식 항목만 복사한다. 원본 미리보기 그림에는 문서 첫 쪽이 들어 있다.
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", source.read("mimetype"), compress_type=ZIP_STORED)
        for name in _STYLE_PARTS:
            archive.writestr(name, source.read(name))
        archive.writestr(_SECTION, _xml(section))
        archive.writestr(_PACKAGE, _xml(package))
        archive.writestr(_SETTINGS, _xml(settings))
        archive.writestr(_PREVIEW, b"")
    out.write_bytes(buffer.getvalue())
    return out


def _sample_paragraph(source: ET.Element, *fields: str) -> ET.Element:
    paragraph = ET.Element(source.tag, source.attrib)
    runs = source.findall(f"{_HP}run")
    if fields:
        # 원제의 HYPERLINK 필드에는 원본 주소가 들어 있으므로 글자 서식만 가져온다.
        text_runs = [run for run in runs if run.find(f"{_HP}t") is not None]
        for run, field in zip(text_runs[:len(fields)], fields, strict=True):
            copy = ET.SubElement(paragraph, run.tag, run.attrib)
            ET.SubElement(copy, f"{_HP}t").text = "{{" + field + "}}"
    else:
        ET.SubElement(paragraph, runs[0].tag, runs[0].attrib)
    return paragraph


def _table_rows(table: ET.Element) -> list[ET.Element]:
    return table.findall(f"{_HP}tr")


def _row_height(row: ET.Element) -> int:
    return max(int(size.attrib["height"]) for size in row.findall(f"{_HP}tc/{_HP}cellSz"))


def _set_rows(table: ET.Element, rows: list[ET.Element]) -> None:
    old_rows = _table_rows(table)
    size = table.find(f"{_HP}sz")
    # 원본 표와 셀 높이 합의 차이를 유지하면서 늘거나 줄어든 행의 높이만 반영한다.
    height_change = sum(map(_row_height, rows)) - sum(map(_row_height, old_rows))
    size.set("height", str(int(size.attrib["height"]) + height_change))
    for row in old_rows:
        table.remove(row)
    for row_number, row in enumerate(rows):
        for column_number, cell in enumerate(row.findall(f"{_HP}tc")):
            cell.find(f"{_HP}cellAddr").attrib.update(
                rowAddr=str(row_number), colAddr=str(column_number),
            )
        table.append(row)
    table.set("rowCnt", str(len(rows)))


def _sample_table(source: ET.Element, columns: dict[str, str]) -> ET.Element:
    paragraph = _sample_paragraph(source)
    table = deepcopy(next(source.iter(f"{_HP}tbl")))
    paragraph[0].append(table)
    ET.SubElement(paragraph[0], f"{_HP}t")
    rows = _table_rows(table)[:2]
    for row, prefix in zip(rows, ("label_", ""), strict=True):
        for cell, key in zip(row.findall(f"{_HP}tc"), columns, strict=True):
            sublist = cell.find(f"{_HP}subList")
            specimen = _sample_paragraph(sublist[0], prefix + key)
            sublist[:] = [specimen]
    _set_rows(table, rows)
    return paragraph


def _finish_section(section: ET.Element) -> None:
    # 바뀐 줄 길이로 쪽을 다시 계산하도록 원본의 줄 배치 캐시를 없앤다.
    for paragraph in section.iter(f"{_HP}p"):
        for lines in paragraph.findall(f"{_HP}linesegarray"):
            paragraph.remove(lines)

    id_tags = {f"{_HP}p", f"{_HP}tbl", f"{_HP}subList"}
    objects = (node for node in section.iter() if node.tag in id_tags)
    for identifier, node in enumerate(objects, start=1):
        node.set("id", str(identifier))
    for z_order, table in enumerate(section.iter(f"{_HP}tbl")):
        table.set("zOrder", str(z_order))


def make_template(src: Path, dst: Path) -> Path:
    """2026-12-09 원본에서 본문·미리보기·문서 정보를 걷어내고 서식 견본을 만든다."""
    with ZipFile(src) as source:
        original = ET.fromstring(source.read(_SECTION))
        section = ET.Element(original.tag, original.attrib)
        for name, (index, fields) in _SAMPLES.items():
            if name in _COLUMNS:
                paragraph = _sample_table(original[index], _COLUMNS[name])
            else:
                paragraph = _sample_paragraph(original[index], *fields)
            section.append(paragraph)

        # 용지·단 설정과 쪽 번호를 정의하는 제목 문단의 제어 요소를 보존한다.
        section_run, title_run = original[0].findall(f"{_HP}run")
        controls = ET.Element(section_run.tag, section_run.attrib)
        controls.append(deepcopy(section_run.find(f"{_HP}secPr")))
        controls.append(deepcopy(section_run.find(f"{_HP}ctrl[{_HP}colPr]")))
        section[0].insert(0, controls)
        section[0][-1].insert(0, deepcopy(title_run.find(f"{_HP}ctrl[{_HP}pageNum]")))

        _finish_section(section)
        return _write_package(source, dst, section, "{{title}}")


# XML 1.0 이 받지 않는 제어 문자. JSON 은 '\u0001' 을 담을 수 있는데 ElementTree 는 그대로 써서, 압축은 되고 한글이 못 여는 파일이 outbox 에
# 남았다 — 있는 파일은 다음 실행이 다시 만들지 않는다(Codex 검토 2026-12-09, 합성 재현). 글자를 쓰는 두 자리(_fill·_render_area)에서 뗀다.
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")   # 단독 서로게이트도(Codex 2차 검토)


def _clean(text: str) -> str:
    return _XML_BAD.sub("", text)


def _fill(element: ET.Element, values: dict[str, str]) -> None:
    for text in element.iter(f"{_HP}t"):
        if text.text and text.text.startswith("{{") and text.text.endswith("}}"):
            text.text = _clean(values[text.text[2:-2]])


def _render_table(
    sample: ET.Element, columns: dict[str, str], records: list[dict[str, str]],
) -> ET.Element:
    paragraph = deepcopy(sample)
    table = next(paragraph.iter(f"{_HP}tbl"))
    header, body = _table_rows(table)
    _fill(header, {"label_" + key: label for key, label in columns.items()})
    rows = [header]
    for record in records:
        row = deepcopy(body)
        _fill(row, record)
        rows.append(row)
    _set_rows(table, rows)
    return paragraph


def _render_area(sample: ET.Element, area: dict) -> ET.Element:
    paragraph = deepcopy(sample)
    _fill(paragraph, {"dash": "- ", "label": area["label"] + ":"})
    plain, bold = paragraph
    items, sep, current = area["items"], area["sep"], area["current"]
    # 구분자는 평문에 붙여 이번 회차 항목의 글자만 굵게 만든다.
    if 0 <= current < len(items):
        before = sep.join(items[:current] + [""])
        after = sep.join([""] + items[current + 1:])
        parts = [(plain, " " + before), (bold, items[current]), (plain, after)]
    else:
        parts = [(plain, " " + sep.join(items))]
    for style, text in parts:
        if text:
            run = ET.SubElement(paragraph, style.tag, style.attrib)
            ET.SubElement(run, f"{_HP}t").text = _clean(text)
    return paragraph


def build_hwpx(doc: dict, out: Path, template: Path = DEFAULT_TEMPLATE) -> Path:
    """회차의 논문과 과제 수에 맞춰 견본을 펼친 뒤 한글 문서로 저장한다."""
    with ZipFile(template) as source:
        section = ET.fromstring(source.read(_SECTION))
        samples = dict(zip(_SAMPLES, section, strict=True))
        section[:] = []

        def add(name: str, **values: str) -> ET.Element:
            paragraph = deepcopy(samples[name])
            _fill(paragraph, values)
            section.append(paragraph)
            return paragraph

        add("title", title=doc["title"])
        add("title_gap")
        # 한 편만 리뷰하는 회차(2026-12-13 사용자 결정 — 사용자가 직접 고른 논문 한 편)에는 Ⅰ 절(선정 배경·흐름 표)이 맞지 않는다.
        # 값이 None 인 칸은 그 문단·표를 통째로 뺀다(여러 편 문서는 늘 값이 있다 — 빈 목록은 예전처럼 머리행만 그린다).
        if doc.get("selection_heading") is not None:
            add("selection_heading", selection_heading=doc["selection_heading"])
        if doc.get("intro_lead"):
            add("intro_lead", intro_lead=doc["intro_lead"])
            add("intro_gap")
            for area in doc["areas"]:
                section.append(_render_area(samples["area"], area))
            add("intro_gap")
        if doc.get("intro") is not None:
            add("intro", intro=doc["intro"])
            add("table_gap")
        if doc.get("flow") is not None:
            section.append(_render_table(samples["flow"], _COLUMNS["flow"], doc["flow"]))
            add("table_gap")
        add("overview_gap")
        add("overview_heading", overview_heading=doc["overview_heading"])
        section.append(_render_table(samples["overview"], _COLUMNS["overview"], doc["overview"]))
        for index, note in enumerate(doc["notes"]):
            add("first_note" if index == 0 else "note", note=note)

        for index, paper in enumerate(doc["papers"]):
            if index:
                add("paper_gap")
            heading = add("paper_heading", paper_heading=paper["heading"])
            # 원본에서 빈 줄로 밀어낸 쪽을 본문 길이와 무관하게 제목에서 나눈다.
            heading.set("pageBreak", "1")
            add("one_line", one_line="- " + paper["one_line"])
            add("one_line_gap")
            add("original_title", label="원제: ", original_title=paper["title"], tail=" ")
            add("authors", label="저자: ", authors=paper["authors"])
            add("authors_gap")
            add("context_heading", context_heading="① 연구 배경 및 문제의식")
            for context in paper["context"]:
                add("context", context="• " + context)
                add("bullet_gap")

            add("ideas_heading", ideas_heading="② 핵심 아이디어 및 주요 결과")
            for field, label in (
                ("mechanism", "작동 원리:"), ("results", "주요 결과:"), ("applications", "적용 분야:"),
            ):
                add(field, bullet="• ", label=label, **{field: " " + paper[field]})
                add("bullet_gap")

            add("lab_heading", lab_heading="③ 우리 연구실 과제 활용 방안 및 차별성")
            for project_index, project in enumerate(paper["lab_uses"]):
                if project_index:
                    add("project_gap")
                add("project", bullet="• ", project=project["project"])
                add("stage", dash="– ", label="적용 지점:", stage=" " + project["stage"])
                add("project_gap")
                add(
                    "difference", dash="– ", label="기존 기법 대비 차별성:",
                    difference=" " + project["difference"],
                )

        _finish_section(section)
        return _write_package(source, out, section, doc["title"])
