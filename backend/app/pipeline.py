"""Reusable ingestion pipeline: validate → identify → parse/extract → structure → validate → template.

Each uploaded file becomes a Job that runs in a worker thread and reports its
stages, so the Processing screen shows what is actually happening.
"""
from __future__ import annotations

import io
import os
import re
import threading
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from .importers.assets import AssetStore
from .importers.docx_importer import import_docx
from .importers.html_importer import import_html
from .importers.md_importer import import_markdown
from .importers.pdf_importer import import_pdf
from .schema import Exam, ExtractionStage, ImportReport, ImportResult, new_id, now_iso
from .storage import ASSETS, UPLOADS, save_exam
from .validation import exam_stats, validate_exam

MAX_BYTES = 25_000_000
EXTENSIONS = {".html": "html", ".htm": "html", ".pdf": "pdf", ".docx": "docx", ".md": "markdown", ".markdown": "markdown"}
STAGES = ["Validate file", "Identify format", "Parse document", "Extract & classify questions", "Validate content", "Build exam template"]

IMPORTERS: dict[str, Callable] = {
    "html": import_html,
    "pdf": import_pdf,
    "docx": import_docx,
    "markdown": import_markdown,
}


class UserFacingError(Exception):
    pass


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

    def to_dict(self) -> dict:
        return {
            "id": self.id, "filename": self.filename, "size": self.size, "format": self.format, "status": self.status,
            "stages": [s.model_dump() for s in self.stages], "log": self.log[-40:], "exam_id": self.exam_id,
            "error": self.error, "created_at": self.created_at, "stats": self.stats,
        }

    def stage(self, i: int, status: str, detail: str = "") -> None:
        s = self.stages[i]
        s.status = status  # type: ignore[assignment]
        if detail:
            s.detail = detail
        if status == "running":
            s.started_at = now_iso()
        elif status in ("done", "failed", "skipped"):
            s.finished_at = now_iso()
        if detail:
            self.log.append(f"{s.name}: {detail}")


JOBS: dict[str, Job] = {}
# Documents processed at the same time. Use 1 on hosts with 512 MB of RAM: OCR on
# one scanned page peaks at ~390 MB, so two at once would not fit.
_executor = ThreadPoolExecutor(max_workers=max(1, int(os.environ.get("EXAMFORGE_WORKERS") or "2")))
_jobs_lock = threading.Lock()


def submit(filename: str, data: bytes) -> Job:
    job = Job(filename, len(data))
    with _jobs_lock:
        JOBS[job.id] = job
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
    try:
        # 1. validate
        job.stage(0, "running")
        ext = Path(job.filename).suffix.lower()
        if ext not in EXTENSIONS:
            raise UserFacingError(f"Unsupported file type '{ext or 'none'}'. Supported: .html, .htm, .pdf, .docx, .md")
        if len(data) == 0:
            raise UserFacingError("The file is empty.")
        if len(data) > MAX_BYTES:
            raise UserFacingError(f"The file is {len(data) / 1e6:.1f} MB; the limit is {MAX_BYTES // 1_000_000} MB.")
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

        kwargs = {"progress": progress} if fmt in ("pdf", "html") else {}
        res: ImportResult = importer(data, job.filename, assets, **kwargs)
        job.stage(2, "done", res.strategy)

        cur = 3
        job.stage(3, "running")
        if not res.questions:
            res.warnings.append("No questions could be identified in this document.")
        exam = _to_exam(exam_id, job, fmt, res)
        types = ", ".join(f"{v} {k}" for k, v in sorted(_count(q.type for q in exam.questions).items(), key=lambda x: -x[1]))
        job.stage(3, "done", f"{len(exam.questions)} question(s): {types or 'none'}")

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
        exam.import_report.finished_at = now_iso()  # type: ignore[union-attr]
        exam.import_report.stages = [s.model_copy() for s in job.stages]  # type: ignore[union-attr]
        save_exam(exam)
        job.exam_id = exam.id
        job.stage(5, "done", "editable examination draft saved")
        job.status = "done"
    except UserFacingError as e:
        job.stage(cur, "failed", str(e))
        job.error = str(e)
        job.status = "failed"
    except ValueError as e:
        job.stage(cur, "failed", str(e))
        job.error = str(e)
        job.status = "failed"
    except Exception as e:  # unexpected: keep the trace in the log for debugging
        job.stage(cur, "failed", f"{type(e).__name__}: {e}")
        job.error = f"Unexpected error while processing the document: {type(e).__name__}: {e}"
        job.log.append(traceback.format_exc()[-1500:])
        job.status = "failed"
    for s in job.stages:
        if s.status == "pending" and job.status == "failed":
            s.status = "skipped"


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
        strategy=res.strategy, pages=res.pages, ocr_used=res.ocr_used, ocr_engine=res.ocr_engine,
        warnings=res.warnings, unrecognised=res.unrecognised, started_at=job.created_at,
    )
    exam = Exam(
        id=exam_id, title=title[:150], subject=res.subject, instructions=res.instructions,
        duration_minutes=res.duration_minutes or max(10, min(180, int(n * 1.0) or 30)),
        total_marks=res.total_marks, languages=res.languages or ["en"], sections=res.sections,
        passages=res.passages, questions=res.questions, import_report=report,
    )
    for q in exam.questions:
        q.source.document = job.filename
        q.source.format = fmt
    if n > 150:
        # large question banks: sensible default selection the teacher can change on the configuration screen
        exam.settings.question_limit = 50
        exam.settings.shuffle_questions = True
        exam.duration_minutes = 60
        report.warnings.append(f"Large bank ({n} questions): the generated exam defaults to a random selection of 50; change this on the configuration screen.")
    if len(exam.languages) > 1:
        exam.settings.default_language = "en" if "en" in exam.languages else exam.languages[0]
    return exam
