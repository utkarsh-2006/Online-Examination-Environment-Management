# Extraction accuracy audit and Render 502 investigation

Date: 21 Dec 2026. All results below come from the four attached files, copied unchanged to
`fixtures/user_samples/`:

- `Sample_Physics_Exam.md`
- `Sample_Physics_Exam.pdf`
- `Sample_Physics_Exam.docx`
- `Sample_Physics_Exam_With_Answers.md`

Raw evidence is in `logs/`:

| File | What it holds |
|---|---|
| `audit_*.txt` | Per-file extraction dumps |
| `perf.json` / `stress_run*.txt` | Stress-test measurements |
| `pytest_out.txt` | Test run output |

---

## A. Root cause of the 502

### What the Render dashboard showed (Events and Logs pages, service `exam-ingestion-studio`)

| Time (21 Dec) | Event |
|---|---|
| 4:02 PM | Deploy `bc7fee9` live |
| 5:30 PM | **"Instance failed: Ran out of memory (used over 512MB)"** (instance tznm9) |
| 5:38, 5:39, 5:42, 5:43 PM | **"Exited with status 139"**: SIGSEGV, a native crash, not Python |
| 6:14:13 PM | `POST /api/upload` (your upload, job_2c1d1640bb) on instance twcql |
| 6:14:22 PM | Instance restart, 9 s after the upload |

Each restart in the logs follows an upload.

### Confirmed

1. **The 502 came from Render's proxy, not from the application.**
   - The Python process died while processing the upload, and the browser's status polling hit an instance that was restarting.
   - Job state lived only in memory, so the restarted process no longer knew the job. The UI then showed the raw "502".
2. **The native crash is in PyMuPDF's table finder.**
   - PyMuPDF 2.x's `page.find_tables()` runs an ONNX graph-neural-network layout model by default (`pymupdf_layout`, BoxRFDGNN).
   - On `Sample_Physics_Exam.pdf`, that code path crashed the process with **access violation 0xC0000005**, the Windows equivalent of Linux exit 139, in **2 of 2 runs**.
   - The crash was reproduced by a stress scenario that re-creates the old behaviour (`pdf_sample_OLD`).
   - The new code path was run on the same file in every scenario, including 25 repeats, with 0 crashes.
3. **The same table-finder path also costs a lot of memory.**
   - On a 40-page digital PDF, the old path peaked at **331.7 MB**; the new path peaked at **82.1 MB**.
   - The old path took 25.7 s; the new path takes 6.8 s.
4. **OCR is the other large memory consumer.**
   - Scanned PDFs peak at **338 MB** (1 page) and **416 MB** (4 pages).
   - Two scanned uploads processed concurrently peaked at **567 MB**, which is over the 512 MB limit.

### Hypotheses (not proven)

- **Which upload caused the 5:30 PM out-of-memory event is unknown.** Render's logs do not name the file. The likely candidates are:
  - OCR of a scanned upload;
  - the layout model on a multi-page PDF;
  - two uploads overlapping.

  Any of these, added to the baseline (~72 MB), can approach or exceed 512 MB.
- **That the Linux SIGSEGVs (139) are the same crash as the Windows access violation.**
  - The evidence is the same file, the same code path, and the same kind of native fault.
  - It was not reproduced on Linux, because Docker is not available on this machine.
- Memory was measured as the Windows working set. Linux RSS on Render will differ somewhat.

---

## B. Code changes (all uncommitted)

### Extraction (`backend/app/importers/segmenter.py`, `schema.py`)

- **New block classes:** exam title, metadata, candidate fields, instructions, section headings, questions, options, response areas, answer-key entries, teacher notes and marking notes. Every block is recorded in a content map.
- **Numbered lines are not automatically questions.**
  - A numbered line under an Instructions heading, or in the header, is an instruction.
  - It is treated as a question only with strong evidence: options follow, it has a blank, or it has a marks tag.
  - Ambiguous lines are kept, and a warning is raised; nothing is discarded.
