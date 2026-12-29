"""학술지 PDF 의 그림 자르기 — 자리 계산은 손으로 만든 쪽으로, 샌드박스는 실제로 돌려 본다."""
import shutil
import subprocess

import pytest

import pdf_figures as P

W, H = 600.0, 800.0


def line(text, x0, y0, x1=None, size=10.0):
    return {"text": text, "box": [x0, y0, x1 if x1 is not None else x0 + 5 * len(text), y0 + size]}


def prose(y, x0=50.0, x1=550.0):
    return line("This is an ordinary sentence of the body text that fills the whole line.", x0, y, x1)


CAP = line("Figure 1. Overview of the method.", 150, 400, 450)
ART = [100.0, 200.0, 500.0, 390.0]


def spot(lines, marks, heads=frozenset(), number="1"):
    return P.find_spots(lines, marks, W, H, heads).get(number)


def test_box_covers_the_whole_figure():
    box = spot([prose(100), prose(112), CAP, prose(430)], [ART, [120, 210, 300, 300]])
    assert box[0] <= 100 and box[1] <= 200 and box[2] >= 500 and 390 <= box[3] < 400


def test_labels_belong_to_the_figure_but_body_text_does_not():
    """축 이름과 양 끝의 짧은 글은 넣고, 앞 문단의 마지막 줄·절 제목은 뺀다."""
    lines = [prose(150), line("intervention.", 50, 162), line("Accuracy (%)", 250, 188, 320, 8), line("y", 506, 300, 511, 8), line("Patient 10", 84, 260, 90, 60), CAP]
    box = spot(lines, [ART])
    assert 172 < box[1] <= 188 and box[2] >= 511 and box[0] <= 84
    assert spot([prose(150), line("3.6 Evaluation Protocol", 50, 185, 170, 11), CAP], [ART])[1] > 190


def test_running_head_is_not_part_of_the_figure():
    pages = [[line("Journal of Robots 12 (2026)", 200, 30)], [line("Journal of Robots 13 (2026)", 200, 30)], [line("Input", 200, 60)], [line("Input", 200, 90)]]
    heads = P.running_heads(pages, [H] * 4)
    assert heads == {"journalofrobots"}
    names = [[line("Activation curves", 200, 30)] if n in (2, 6) else [] for n in range(12)]
    assert P.running_heads(names, [H] * 12) == set()                                            # 그림 두 장이 되풀이한 열 이름
    logo = [[[40.0, 20.0, 90.0, 50.0], [100.0, 200.0, 300.0, 300.0]]] * 4
    assert P.running_marks(logo, [H] * 4) == {(40, 20, 90, 50)}
    top = [100.0, 50.0, 500.0, 390.0]
    assert spot([line("Journal of Robots 14 (2026)", 200, 30), CAP], [top, [50, 42, 550, 43]], heads)[1] >= 40


def test_uncertain_figures_are_left_to_the_whole_page():
    assert spot([CAP], []) is None                                                              # 그림이 없다
    assert spot([CAP], [[100, 420, 500, 600]]) is None                                          # 그림이 설명 아래에 있다
    assert spot([line("Table 2. Scores of all methods.", 100, 185, 400), CAP], [ART]) is None   # 바로 위가 표다
    assert spot([prose(250, 50, 550), CAP], [[100, 200, 500, 300], [100, 300, 500, 390]]) is None      # 본문이 가로지른다


def whole(pages):
    return {n: (s["whole"], [p[0] for p in s["parts"]]) for n, s in P.choose([(ls, ms, W, H) for ls, ms in pages], set()).items()}


