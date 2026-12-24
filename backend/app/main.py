"""ExamForge ingestion demo — HTTP API and static frontend."""
from __future__ import annotations

import re
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import logging

from . import generator, pipeline, resources, storage
from .importers import ocr, pdf_importer
from .richtext import _tex_to_mathml
from .schema import QUESTION_TYPES, Exam
from .validation import REVIEW_STATUSES, exam_stats, validate_exam

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"

app = FastAPI(title="ExamForge — document ingestion & exam generation demo")

CSP = ("default-src 'self'; img-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
       "object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/") or request.url.path.endswith((".js", ".css", ".html", "/")):
        resp.headers["Cache-Control"] = "no-store"
    return resp


def _stamp_content_reviews(exam: Exam, old: Exam) -> None:
    """The extraction findings are the server's: an edited draft cannot drop them (which would bypass the review gate).
    A teacher's content-review decision is kept with the time the server first saw it."""
    from .schema import now_iso

    prev = {q.id: q for q in old.questions}
    for q in exam.questions:
        o = prev.get(q.id)
        if o is not None:
            q.metadata["extraction_issues"] = o.metadata.get("extraction_issues", [])
        review = q.metadata.get("content_review")
        if review is None:
            continue
        if not isinstance(review, dict) or review.get("status") not in REVIEW_STATUSES:
            q.metadata.pop("content_review", None)  # anything else is not a decision
            continue
        before = (o.metadata.get("content_review") or {}) if o is not None else {}
        same = isinstance(before, dict) and before.get("status") == review["status"] and before.get("at")
        q.metadata["content_review"] = {"status": review["status"], "at": before["at"] if same else now_iso(), "by": "teacher"}


def _exam_or_404(exam_id: str) -> Exam:
    try:
        return storage.load_exam(exam_id)
    except KeyError:
        raise HTTPException(404, "Examination not found")


def _with_stats(exam: Exam) -> dict:
    d = exam.model_dump()
    d["stats"] = exam_stats(exam)
    return d


@app.get("/api/health")
def health():
    # engine_available() must not load the OCR models: Render calls this endpoint every few seconds
    return {"ok": True, "ocr_engine": ocr.engine_available(), "tex_to_mathml": _tex_to_mathml is not None,
            "max_upload_mb": pipeline.MAX_BYTES // 1_000_000, "formats": sorted(set(pipeline.EXTENSIONS)),
            "question_types": QUESTION_TYPES, "memory": resources.snapshot(),
            "limits": {"pdf_pages": pdf_importer.MAX_PAGES, "ocr_pages": pdf_importer.MAX_OCR_PAGES,
                       "process_seconds": pipeline.MAX_SECONDS, "workers": pipeline.WORKERS}}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...)):
    if len(files) > 10:
        raise HTTPException(400, "Upload at most 10 files at a time.")
    jobs = []
    for f in files:
        data = await f.read(pipeline.MAX_BYTES + 1)
        try:
            job = pipeline.submit(f.filename or "upload", data)
        except pipeline.QueueFullError as e:
            if not jobs:
                raise HTTPException(503, str(e))
            break
        jobs.append(job.to_dict())
    return {"jobs": jobs}


@app.get("/api/jobs/{job_id}")
def job(job_id: str):
    j = pipeline.get_job(job_id)
    if not j:
        raise HTTPException(404, "Job not found")
    return j


@app.get("/api/exams")
def exams():
    return {"exams": storage.list_exams()}


@app.get("/api/exams/{exam_id}")
def get_exam(exam_id: str):
    return _with_stats(_exam_or_404(exam_id))


@app.put("/api/exams/{exam_id}")
def put_exam(exam_id: str, exam: Exam = Body(...)):
    old = _exam_or_404(exam_id)
    if exam.id != exam_id:
        raise HTTPException(400, "Examination id mismatch")
    exam.import_report = old.import_report  # the import report is not editable
    exam.created_at = old.created_at
    _stamp_content_reviews(exam, old)
    validate_exam(exam)
    storage.save_exam(exam)
    return _with_stats(exam)


@app.delete("/api/exams/{exam_id}")
def del_exam(exam_id: str):
    _exam_or_404(exam_id)
    storage.delete_exam(exam_id)
    return {"ok": True}


@app.get("/api/exams/{exam_id}/summary")
def summary(exam_id: str):
    exam = _exam_or_404(exam_id)
    validate_exam(exam)
    return {"exam_id": exam.id, "title": exam.title, "report": exam.import_report.model_dump() if exam.import_report else None,
            "stats": exam_stats(exam), "sections": [s.model_dump() for s in exam.sections], "languages": exam.languages}


@app.post("/api/exams/{exam_id}/generate")
def generate(exam_id: str):
    exam = _exam_or_404(exam_id)
    validate_exam(exam)
    try:
        paper = generator.generate(exam)
    except generator.ReviewRequiredError as e:
        # 409: the draft is fine to keep editing, but it is not in a state that may be published
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    exam.status = "generated"
    storage.save_exam(exam)
    return paper


@app.get("/api/papers/{paper_id}")
def paper(paper_id: str):
    try:
        stored = storage.load_json(storage.GENERATED, paper_id)
    except KeyError:
        stored = None
    if not stored:
        raise HTTPException(404, "Paper not found")
    return stored["paper"]  # the answer key is never sent to the student view


@app.post("/api/papers/{paper_id}/submit")
def submit(paper_id: str, body: dict = Body(...)):
    try:
        return generator.grade(paper_id, body.get("responses") or {}, body.get("started_at"), body.get("time_taken_s"))
    except KeyError:
        raise HTTPException(404, "Paper not found")


ASSET_NAME = re.compile(r"^(?:img_[0-9a-f]{10}|page_\d{1,4})\.png$")  # extracted images and rendered page previews


@app.get("/api/assets/{exam_id}/{name}")
def asset(exam_id: str, name: str):
    try:
        storage.safe_id(exam_id)
    except KeyError:
        raise HTTPException(404)
    if not ASSET_NAME.match(name):
        raise HTTPException(404)
    p = storage.ASSETS / exam_id / name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="image/png")


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    logging.getLogger("examforge").exception("unhandled error on %s", request.url.path)
    return JSONResponse({"detail": "Internal error. The details were logged on the server."}, status_code=500)


@app.get("/")
def index():
    return FileResponse(FRONTEND / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND), name="static")