- **Instructions inside a later section** go to that section, not into the previous question.
- **Teacher-only material is set aside:**
  - teacher headings ("TEACHER ANSWER KEY — DO NOT DISPLAY…");
  - answer-key tables (identified by a question column that holds only numbers);
  - marking notes.

  These are stored as `teacher_material` on the exam and never copied into the student paper.
- **Answer-key patterns handled:**

  | Pattern | Example |
  |---|---|
  | A | inline "Correct answer: B" |
  | B | "Expected answer: 5 A" (kept as the model answer) |
  | C | consolidated table |
  | D | separate key section |

  - When both an inline answer and a consolidated key exist, they are cross-checked. Each answer is noted as agreeing, or the wording difference is recorded.
  - If two keys conflict, the answer is marked *uncertain*.
  - If numbering repeats (two papers in one file), the key is flagged rather than guessed.
- **Missing answers** are reported ("none was invented"). Missing model answers for written questions are reported too.
- **New question type `numerical`:**
  - Students give their working and a final answer.
  - The final value is compared with the key within 1%.
  - A wrong value goes to teacher review instead of scoring 0.
- **Marks and declared type** are read from tags such as "[2 marks | Multiple select]" and "Question 6 — 2 marks — Multiple select", and the tag text is removed from the question.
- **PDF-specific fixes:**
  - Ligatures in table cells were garbled ("ful x" instead of "flux"). Cells are now read by their rectangle.
  - A minus sign set in another font moved to the end of the cell ("ε = N × ΔΦ/Δt … sign −"). Cell spans are now ordered by line, then by x.
  - Words hyphenated across lines are re-joined.
  - Answer-space lines ("Answer: ____", "True / False") are no longer read as answers.

### Resources and reliability

| Where | Change |
|---|---|
| `pdf_importer.py`, `resources.py` | `find_tables(use_layout=False)`; tables are only searched for when the page has ruling lines. This removes the crashing ONNX model. |
| | The PDF is closed in a `finally` block, OCR images are released after each page, and memory is garbage-collected after each page. |
| | Page cap: default 80; Render 60. |
| | OCR page cap: default 25; Render 5. Pages beyond the cap are skipped with a warning, not dropped silently. |
| | Memory guard: before each OCR page, the server checks RSS against 80% of its limit (cgroup or `EXAMFORGE_MEMORY_LIMIT_MB`). Over that, the job fails with `memory_limit` instead of the process being killed. |
| | Processing deadline: default 300 s; the job fails with `timeout`. |
| `pipeline.py` | Bounded queue (20), returning 503 "busy". One worker on Render. |
| | Jobs are saved to `jobs/*.json` at every stage. After a restart, a job that was running reports *"interrupted by a server restart"* instead of "not found". |
| | Error codes include `unsupported_type`, `empty_file`, `file_too_large`, `unreadable_document`, `page_limit`, `memory_limit`, `timeout`, `out_of_memory`, `interrupted` and `internal_error`. Users see a message with a reference id, never a traceback. |
| | Phases: Queued → Validating → Extracting text → Running OCR → Identifying questions → Validating → Generating → Completed / Failed. |
| `main.py` | The health check no longer loads the OCR models. It reports memory and limits. |
| `ocr.py` | Optional `EXAMFORGE_OCR_THREADS`. Measured: no memory benefit (337 vs 338 MB), and about 3× slower, so it is **not** enabled. |
| `frontend/app.js` | The UI shows the current phase. If the server is unreachable, it keeps the last state, shows "Waiting for the server…", retries for 3 minutes, and then explains what happened. |
| | Failures show a meaningful title for each error code. |
| | The configuration screen shows institution, academic level, header metadata, and a collapsed "Teacher-only material" panel. |
| | Results show numerical answers correctly (previously "[object Object]") and show the assertion for assertion-reason questions. |
| Deployment | `pymupdf>=2.3,<2.4` is pinned. Limits are set in both `Dockerfile` and `render.yaml`. |

### Tests (`tests/test_user_samples.py`, 18 new; 31 in total, all passing)

The new tests cover:

