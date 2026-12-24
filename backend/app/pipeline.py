"""Reusable ingestion pipeline: validate → identify → parse/extract → structure → validate → template.

Each uploaded file becomes a Job that runs in a bounded worker pool and reports
its stages, so the Processing screen shows what is actually happening.

Robustness rules (the demo host has 512 MB RAM and restarts the server when a
native library crashes or memory runs out):
  * Job state is written to disk at every stage, so the status of a job stays
    readable after a restart; a job that was running when the server stopped is
    reported as interrupted instead of disappearing (which showed up as "502").
  * Errors are reported as a category plus a plain message. Technical details
    (exception text, traceback) go to the server log only.
  * Processing has a time budget and the PDF importer has page / OCR / memory
    limits; reaching one fails the job with a clear message.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import threading
import time
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from . import resources
from .importers.assets import AssetStore
from .importers.docx_importer import import_docx
from .importers.html_importer import import_html
from .importers.md_importer import import_markdown
from .importers.pdf_importer import import_pdf
from .schema import Exam, ExtractionStage, ImportReport, ImportResult, new_id, now_iso
from .storage import ASSETS, ROOT, UPLOADS, save_exam
from .validation import exam_stats, validate_exam

log = logging.getLogger("examforge")

MAX_BYTES = int(os.environ.get("EXAMFORGE_MAX_UPLOAD_MB") or "25") * 1_000_000
MAX_QUEUED = int(os.environ.get("EXAMFORGE_MAX_QUEUED") or "20")
MAX_SECONDS = int(os.environ.get("EXAMFORGE_MAX_PROCESS_SECONDS") or "300")
JOBS_DIR = ROOT / "jobs"
EXTENSIONS = {".html": "html", ".htm": "html", ".pdf": "pdf", ".docx": "docx", ".md": "markdown", ".markdown": "markdown"}
STAGES = ["Validate file", "Identify format", "Extract text", "Identify questions", "Validate content", "Build exam template"]
# the phase shown to the user while a stage runs
PHASES = ["Validating", "Validating", "Extracting text", "Identifying questions", "Validating", "Generating"]

IMPORTERS: dict[str, Callable] = {
    "html": import_html,
    "pdf": import_pdf,
    "docx": import_docx,
    "markdown": import_markdown,
}


class UserFacingError(Exception):
    def __init__(self, message: str, code: str = "invalid_file"):
        super().__init__(message)
        self.code = code


def sniff_format(data: bytes, ext: str) -> str:
    head = data[:2048]
    if head.startswith(b"%PDF") or b"%PDF-" in head[:1024]:
        return "pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        raise UserFacingError("This is a legacy Word 97-2003 (.doc) file. Open it in Word and save it as .docx, then upload again.")
    if head.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = set(z.namelist())
        except zipfile.BadZipFile:
            raise UserFacingError("The file looks like a ZIP/Office document but is corrupted.")
        if "word/document.xml" in names:
            return "docx"
        raise UserFacingError("This ZIP-based file is not a Word document (no word/document.xml). Only .docx is supported among Office formats.")
    if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
        raise UserFacingError("The file contains binary data and is not a supported text document.")
    low = head.lower()
    if re.search(rb"<!doctype html|<html[\s>]|<body[\s>]|<head[\s>]|<script[\s>]", low):
        return "html"
    if ext in ("html", "markdown"):
        return ext
    return "markdown"


class Job:
    def __init__(self, filename: str, size: int):
        self.id = new_id("job")
        self.filename = filename
        self.size = size
        self.format: Optional[str] = None
        self.status = "queued"
        self.stages = [ExtractionStage(name=n) for n in STAGES]
        self.log: list[str] = []
        self.exam_id: Optional[str] = None
        self.error: Optional[str] = None
        self.created_at = now_iso()
        self.stats: dict = {}
        self.phase = "Queued"
        self.error_code: Optional[str] = None
        self.metrics: dict = {}

    def to_dict(self) -> dict:
        return {
            "id": self.id, "filename": self.filename, "size": self.size, "format": self.format, "status": self.status,
            "phase": self.phase, "stages": [s.model_dump() for s in self.stages], "log": self.log[-40:], "exam_id": self.exam_id,
            "error": self.error, "error_code": self.error_code, "created_at": self.created_at, "stats": self.stats,
            "metrics": self.metrics,
        }

    def stage(self, i: int, status: str, detail: str = "") -> None:
        s = self.stages[i]
        s.status = status  # type: ignore[assignment]
        if detail:
            s.detail = detail
        if status == "running":
            s.started_at = now_iso()
            self.phase = PHASES[i]
        elif status in ("done", "failed", "skipped"):
            s.finished_at = now_iso()
        if detail:
            self.log.append(f"{s.name}: {detail}")
        self.persist()

    def persist(self) -> None:
        """Keep the job's status readable even if the server restarts."""
        try:
            JOBS_DIR.mkdir(parents=True, exist_ok=True)
            tmp = JOBS_DIR / f"{self.id}.json.tmp"
            tmp.write_text(json.dumps(self.to_dict()), encoding="utf-8")
            os.replace(tmp, JOBS_DIR / f"{self.id}.json")
        except OSError:
            log.warning("could not persist job %s", self.id)


