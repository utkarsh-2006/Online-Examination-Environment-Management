# Student Behaviour Monitoring & Examination Lockdown: implementation plan

Status: **proposal for review**. Nothing here is implemented. Date: 24 December 2026.

The goal is an examination environment that enforces the rules, records what happens during an attempt, and helps the
teacher review suspicious behaviour fairly. The plan is built on the code as it is today (section 1). It keeps the
working ingestion → review → generate → grade path as it is.

---

## 1. Current architecture assessment

What exists today. Each finding was checked against the code.

| Area | Today | Where | Consequence for monitoring |
|---|---|---|---|
| Teacher authentication | **None.** Every API is open to anyone with the URL | `backend/app/main.py` | Violation logs could not be protected. An identity model is a prerequisite |
| Student authentication | **None.** A student is whoever opens `#/paper/{paper_id}` | `frontend/app.js` `viewPaper` | No candidate identity to attach events to |
| Examination session ("sitting") | **None.** `generate()` freezes a draft into a *paper* (questions + separate answer key). There is no scheduled sitting, window, roster or access code | `backend/app/generator.py` | Need a "sitting" between paper and attempt |
| Student runtime | Single-page view: start screen → questions → palette → submit. It is labelled **"Preview mode — the controlled examination environment is not part of this demo"** | `app.js` `viewPaper`, `runExam` | Reuse the rendering; add a real attempt mode beside the preview |
| Attempt state | **Client only.** `sessionStorage["exam-state-{paper}"]` holds the start time, current question and responses. Clearing it (or a new tab) gives a fresh attempt; "Retake preview" deletes it | `app.js` lines ~1114–1116 | A refresh keeps state, but a cleared tab resets everything. History must move to the server |
| Timer | Client clock: `S.started + duration`. Auto-submit when it reaches zero | `app.js` `runExam` | Must be server-authoritative |
| Autosave | Only to `sessionStorage`. **Nothing reaches the server before submit** | `app.js` `setResp` | A lost browser loses the answers; the server can't see progress |
| Submission | `POST /api/papers/{id}/submit` with `responses`, plus **client-supplied** `started_at` and `time_taken_s`. Graded on the server against the stored key; saved as `attempts/att_*.json` | `main.py` `submit`, `generator.grade` | The client's times are trusted. Submission is not tied to any attempt or session |
| Persistence | JSON files under `EXAMFORGE_DATA` (`uploads/`, `assets/`, `exams/`, `generated/`, `attempts/`), one global write lock, atomic replace for exams only | `backend/app/storage.py` | Fine for drafts. Not fit for an append-only event log under concurrent writes. **On Render free, the disk is wiped at every restart, sleep and deploy** (`render.yaml`) |
| Database | None | — | A database must be introduced (section 3) |
| Process model | One uvicorn process. Ingestion jobs run in in-process worker threads (`EXAMFORGE_WORKERS=1`). Free plan: 0.1 CPU, sleeps after 15 idle minutes | `Dockerfile`, `render.yaml`, `pipeline.py` | Live exams can't share a starved process with OCR jobs (see ING-01). Sleep and cold start mid-exam is unacceptable |
| Frontend | Vanilla JS single-page app, **no build step**, no libraries; strict CSP (`script-src 'self'`) | `frontend/`, `main.py` CSP | New code goes in new static files (`monitor.js`, …). The CSP already blocks injected scripts |
| Security headers | CSP, `nosniff`, `no-referrer`, `no-store` on API | `main.py` middleware | Keep; add `Permissions-Policy` for fullscreen and keyboard lock |

**Summary.** The question-paper side is mature. The examination-runtime side is a preview: it has no identities, no
server-side attempt and no persistence that survives a restart. Monitoring that the server can trust can't be added
on top of a client-only attempt. So the first milestones build that missing foundation **once**, and reuse the
existing paper rendering and grading (`generator.grade`) instead of rewriting them.

### Integration points (no duplication)

- **Reuse:** the paper format and `GET /api/papers/{id}` content, the answer-key separation, `generator.grade()`,
  the question rendering (`runExam` draw/palette), `richNode` sanitising, the `api()` client and its error handling,
  and `toast()`.
- **Extend:**
  - `ExamSettings` gains nothing. Policy belongs to the *sitting*, not the draft.
  - `grade()` gets an attempt-bound wrapper that uses server times and server-held responses.
- **Leave alone:** ingestion, the review editor, the content review gate, and generation. The teacher's
  **preview** keeps working without monitoring, clearly labelled as a preview.