- metadata, instructions, sections, and the type, marks and answer of each question, for all four files;
- the cross-checking notes;
- that no teacher material reaches the student paper;
- numerical grading;
- a generic numbered-paragraph case;
- two papers in one PDF;
- job status surviving a restart;
- that the ONNX layout model is never used.

The expected 14-question result exists only in the tests. The importers contain nothing specific to these files.

---

## C. Extraction results per file (final code)

| | .md | .pdf | .docx | With_Answers.md |
|---|---|---|---|---|
| Status / time | done 0.12 s | done 0.58 s | done 0.16 s | done 0.11 s |
| Questions | 14 | 14 | 14 | 14 |
| Sum of marks / declared | 21 / 21 | 21 / 21 | 21 / 21 | 21 / 21 |
| Title | Grade 12 Physics — Electricity & Magnetism | same | same | same |
| Subject / level / duration | Physics / Grade 12 / 45 min | same | same | same |
| Instructions (not questions) | 5 | 5 | 5 | 6 |
| Sections | A, B, C, D | A, B, C, D | A, B, C, D | A, B, C, D |
| Candidate fields (not questions) | name, ID | name, ID | name, ID | none in the file |
| Answers extracted / missing / uncertain | 14 / 0 / 0 | 14 / 0 / 0 | 14 / 0 / 0 | 14 / 0 / 0 |
| Validation ok | 14 | 14 | 14 | 14 |
| Teacher material in student paper | none | none | none | none |

Types, identical in all four files:

| Questions | Type |
|---|---|
| Q1–5 | single-answer MCQ |
| Q6 | multiple-select (A, C) |
| Q7 | true/false (True) |
| Q8 | fill in the blank (Coulomb) |
| Q9 | match the following (1→c, 2→b, 3→a, 4→d) |
| Q10 | assertion–reason (B) |
| Q11, Q12, Q14 | numerical (3 A, 5 Ω, 5 μF) |
| Q13 | long answer (model answer kept for the teacher) |

In `With_Answers.md`, all 14 inline answers were cross-checked against the consolidated key:

- 13 agree.
- For Q13, a different wording is recorded.
- The "Expected answer" lines are kept as model answers.

**End-to-end check in the browser** (PDF):

1. Upload, then the editor: 14 questions, 0 missing.
2. Configuration: metadata is filled in, and teacher material sits in a separate panel.
3. Generate, then the student view: the instructions appear on the start page, with no answers and no metadata shown as questions. Numerical questions show Working and Final answer fields.
4. The student-paper JSON was checked for leaks. The only matches for "correct" and "explanation" were student-visible text: an instruction line and an assertion–reason option.
5. Submitting gave the expected grading:
   - Q1 correct;
   - Q11 "3 A": correct, 2/2;
   - Q12 "20 ohm": sent to teacher review with "final value does not match the key";
   - Q13: teacher evaluation.

---

## D. Performance (local, Windows, Python 3.13; peak = peak working set of a separate process)

| Scenario | Input | Result | Peak MB | Wall s |
|---|---|---|---|---|
| Your PDF | 134 KB, 4 pages | 14 Q | 78 | 0.8 |
| Your PDF, **old code** | same | **crash 0xC0000005** (2/2 runs) | — | ~10 |
| 40-page digital PDF | 618 KB | 185 Q | 82 | 6.8 |
| 40-page PDF, **old code** | same | done | **332** | 25.7 |
| Scanned PDF, 1 page (OCR) | 2.1 MB | 4 Q | 338 | 5.8 |
| Scanned PDF, 4 pages (OCR) | 8.2 MB | 14 Q | 416 | 45.9 |
| OCR engine loaded only | — | — | 148 | 1.8 |
| DOCX with tables (×2) | 41 KB + 45 KB | 14 + 10 Q | 85 | 0.4 |
| Markdown samples (×2) | 5 KB + 6 KB | 14 + 14 Q | 74 | 0.3 |
| Ambiguous document (no key) | 0.6 KB | 7 Q, missing answers reported | 73 | 0.1 |
| Corrupted PDF / .txt / binary | — | failed: `unreadable_document` / `unsupported_type` / `invalid_file` | 73 | 0.1 |
| 5 files uploaded together, 1 worker | mixed | all done | 342 | 7.1 |
| Same PDF ×25 (leak check) | — | all done, RSS 72 → 80 MB, flat after the first run | 80 | 11.4 |
| Scanned ×6 (leak check) | — | all done, RSS returns to ~150–170 MB | 397 | 17.0 |
| 3 scanned concurrently, **1 worker** | — | all done | 449 | 195 |
| 3 scanned concurrently, **2 workers** | — | all done, but **567 MB > 512 MB** | 567 | 212 |
| Guard: memory limit 160 MB | scanned 4 p | failed `memory_limit`, clear message | 162 | 3.8 |
| Guard: page limit 30 | 40 p | failed `page_limit` | 74 | 0.03 |
| Guard: OCR page limit 2 | scanned 4 p | done, 2 pages skipped with a warning | 406 | 55.9 |
| Guard: 2 s deadline | scanned 4 p | failed `timeout` at page 2 | 361 | 28.2 |