def test_uncertain_figure_becomes_the_whole_page():
    """포기하지 않는다 — 쪽 전체를 줄여 싣는다(2026-12-29 사용자 결정). 그림이 놓인 쪽을 고른다."""
    text = line("Figure 1. Using the parts above, we build", 50, 300, 550)
    assert whole([([text], [[60, 500, 62, 510]]), ([CAP], [[100, 420, 500, 600]])]) == {"1": (True, [1])}
    assert whole([([CAP], [ART])]) == {"1": (False, [0])}
    page = P.choose([([CAP], [], W, H)], set())["1"]
    assert page == {"parts": [[0, 0, 0, W, H]], "whole": True}


def test_caption_on_the_next_page_points_back_to_the_figure():
    top = line("Figure 1. Overview of the method.", 150, 60, 450)
    assert whole([([prose(100)], [[100, 200, 500, 700]]), ([top, prose(200)], [[50, 40, 550, 41]])]) == {"1": (True, [0])}


def test_frame_at_the_page_top_is_not_a_logo():
    rules = [[60, 80, 560, 81], [60, 419, 560, 420], [60, 80, 61, 420], [559, 80, 560, 420]]
    pages = [([line(f"Figure {n}. Overview.", 100, 400, 500)], [*rules, [100, 200, 300, 390]], W, H) for n in (1, 2, 3, 4)]
    assert all(s["parts"][0][3] > 555 and not s["whole"] for s in P.choose(pages, set()).values())


def test_sentence_starting_with_the_number_does_not_pick_the_page():
    """"Fig. 11. shows …" 는 설명이 아니다. 진짜 설명이 있는 쪽을 고른다(375a5d27e7)."""
    text = line("Figure 1. shows a grouped bar graph", 50, 60, 550)
    assert whole([([prose(100)], [[100, 200, 500, 700]]), ([text, CAP], [[100, 420, 500, 600]])]) == {"1": (True, [1])}


def test_sentence_never_beats_the_real_caption():
    """다른 그림 아래에 온 "Fig. 11. shows …" 가 그 그림을 11번으로 만들었다(Codex 재현 2026-12-29)."""
    text = line("Figure 1. shows a graph", 50, 400, 550)
    assert whole([([text], [[50, 150, 250, 390]]), ([CAP], [ART])]) == {"1": (False, [1])}
    both = [line("Figure 1. Overview.", 60, 300, 250), line("Figure 1. shows a graph", 350, 700, 550)]
    assert P.find_spots(both, [[60, 120, 250, 290], [350, 500, 550, 690]], W, H)["1"][3] <= 300


def test_captions_above_with_a_wide_gap():
    pages = [([line("Figure 1. First", 50, 80, 250), line("Figure 2. Second", 50, 350, 250)], [[50, 140, 250, 340], [50, 410, 250, 620]])]
    assert whole(pages) == {"1": (True, [0]), "2": (True, [0])}


def test_far_and_low_panels_are_not_dropped():
    far = spot([line("Figure 1. Panels.", 50, 730, 250)], [[50, 30, 250, 110], [50, 130, 250, 720]])
    assert far[1] <= 30
    assert spot([line("Figure 1. Panels.", 50, 400, 250)], [[50, 150, 250, 390], [320, 150, 530, 405]]) is None      # 설명보다 아래까지 내려온 패널


@pytest.mark.parametrize("text, marks", [("Figure 1. Overview.", []), ("Figure 1. shows a graph", [[50, 20, 550, 21]])])
def test_caption_alone_on_the_next_page(text, marks):
    assert whole([([], [[50, 200, 550, 700]]), ([line(text, 50, 30, 500)], marks)]) == {"1": (True, [0])}


def test_continued_caption_carried_over_points_to_its_figure():
    pages = [([CAP], [ART]), ([], [[50, 200, 550, 700]]), ([line("Figure 1. Cont.", 50, 25, 250)], [[50, 20, 550, 21]])]
    assert whole(pages) == {"1": (True, [0, 1])}


def test_long_continued_figure_is_never_cut_short():
    def run(n):
        return whole([*[([line("Figure 1. Cont.", 150, 400, 250)], [ART])] * (n - 1), ([CAP], [ART])])
    assert run(5) == {"1": (False, [0, 1, 2, 3, 4])}
    assert run(P.MAX_PARTS + 1) == {}


