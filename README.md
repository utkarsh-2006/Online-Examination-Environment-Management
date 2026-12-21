# Exam Ingestion Studio (demo)

Turns teachers' existing examination documents — **HTML, PDF (digital and scanned), Word (.docx) and Markdown** — into one standard, editable examination model, and generates an interactive student-facing examination from it.

```
UPLOAD → UNDERSTAND → EXTRACT → STRUCTURE → REVIEW → GENERATE EXAM
```

This is the document ingestion and examination preparation part of the wider exam-integrity platform. The lockdown and behaviour-monitoring system (fullscreen, tab-switch detection and so on) is **not** part of this demo.

---

## Quick start (Windows, PowerShell)

Requirements: Python 3.11+ (tested on 3.13). Node.js is **not** needed, because the frontend has no build step. Tesseract is **optional**: scanned PDFs are OCR'd with RapidOCR, which installs from pip.

```powershell
python -m venv .venv
```
```powershell
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
```
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run.ps1
```

Then open **http://127.0.0.1:8765**.

On macOS or Linux, use the same steps with `.venv/bin/python` and run
`python -m uvicorn app.main:app --app-dir backend --port 8765`.

### Generate the test fixtures and run the tests

```powershell
.\.venv\Scripts\python.exe fixtures\make_fixtures.py
```
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\run_tests.ps1
```

`scripts\check_fixtures.ps1` runs every fixture through the pipeline and writes a readable extraction report to `logs\fixtures-report.txt`.

### Check any document from the command line (no server)

```powershell
.\.venv\Scripts\python.exe backend\inspect_import.py "C:\path\to\12th_Chemistry_Public exam year wise_MCQ_Practice.html" --show 10
```

This prints the pipeline stages, the strategy used, statistics and the first N questions with options, answers, answer evidence and validation issues.

### Deploy on Render

The repository includes a `Dockerfile` and a Render Blueprint (`render.yaml`).

1. In the Render dashboard choose **New → Blueprint** and connect this GitHub repository.
2. Render builds the Docker image and starts one web service. Health check: `/api/health`.

Plans:
- **Free** (the blueprint default): 512 MB RAM. The service sleeps after 15 idle minutes, and the first request after that takes about a minute. Free services cannot have a disk, so imported exams, generated papers and attempts are **lost on every restart, sleep or deploy**.
- **Starter** ($7/month): always on. To keep data, set `plan: starter` and uncomment the `disk` block in `render.yaml`. A 1 GB disk mounted at `/data` adds about $0.25/month.

Memory settings (already set in `render.yaml` and the Dockerfile):

| Variable | Value | Why |
|---|---|---|
| `EXAMFORGE_WORKERS` | `1` | Process one document at a time. OCR on a scanned page peaks at about 390 MB, so two at once won't fit in 512 MB. |
| `EXAMFORGE_OCR_DET_SIDE` | `1280` | Text detection runs on a page scaled down to this size; recognition still reads full-resolution crops. Without the cap, one page peaked at about 670 MB. |
| `EXAMFORGE_DATA` | `/data` | Storage folder. |

Run exactly one server process, because upload jobs are tracked in memory.

---

## The workflow (six screens, one flow)

| # | Screen | What it does |
|---|---|---|
| 1 | **Upload** | Drag-and-drop or file picker; several files at once; client-side type and size checks; recent imports. |
| 2 | **Processing** | Live per-document pipeline: validate → identify format → parse → extract & classify → validate → build template, with the strategy used, counts and a log. Errors are explained (corrupted, unsupported, legacy `.doc`, password-protected PDF…). |
| 3 | **Review & edit** | Statistics; filters (type, needs review, missing or uncertain answer, low confidence, images, section); search; and per question: edit text (with sub/sup helpers and a live preview), change type, add, remove or reorder options, set or confirm the answer key, edit marks and section, matching pairs, assertion/reason, explanation, linked passage; plus add, delete and reorder questions. Confidence bars, answer-status badges and validation issues are shown on every question, along with the source location and raw excerpt. |
| 4 | **Configuration** | Title, subject, duration, declared total marks, instructions, sections/banks to include, number of questions, randomised question and option order, negative marking, result visibility, default language and language switching. A readiness panel shows what will be auto-marked, what goes to the teacher, and what is excluded. |
| 5 | **Exam preview** | The generated student examination: start screen, countdown timer (auto-submit at 0), question palette with answered/marked states, progress bar, previous/next, mark for review, clear response, language switch (English / Tamil / both), a submit confirmation and a result screen. Each question shows the source document and page or locator it came from. |
| 6 | **Summary** | Original filename, format, size, pages, importer, strategy, OCR use, stage timeline, question-type breakdown, answer-key counts, confidence, validation status, warnings, and **content that could not be placed** (listed, never silently dropped). |

---

## Architecture

