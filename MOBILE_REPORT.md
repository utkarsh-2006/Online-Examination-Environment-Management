# Mobile UI/UX optimisation — change & test report

Scope: frontend only (`frontend/`), plus one header line in `backend/app/main.py` (see below).
No parsing, OCR, schema, generation, grading or API contract was changed. No UI framework was added,
no mock data is used, and no branding was reintroduced.

## 1. Audit — problems found before the change (375 × 812)

| Screen | Problem |
|---|---|
| All | Sticky header ~135 px tall (step pills wrapped onto 2–3 rows); buttons 26–35 px tall; 11.5 px labels; inputs < 16 px (iOS zooms on focus) |
| Upload | Page 586 px wide (recent-imports table); 78 overflowing elements, 51 undersized tap targets; drag-and-drop wording on a touch device |
| Processing / Summary | Page 418 px wide: stage rows used a fixed 210 px label column, stats a fixed 5-column grid |
| Editor | **Critical:** the sticky statistics sidebar (`max-height` + `overflow:auto`) slid over the question list while scrolling; save bar wrapped to ~85 px; crowded question header; cramped option/match editing rows |
| Configuration | 35 px inputs; Generate button only at the very bottom of a long form |
| Student exam | **Critical:** ~190 px header squeezed the question pane so answer options were hidden; palette was a long block under the question; start-screen stats overflowed (418 px); 27 px language buttons |
| Results | 4-column result rows (50 / 1fr / 130 / 80 px) unreadable at phone width |

## 2. What changed (by component)

**`frontend/index.html`**: viewport `viewport-fit=cover` (safe areas) and `interactive-widget=resizes-content` (keyboard), `theme-color`.