JOBS: dict[str, Job] = {}


def get_job(job_id: str) -> Optional[dict]:
    """A job from memory, or from disk after a server restart."""
    j = JOBS.get(job_id)
    if j:
        return j.to_dict()
    if not re.fullmatch(r"job_[0-9a-f]{10}", job_id or ""):
        return None
    p = JOBS_DIR / f"{job_id}.json"
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if d.get("status") in ("queued", "running"):
        # it was in progress when this server process stopped (crash, out of memory, redeploy)
        d["status"] = "failed"
        d["phase"] = "Failed"
        d["error_code"] = "interrupted"
        d["error"] = ("Processing was interrupted because the server restarted while this document was being processed "
                      f"(during '{d.get('phase') or 'processing'}'). Nothing was saved for this file. Upload it again; "
                      "if it is a large or scanned PDF, upload fewer pages at a time.")
        for s in d.get("stages", []):
            if s.get("status") == "running":
                s["status"] = "failed"
                s["detail"] = "interrupted by a server restart"
            elif s.get("status") == "pending":
                s["status"] = "skipped"
    return d
# Documents processed at the same time. Use 1 on hosts with 512 MB of RAM: OCR on
# one scanned page peaks at ~390 MB, so two at once would not fit.
WORKERS = max(1, int(os.environ.get("EXAMFORGE_WORKERS") or "2"))
_executor = ThreadPoolExecutor(max_workers=WORKERS)
_jobs_lock = threading.Lock()


class QueueFullError(Exception):
    pass


def submit(filename: str, data: bytes) -> Job:
    with _jobs_lock:
        active = sum(1 for j in JOBS.values() if j.status in ("queued", "running"))
        if active >= MAX_QUEUED:
            raise QueueFullError(f"{active} documents are already waiting to be processed. Try again in a minute.")
        job = Job(filename, len(data))
        JOBS[job.id] = job
    job.persist()
    if len(data) <= MAX_BYTES:
        # keep the original upload apart from everything generated from it
        d = UPLOADS / job.id
        d.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^\w.\- ]+", "_", Path(filename).name)[:120] or "upload"
        (d / safe_name).write_bytes(data)
    _executor.submit(_run, job, data)
    return job