def test_crowded_page_stays_fast():
    """선과 글이 촘촘한 쪽. 조합을 모두 견주면 분 단위로 는다."""
    import time
    marks = [r for n in range(1500) for r in ([0, n / 9, 150, n / 9 + 1], [0, 300 + n / 9, 150, 301 + n / 9], [75, n / 9, 76, 320 + n / 9])]
    lines = [line("ab", (n % 40) * 14, 10 + n // 40 * 9, (n % 40) * 14 + 9, 7) for n in range(3000)]
    began = time.process_time()
    P._ruled(marks)
    P.find_spots(lines, [], W, H)
    assert time.process_time() - began < 6


def test_continued_figure_keeps_every_page():
    assert whole([([line("Figure 1. Cont.", 150, 400, 250)], [ART]), ([CAP], [ART])]) == {"1": (False, [0, 1])}


def test_captions_above_never_take_the_previous_figure():
    """설명이 위에 붙는 학술지에서 설명 위는 앞 그림이다(bb9450ea62: 그림 3 자리에 그림 2가 나왔다)."""
    lines = [line(f"Figure {n}. Forest plot.", 100, 60 + 200 * n, 300) for n in (1, 2, 3)]
    marks = [[100, 75 + 200 * n, 500, 230 + 200 * n] for n in (1, 2)] + [[100, 675, 500, 780]]
    assert {v[0] for v in whole([(lines, marks)]).values()} == {True}


def test_two_column_figure_does_not_take_the_other_column():
    lines = [prose(100, 50, 290), line("Figure 1. Left figure.", 60, 400, 200), *[prose(y, 310, 550) for y in range(200, 390, 12)]]
    box = spot(lines, [[60, 200, 280, 390]])
    assert box[2] < 300


def test_missing_panel_widens_the_figure():
    """설명이 가운데 패널에만 걸친 그림. 옆 패널까지 넓힌다(실제로 여섯 장 중 두 장만 잘렸다)."""
    cap = line("Figure 1. Samples.", 260, 400, 340)
    box = spot([cap, line("(c)", 440, 392, 455, 6)], [[80, 200, 220, 390], [240, 200, 360, 390], [380, 200, 520, 390]])
    assert box[0] <= 80 and box[2] >= 520


def test_paragraph_over_the_blank_top_of_a_picture_is_trimmed():
    box = spot([prose(180, 100, 500), prose(192, 100, 500), prose(204, 100, 500), CAP], [ART])
    assert 213 < box[1] < 217


def test_column_names_above_the_pictures_are_kept():
    names = [line(t, x, 182, x + 40) for t, x in (("Model", 130), ("30dB", 280), ("10dB", 430))]
    box = spot([prose(168, 100, 500), *names, CAP], [[100, 200, 200, 390], [250, 200, 350, 390], [400, 200, 500, 390]])
    assert 178 < box[1] <= 182


def test_frame_around_figure_and_caption_holds_everything():
    """테두리를 두른 학술지에서는 그림에서 멀리 떨어진 범례도 그림이다."""
    box = spot([CAP, line("Residual attention block", 420, 300, 540)], [[60, 150, 560, 420], [100, 200, 300, 390]])
    assert box[2] >= 540 and box[3] <= 400
    rules = [[60, 150, 560, 151], [60, 419, 560, 420], [60, 150, 61, 420], [559, 150, 560, 420]]
    drawn = spot([CAP], [*rules, [100, 200, 300, 390]])                                         # 선 네 개로 두른 테두리, 글자로 안 읽히는 범례
    assert drawn[0] < 65 and drawn[2] > 555 and drawn[3] <= 400
    assert spot([CAP], [*rules[:3], [100, 200, 300, 390]])[2] < 400                             # 한 변이 없으면 테두리가 아니다


def test_neighbour_column_figure_is_not_a_missing_panel():
    lines = [line("Figure 1. Left.", 130, 400, 200), line("Figure 2. Right.", 400, 412, 470)]
    marks = [[60, 200, 280, 390], [310, 200, 350, 400], [370, 200, 540, 400]]
    boxes = P.find_spots(lines, marks, W, H)
    assert boxes["1"][2] < 300


def test_ambiguous_numbers_are_not_figures():
    assert P.find_spots([line("Figure 1.2: Hierarchical number.", 150, 400, 450)], [ART], W, H) == {}
    assert P.find_spots([line("Figure 1. Left. Figure 2. Right.", 100, 400, 500)], [ART], W, H) == {}
    for text in ("Fig 1 . Samples.", "FIGURE 1", "Figur e 1. Flow", "Fig. 1 — Patch.", "Figure 1 Heat map"):
        assert P._CAPTION.match(text)[1] == "1", text
    assert not P._CAPTION.match("Fig 1 shows the structure") and not P._CAPTION.match("Figures 1, 3")
    assert spot([line("Table S1. Data.", 100, 185, 400), CAP], [ART]) is None


@pytest.mark.parametrize("parts", ["[[-1, 1, 2, 3, 4]]", "[[60, 1, 2, 3, 4]]", "[[0, 1, NaN, 3, 4]]", "[[0, 1, 2, Infinity, 4]]", "[[0, 4, 3, 2, 1]]", "[[0, -2, 2, 3, 4]]", "[]", "[[0, 1, 2]]", '[["0", 1, 2, 3, 4]]',
                                   "[" + ", ".join(["[0, 1, 2, 3, 4]"] * 13) + "]", "7"])
def test_impossible_boxes_are_rejected(monkeypatch, tmp_path, parts):
    """샌드박스 안의 출력도 믿지 않는다."""
    good = '"2": {"parts": [[0, 1, 2, 3, 4]], "whole": false}, "../x": {"parts": [[0, 1, 2, 3, 4]]}'
    monkeypatch.setattr(P, "_run", lambda *a: ('{"1": {"parts": %s}, %s}' % (parts, good)).encode())
    assert P.locate(tmp_path / "a.pdf") == {"2": {"parts": [[0, 1, 2, 3, 4]], "whole": False}}


def test_huge_output_is_refused_before_decoding(monkeypatch, tmp_path):
    """작게 압축된 큰 그림은 풀기 전에, 큰 목록은 읽기 전에 거른다."""
    import struct
    import brief_figures
    monkeypatch.setattr(brief_figures, "shrink", lambda *a: pytest.fail("풀면 안 된다"))
    for png in (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 60_000, 60_000) + b"x" * 20, b"GIF89a" + b"x" * 40):
        monkeypatch.setattr(P, "_run", lambda *a, png=png: png)
        with pytest.raises(ValueError):
            P.capture(tmp_path / "a.pdf", {"parts": [[0, 0, 0, 9, 9]], "whole": False}, tmp_path / "x.jpg")
    monkeypatch.setattr(P, "_run", lambda *a: b"[" * (P.MAX_SPOTS_BYTES + 1))
    with pytest.raises(ValueError, match="너무 큼"):
        P.locate(tmp_path / "a.pdf")


sandbox = pytest.mark.skipif(not shutil.which("bwrap") or not shutil.which("prlimit"), reason="bwrap 없음")


@sandbox
def test_sandbox_hides_network_home_and_environment(tmp_path, monkeypatch):
    """PDF 를 여는 코드가 장악돼도 저장소·홈·네트워크·환경변수에 닿지 못한다."""
    monkeypatch.setenv("SECRET_FOR_TEST", "x")
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    cmd = P._command(pdf, [])
    cut = cmd.index("-I")
    probe = """
import os, socket
assert not os.path.exists("/home") and not os.path.exists("/mnt") and not os.path.exists("/etc/passwd")
assert "SECRET_FOR_TEST" not in os.environ
try:
    open("/in.pdf", "ab"); raise SystemExit("쓰기 가능")
except OSError: pass
try:
    socket.create_connection(("1.1.1.1", 443), 2); raise SystemExit("네트워크 가능")
except OSError: pass
import resource
assert resource.getrlimit(resource.RLIMIT_AS)[1] == %d and resource.getrlimit(resource.RLIMIT_FSIZE)[1] == %d
print("ok")
""" % (P.MEMORY_BYTES, P.MAX_OUT_BYTES)
    done = subprocess.run([*cmd[:cut], "-I", "-c", probe], capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "ok", done.stderr


def make_pdf(path, box=b"/MediaBox[0 0 600 800]", pages=1):
    """검은 사각형 하나와 그 아래 "Figure 1. ..." 이 있는 쪽의 PDF."""
    body = b"0 0 0 rg 150 450 300 200 re f BT /F1 10 Tf 150 430 Td (Figure 1. Overview of the method.) Tj ET"
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[%s]/Count %d>>" % (b" 3 0 R" * pages, pages), b"<</Type/Page/Parent 2 0 R%s/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>" % box,
            b"<</Length %d>>stream\n%s\nendstream" % (len(body), body), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    out, at = b"%PDF-1.4\n", []
    for n, obj in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj%s endobj\n" % (n, obj)
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at) + b"trailer<</Size 6/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % start
    path.write_bytes(out)
    return path


def shoot(pdf, dest):
    from PIL import Image
    spot = P.locate(pdf)["1"]
    shot = P.capture(pdf, spot, dest)
    return spot, shot, Image.open(dest)


@sandbox
@pytest.mark.parametrize("box, left", [(b"/MediaBox[0 0 600 800]", 147), (b"/MediaBox[0 0 600 800]/CropBox[40 0 600 800]", 107), (b"/MediaBox[40 0 640 800]", 107)])
def test_figure_is_cut_exactly_even_when_the_page_origin_moves(tmp_path, box, left):
    spot, shot, image = shoot(make_pdf(tmp_path / "a.pdf", box), tmp_path / "img" / "f.jpg")
    assert not spot["whole"] and spot["parts"][0] == pytest.approx([0, left, 147, left + 306, 353], abs=2)
    assert shot["file"] == "f.jpg" and image.width / image.height == pytest.approx(1.5, abs=0.08)
    assert all(image.getpixel((round(image.width * x), round(image.height * y))) == (0, 0, 0) for x in (0.05, 0.5, 0.95) for y in (0.05, 0.5, 0.95))


@sandbox
def test_rotated_page_is_shown_whole(tmp_path):
    """돌려 놓은 쪽은 자리가 어긋나 엉뚱한 곳이 잘린다(Codex 재현) — 쪽 전체로 싣는다."""
    spot, shot, image = shoot(make_pdf(tmp_path / "a.pdf", b"/MediaBox[0 0 600 800]/Rotate 180"), tmp_path / "f.jpg")
    assert spot["whole"] and shot["whole"] and min(image.convert("L").getextrema()) == 0


@sandbox
def test_parts_are_stacked(tmp_path):
    from PIL import Image
    P.capture(make_pdf(tmp_path / "a.pdf", pages=2), {"parts": [[0, 150, 150, 450, 350], [1, 150, 150, 450, 350]], "whole": False}, tmp_path / "f.jpg")
    image = Image.open(tmp_path / "f.jpg")
    assert image.width / image.height == pytest.approx(0.75, abs=0.03)


@sandbox
def test_broken_pdf_is_an_error_not_a_crash(tmp_path):
    (tmp_path / "bad.pdf").write_bytes(b"not a pdf")
    with pytest.raises(ValueError):
        P.locate(tmp_path / "bad.pdf")