**`frontend/app.js`** (markup hooks only; behaviour unchanged unless noted)
- *Stepper*: steps are real links; the active step scrolls into view in the horizontal strip.
- *Upload*: dropzone is keyboard-operable (Enter/Space); phone wording "Add question papers" + a primary **Choose files** button; file rows wrap long names; "Process N documents" label; recent imports get table semantics + classes so they collapse to cards.
- *Processing*: class hooks for the stats grid and actions (`sg-5`, `job-actions`).
- *Editor*: secondary sidebar panels (types / answer-key status / extraction notes) wrapped in a `<details>` that is open on wide screens and collapsed on phones/tablets; new sticky **question strip** (`.qstrip`, phones) with status-coloured chips that jump to each card on the current page (pagination kept); question actions grouped (`.qactions`) with aria-labels; short save-bar labels ("Save", "Configure →").
- *Configuration*: Generate action shared by the panel button and a sticky phone **generate bar** that shows the ready-question count.
- *Student exam*: compact header (title/meta ellipsis, short "Exit", timer always visible, `role=timer`); a full-width language switch above the question on compact screens (both switches stay in sync); sticky bottom bar **‹ Previous · [n / total, answered count] · Next ›** with a thin progress line; the counter opens the question palette as a **bottom-sheet drawer** (backdrop, Close, choosing a question closes it and scrolls to top); Mark/Clear moved under the answers on compact screens; match answers stack; palette buttons have aria-labels/`aria-current`.
- *Submit confirmation*: now lists unanswered and marked questions as tap-to-jump buttons, focuses "Keep working", closes on Esc/backdrop, `role=dialog`. Shown as a bottom sheet on phones.
- *Results*: class hooks so rows become a "#  status  marks / question body" card on compact screens.
- *Router fix*: leaving the exam by any route (e.g. the phone's Back button) now removes the full-screen exam overlay — previously it stayed on top of the next page.

**`frontend/styles.css`** — one appended responsive section (existing desktop rules untouched except `.step{text-decoration:none}` and `.stepper{position:relative}`):
- helpers `.mob-only/.desk-only` (720 px) and `.exam-mob/.exam-desk` (≤900 px wide or ≤500 px tall); `sg-2…sg-5` grids; `min-width:0` on grid children; `overflow-wrap` for filenames/sources.
- ≤1000 px: editor sidebar is static (fixes the overlap); 4-column stats on tablets.
- ≤900 px: tables and display MathML scroll inside their own box; images max-width 100 %.
- Compact exam layout (column flex; sticky header and footer; footer at the bottom even for short questions; safe-area padding; 52 px answer choices; drawer).
- ≤720 px or `pointer:coarse`: 44 px minimum for buttons, selects, inputs, step pills, palette items, summaries; 20–26 px radios/checkboxes.
- ≤720 px: 16 px form fields, ≥12 px labels, header scrolls away with a horizontally scrollable step strip, recent-imports cards, 2-column stage rows, filter grid, compact save bar, sticky generate bar, bottom-sheet modal, toast above bottom bars; `:focus-visible` outlines for keyboard users; reduced-motion respected.

**`backend/app/main.py`**: `.css` added to the existing no-store cache rule for `.js`/`.html`, so browsers never pair a cached old stylesheet with the new script after a deploy (found during testing).

## 3. Test results

Automated audit run in the browser on every screen (upload, processing, editor ×2 exams, configuration, summary, running exam, submitted results): horizontal overflow, interactive elements under 44 px, text under 12 px.

| Viewport | Page overflow | Tap targets < 44 px | Exam bottom bar at viewport bottom |
|---|---|---|---|
| 320 × 640 | 0 on all screens | 0 | yes |
| 360 × 740 | 0 | 0 | yes |
| 375 × 812 | 0 | 0 | yes |
| 390 × 844 | 0 | 0 | yes |
| 430 × 932 | 0 | 0 | yes |
| 768 × 1024 (tablet) | 0 | n/a | yes |
| 812 × 375 (landscape) | 0 | n/a | yes (compact layout) |
| 1024 × 768 (desktop) | 0 | n/a | desktop layout, no phone-only elements visible |
| 1440 × 900 (desktop) | 0 | n/a | desktop layout, no phone-only elements visible |

Functional regression (performed on the phone viewport unless stated):

| # | Flow | Result |
|---|---|---|
| 1–2 | Upload, multi-upload | ✔ DOCX + PDF added, listed, "Process 2 documents" |
| 3–4 | Processing, extraction | ✔ both jobs ran all stages (DOCX: 10 questions, answers 6/3 missing/1 uncertain) |
| 5 | Bilingual | ✔ English / Tamil / Both in editor and exam; switches stay in sync |
| 6–7 | Editing, answer-key correction | ✔ changed the key to B on the phone, saved → API returned B / `teacher_confirmed`; fixture then restored to its original key |
| 8 | Marks | field present and editable in the phone edit form; saved through the same save call as #7 (not separately changed) |
| 9–10 | Configuration, generation | ✔ generated from the sticky phone bar → new paper opened |
| 11–12 | Navigation, answer selection | ✔ Prev/Next, palette drawer jump, selection updates counter and progress |
| 13 | Timer | ✔ counts down, visible in the header at all sizes |
| 14–15 | Submission, auto-evaluation | ✔ confirmation sheet → submitted; 2/12 auto-marked, correct/incorrect per question |
| 16 | Manual evaluation workflow | ✔ subjective / key-less questions reported as "marks awaiting teacher evaluation" (7) and per question |
| — | Desktop regression | ✔ editor sidebar, filters, exam palette and header unchanged at 1024 / 1440 |
| — | Backend tests | ✔ `pytest`: 13 passed |

Not covered: a real iOS/Android device (tests used Chromium device emulation with touch), and the on-screen keyboard's behaviour.

## 4. Screenshots (`docs/mobile/`)

01 upload · 02 two files selected · 03 processing · 04 editor top (collapsed secondary panels) · 05 editor question strip + bilingual match · 06 editor edit form · 07 configuration with generate bar · 08 exam start · 09 question with subscripts · 10 bilingual "Both" · 11 palette drawer · 12 submit confirmation · 13 results · 14 match question at 320 px · 15 tablet 768 · 16 landscape · 17–18 desktop 1440 regression.

## 5. Noted, out of scope

Some benchmark questions show raw notation from the source bank (e.g. `{PCl5}`, `H3O^+^`). That is an extraction issue in the HTML importer, not a layout issue, and was left unchanged per the brief.