---

## 2. Proposed module architecture

```
                 ┌────────────── Student browser ──────────────┐
                 │ exam runtime (existing rendering)            │
                 │  + lockdown.js  fullscreen / restrictions    │
                 │  + monitor.js   event capture → outbox queue │──┐ batched events + heartbeat (HTTPS)
                 │  + autosave     answers → server (debounced) │  │ sendBeacon on pagehide
                 └──────────────────────────────────────────────┘  │
                                                                    ▼
┌──────────────────────────── FastAPI (backend/app) ─────────────────────────────┐
│ auth.py        teacher accounts, session cookies, candidate access codes       │
│ sittings.py    sitting = paper + window + roster + policy                       │
│ attempts.py    attempt state machine, server clock, single active client        │
│ monitoring.py  event ingestion: validate, de-duplicate, order, hash-chain       │
│ policy.py      pure rules engine: events → warnings / flags / proposed actions  │
│ liveness.py    heartbeat gaps → server-observed disconnects (not client claims) │
│ review.py      teacher timeline, notes, decisions, audit of teacher actions     │
│ db.py          SQLite (WAL) repository; Postgres-compatible SQL                 │
└──────────────────────────────────────────────────────────────────────────────┘
                                                                    ▲
                 ┌────────────── Teacher browser ───────────────┐   │ polling (5 s); SSE later
                 │ live sitting dashboard, student timeline,     │──┘
                 │ review decisions                              │
                 └──────────────────────────────────────────────┘
```

Principles:
1. **The server is authoritative** for identity, time, attempt state, answers, warning level and outcomes. The browser
   *reports observations*. The server *decides*.
2. **The most trustworthy signals are the ones the server observes itself:**
   - missing heartbeats;
   - a second client taking over an attempt;
   - gaps in event sequence numbers;
   - submissions after the deadline.

   Client events are useful, but they can be suppressed or forged.
3. **Monitoring records and escalates; people decide.** Automatic outcomes are reversible and need institution
   opt-in.
4. **No new heavy dependencies:**
   - SQLite comes from the standard library;
   - password hashing uses the standard library's `hashlib.scrypt`;
   - the frontend stays dependency-free.

---

## 3. Database schema changes

Introduce `backend/app/db.py` with SQLite in WAL mode, accessed through small repository functions. The SQL is
written to port to Postgres later. Existing JSON storage stays for drafts, papers and assets; attempts move into the
database. Times are stored as UTC ISO-8601 from the **server clock**, plus a monotonic per-attempt sequence.

| Table | Key columns | Notes |
|---|---|---|
| `teachers` | `id`, `email`, `name`, `password_hash` (scrypt), `role` (`teacher`/`admin`), `created_at` | Minimal accounts. SSO later |
| `sittings` | `id`, `paper_id`, `owner_teacher_id`, `title`, `opens_at`, `closes_at`, `duration_s`, `access_code_hash`, `policy_json`, `policy_version`, `status` (`draft`/`open`/`closed`), `retention_days` | One paper can have several sittings |
| `candidates` | `id`, `sitting_id`, `display_name`, `roll_no`, `candidate_code_hash`, `accommodations_json` (extra time, fullscreen exemption, …) | Roster: CSV import or manual entry. No student accounts needed for v1 |
| `attempts` | `id`, `sitting_id`, `candidate_id` (UNIQUE per sitting unless re-sit allowed), `state`, `token_hash`, `active_instance_id`, `rules_ack_at`, `started_at`, `deadline_at`, `last_seen_at`, `submitted_at`, `submit_reason` (`student`/`time`/`policy`/`teacher`), `warning_level`, `flagged` | The server-side attempt that replaces `sessionStorage` as the source of truth |
| `attempt_answers` | `attempt_id`, `question_id`, `response_json`, `revision`, `saved_at` | Upsert with a revision check (stale writes rejected). Feeds `grade()` at submit |
| `monitor_events` | `id`, `attempt_id`, `instance_id`, `client_seq`, `type`, `client_ts`, `server_ts`, `duration_ms`, `details_json` (small, schema-checked), `source` (`client`/`server`), `prev_hash`, `hash` | **Append-only.** UNIQUE (`attempt_id`, `instance_id`, `client_seq`) for de-duplication. Each row hashes the previous row of that attempt, so later tampering with stored rows is detectable |
| `policy_outcomes` | `id`, `attempt_id`, `rule_id`, `level`, `action` (`warn`/`strong_warn`/`flag`/`propose_terminate`/`terminate`), `trigger_event_ids`, `created_at`, `acknowledged_at` | What the engine decided, and when the student saw it |
| `reviews` | `id`, `attempt_id`, `teacher_id`, `decision` (`no_issue`/`concern`/`misconduct_referred`/`allow_resume`/`extend_time`/`terminate`), `note`, `created_at` | Human decisions. Never overwritten |
| `audit_log` | `id`, `actor`, `action`, `target`, `at`, `details_json` | Teacher views and decisions, policy changes, exports |

