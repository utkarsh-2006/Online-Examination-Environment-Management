# Issue register

A short list of known open issues and limitations. The evidence for each is in
[FINAL_REAL_DOCUMENT_VALIDATION.md](FINAL_REAL_DOCUMENT_VALIDATION.md). Update the status here when an issue is
fixed; don't delete the row.

Last updated: 24 December 2026 · Branch `betadev` at the end of the ingestion cycle (`068be9b`)

| ID | Issue | Impact | Status |
|---|---|---|---|
| ING-01 | Render 502 under constrained CPU | Processing may time out or cause slow health checks | Open |
| ING-02 | Complex MathType equations in EC18502 | Some equations require teacher correction or override | Known limitation |
| ING-03 | Advanced mathematical symbols | Hats, arrows and other special notation may not be recovered | Known limitation |
| ING-04 | Nested C-or-D alternatives | Preserved as printed text rather than fully structured choices | Known limitation |
| ING-05 | Merged table headers | Some merged cells are represented as ordinary cells | Known limitation |

## Details

### ING-01 — Render 502 under constrained CPU
- **Recorded:** 2026-12-24 (first seen on the hosted demo, before the validation cycle).
- **Module:** deployment / `backend/app/pipeline.py` (jobs run in the web process).
- **Reproduce / reference:** upload `Science-SQP.pdf` (15 pages, about 3.5 CPU-seconds locally) to the Render free instance.
  - Locally, `/api/health` slows to about 1.2 s while a document is processed, even on 4 cores.
  - Render's free plan gives 0.1 CPU.
  - See the validation report, section "The Render 502".
- **Cause:** not established. The suspects are CPU starvation of the single process and free-instance cold starts. Confirming either needs Render's event and metrics logs from a failing request.
- **Workaround:** retry after the instance has woken up, keep scanned uploads small, or use a paid instance with more CPU.

### ING-02 — Complex MathType equations (EC18502)
- **Recorded:** 2026-12-24.
- **Module:** `backend/app/importers/pdf_importer.py`, `segmenter.py`.
- **Reproduce / reference:** EC18502 Q12(a), Q13(b), Q14(b). The PDF's own text layer stores piecewise and fraction layouts as fallback glyphs (`∨`, `¿`).
- **Workaround:** the content review gate blocks generation until the teacher corrects each question in the editor, or explicitly chooses "Publish as extracted". Leaving the section out of the examination also works.

### ING-03 — Advanced mathematical symbols
- **Recorded:** 2026-12-24.
- **Module:** `pdf_importer.py` (drawn-symbol recovery).
- **Reproduce / reference:** only thin overbars over letters are rebuilt from the page drawing (OM22001 Q18: X̄, X̿, R̄). Hats, vector arrows, radicals and other drawn notation are not.
- **Workaround:** every question set with an equation editor is gated (`equation_check`), so the teacher confirms or fixes it before the examination can be generated.

### ING-04 — Nested C-or-D alternatives
- **Recorded:** 2026-12-24.
- **Module:** `segmenter.py` (part model).
- **Reproduce / reference:** Science-SQP Q15, Q28 and Q38, case studies with "attempt either sub-part C or D". They are kept as printed text with **OR** and flagged `nested_choice`.
- **Workaround:** the teacher checks the wording in the editor. Students see the choice as printed, and the marks are correct.

### ING-05 — Merged table headers
- **Recorded:** 2026-12-24.
- **Module:** `pdf_importer.py` (table extraction).
- **Reproduce / reference:** OM22001 Q24(b): the merged "Salesman" header cell is shown as an ordinary cell.
- **Workaround:** none needed for meaning (the data is intact). It is cosmetic; the teacher can edit the table in the editor.
