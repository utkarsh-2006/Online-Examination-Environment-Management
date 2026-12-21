"""End-to-end tests of the ingestion pipeline on the generated fixtures.

Run:  .venv\\Scripts\\python.exe -m pytest -q tests
(Fixtures are created by fixtures/make_fixtures.py; the test session regenerates them.)
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "fixtures" / "generated"
os.environ["EXAMFORGE_DATA"] = tempfile.mkdtemp(prefix="examforge-test-")
sys.path.insert(0, str(ROOT / "backend"))

from app import generator, pipeline  # noqa: E402
from app.importers.js_literal import NotALiteral, find_literal_assignments, parse_literal_at  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def fixtures():
    subprocess.run([sys.executable, str(ROOT / "fixtures" / "make_fixtures.py")], check=True, capture_output=True)


def run(name: str):
    job = pipeline.submit(name, (FIX / name).read_bytes())
    t0 = time.time()
    while job.status in ("queued", "running"):
        time.sleep(0.05)
        assert time.time() - t0 < 120
    return job


def exam_of(name: str):
    job = run(name)
    assert job.status == "done", job.error
    ex = load_exam(job.exam_id)
    return ex, exam_stats(ex)


def by_num(ex, n):
    return next(q for q in ex.questions if q.number == str(n))


def correct_labels(q):
    return [o.label for o in q.options if o.id in q.answer.option_ids]


# ------------------------------------------------------------ JS literals --
def test_js_literal_parser_handles_data_and_refuses_code():
    src = "const Q = [ {ta:'அ\\u0b85', en:\"x\\\"y\", o:['a','b',], a:1, /* c */ m:{l:[1,2], r:[3,4]}}, ];"
    (name, value, _s, _e), = find_literal_assignments(src, min_len=1)  # nested o:[...] / m:{...} are not reported separately
    assert name == "Q" and value[0]["en"] == 'x"y' and value[0]["o"] == ["a", "b"] and value[0]["m"]["r"] == [3, 4]
    assert value[0]["ta"] == "அஅ"
    for bad in ["[alert(1)]", "[fetch('x')]", "{a: window.location}", "[`${document.cookie}`]", "[x => 1]"]:
        with pytest.raises(NotALiteral):
            parse_literal_at(bad, 0)


# ------------------------------------------------------------------- HTML --
def test_html_js_bank_bilingual_matching_and_sanitized():
    ex, st = exam_of("js_question_bank_bilingual.html")
    assert st["total_questions"] == 6
    assert len(ex.sections) == 3 and ex.sections[0].title.startswith("March 2019")
    assert set(ex.languages) == {"en", "ta"}
    q = ex.questions[1]
    assert "atomic number 6" in q.text and "அணு" in q.translations["ta"]
    assert q.options[0].translations["ta"] and correct_labels(q) == ["A"] and q.answer.status == "extracted"
    match = next(q for q in ex.questions if q.type == "match_following")
    assert [to_plain(x) for x in match.match.right] == ["NH3", "H2SO4", "HNO3"]
    assert "<sub>" in match.match.right[0]
    # script tag inside question text is neutralised
    assert all("<script" not in q.text for q in ex.questions)
    assert by_num(ex, 1).answer.status == "extracted"


def test_html_large_bank_speed_and_coverage():
    t0 = time.time()
    ex, st = exam_of("large_js_bank_stress.html")
    dt = time.time() - t0
    assert (FIX / "large_js_bank_stress.html").stat().st_size > 400_000
    assert st["total_questions"] == 16 * 90 + 60
    assert len(ex.sections) == 17
    assert st["by_type"]["match_following"] == 16 * 6 + 4  # every 15th item (k % 15 == 7) is a matching question
    assert st["answers"]["extracted"] == st["total_questions"]
    assert any("×" in to_plain(o.text) for q in ex.questions for o in q.options)
    assert dt < 30, f"too slow: {dt:.1f}s"


def test_html_conventional_form():
    ex, st = exam_of("conventional_quiz_form.html")
    assert st["total_questions"] == 3
    assert ex.questions[1].type == "mcq_multi" and correct_labels(ex.questions[1]) == ["A", "C"]
    assert ex.questions[2].answer.status == "missing"


# --------------------------------------------------------------- Markdown --
def test_markdown_paper():
    ex, st = exam_of("chemistry_unit_test.md")
    assert st["total_questions"] == 14
    assert ex.subject == "Chemistry" and ex.duration_minutes == 45 and ex.total_marks == 20
    assert "Answer all questions" in ex.instructions
    assert correct_labels(by_num(ex, 2)) == ["D"]
    assert by_num(ex, 3).type == "mcq_multi" and correct_labels(by_num(ex, 3)) == ["A", "C"]
    assert "<math" in by_num(ex, 4).text
    assert "<pre>" in by_num(ex, 5).text
    assert by_num(ex, 8).answer.text == ["6.022"]
    assert by_num(ex, 9).type == "true_false" and by_num(ex, 9).answer.option_ids == ["false"]
    q11 = by_num(ex, 11)
    assert q11.type == "match_following" and q11.answer.pairs == {"0": 1, "1": 0, "2": 2}
    q12 = by_num(ex, 12)
    assert q12.type == "assertion_reason" and "inert" in q12.assertion and correct_labels(q12) == ["A"]
    assert by_num(ex, 13).type == "short_answer" and by_num(ex, 14).type == "long_answer"


def test_ambiguous_document_never_invents_answers():
    ex, st = exam_of("ambiguous_no_answer_key.md")
    assert st["answers"]["extracted"] == 0 and st["answers"]["teacher_confirmed"] == 0
    assert all(q.answer.status in ("missing", "uncertain") for q in ex.questions)
    codes = {i.code for q in ex.questions for i in q.validation.issues}
    assert {"numbering_gap", "option_sequence", "single_option", "answer_missing", "answer_uncertain", "not_a_question"} <= codes
    assert by_num(ex, 7).answer.status == "uncertain" and not by_num(ex, 7).answer.option_ids


# ------------------------------------------------------------------- DOCX --
def test_docx_paper():
    ex, st = exam_of("science_half_yearly.docx")
    assert st["total_questions"] == 10
    q1 = by_num(ex, 1)
    assert "<sub>3</sub>" in q1.options[1].text and correct_labels(q1) == ["B"]
    assert correct_labels(by_num(ex, 2)) == ["C"]  # options from a 2x2 Word table
    q3 = by_num(ex, 3)
    assert q3.assets and q3.answer.status == "uncertain"  # highlight only -> never trusted
    assert by_num(ex, 4).type == "short_answer"  # Word auto-numbering starting at 4
    assert by_num(ex, 6).answer.pairs == {"0": 2, "1": 0, "2": 1}
    assert by_num(ex, 7).type == "image_based"
    assert correct_labels(by_num(ex, 9)) == ["C"] and by_num(ex, 10).answer.status == "missing"


# -------------------------------------------------------------------- PDF --
def test_pdf_digital():
    ex, st = exam_of("biology_model_paper.pdf")
    assert st["total_questions"] == 10 and len(ex.sections) == 3
    assert [correct_labels(by_num(ex, n)) for n in range(1, 7)] == [["B"], ["D"], ["C"], ["A"], ["B"], ["A"]]
    assert "<sub>2</sub>" in by_num(ex, 5).options[1].text
    assert by_num(ex, 6).assets and by_num(ex, 6).assets[0].kind == "image"
    assert by_num(ex, 10).type == "match_following" and by_num(ex, 10).source.page == 2
    assert by_num(ex, 9).marks == 5 and by_num(ex, 9).type == "long_answer"


def test_pdf_scanned_ocr():
    job = run("scanned_physics_test.pdf")
    ex = load_exam(job.exam_id)
    rep = ex.import_report
    assert rep.ocr_used
    assert len(ex.questions) == 4
    assert "electric charge" in to_plain(by_num(ex, 1).text).lower()
    assert all(q.source.page == 1 and "ocr_confidence" in q.metadata for q in ex.questions)


# ----------------------------------------------------------- bad inputs ----
@pytest.mark.parametrize("name,msg", [("corrupted.pdf", "corrupted"), ("unsupported.txt", "Unsupported"), ("renamed_image.docx", "binary")])
def test_bad_files_fail_cleanly(name, msg):
    job = run(name)
    assert job.status == "failed" and msg.lower() in job.error.lower()


# ------------------------------------------------------- generate & grade --
def test_generate_and_grade():
    ex, _ = exam_of("chemistry_unit_test.md")
    ex.settings.negative_marking.enabled = True
    paper = generator.generate(ex)
    assert "answer" not in str(paper["questions"][0].keys())
    qs = {q["number"]: q for q in paper["questions"]}
    key_q1 = next(o["id"] for o in qs["1"]["options"] if "C<sub>6</sub>" in o["text"])
    wrong_q2 = qs["2"]["options"][0]["id"]
    resp = {qs["1"]["id"]: key_q1, qs["2"]["id"]: wrong_q2, qs["7"]["id"]: " Mole ", qs["9"]["id"]: "false",
            qs["11"]["id"]: {"0": "1", "1": "0", "2": "0"}, qs["13"]["id"]: "moles per litre"}
    res = generator.grade(paper["paper_id"], resp)
    d = {x["id"]: x for x in res["details"]}
    assert d[qs["1"]["id"]]["status"] == "correct"
    assert d[qs["2"]["id"]]["awarded"] == -0.25
    assert d[qs["7"]["id"]]["status"] == "correct"
    assert d[qs["11"]["id"]]["status"] == "partial"
    assert d[qs["13"]["id"]]["status"] == "pending_manual"
    assert res["score"] == round(1 - 0.25 + 1 + 1 + 2 / 3, 2)