Migration: a `schema_version` table and plain SQL migration files run at startup. Existing `attempts/*.json` from the
preview stay readable for the summary pages. New monitored attempts live only in the database.

---

## 4. Backend API requirements

All new endpoints are under `/api`. Teacher endpoints need a teacher session cookie (`HttpOnly`, `Secure`,
`SameSite=Strict`). Attempt endpoints need the attempt token (`Authorization: Bearer`). The token is issued once at
join and kept in `sessionStorage`, plus a same-site cookie as a fallback for `sendBeacon`. Every request body is
size-limited and schema-validated (pydantic).

**Teacher**
- `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`
- `POST /api/sittings` (from a generated `paper_id`), `GET/PUT /api/sittings/{id}` (window, duration, policy, retention)
- `POST /api/sittings/{id}/candidates` (CSV or list): the response returns candidate codes **once**
- `POST /api/sittings/{id}/open`, `POST /api/sittings/{id}/close`
- `GET /api/sittings/{id}/live`: one row per candidate (state, last seen, warning level, counts by type,
  submitted). Polled every 5 s; an `ETag` keeps unchanged polls cheap
- `GET /api/attempts/{id}/timeline`: events, outcomes, answer-save activity and reviews, in server order
- `POST /api/attempts/{id}/review`; also `…/allow-resume`, `…/extend`, `…/terminate`, all audited
- `GET /api/sittings/{id}/export` (CSV or JSON), audited

**Student / attempt**
- `POST /api/join` `{access_code, candidate_code}` → `{attempt_id, token, sitting summary, rules, policy summary}`.
  Rate-limited. Joining again with the same candidate returns the **same** attempt and a fresh `instance_id`. The
  previous instance is invalidated, and the takeover is logged as a server event.
- `POST /api/attempts/{id}/acknowledge-rules`: records the student's acknowledgement of the monitoring notice
- `POST /api/attempts/{id}/start`: the server sets `started_at` and `deadline_at` (window, duration,
  accommodations). Allowed only after acknowledgement. The client confirms that fullscreen was entered (or that the
  candidate is exempt)
- `GET /api/attempts/{id}/state`: resume point (server time, deadline, current answers, warning level, pending
  warnings). Called on every load, so **a refresh restores state from the server instead of resetting it**, and the
  reload itself is logged
- `PUT /api/attempts/{id}/answers` `{question_id, response, base_revision}`: debounced autosave; idempotent
- `POST /api/attempts/{id}/events` `{instance_id, events:[{seq, type, client_ts, duration_ms, details}]}`: batched
  (up to 50 per request). The response gives the current warning level, warnings to show, and the server time (for
  the timer)
- `POST /api/attempts/{id}/heartbeat`: about every 15 s (it piggy-backs on event posts when there is traffic)
- `POST /api/attempts/{id}/submit`: the server uses **its own clock** and the **server-held answers** (merged with
  any final payload within a small grace window), calls `grade()`, and closes the attempt. Late submissions are
  accepted but marked

Server-side rules on every attempt call:
- the attempt must be `active`;
- the instance must be the active one; otherwise the call is rejected with 409 and an `instance_replaced` event is logged;
- the request must arrive before the deadline plus grace;
- the per-attempt rate limit must not be exceeded.

---

## 5. Frontend components

Separate files, no build step, loaded only on the student exam route. The CSP is unchanged (`script-src 'self'`).

