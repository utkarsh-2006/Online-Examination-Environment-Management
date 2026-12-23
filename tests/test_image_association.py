"""Regression tests for image-to-question association (fixtures/user_samples/ME18701.pdf).

ME18701 is a real university paper: Part B questions 11–15 each offer two
alternatives, "(a) … (OR) (b) …", and several of them carry a figure. Before
the fix, every "(OR)" was read as a section heading: the question closed there,
the (b) alternative's text was lost, and the (b) figure was carried forward to
the *next* question (Figure 12(b) appeared under Q13(a), Figure 13(b) under
Q14(a)).

Ground truth below was taken by looking at the rendered PDF pages: each figure
is identified by its page and the top edge of its picture (PDF points). The
application knows none of this; the tests run the complete import pipeline and
check what it derived from the document (captions, figure references, layout).

Run:  .venv\\Scripts\\python.exe -m pytest -q tests\\test_image_association.py
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "fixtures" / "user_samples"
os.environ.setdefault("EXAMFORGE_DATA", tempfile.mkdtemp(prefix="examforge-test-"))
sys.path.insert(0, str(ROOT / "backend"))

import pymupdf as fitz  # noqa: E402
from PIL import Image  # noqa: E402

from app import generator, pipeline  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import ASSETS, load_exam  # noqa: E402
from app.validation import validate_exam  # noqa: E402

# figure -> (page, top of the picture in PDF points, expected question, expected part)
GROUND_TRUTH = {
    "Figure 12(a)": (2, 391.3, "12", "a"),
    "Figure 12(b)": (2, 636.4, "12", "b"),
    "Figure 13(a)": (3, 133.2, "13", "a"),
    "Figure 13(b)": (3, 377.3, "13", "b"),
    "Figure 15(a)": (4, 68.4, "15", "a"),
    "Figure 16": (4, 355.3, "16", None),
}

_cache: dict = {}


def run(name: str, data: bytes | None = None):
    if name not in _cache:
        job = pipeline.submit(name, data if data is not None else (SAMPLES / name).read_bytes())
        t0 = time.time()
        while job.status in ("queued", "running"):
            time.sleep(0.05)
            assert time.time() - t0 < 120
        assert job.status == "done", job.error
        _cache[name] = load_exam(job.exam_id)
    return _cache[name]


def q_(ex, n):
    return next(q for q in ex.questions if q.number == str(n))


def part(ex, n, label):
    return next(p for p in q_(ex, n).parts if p.label == label)


def holders(ex):
    """Every place an image can be: (question number, part label or None, asset); unassigned -> (None, None, asset)."""
    out = []
    for q in ex.questions:
        out += [(q.number, None, a) for a in q.assets]
        for p in q.parts:
            out += [(q.number, p.label, a) for a in p.assets]
    out += [(None, None, a) for a in ex.unassigned_assets]
    return out


def locate(ex, page, top):
    hits = [(n, lab, a) for n, lab, a in holders(ex) if a.page == page and a.bbox and abs(a.bbox[1] - top) < 3]
    assert len(hits) == 1, f"expected exactly one image at page {page}, y={top}: {hits}"
    return hits[0]


@pytest.fixture(scope="module")
def me():
    return run("ME18701.pdf")


# ------------------------------------------------------------- structure --
def test_or_alternatives_keep_their_part_relationships(me):
    for n in (11, 12, 13, 14, 15):
        q = q_(me, n)
        assert q.part_mode == "alternatives", n
        assert [p.label for p in q.parts] == ["a", "b"], n
        assert all(p.marks == 14 for p in q.parts) and q.marks == 14, n
        assert all(to_plain(p.text) for p in q.parts), n
    # the (b) alternatives used to be swallowed by a bogus "(OR)" section: their text is back
    assert "Rayleigh-Ritz" in to_plain(part(me, 11, "b").text)
    assert "nodal displacements at the middle of the beam" in to_plain(part(me, 12, "b").text)
    assert "natural frequencies" in to_plain(part(me, 14, "b").text)
    assert "8- noded" in to_plain(part(me, 15, "b").text) or "8-noded" in to_plain(part(me, 15, "b").text)
    assert not q_(me, 16).parts
    assert not any(s.title.strip() == "(OR)" for s in me.sections)
    assert [q.number for q in me.questions] == [str(i) for i in range(1, 17)]


# ---------------------------------------------------------- associations --
@pytest.mark.parametrize("figure", list(GROUND_TRUTH))
def test_each_figure_is_attached_to_its_question_part(me, figure):
    page, top, qn, lab = GROUND_TRUTH[figure]
    n, label, a = locate(me, page, top)
    assert (n, label) == (qn, lab), f"{figure} is attached to Q{n}({label}), expected Q{qn}({lab})"
    assert a.association.confidence == "high", (figure, a.association)
    assert a.association.question_id == q_(me, qn).id
    assert a.page == page and a.page_url.endswith(f"/page_{page}.png")
    assert (ASSETS / me.id / f"page_{page}.png").exists()
    assert a.source_document == "ME18701.pdf"


def test_previously_wrong_associations_are_fixed(me):
    fig12b = locate(me, *GROUND_TRUTH["Figure 12(b)"][:2])[2]
    fig13b = locate(me, *GROUND_TRUTH["Figure 13(b)"][:2])[2]
    assert fig12b.id not in {a.id for a in part(me, 13, "a").assets}
    assert fig13b.id not in {a.id for a in part(me, 14, "a").assets}
    # Q14 has no figure in the source: neither alternative receives one
    assert not q_(me, 14).assets and not part(me, 14, "a").assets and not part(me, 14, "b").assets
    # Q13(a) shows exactly its own figure
    assert [a.figure for a in part(me, 13, "a").assets] == ["13a"]


def test_captions_are_read_and_matched_to_references(me):
    by_fig = {a.figure: a for _, _, a in holders(me) if a.figure}
    assert set(by_fig) == {"13a", "13b", "15a", "16"}  # 12(a)/12(b) captions are drawn inside the pictures
    for k in by_fig:
        assert by_fig[k].association.method == "caption_reference"
    # the caption lines are not left behind in the question text
    assert "Figure 13a." not in to_plain(part(me, 13, "a").text)


def test_no_image_is_lost_or_duplicated(me):
    ids = [a.id for _, _, a in holders(me)]
    assert len(ids) == len(set(ids)) == 7  # 6 figures + the equation image in Q11(a)
    assert not me.unassigned_assets  # nothing in this paper is ambiguous
    eq = part(me, 11, "a").assets
    assert len(eq) == 1 and eq[0].association.confidence == "medium" and eq[0].association.method == "layout"


def test_student_paper_shows_only_the_right_diagrams(me):
    paper = generator.generate(me)
    by_num = {q["number"]: q for q in paper["questions"]}
    want = {
        ("12", "a"): GROUND_TRUTH["Figure 12(a)"], ("12", "b"): GROUND_TRUTH["Figure 12(b)"],
        ("13", "a"): GROUND_TRUTH["Figure 13(a)"], ("13", "b"): GROUND_TRUTH["Figure 13(b)"],
        ("15", "a"): GROUND_TRUTH["Figure 15(a)"],
    }
    for (n, lab), (page, top, _, _) in want.items():
        p = next(x for x in by_num[n]["parts"] if x["label"] == lab)
        expected = locate(me, page, top)[2]
        assert [a["id"] for a in p["assets"]] == [expected.id], (n, lab)
    assert [a["id"] for a in by_num["16"]["assets"]] == [locate(me, *GROUND_TRUTH["Figure 16"][:2])[2].id]
    assert all(not p["assets"] for p in by_num["14"]["parts"]) and not by_num["14"]["assets"]
    # students get the image, not the source positions or the association notes
    for q in paper["questions"]:
        for a in q["assets"] + [x for p in q["parts"] for x in p["assets"]]:
            assert set(a) == {"id", "kind", "url", "caption", "width", "height"}


def test_teacher_corrections_are_kept_consistent(me):
    ex = me.model_copy(deep=True)
    a = part(ex, 13, "a").assets[0]
    # the teacher removes the image: the part now refers to a figure it does not show -> flagged
    part(ex, 13, "a").assets.remove(a)
    ex.unassigned_assets.append(a)
    validate_exam(ex)
    q13 = q_(ex, 13)
    assert any(i.code == "figure_missing" for i in q13.validation.issues)
    assert a.association.question_id is None
    # ... and puts it back on Q13(a)
    ex.unassigned_assets.remove(a)
    part(ex, 13, "a").assets.append(a)
    validate_exam(ex)
    assert not any(i.code == "figure_missing" for i in q_(ex, 13).validation.issues)
    assert a.association.question_id == q13.id and a.association.part_id == part(ex, 13, "a").id


# --------------------------------------------- multiple / uncertain images --
def _png(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 90), color).save(buf, format="PNG")
    return buf.getvalue()


def _synthetic_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    y = 60.0

    def text(s):
        nonlocal y
        page.insert_text((50, y), s, fontsize=11)
        y += 18

    def img(color, h=70):
        nonlocal y
        page.insert_image(fitz.Rect(100, y - 6, 260, y - 6 + h), stream=_png(color))
        y += h + 8

    text("Section A")
    text("1. Compare the circuits shown in Figure 1 and Figure 2. Which draws more current?")
    img((200, 40, 40))
    text("Figure 1")
    img((40, 160, 40))
    text("Figure 2")
    text("2. (a) Define electric current.")
    text("(OR)")
    img((40, 40, 200))  # after the "(OR)", before the alternative: ambiguous
    text("(b) Define potential difference.")
    text("3. State Ohm's law.")
    data = doc.tobytes()
    doc.close()
    return data


@pytest.fixture(scope="module")
def syn():
    return run("synthetic_figures.pdf", _synthetic_pdf())


def test_multiple_legitimate_images_stay_on_one_question(syn):
    q1 = q_(syn, 1)
    assert [a.figure for a in q1.assets] == ["1", "2"]
    assert all(a.association.confidence == "high" for a in q1.assets)


def test_uncertain_image_is_queued_for_the_teacher_not_guessed(syn):
    q2 = q_(syn, 2)
    assert [p.label for p in q2.parts] == ["a", "b"] and q2.part_mode == "alternatives"
    assert not q2.assets and not any(p.assets for p in q2.parts)
    assert not q_(syn, 3).assets
    assert len(syn.unassigned_assets) == 1
    a = syn.unassigned_assets[0]
    assert a.association.confidence == "low" and a.association.suggested_target == "Q2(a)"
    assert a.page == 1 and a.page_url
    assert any(i.code == "image_unassigned" for i in q2.validation.issues)
    # an unassigned image never reaches the student paper
    paper = generator.generate(syn)
    shown = {x["id"] for q in paper["questions"] for x in q["assets"] + [y for p in q["parts"] for y in p["assets"]]}
    assert a.id not in shown