What this does **not** show:

- **The app is not proven safe under 512 MB on Render in every case.**
  - Digital PDF, DOCX and Markdown stay below about 90 MB.
  - OCR stays about 100 MB under the limit, with one worker.
  - The memory guard checks *between* OCR pages. One very large scanned page could still spike memory within a page.
- **CPU, not memory, is the practical limit for OCR on the free plan.**
  - One OCR page used 10–22 CPU-seconds here.
  - At Render's 0.1–0.15 CPU, a single scanned page can take minutes. That is why `EXAMFORGE_MAX_OCR_PAGES=5` and a 300 s deadline are set on Render.
  - Scanned uploads on the free plan may still end with a clear `timeout` error.
- **The Windows job-object 512 MB caps** (`cap512_*`) did not act as hard limits. They limit committed memory, not the working set, so all those runs finished. They are not evidence about Linux OOM behaviour.

---

## E. Deployment notes

- **Render reads the Dockerfile.** The new limits are set there as `ENV` values, so they apply even if the service was not created from `render.yaml`. `render.yaml` has the same values, plus `EXAMFORGE_MEMORY_LIMIT_MB=512`.
- **The memory limit is otherwise read from the container cgroup.** After deploying, open `/api/health`: `memory.limit_mb` should be 512. If it is `null`, add `EXAMFORGE_MEMORY_LIMIT_MB=512` in the Render dashboard.
- **Not verified locally:** the Linux container build. Docker is not installed on this machine. Watch the first deploy's build log and try one upload of `Sample_Physics_Exam.pdf`.
- **Data on the free plan is still lost** on each restart, sleep or deploy, because the free plan has no disk.
  - This now includes `jobs/*.json`.
  - Within one instance's lifetime, a restart produces an "interrupted" message instead of a 502.
  - Keeping data needs a paid plan with a disk (see `render.yaml`).
- **Pushing to `main` auto-deploys.** The mobile UI changes from the previous task are also uncommitted and would ship in the same push.

---

## F. Verification checklist

- [x] All four attached files → 14 questions, 21 marks, 45 min, Physics, Grade 12, with metadata, instructions and sections stored separately
- [x] Each question has the correct type, marks and associated answer key, in every file
- [x] Numbered instructions, headings, candidate fields, the answer-key table and teacher notes are not counted as questions
- [x] Teacher material is absent from the student-paper payload, in every file
- [x] Missing and uncertain answers are reported, never invented (ambiguous document; two papers in one PDF)
- [x] Editor → configuration → generate → student preview → submit → grading tested in the browser with the PDF
- [x] The crashing native path was reproduced (2/2) and is removed. The new path had 0 crashes in all runs.
- [x] Memory and page limits, OCR page cap, deadline and corrupted/unsupported files all fail gracefully, with codes and no tracebacks
- [x] No memory growth across 25 repeated PDF imports or 6 repeated OCR imports
- [x] Job status survives a process restart
- [x] `pytest`: 31 passed
- [ ] Linux/Docker build and behaviour on Render (needs a deploy)
- [ ] OCR speed on Render's 0.1 CPU (expected to be slow; bounded by the 5-page cap and 300 s deadline)