| File | Responsibility |
|---|---|
| `frontend/exam-session.js` | Join screen (access code + candidate code), the rules and monitoring notice, the acknowledgement checkbox, the fullscreen gate, resume after a refresh, the server-driven timer |
| `frontend/monitor.js` | Captures events, pairs start and end into durations, assigns `seq`, keeps an **outbox** (memory + `localStorage`) for offline periods, sends batches every 5 s, sends a heartbeat, and calls `sendBeacon` on `pagehide` |
| `frontend/lockdown.js` | Fullscreen request and re-entry prompt; copy/cut/paste, context-menu, print and selected-shortcut handlers; `beforeunload` prompt; optional Keyboard Lock (Chromium) |
| `frontend/warnings.js` | Modal warnings driven by the server's policy outcomes (level 1, 2, flagged, terminated), with the student's acknowledgement sent back |
| `app.js` | Refactor `viewPaper/runExam` so the same renderer serves **preview** (as today) and **monitored attempt**, through an adapter: `responses` → server autosave instead of `sessionStorage` |
| Teacher views in `app.js` | `#/sittings` (list, create from a generated paper), `#/sitting/{id}` (settings, policy, roster), `#/sitting/{id}/live` (dashboard), `#/attempt/{id}` (timeline and review) |

Event capture (browser APIs):
- `fullscreenchange`: exit and re-entry, with duration.
- `visibilitychange`: hidden and visible, with duration.
- `window` `blur` and `focus`: focus loss, with duration. A blur shorter than the grace period is ignored on the client and recorded as low severity on the server.
- `copy` / `cut` / `paste` / `contextmenu`: blocked and recorded. **Only the event type is recorded, never the content.**
- `keydown` for selected shortcuts (Ctrl/Cmd + C, V, X, P, S, A, F12, Ctrl+Shift+I/J/C, PrintScreen where it is delivered): blocked if possible, and recorded.
- `beforeprint`.
- `online` / `offline`.
- `pagehide` / `pageshow` (navigation and reload).
- `resize`: record only, low confidence.
- `screen.isExtended` (Chromium): a second display is connected; record at start and on change.

---

## 6. Student examination lifecycle

```
join ──► rules & monitoring notice ──► acknowledge ──► enter fullscreen ──► start (server sets deadline)
                                                                         │
            ┌────────────────────────────────────────────────────────────┘
            ▼
         ACTIVE ◄──────────── resume (refresh, reconnect, same candidate code) ───────┐
          │  answer → autosave (debounced 1–2 s, revisioned)                           │
          │  navigate questions (logged as low-volume "question_view" only if enabled) │
          │  events → batch → server → policy → warning modal                          │
          │  network lost → outbox buffers; timer continues from server deadline ──────┘
          │
          ├─► student submits ─────────────────► SUBMITTED (graded; result per settings)
          ├─► deadline reached (server) ───────► SUBMITTED (submit_reason = time)
          ├─► policy "terminate" (only if the institution enabled it) ─► LOCKED → SUBMITTED, flagged for review
          └─► teacher terminate / allow-resume / extend (audited)
```

- **Login:** the access code identifies the sitting and the candidate code identifies the student. This needs no
  passwords for students in v1. Institutions with SSO come later.
- **Rules screen:**
  - plain-language list of what is monitored and what isn't (no camera, microphone, screen recording or clipboard content);
  - the warning levels and the possible outcomes;
  - who sees the data and for how long.

  The acknowledgement is stored.
- **Fullscreen entry:** needs a user click (a browser requirement). Start is refused until fullscreen is entered,
  unless the candidate is exempt (accessibility, or a device without fullscreen support such as iPhone Safari). The
  exemption is recorded as such, not as a violation.
- **Refresh:** state comes back from `GET …/state`. Warning level, counts and history are server-side, so a refresh,
  a new tab or clearing storage **cannot reset them**. The reload is itself an event, and the outbox flushes on load.
- **Autosave:** each answer is saved to the server within about 2 s of the last change. The palette shows
  saved / saving / offline per question.
- **Disconnection:** the client keeps working from the server deadline it last received. The outbox persists
  events and unsaved answers in `localStorage`. The server marks the attempt *disconnected* after two missed
  heartbeats (about 30 s) and records a server event with the gap. This record exists even if the client never
  reports anything.
- **Reconnection:**
  - the outbox flushes in sequence;
  - the server accepts events with their `client_ts`, but orders and judges them by `server_ts` and sequence;
  - offline time is shown to the teacher as its own category, **not** as tab switching.
- **Warnings:** server outcomes are shown as blocking modals that need acknowledgement. The acknowledgement time is
  recorded.
- **Submission:**
  - student submit, or server time-out;
  - answers come from the server copy;
  - grading uses the existing `grade()`;
  - results are shown per sitting settings;
  - the outbox is flushed first, with a short wait.