```
frontend/            plain HTML + CSS + JS single-page app (no build, no external libraries)
backend/app/
  main.py            FastAPI routes, security headers, static frontend
  schema.py          ★ unified examination data model (Pydantic)
  pipeline.py        reusable staged pipeline + format sniffing + job tracking
  validation.py      per-question validation and exam statistics
  generator.py       exam generation (selection, shuffling, answer-key separation) and grading
  storage.py         separate stores: uploads / assets / exams / generated papers / attempts
  richtext.py        sanitizer (bleach whitelist), TeX → MathML, script detection
  importers/
    html_importer.py JS question banks (safe literal parsing), JSON blocks, DOM forms/containers, generic flow
    js_literal.py    safe JavaScript literal parser — never executes code
    pdf_importer.py  PyMuPDF layout extraction, tables, images, columns, headers/footers, OCR fallback
    ocr.py           Tesseract (if installed) → RapidOCR (pip) fallback, per-line confidence
    docx_importer.py python-docx body walk, Word auto-numbering, tables, images, OMML equations
    md_importer.py   markdown-it token stream, task lists, tables, code, $math$
    segmenter.py     ★ common question-structure engine shared by PDF/DOCX/MD/HTML-flow
    blocks.py        intermediate block representation
    assets.py        image extraction with Pillow re-encoding; remote images never fetched
fixtures/            make_fixtures.py → fixtures/generated/ (all GENERATED test documents)
tests/               pytest end-to-end tests
scripts/             run.ps1, run_tests.ps1, check_fixtures.ps1
data/                runtime storage (created automatically)
```

**One model, one renderer.** Every importer produces the same `ImportResult` → `Exam` (see `schema.py`). The editor, the validator, the generator and the student exam only ever see that model. There is one rendering system for all formats.

**Two extraction routes.**
1. *Structured data* (HTML JS banks, JSON blocks, HTML forms, Word/Markdown question tables) is mapped field by field.
2. *Layout documents* (PDF, DOCX, Markdown, ordinary HTML) are converted to an ordered stream of blocks (headings, paragraphs, list items with their real numbering, tables, images, code, each with page/line/paragraph locators and OCR confidence). The **common segmenter** then finds sections (with marks schemes), instructions, passages, question starts, options (separate lines, inline `(a) … (b) …`, Word tables, bullets, task lists), assertion/reason pairs, matching lists (tables or text rows), inline answers, explanations and answer-key sections (lists, compact `1.b 2.c`, tables, keys per section).

### Unified question model (abridged)

`id, number, type, text, translations{lang}, options[{id,label,text,translations}], answer{status, option_ids, text[], pairs{}, raw, note}, match{left,right,+translations}, assertion, reason, passage_id, marks, negative_marks, section_id, assets[], explanation, source{document, format, page, locator, excerpt}, confidence, type_confidence, validation{status, issues[]}, metadata`

Question types: `mcq_single, mcq_multi, true_false, fill_blank, short_answer, long_answer, match_following, assertion_reason, image_based, case_based, unclassified`.

Exam level: `title, subject, instructions, duration_minutes, total_marks, languages, sections[], passages[], questions[] (ordered), settings{shuffle_questions, shuffle_options, question_limit, included_sections, negative_marking{enabled, per_wrong}, show_results_to_student, default_language, allow_language_switch}, import_report`.

### Answer integrity

`answer.status` is always one of:
- `extracted`: read directly from the source (an answer key, an answer line, a ticked option, `[x]`, a JS `a` field, a form attribute). `note` and `raw` record the exact evidence and location.
- `teacher_confirmed`: set or confirmed in the editor.
- `missing`: the source has no answer. **The system never guesses one.**
- `uncertain`: something answer-like exists but is not trustworthy. Examples: only a highlighted option, an answer that cannot be mapped (*"Answer: the second one"*), an ambiguous key when question numbers repeat, or an unconfirmed JS index base.

Only `extracted` and `teacher_confirmed` keys are used for automatic marking. Everything else is recorded for teacher evaluation.

### Security

- Uploaded HTML is parsed (BeautifulSoup/lxml), never rendered or executed. JavaScript question banks are read by `js_literal.py`, which accepts **data syntax only**: function calls, identifiers as values and template interpolation are rejected. Remote scripts and images are never fetched.
- All document text shown in the browser is sanitized twice: server-side (bleach whitelist: formatting, tables, MathML) and client-side (a DOMParser whitelist; nothing from a document reaches `innerHTML`).
- Extracted images are decoded and re-encoded as PNG with Pillow, and served only by strict ID patterns. A strict Content-Security-Policy is applied (no inline scripts, `img-src 'self'`).
- File type is checked by content, not just extension. There are size limits (25 MB/file, 10 files per upload).
- Originals (`data/uploads`), extracted assets, editable drafts, generated papers and attempts are stored separately. Answer keys are stored apart from the student paper and never sent to the exam page; grading happens on the server.

---

## Benchmark file

The supplied benchmark `12th_Chemistry_Public exam year wise_MCQ_Practice.html` was **not present** in this workspace when the demo was built. Its importer (`html_importer.py`, strategy 1) was built from the description of its structure:
- arrays `Q1 … Q14x, QF`
- `ta`/`en` text
- `o` options, as strings or bilingual pairs
- `a` answer index
- `m{l,r}` matching lists
- formula markup

It was verified on generated look-alike fixtures, including a 737 KB, 1,500-question stress bank. To run it on the real file, use the command-line check above, or upload it in the UI. See `TEST_REPORT.md` for what remains to be verified.

## Limitations (summary; details in TEST_REPORT.md)

- Tested only on generated fixtures. That is not proof of compatibility with arbitrary real papers.
- Complex PDF layouts (multi-column with figures between columns, scanned handwriting, rotated pages) may need manual correction. OCR does not reconstruct sub/superscripts.
- Word equations (OMML) are linearised to text with sub/superscripts, not full MathML.
- Matching questions and multiple-select questions are graded strictly; partial credit applies only to matching questions answered pair by pair.
- No authentication or multi-tenancy, and the job queue lives in memory (by design for the demo).
