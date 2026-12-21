# Test report — Exam Ingestion Studio demo

Date: 2026-12-21 · Environment: Windows 10, Python 3.13.14, PyMuPDF 2.3, python-docx 1.2, markdown-it-py 4.4, RapidOCR (onnxruntime) 1.2.3. Tesseract is not installed.

## 1. What the test documents are

**All test documents are generated fixtures** created by `fixtures/make_fixtures.py` for this demo. None of them is an independently supplied teacher document. They were written to exercise specific structures, so passing them shows the mechanisms work. It does **not** show compatibility with arbitrary real papers.

| Fixture | Purpose |
|---|---|
| `chemistry_unit_test.md` | Markdown paper: metadata, instructions, 6 sections with marks schemes, bulleted / `a)` / inline `(a)…(d)` options, task-list answers, `$\Delta G$` TeX, a code block, fill-blanks, true/false, matching table, assertion–reason, short/long answers, answer-key list |
| `science_half_yearly.docx` | Word paper: Title/Heading styles, run-level subscripts, options in a 2×2 table, an embedded image, answer shown **only by highlighting**, Word auto-numbering starting at 4 (`startOverride`), matching table, a question-bank table (Q.No / Question / A–D / Answer), answer-key table |
| `biology_model_paper.pdf` | Digital PDF (ReportLab): 2 pages, running header and page-number footer, options on separate lines and inline, subscripts, an embedded figure, a table-based matching question, compact answer key `1. b 2. d …` |
| `scanned_physics_test.pdf` | **Image-only PDF** (no text layer, slightly rotated) to force OCR |
| `js_question_bank_bilingual.html` | Imitates the described benchmark structure: `const Q1/Q2/QF = [...]`, `ta`/`en`, `o` with bilingual pairs, `a` index, `m{l,r}`, `<sub>/<sup>`, a `<script>` inside a question string, a `fetch(document.cookie)` call and an `onload` handler that must never run |
| `large_js_bank_stress.html` | 737 KB, 17 banks (`Q1…Q14`, `Q14a`, `Q14b`, `QF`), 1,500 bilingual questions in hand-written JS style (unquoted keys, single quotes, comments, trailing commas, `\u` escapes) |
| `conventional_quiz_form.html` | Ordinary HTML quiz: radio/checkbox groups, `data-correct`, a remote image with `onerror` |
| `ambiguous_no_answer_key.md` | Test 5: no answer key, numbering gap, missing option (b), single-option question, an "Answer: see textbook" item, an unmappable answer line |
| `corrupted.pdf`, `renamed_image.docx`, `unsupported.txt` | Error handling |

## 2. Automated tests (`tests/test_pipeline.py`)

`scripts\run_tests.ps1` result: **13 passed in 17.7 s** (log: `logs/pytest.txt`).

| Test | Checks |
|---|---|
| JS literal parser | Parses data literals with escapes, comments and trailing commas. **Refuses** `alert(1)`, `fetch(...)`, `window.location`, `${document.cookie}` and arrow functions. |
| HTML bilingual bank | 3 banks found; titles resolved from `banks=[{name:'March 2019', data:Q1}]` without executing code; English + Tamil text and options; matching lists with `<sub>`; answers 0-based (inferred from data); `<script>` text neutralised |
| HTML large bank | 1,500/1,500 questions, 17 sections, 100 matching questions, all 1,500 answers extracted, `\u00d7` decoded; under 30 s (measured 5.7 s) |
| HTML form | radio + checkbox groups; `data-correct` answers; question without a marker → `missing` |
| Markdown | 14 questions; subject/duration/marks/instructions; each type, MathML, code block, T/F, matching pairs, assertion–reason, short vs long |
| Ambiguity (Test 5) | **0 extracted answers**; every answer `missing`/`uncertain`; issues raised: numbering gap, option sequence, single option, missing answer, uncertain answer, "not a question" |
| DOCX | subscripts kept; options from a Word table; image attached; highlight-only answer stays `uncertain`; auto-numbered items get numbers 4 and 5; matching pairs; image-based question; question-bank table rows |
| PDF digital | 10 questions, 3 sections, 6 keyed MCQs correct, `<sub>` kept, figure attached to Q6, matching question on page 2, `[5 marks]` → long answer |
| PDF scanned | OCR used, 4 questions, page reference and OCR confidence recorded on each |
| Bad files | corrupted PDF, image renamed `.docx`, `.txt` → clean, specific failures |
| Generate & grade | answer key not in the student paper; correct, negative-marked wrong, case-insensitive fill-blank, partial matching, subjective → pending; score arithmetic |

## 3. Extraction results (`scripts\check_fixtures.ps1` → `logs/fixtures-report.txt`)