- **Automatic termination:** off by default. If an institution enables it:
  - it triggers only on a configured critical pattern, never on one event;
  - it locks and submits what the student has, marked `policy`, and flags the attempt for review;
  - a teacher can reverse it with **allow resume**.

---

## 7. Teacher monitoring dashboard

`#/sitting/{id}/live`:
- **Header:** sitting title, window, time remaining, and counts for not started / active / disconnected / submitted
  / flagged.
- **One row per candidate:**
  - name / roll number and state chip (active / disconnected for N s / submitted / locked);
  - progress (answered / total) and last seen;
  - warning level;
  - counts: fullscreen exits, tab switches, focus losses, blocked actions, offline periods, instance takeovers;
  - total time away (the sum of durations), which says more than counts alone.
- **Filters and sorting:** flagged first, by warning level, by time away, by state.
- **Row → `#/attempt/{id}`:**
  - a **timeline**: events on a time axis with durations, policy outcomes, warnings and their acknowledgement,
    answer saves, reconnects and teacher actions;
  - integrity markers: sequence gaps, hash-chain check result, clock skew, and instance changes;
  - review panel: decision + note, plus actions (allow resume, extend time, terminate). Every action is audited.
- **Updates:** polled every 5 s with ETag. Server-Sent Events are an optimisation for later. WebSockets are not
  needed.
- **Export:** CSV of per-candidate summaries, plus JSON of a full attempt for appeals.

---

## 8. Violation policy engine

A **pure, deterministic** function in `policy.py`: `(policy, ordered events, prior outcomes) → new outcomes`. It is
run on the server for each new batch and each server-observed event. The policy is JSON stored per sitting with a
version. Each outcome records the policy version that produced it.

Rule model:
```json
{
  "grace": {"ignore_focus_loss_under_ms": 2000, "ignore_first_seconds": 20, "ignore_while_offline": true},
  "rules": [
    {"id": "away-1", "events": ["visibility_hidden", "fullscreen_exit", "window_blur"], "count": 1,  "action": "warn"},
    {"id": "away-2", "events": ["visibility_hidden", "fullscreen_exit", "window_blur"], "count": 2,  "action": "strong_warn"},
    {"id": "away-3", "events": ["visibility_hidden", "fullscreen_exit", "window_blur"], "count": 4,  "action": "flag"},
    {"id": "away-long", "events": ["visibility_hidden"], "total_duration_s": 60, "action": "flag"},
    {"id": "takeover", "events": ["instance_replaced"], "count": 2, "action": "flag"},
    {"id": "critical", "events": ["visibility_hidden"], "count": 8, "action": "propose_terminate"}
  ],
  "auto_terminate": false
}
```

These are defaults for teachers to edit, not universal rules. Design rules:
- **No single browser event ever disqualifies.** The most a single event can produce is a warning.
- **Proposed, not automatic.** `propose_terminate` puts the attempt in the teacher's queue. It becomes `terminate`
  only if the sitting has `auto_terminate: true` (an institution decision), and even then a teacher can reverse it.
- **False positives handled explicitly:**
  - very short blurs (notifications, OS dialogs, password managers) fall under the grace thresholds;
  - offline periods are their own category, never a "tab switch";
  - focus changes at start-up (the fullscreen prompt) are ignored;
  - repeats within a few seconds are de-bounced into one incident with a duration;
  - accommodations (screen readers, magnifiers, on-screen keyboards that take focus) can exempt a candidate from
    focus and fullscreen rules, and that is recorded.
- **Explainable:** every outcome lists the event IDs that triggered it, so the teacher sees why.
- **Testable:** pure function, table-driven tests, and replay of a recorded attempt against a changed policy.

---

## 9. Security and privacy considerations

**Don't trust the browser.** Any student can open developer tools, block requests, replay or forge events, or run a
modified page. The design assumes this:
- **Server-authoritative state:** time, deadline, attempt state, answers, warning level, outcomes.
- **Signals the server can trust:** heartbeat gaps; a second instance or device taking over; sequence gaps; late
  submissions; a rate of events that is impossible for a human. Client-reported events count as *evidence*, not proof.
- **Session identifiers:**
  - an opaque random attempt token (256-bit; only its hash is stored);
  - an `instance_id` per page load, with **one active instance per attempt**;
  - teacher sessions are separate `HttpOnly` cookies;
  - CSRF protection comes from `SameSite=Strict` plus a header token on teacher mutations.