def _run(job: Job, data: bytes) -> None:
    job.status = "running"
    cur = 0
    t0 = time.monotonic()
    resources.set_deadline(MAX_SECONDS)
    rss0 = resources.rss_mb()
    try:
        # 1. validate
        job.stage(0, "running")
        ext = Path(job.filename).suffix.lower()
        if ext not in EXTENSIONS:
            raise UserFacingError(f"Unsupported file type '{ext or 'none'}'. Supported: .html, .htm, .pdf, .docx, .md", "unsupported_type")
        if len(data) == 0:
            raise UserFacingError("The file is empty.", "empty_file")
        if len(data) > MAX_BYTES:
            raise UserFacingError(f"The file is {len(data) / 1e6:.1f} MB; the limit is {MAX_BYTES // 1_000_000} MB.", "file_too_large")
        job.stage(0, "done", f"{ext} file, {len(data):,} bytes")

        # 2. identify
        cur = 1
        job.stage(1, "running")
        declared = EXTENSIONS[ext]
        fmt = sniff_format(data, declared)
        job.format = fmt
        note = f"content identified as {fmt.upper()}"
        if fmt != declared:
            note += f" (extension says {declared.upper()}; using the detected format)"
        job.stage(1, "done", note)

        # 3. parse + 4. extract (inside the importer)
        cur = 2
        exam_id = new_id("exam")
        assets = AssetStore(ASSETS, exam_id)
        job.stage(2, "running", f"running the {fmt.upper()} importer")
        importer = IMPORTERS[fmt]

        def progress(msg: str) -> None:
            job.stages[2].detail = msg
            job.log.append(msg)
            job.phase = "Running OCR" if "OCR" in msg else "Identifying questions" if msg.startswith("Identifying") else "Extracting text"
            resources.check_deadline(msg)

        kwargs = {"progress": progress} if fmt in ("pdf", "html") else {}
        res: ImportResult = importer(data, job.filename, assets, **kwargs)
        data = b""  # the upload is on disk; release the in-memory copy
        detail = res.strategy
        if res.ocr_pages:
            detail += f"; OCR on {res.ocr_pages} page(s)"
        job.stage(2, "done", detail)

        cur = 3
        job.stage(3, "running")
        if not res.questions:
            res.warnings.append("No questions could be identified in this document.")
        exam = _to_exam(exam_id, job, fmt, res)
        types = ", ".join(f"{v} {k}" for k, v in sorted(_count(q.type for q in exam.questions).items(), key=lambda x: -x[1]))
        cc = res.content_counts
        other = [f"{cc[k]} {k.replace('_', ' ')}" for k in ("instruction", "section_heading", "answer_key_entry", "teacher_note") if cc.get(k)]
        job.stage(3, "done", f"{len(exam.questions)} question(s): {types or 'none'}" + (f" (not questions: {', '.join(other)})" if other else ""))

        # 5. validate
        cur = 4
        job.stage(4, "running")
        validate_exam(exam)
        stats = exam_stats(exam)
        exam.import_report.stats = stats  # type: ignore[union-attr]
        job.stats = stats
        a = stats["answers"]
        job.stage(4, "done", f"answers: {a['extracted']} extracted, {a['missing']} missing, {a['uncertain']} uncertain; "
                             f"{stats['validation']['needs_review'] + stats['validation']['error']} need review")

        # 6. template
        cur = 5
        job.stage(5, "running")
        job.metrics = _metrics(t0, rss0)
        exam.import_report.finished_at = now_iso()  # type: ignore[union-attr]
        exam.import_report.stages = [s.model_copy() for s in job.stages]  # type: ignore[union-attr]
        exam.import_report.processing = dict(job.metrics)  # type: ignore[union-attr]
        save_exam(exam)
        job.exam_id = exam.id
        job.stage(5, "done", "editable examination draft saved")
        job.status = "done"
        job.phase = "Completed"
    except UserFacingError as e:
        _fail(job, cur, e.code, str(e))
    except resources.ResourceLimitError as e:
        _fail(job, cur, e.code, str(e))
    except MemoryError:
        # never reported as success: the import is abandoned and the reason shown
        _fail(job, cur, "out_of_memory", "The server ran out of memory while processing this document. "
                                         "Upload a smaller file or fewer scanned pages at a time.")
    except ValueError as e:  # importers raise ValueError with a readable message for malformed documents
        _fail(job, cur, "unreadable_document", str(e)[:400])
    except Exception as e:  # unexpected: details stay in the server log, the user gets a reference
        log.error("job %s failed in stage %s: %s\n%s", job.id, STAGES[cur], e, traceback.format_exc())
        _fail(job, cur, "internal_error", f"An internal error stopped the processing of this document at '{STAGES[cur]}'. "
                                          f"The details were logged on the server (reference {job.id}). Try again, or try another format of the same paper.")
    finally:
        resources.set_deadline(None)
        if job.status == "failed":
            job.metrics = _metrics(t0, rss0)
        for s in job.stages:
            if s.status == "pending" and job.status == "failed":
                s.status = "skipped"
        job.persist()
        log.info("job %s %s: %s %s bytes, %s", job.id, job.status, job.format, job.size, job.metrics)


