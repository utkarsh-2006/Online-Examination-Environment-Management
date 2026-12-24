# Final real-document validation — Examination Ingestion Engine

Date: 24 December 2026 · Branch: `betadev` · Tester role: QA (every expected value was read off the printed PDF)

Three real examination papers went through the complete application: upload → processing → review & edit →
configure → generate → student exam → submission. Each was checked twice: through the browser UI
(Exam Ingestion Studio on `localhost:8765`) and through the HTTP API with a load script. Every expected value was then
fixed in automated regression tests (`tests/test_real_documents.py`).

| Document | Paper | Pages | Questions | Marks | Duration |
|---|---|---|---|---|---|
| A | `Science-SQP.pdf` — CBSE Class X Science sample paper (Code 086), sections A Biology / B Chemistry / C Physics | 15 | 39 | 80 | 3 h |
| B | `EC18502.pdf` — Principles of Digital Signal Processing, Q. code 334596 | 3 | 16 | 100 | 3 h |
| C | `OM22001-25211048.pdf` — Statistical Methods for Engineers, Q. code 323580 | 5 | 26 | 100 | 3 h |

The PDFs are **not committed**. To reproduce this report, put them in `logs/validation/pdfs/` (git-ignored) and run:

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_real_documents.py
.venv\Scripts\python.exe scripts\validation\extract.py logs\validation\pdfs\EC18502.pdf logs\validation\EC18502.txt
.venv\Scripts\python.exe scripts\validation\loadtest.py logs\validation\pdfs logs\validation\load.txt 1
```

## Overall result

| | Science-SQP | EC18502 | OM22001 |
|---|---|---|---|
| Before this work | **0 questions** (the whole paper sits in a bordered grid) | **Part B missing** (Q11–15), 30 of 100 marks lost | 26 questions, but wrong instructions, broken table digits, split table |
| After | 39 / 39 questions, 80 / 80 marks | 16 / 16 questions, 100 / 100 marks | 26 / 26 questions, 100 / 100 marks |
| Marks (hard requirement) | **PASS** — A 30 / B 25 / C 25 | **PASS** — 20 / 70 / 10 | **PASS** — 40 / 50 / 10 |
| Verdict | PASS (3 questions flagged for teacher check) | PASS WITH TEACHER REVIEW — 3 equations need correcting | PASS (1 symbol needs teacher check) |

---

## Document A — Science-SQP.pdf (CBSE Class X)

| Check | Expected (from the PDF) | Actual | Result |
|---|---|---|---|
| Question count | 39 | 39 (Q1–Q39, each once, in order) | ✅ PASS |
| Section count | 3 (A Biology, B Chemistry, C Physics) | 3: Section – A (Q1–16), B (Q17–29), C (Q30–39) | ✅ PASS |
| Maximum marks | 80 (A 30, B 25, C 25) | 80 (30 / 25 / 25); every question's marks read from the marks column | ✅ PASS |
| Duration | 3 hours | 180 min | ✅ PASS |
| Metadata | Title "SCIENCE – CODE NO. 086", class X (2026-27), general instructions | Title, level "X (2026-27)", subtitle "SAMPLE QUESTION PAPER*", instructions (i)–(ii) | ✅ PASS |
| Question numbering | 1–39; grid numbers not part of text | 1–39; no grid number or marks left in any question text | ✅ PASS |
| OR alternatives | Q11, 16, 26, 29, 34, 39: "attempt either A or B", counted once | All six are alternatives A/B, marks counted once | ✅ PASS |
| Internal choice inside a case study | Q15, 28, 38: "Attempt either sub-part C or D" | Kept as printed text with **OR**, flagged `nested_choice` for the teacher | ⚠️ Teacher review (structure kept, not guessed) |
| Visually-impaired alternatives | Printed for Q2, 16, 21, 22, 26, 28, 35, 37, 38, 39; must not become questions | None became a question; all 10 kept as teacher-only notes; never in the student paper | ✅ PASS |
| Image associations | 14 pictures | 14 placed (Q2, Q14, Q16 ×2, Q21 ×4, Q22, Q28 ×2, Q35, Q37, Q38), 0 unassigned, 0 duplicated | ✅ PASS |
| Picture options | Q21 options A–D are structural formulae | 4 images captioned "Option A…D"; flagged `picture_options` so the teacher confirms | ✅ PASS (flagged) |
| Tables and equations | Q18 table (chlor-alkali); chemical formulae (C₂H₆O, H₂SO₄, Ca²⁺) | Q18 table 5×4 intact; subscripts / superscripts kept | ✅ PASS |
| Assertion–Reason | Q8, 9, 24, 32 share one options block | Each has assertion, reason and the 4 shared options | ✅ PASS |
| Student rendering | Matches the paper | Checked Q1, Q10, Q16, Q18, Q21 (screenshots below) | ✅ PASS |
| Submission workflow | Submit, auto-mark keyed MCQs, rest to teacher | Q1 key set by the teacher in the editor → 1/1 auto-marked, 79 marks awaiting teacher | ✅ PASS |

## Document B — EC18502.pdf (DSP, Q. code 334596)

| Check | Expected (from the PDF) | Actual | Result |
|---|---|---|---|
| Question count | 16 | 16 (Q1–16) | ✅ PASS (was 11: Part B missing) |
| Section count | 3 (Part A, B, C) | 3, with declared 10 × 2, 5 × 14, 1 × 10 read from the headings | ✅ PASS |
| Maximum marks | 100 = 20 + 70 + 10 | 100 = 20 + 70 + 10; declared and computed agree | ✅ PASS |
| Duration | 3 hours | 180 min | ✅ PASS |
| Metadata | B.E./B.TECH. DEGREE EXAMINATIONS, MAY 2026; Fifth Semester; EC18502; Q. code 334596; Regulation 2018A | All read correctly; "Reg. No." recorded as candidate field only; CO1–CO5 statements kept as header lines | ✅ PASS |
| Question numbering | 1–16; "11.(a)" style | 1–16 | ✅ PASS (fixed) |
| OR alternatives | Q11–15 (a) OR (b), 14 marks each, counted once | All five alternatives a/b, 14 marks each, question = 14 | ✅ PASS |
| Sub-part marks | 12(b) and 14(b) are (i) 7 + (ii) 7 | 14 each, breakdown "7 + 7" recorded; "(7) 2 3" columns removed from the text | ✅ PASS (fixed) |
| CO / RBT | Per question, never in the text | CO1–CO5 / RBT level stored as metadata for all 16; none in question text | ✅ PASS |
| Image associations | No figures | 0 images, 0 unassigned | ✅ PASS |
| Tables and equations | Q2 W₁₆⁴; difference equations; filter specifications | Q2 now `W` with subscript 16 and superscript 4. Q13(a), Q14(a) difference equations readable. **Q12(a), Q13(b), Q14(b) specs** are piecewise / fraction layouts that the PDF's MathType text layer stores as fallback glyphs (`∨`, `¿`) | ⚠️ Teacher review — flagged `equation_unreadable` / `equation_check`, never presented as verified |
| Student rendering | Matches the paper | Matches, except the three flagged equations (screenshot) | ⚠️ Limitation |
| Submission workflow | Submit; all written → teacher | 0/0 auto, 100 marks awaiting teacher | ✅ PASS |

## Document C — OM22001-25211048.pdf (Statistics, Q. code 323580)

| Check | Expected (from the PDF) | Actual | Result |
|---|---|---|---|
| Question count | 26 | 26 (Q1–26) | ✅ PASS |
| Section count | 3 | 3 (20 × 2, 5 × 10, 1 × 10) | ✅ PASS |
| Maximum marks | 100 = 40 + 50 + 10 | 100 = 40 + 50 + 10 | ✅ PASS |
| Duration | 3 hours | 180 min | ✅ PASS |
| Metadata | B.E. / B.TECH. DEGREE EXAMINATIONS, MAY 2026; Sixth Semester; OM22001; 323580; Regulation 2022; no student instructions | All correct; instructions empty (was "Engineering." — the wrapped tail of CO4) | ✅ PASS (fixed) |
| Question numbering | 1–26 | 1–26; Q15 "…for factor A." stays one sentence (no fake option A) | ✅ PASS |
| OR alternatives | Q21–25 (a) OR (b), 10 marks, counted once | All five alternatives, 10 marks each, CO1–CO5 recorded | ✅ PASS |
| Image associations | No figures | 0 images | ✅ PASS |
| Tables | 11 data tables; Q24(a) table continues across a page break | All 11 tables; Q24(a) one table (first row "Mathematics" re-joined across the page); wrapped cells "60-70", "1000", "600" correct (were "60- 70", "100 0", "60 0") | ✅ PASS (fixed) |
| Equations | Q18 X̄ and R̄ | Bars over X and R are drawn lines, not text: read as "X", "R"; flagged `equation_check` | ⚠️ Teacher review |
| Student rendering | Matches the paper | Matches (Q24 tables shown); merged header cell "Salesman" in Q24(b) shows as a plain cell | ✅ PASS (cosmetic) |
| Submission workflow | Submit; written → teacher | 0/0 auto, 100 marks awaiting teacher | ✅ PASS |

---

## Discrepancies and classification

| # | Doc | Item | Classification | Action |
|---|---|---|---|---|
| 1 | A | Whole paper in a bordered number / question / marks grid read as data tables → 0 questions | was **missing** → now auto-correct | Fixed: question-grid detection |
| 2 | A | Q10 lost (its number-only grid row looked like a spanning instruction row) | was **missing** → auto-correct | Fixed |
| 3 | A | Q15, 28, 38 "attempt either sub-part C or D" inside a case study | **needs teacher review** | Kept as printed, flagged `nested_choice` |
| 4 | A | Q21 picture options | **needs teacher review** (confirm) | Images captioned Option A–D, flagged |
| 5 | A | Q5 / Q20 justified text keeps runs of spaces; Q19 bullet glyph "" | cosmetic, auto-correct otherwise | Not changed |
| 6 | B | Part B (Q11–15) missing: "11.(a)" not a question start | was **missing** → auto-correct | Fixed |
| 7 | B | Q2 "W 16 4" lost sub/superscript | was **incorrect** → auto-correct | Fixed (glyph-box position) |
| 8 | B | 12(b), 14(b) marks 7 instead of 14 | was **incorrect** → auto-correct | Fixed (sub-part marks "7 + 7") |
| 9 | B | Q12(a), Q13(b), Q14(b) MathType equations garbled in the PDF text layer | **needs teacher review** | Flagged; teacher corrects in the editor |
| 10 | B | Section title "PART- C (1 x 10 = 10 Ma rks)" | cosmetic — the space is in the PDF's own text | Not changed |
| 11 | C | Instructions = "Engineering." (wrapped CO4) | was **incorrect** → auto-correct | Fixed |
| 12 | C | Table cells "100 0", "60- 70"; Q24(a) table split across pages | was **incorrect** → auto-correct | Fixed |
| 13 | C | Part B had no CO / RBT | was **missing** metadata → auto-correct | Fixed |
| 14 | C | Q18 X̄ / R̄ bars lost (drawn lines) | **needs teacher review** | Flagged `equation_check` |
| 15 | C | Q16 "Why a 2 × 2 Latin square … Explain" typed long answer (2 marks) | cosmetic (type only; marks correct) | Not changed |

Manual corrections made during the browser test: Science Q1 answer key set to A in the editor (the source has
no answer key). This checked the edit → save → re-validate → auto-marking path. No other correction was needed to reach
the totals above.

## Regressions found by this validation and fixed before release

Two problems in the *new* code were caught by the existing test suite and fixed:

- the question-grid detector first also matched the Sample Physics paper's **match-the-following table** and its
  **answer-key table**, which removed the answer key. Grids now need a marks column, and a short
  "Answer / Key" header excludes the table;
- the garbled-equation check fired on short options read side by side ("6 J 12 J 24 J"). Each text is now checked on its own.

The fixture comparison (all generated fixtures and user samples, old backend vs new) shows **no differences**
in titles, marks, sections, question text or parts.

## Timings and resources

Local machine: 4 logical CPUs, one worker (`EXAMFORGE_WORKERS=1`, as on Render). No page needed OCR.

| Document | Processing time | CPU time | Peak RSS (process) | OCR pages |
|---|---|---|---|---|
| Science-SQP (15 pp, 14 images) | 3.5 s | 3.5 s | 98–124 MB | 0 |
| EC18502 (3 pp) | 0.3 s | 0.3 s | 84 MB | 0 |
| OM22001 (5 pp, 11 tables) | 1.0–1.3 s | 1.0 s | 89 MB | 0 |

Concurrency through the API (`scripts/validation/loadtest.py`):

| Scenario | Upload response | All done | Peak RSS | `/api/health` while processing (p50 / max) |
|---|---|---|---|---|
| One at a time | 22 ms | — | 124 MB | 35–127 ms / 0.5–1.0 s |
| Three files in one request | 37 ms | 5.3 s | 132 MB | 189 ms / 1.15 s |
| Three parallel requests | 28–84 ms | 5.9 s | 136 MB | 198 ms / 1.12 s |

- **Blocking:** uploads return at once (the work is queued to a worker thread); the server keeps answering. But
  extraction is CPU-bound Python in the same process, so health checks slow down while it runs (GIL).
- **Generate → student paper → submit** through the API worked for all three. The student paper contained no
  answer, key, explanation or teacher material.
- **Temporary files:** no new files in the system temp directory. Originals are kept on purpose in `uploads/<job>/`,
  apart from generated exam data (`exams/`, `assets/`, `generated/`, `attempts/`). They are not cleaned up
  automatically; on the Render free plan the disk is ephemeral and is wiped at each restart.

### The Render 502

**The cause of the 502 is not established.** None of the three documents comes near any limit locally: peak RSS
137 MB against Render's 512 MB, and no OCR. The most likely cause, still **unconfirmed**, is CPU starvation: the free
plan gives 0.1 CPU. Science needs ~3.5 CPU-seconds, so ~35 s of wall time there. During that time the same process
must answer Render's health checks and the browser's job polling. Locally, health latency already rises to ~1.2 s on 4 cores.
At 0.1 CPU it could exceed the proxy's timeouts. Cold starts of the free instance are a second candidate. Confirming
either needs Render's event and metrics logs from a failing request; those were not available in this validation.

## Screenshots

`docs/validation_screenshots/`:

| File | Shows |
|---|---|
| `science_1_processing.jpg` | Pipeline finished: 39 questions, 0 errors |
| `science_2_editor_after_edit.jpg` | Editor after setting Q1's key: "Saved — validation refreshed", 1/20 keyed |
| `science_3_q10_parts.jpg` | Q10 (the question that used to be lost) with parts A and B, 2 marks |
| `science_4_q16_or_images.jpg` | Q16: either A or B, heart diagram, OR separator |
| `science_5_q18_table.jpg` | Q18 table |
| `science_6_q21_picture_options.jpg` | Q21 picture options A–D |
| `science_7_submitted.jpg` | Submission: 1/1 auto-marked, 79 awaiting teacher |
| `ec18502_1_q2_subscript.png` | Q2 "Compute W₁₆⁴" |
| `ec18502_2_q12_garbled_equation.jpg` | Q12: OR alternatives, and the MathType equation that needs a teacher's correction |
| `om22001_1_q24_tables.jpg` | Q24 (a)/(b) tables, the first one re-joined across the page break |
| `om22001_2_submitted.png` | Submission: 100 marks awaiting teacher |

## Tests

`pytest`: **87 passed, 0 failed** — 58 existing tests (image association and ME18701 included, unchanged) plus 29 new:

- `tests/test_real_documents.py` — 19 tests on the three papers (they skip if the PDFs are absent);
- `tests/test_pdf_layout_regressions.py` — 10 tests on synthetic PDFs: question grid, "11.(a)", wrapped "A.",
  picture-option labels, wrapped table cells, dashed rules.

Build checks: `compileall` clean, `scripts/check_fixtures.ps1` passes. `node --check` could not run (Node.js is not
installed on the test machine); the frontend was not changed.

## Known limitations (not fixed)

1. Equations typeset with an equation editor whose text layer holds fallback glyphs (EC18502 Q12–14) cannot be
   recovered from the text. They are flagged and must be corrected by the teacher; generation does not block on them.
2. Overbars and other drawn math decorations (OM22001 Q18) are lost; flagged.
3. Nested "either C or D" choices inside a question are kept as printed text, not as a structured choice.
4. Merged table header cells are rendered as plain cells.
5. The 502 on Render is not reproduced or explained (see above).