- **Timestamps:**
  - `server_ts` is authoritative;
  - `client_ts` is kept only to order events inside an offline batch;
  - clock skew is measured on every heartbeat and shown when it is large;
  - the timer is computed from the server's `deadline_at` minus a skew estimate.
- **Duplicates:** UNIQUE (`attempt`, `instance`, `seq`) makes retries idempotent; a missing `seq` range is flagged as
  an integrity gap.
- **Tamper evidence for stored logs:**
  - a per-attempt hash chain;
  - teacher reviews and audit rows are append-only;
  - an export includes the chain so it can be verified later.

  This protects the record after it is written. It can't make the client's claims true.
- **Abuse limits:** payload size caps, at most 50 events per batch, per-attempt rate limits, schema-checked
  `details`, and no free text from the client shown unescaped (existing `richNode` / text-only rendering).
- **Data minimisation:** event types, durations and timestamps only. No keystrokes, no clipboard or page content,
  no camera, microphone or screen capture in the browser milestones. The IP address, if stored at all, is truncated
  and retained only briefly.
- **Retention:** per sitting (default: 90 days after results are released, then delete events and keep only the
  summary and teacher decisions). A deletion job runs daily. Deletion is audited.
- **Access control:**
  - a teacher sees only sittings they own or were added to;
  - admins see their institution;
  - every timeline view and export is audited;
  - students can be shown their own record after the sitting, which is useful for appeals.
- **Transparency:** the rules screen tells the student exactly what is collected, why, who sees it and for how long,
  before the exam starts. The acknowledgement is stored. Data-protection law applies to the institution (for Indian
  institutions, for example, the Digital Personal Data Protection Act 2023). Legal review of the notice wording is
  a dependency, not something this plan settles.

---

## 10. Browser limitations (what a normal website can and cannot do)

| Control | Web platform | Reality |
|---|---|---|
| Fullscreen | Fullscreen API | Needs a user gesture to enter. **The user can always leave** (Esc, F11, OS gestures). The page can only *detect* the exit and ask to re-enter. Not available for page content on iPhone Safari |
| Escape key | Keyboard Lock API (`navigator.keyboard.lock`) | Chromium only, only in fullscreen the page requested. Esc then needs a long press to exit. Some, but not all, OS shortcuts can be captured, varying by OS. Ctrl+Alt+Del and similar are never capturable |
| Tab / app switching | Page Visibility, `blur`/`focus` | **Detectable, not preventable.** A second monitor, a window beside the browser, a phone, or a second device produce *no* event at all. `screen.isExtended` (Chromium) can say that a second display is attached |
| Copy / paste / right-click | `copy`, `paste`, `contextmenu` events | Blocked inside the page. OS clipboard tools, typing, and other devices are unaffected |
| Shortcuts | `keydown` + `preventDefault` | Works for ordinary combinations. Browser-reserved ones (new tab, close tab, new window, quit) are **not delivered** to pages, except partly under Keyboard Lock |
| Leaving the page | `beforeunload` | Only a generic browser prompt, after user interaction. Cannot stop closing, killing the browser or shutting down |
| Developer tools | — | No reliable detection. The size heuristics have many false positives; record only, never act on them |
| **OS screenshots** | — | **Cannot be prevented or reliably detected.** PrintScreen may reach the page on some platforms, *after* the capture. Snipping tools, OS shortcuts and mobile screenshots are invisible to the page |
| **Screen recording / remote desktop** | — | **Cannot be prevented or detected** from a page |
| **Camera photography / another device** | — | **Impossible** for any software on the exam device to prevent |
| DRM-protected video | Encrypted Media Extensions | Hardware-protected *video* can appear black in some captures. Rendering questions as protected video is fragile and platform-dependent, breaks accessibility, and does nothing against cameras. **Not recommended** |
| Virtual machines, second browser profiles | — | Not detectable reliably |

Browser-side **deterrence** that does help:
- a visible, per-candidate **watermark** (name / roll number / attempt ID) over the questions, which makes leaked
  screenshots traceable;
- `user-select: none` on question text;
- randomised question and option order (already supported in generation);
- one active session per candidate;
- short sitting windows;
- clear, enforced consequences that teachers review.

These raise the cost of cheating and create accountability. They are **not** lockdown.

### Is a dedicated lockdown application necessary?

**For real screenshot and screen-capture restriction and OS-level lockdown, yes.** No web page can do it. Options,
in order of effort:

1. **Integrate an existing lockdown browser** (recommended first). For example, Safe Exam Browser is open source and
   available for Windows, macOS and iPadOS. It runs the exam in a kiosk-mode browser that blocks task switching,
   other applications and many capture tools, and it adds request headers the server can verify (Config Key /
   Browser Exam Key hashes). The integration is mostly server-side: issue a configuration and verify the headers.
   It doesn't need a desktop codebase of our own.
2. **A custom desktop client** (for example Electron or Tauri). It could use OS window-capture exclusion (Windows
   `SetWindowDisplayAffinity`; macOS window sharing settings, whose effectiveness varies by macOS version) plus kiosk
   mode and process checks. Large ongoing cost: signing, updates, anti-tamper, per-OS behaviour, support.
3. **Managed devices** (institution-owned Chromebooks or kiosk policies). The strongest and cheapest where the
   institution controls the hardware.

None of these stops a phone camera. Only invigilation (in person or remote, by camera) addresses that, which is a
policy and privacy decision outside this plan.

**Recommendation:** do not build a desktop application in the first milestones. Ship browser monitoring (detection,
deterrence, server-side accountability). Then, in Milestone 6, assess Safe Exam Browser integration as the
lockdown tier, because it gives OS-level control without owning a desktop codebase.

---

## 11. Testing strategy

- **Policy engine (unit, pytest):** table-driven cases per rule, grace thresholds, de-bouncing, offline exclusion,
  accommodations, "no single event disqualifies", and replay of recorded event streams. This is the largest test set.
- **Attempt lifecycle (API tests):**
  - join, acknowledge, start, autosave, refresh/resume, takeover, deadline, late submit, terminate / allow-resume;
  - the server clock is injected so time can be simulated;
  - assertions that **refresh, new instance and cleared storage never reset counts**.

  FastAPI's `TestClient` needs `httpx` as a test-only dependency; the alternative is the current pattern of calling
  route functions directly.
- **Ingestion integrity:** duplicate batches, out-of-order batches, sequence gaps, oversize payloads, forged
  `client_ts`, rate limits, hash-chain verification, and the tamper-detection check.
- **Security:** teacher access isolation (teacher A can't read B's sitting), token theft or replay across attempts,
  CSRF on teacher mutations, enumeration of access codes (rate limit + lockout).
- **Browser behaviour:**
  - automated where possible (Playwright: visibility, blur, copy/paste, shortcuts, offline via network emulation);
  - fullscreen and Keyboard Lock need **headed** runs and a **manual test matrix**: Chrome / Edge / Firefox /
    Safari on Windows, macOS and ChromeOS, plus Android Chrome and iPadOS Safari, with iPhone Safari documented as
    "no fullscreen";
  - false-positive scenarios: OS notifications, password-manager pop-ups, screen readers (NVDA / VoiceOver),
    on-screen keyboards, a laptop lid closing, Wi-Fi drop.
- **Load:**
  - N simulated candidates (heartbeat every 15 s, events, autosave) against the target instance size;
  - the measure is p95 latency of heartbeat and autosave while an ingestion job runs at the same time, because that
    is the ING-01 risk;
  - the existing `scripts/validation/loadtest.py` can be extended.
- **Regression:** the existing 101 tests stay green. The teacher preview path is unchanged.

---

## 12. Deployment considerations

- **Render free is not suitable for live examinations:**
  - data is wiped on restart, sleep and deploy, so attempts and logs would be lost;
  - it sleeps after 15 idle minutes, so there is a cold start mid-exam;
  - 0.1 CPU is shared with ingestion (ING-01).

  The minimum is a paid instance with a **persistent disk** (SQLite) or a managed Postgres, and enough CPU for the
  expected number of candidates.
- **Isolate ingestion from live exams:** run OCR / extraction in a separate worker service, or pause ingestion
  during open sittings. Live-exam endpoints must never queue behind a document job.
- **One process is fine at first.** SQLite WAL with a single writer handles hundreds of candidates at a 15 s
  heartbeat. Move to Postgres before running several instances.
- **HTTPS everywhere**, plus `Permissions-Policy: fullscreen=(self), keyboard-lock=(self)`. Keep the existing
  CSP; the new static files fit `script-src 'self'`.
- **Backups:** a daily database snapshot while sittings are retained; retention deletion also covers backups past
  their window.
- **Observability:** structured logs of heartbeat gaps and API error rates during sittings, plus an exam-day health
  check that is separate from the ingestion health check.

---

## 13. Estimated development phases