| Document | Questions | Types found | Answers extracted / missing / uncertain | Needs review | Time |
|---|---|---|---|---|---|
| chemistry_unit_test.md | 14 | 8 types | 12 / 2 / 0 (the 2 missing are subjective) | 0 | 0.1 s |
| science_half_yearly.docx | 10 | MCQ, short, matching, image-based | 6 / 3 / 1 (highlight-only) | 2 | 0.1 s |
| biology_model_paper.pdf | 10 | MCQ, short, long, matching | 7 / 3 / 0 (the 3 missing are subjective) | 0 | 2.0 s |
| scanned_physics_test.pdf (OCR) | 4 | MCQ, short | 3 / 1 / 0 | 2 (low-confidence OCR lines) | 7.5 s |
| js_question_bank_bilingual.html | 6 | MCQ, matching | 6 / 0 / 0 | 0 | 0.1 s |
| large_js_bank_stress.html | 1,500 | MCQ, matching | 1,500 / 0 / 0 | 0 | 5.7 s |
| conventional_quiz_form.html | 3 | MCQ single/multi | 2 / 1 / 0 | 1 | 0.1 s |
| ambiguous_no_answer_key.md | 7 | MCQ, short, fill, unclassified | **0** / 6 / 1 | 6 | 0.1 s |
| corrupted.pdf / renamed_image.docx / unsupported.txt | — | failed with explanation | — | — | 0.1 s |

The OCR pass read "Cylindrical" as "Cylindrica!". That line's confidence was below the threshold, so the question was flagged for review with that exact text shown. This is the intended behaviour.

## 4. Manual end-to-end test in the browser (Test 6)

Done in the app's browser at `http://localhost:8765`:

1. Uploaded `chemistry_unit_test.md`. The processing screen showed all six stages with details.
2. In the editor, checked that MathML (`ΔG = ΔH − TΔS`), the code block and subscripts render. Changed Q6's answer from B to A and its marks from 1 to 2, then saved. The answer status became *Confirmed by teacher*, and the stats and validation refreshed.
3. In configuration, enabled negative marking (0.25) and generated the exam. Checked through the API that the student paper contains no `answer`, `option_ids`, `pairs` or `explanation` fields.
4. Took the exam by clicking real controls:
   - an MCQ (correct) and an MCQ (wrong)
   - a multiple-select question (ticked 2 boxes, marked for review)
   - fill-blank "Mole" (key: "mole")
   - True/False
   - matching (2 of 3 pairs right)
   - a written short answer
   
   The palette, progress bar and marked state updated, and the submit dialog showed 7 answered / 7 not answered / 1 marked.
5. Result: **4.42 / 13 auto-marked**, 7 marks awaiting teacher evaluation. Checked by hand: 4 correct + (−0.25) + 2/3 = 4.42. The review lists each question with "From chemistry_unit_test.md (line N)".
6. Uploaded 7 files in one batch (DOCX, 2 PDFs, 2 HTML, ambiguous MD, corrupted PDF, TXT). 5 extracted and 2 failed, each with its reason.
7. Reviewed `ambiguous_no_answer_key.md`. Every problem was flagged and no answers were invented.
8. Generated the bilingual HTML exam. English / தமிழ் / Both switching works, Tamil options are shown under English, and the bank title "March 2019 (Q1)" appears.
9. The 1,500-question bank opens in the editor (75 pages of 20). Configuration defaults to a random 50-question paper for large banks.

Bugs found by this testing and fixed:
- Multi-line Markdown list items were flattened.
- Markdown renumbering hid numbering gaps.
- Answer-key list items were misread.
- A highlight-only answer was not detected.
- An "Assertion (A):" line was mistaken for a section heading.
- The Markdown "Instructions" section was silently dropped.
- Config fields were stretched.
- "null" was rendered as text.
- The language switch highlight was wrong.

## 5. Not verified / known limitations

- **The real benchmark file was not available** in the workspace, so Test 1 was run on look-alike fixtures built from its description, not on the real 582 KB file. Things to check when it is run, using `backend\inspect_import.py` or the UI:
  - (a) every `Q…` bank is found (bank-size list in the warnings)
  - (b) the inferred 0/1-based answer index
  - (c) bilingual option shapes
  - (d) any bank built by code rather than literals (e.g. `JSON.parse('…')`, concatenated arrays, `push()` calls), which this parser intentionally does not evaluate. Such banks would be missing and need a targeted extension.
- **No real (independently supplied) PDF, DOCX or Markdown papers were tested.** Real papers vary widely. Expect manual correction for:
  - multi-column PDFs with figures spanning columns
  - questions split across pages
  - options laid out in unlabelled grids
  - sub-questions (a)/(b) under long questions, which may be read as options; these are flagged when the options are long
  - Word text boxes
  - scanned handwriting
- OCR output is plain text: chemical sub/superscripts are not reconstructed from scans. Only one synthetic scanned page was tested.
- Word OMML equations are linearised (sub/superscripts kept, fractions shown as `(a)/(b)`), not converted to MathML. TeX in Markdown/HTML is converted to MathML.
- DOCX page numbers are approximate (based on rendered page breaks). PDF page references are exact.
- Images referenced by URL or relative path are recorded but never fetched; they show as "image not included".
- Grading: exact match for MCQ / multiple-select; fill-blank compares normalised text and sends non-matches to the teacher instead of marking them wrong; matching gets partial credit when answered pair by pair.
- Demo-scope engineering: the job queue is in memory (jobs are lost on restart; drafts are kept), there is no authentication, the storage is a single-node filesystem, and the monitoring/lockdown system is not included.