def _fail(job: Job, cur: int, code: str, message: str) -> None:
    job.error_code = code
    job.error = message
    job.status = "failed"
    job.phase = "Failed"
    job.stage(cur, "failed", message)


def _metrics(t0: float, rss0: Optional[float]) -> dict:
    snap = resources.snapshot()
    return {"seconds": round(time.monotonic() - t0, 2), "rss_start_mb": round(rss0, 1) if rss0 else None,
            "rss_end_mb": snap["rss_mb"], "peak_rss_mb": snap["peak_mb"], "memory_limit_mb": snap["limit_mb"]}


def _count(it) -> dict:
    d: dict = {}
    for x in it:
        d[x] = d.get(x, 0) + 1
    return d


def _to_exam(exam_id: str, job: Job, fmt: str, res: ImportResult) -> Exam:
    n = len(res.questions)
    title = res.title.strip() or Path(job.filename).stem.replace("_", " ")
    if not res.subject:
        from .importers.html_importer import SUBJECTS
        for s in SUBJECTS:
            if re.search(rf"\b{s}\b", f"{title} {job.filename.replace('_', ' ')}", re.I):
                res.subject = s
                break
    report = ImportReport(
        filename=job.filename, format=fmt, size_bytes=job.size, importer=IMPORTERS[fmt].__module__.rsplit(".", 1)[-1],
        strategy=res.strategy, pages=res.pages, ocr_used=res.ocr_used, ocr_engine=res.ocr_engine, ocr_pages=res.ocr_pages,
        warnings=res.warnings, unrecognised=res.unrecognised, started_at=job.created_at,
        content_counts=res.content_counts, content_map=res.content_map,
    )
    exam = Exam(
        id=exam_id, title=title[:150], institution=res.institution, subject=res.subject, academic_level=res.academic_level,
        instructions=res.instructions,
        duration_minutes=res.duration_minutes or max(10, min(180, int(n * 1.0) or 30)),
        total_marks=res.total_marks, languages=res.languages or ["en"], metadata=res.metadata, sections=res.sections,
        passages=res.passages, questions=res.questions, teacher_material=res.teacher_material, import_report=report,
        unassigned_assets=res.unassigned_assets,
    )
    if res.total_marks and res.questions:
        computed = sum(q.marks for q in res.questions)
        if abs(computed - res.total_marks) > 1e-6:
            report.warnings.append(f"The paper declares {res.total_marks:g} marks but the extracted questions add up to {computed:g}; "
                                   "check the marks of each question.")
    for s in exam.sections:  # "PART- B (5 x 14 = 70 Marks)": each section must match its own heading
        qs = [q for q in exam.questions if q.section_id == s.id]
        got = sum(q.marks for q in qs)
        if s.declared_questions is not None and qs and len(qs) != s.declared_questions:
            report.warnings.append(f"Section '{s.title[:60]}' declares {s.declared_questions} questions but {len(qs)} were extracted.")
        if s.declared_total is not None and qs and abs(got - s.declared_total) > 1e-6:
            report.warnings.append(f"Section '{s.title[:60]}' declares {s.declared_total:g} marks but its questions add up to {got:g} "
                                   "(either/or alternatives count once).")
    for q in exam.questions:
        q.source.document = job.filename
        q.source.format = fmt
        for p in q.parts:
            p.source.document = job.filename
            p.source.format = fmt
    for a in exam.unassigned_assets:
        a.source_document = a.source_document or job.filename
    if n > 150:
        # large question banks: sensible default selection the teacher can change on the configuration screen
        exam.settings.question_limit = 50
        exam.settings.shuffle_questions = True
        exam.duration_minutes = 60
        report.warnings.append(f"Large bank ({n} questions): the generated exam defaults to a random selection of 50; change this on the configuration screen.")
    if len(exam.languages) > 1:
        exam.settings.default_language = "en" if "en" in exam.languages else exam.languages[0]
    return exam