Estimates are for one experienced developer and include tests. They are indicative and should be re-estimated after
Milestone 0.

| Milestone | Scope | Exit criteria | Estimate |
|---|---|---|---|
| **M0 — Architecture & threat model** | Confirm this plan. Threat model (student, teacher, network, insider). Decide hosting and database (paid disk vs Postgres). Identity model (teacher accounts, candidate codes). Default policy. Monitoring notice text for legal review | Signed-off decisions; ADRs in `docs/` | 3–5 days |
| **M1 — Foundations + monitoring event collection** | `db.py` and migrations. Teacher auth. Sittings and rosters. **Server-side attempts** (join, acknowledge, start, state/resume, server deadline). Autosave. Attempt-bound submit using `grade()`. `monitor.js` outbox, batching, heartbeat. `/events` ingestion with de-duplication, ordering and hash chain. Server liveness events | A refresh or cleared storage cannot reset an attempt. All events persisted and reviewable through the API. Existing tests green | 2.5–3.5 weeks (critical path) |
| **M2 — Fullscreen & browser restrictions** | `lockdown.js`: fullscreen gate and re-entry, copy/paste/context-menu/shortcut blocking, print, `beforeunload`, Keyboard Lock where available, watermark, `screen.isExtended`, accessibility exemptions | Browser matrix passed; limitations documented in the UI | 1–1.5 weeks |
| **M3 — Violation policy engine** | `policy.py`, policy editor in the sitting settings, warning modals with acknowledgement, propose-terminate queue, optional auto-terminate (institution flag), replay tool | Table-driven tests; no single-event disqualification provable by test | 1–1.5 weeks |
| **M4 — Teacher monitoring dashboard** | Live sitting view, candidate timeline, review decisions, teacher actions, export, audit log | A teacher can follow a live sitting and decide on every flagged attempt | 1.5–2 weeks |
| **M5 — Session resilience & security hardening** | Offline and reconnect soak tests, clock-skew handling, rate limits and lockouts, takeover rules, retention job, backups, load test at the target scale with concurrent ingestion, security review | Load and soak targets met; security review findings closed | 1–1.5 weeks |
| **M6 — Dedicated lockdown feasibility** | Prototype Safe Exam Browser integration (config issuing + header verification). Assess a custom client and managed devices. Recommendation with costs | Decision document; working SEB prototype against one sitting | 1 week (research + prototype) |

Total to M5: about 7–10 weeks of focused work.

---

## 14. Dependencies and risks

| Risk | Impact | Mitigation |
|---|---|---|
| **No identity or persistence foundation today** | Monitoring built on the current client-only attempt would be trivially reset or forged | M1 builds server attempts *first*; nothing else ships before it |
| **Hosting (free plan wipes data, sleeps, 0.1 CPU)** | Lost attempts and logs, mid-exam outages, slow heartbeats | Paid instance + persistent storage before any real sitting; isolate ingestion (decided in M0) |
| **False positives** | Unfair warnings, loss of trust, appeals | Grace thresholds, durations over counts, offline as its own category, accommodations, human review, no single-event outcomes |
| **Browser limits oversold** | Institutions expect lockdown that a website can't give | State the limits in the product (section 10). Lockdown tier through SEB in M6 |
| **iOS / mobile gaps** | No fullscreen on iPhone; background tabs suspended | Either declare phones unsupported for monitored sittings, or record "fullscreen unavailable" as an exemption, not a violation |
| **Accessibility** | Screen readers and on-screen keyboards trigger focus events | Per-candidate accommodations; test with NVDA and VoiceOver |
| **Privacy and legal** | Monitoring personal behaviour needs a lawful basis, a notice and retention limits | Minimal data, transparency screen, retention job, legal review of the notice (M0 dependency) |
| **Single process / concurrency** | Exam traffic competing with OCR, SQLite write contention | Separate the ingestion worker; WAL; batch writes; Postgres before scaling out |
| **Client tampering** | Forged or suppressed events | Server-observed signals (heartbeat, takeover, sequence gaps) weigh most; client events are evidence only |
| **Scope creep into proctoring** (camera, microphone, AI analysis) | Large privacy and cost increase | Out of scope. A separate decision after M6 if ever needed |

**Dependencies:**
- product decisions in M0 (hosting budget, identity model, default policy, auto-terminate stance);
- legal review of the student notice;
- access to target devices and browsers for the test matrix;
- for M6, willingness to require a lockdown browser on student machines.
