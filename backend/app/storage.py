"""File-system storage.

Uploaded originals, extracted assets, editable exam drafts, generated papers
and student attempts are kept in separate directories. Originals are never
served back over HTTP.
"""
from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Optional

from .schema import Exam, now_iso

ROOT = Path(os.environ.get("EXAMFORGE_DATA", Path(__file__).resolve().parents[2] / "data"))
UPLOADS = ROOT / "uploads"  # original documents (untrusted, never served)
ASSETS = ROOT / "assets"  # re-encoded images extracted from documents
EXAMS = ROOT / "exams"  # editable exam drafts (unified model)
GENERATED = ROOT / "generated"  # generated student papers + answer keys
ATTEMPTS = ROOT / "attempts"  # student submissions

for d in (UPLOADS, ASSETS, EXAMS, GENERATED, ATTEMPTS):
    d.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
SAFE_ID = re.compile(r"^[a-z]+_[0-9a-f]{10}$")


def safe_id(x: str) -> str:
    if not SAFE_ID.match(x or ""):
        raise KeyError(x)
    return x


def save_exam(exam: Exam) -> Exam:
    exam.updated_at = now_iso()
    with _lock:
        tmp = EXAMS / f"{exam.id}.json.tmp"
        tmp.write_text(exam.model_dump_json(), encoding="utf-8")
        tmp.replace(EXAMS / f"{exam.id}.json")
    return exam


def load_exam(exam_id: str) -> Exam:
    p = EXAMS / f"{safe_id(exam_id)}.json"
    if not p.exists():
        raise KeyError(exam_id)
    return Exam.model_validate_json(p.read_text(encoding="utf-8"))


def list_exams() -> list[dict]:
    out = []
    for p in sorted(EXAMS.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        rep = d.get("import_report") or {}
        out.append({
            "id": d["id"], "title": d.get("title"), "subject": d.get("subject"), "status": d.get("status"),
            "questions": len(d.get("questions", [])), "updated_at": d.get("updated_at"),
            "source": rep.get("filename"), "format": rep.get("format"),
        })
    return out


def delete_exam(exam_id: str) -> None:
    p = EXAMS / f"{safe_id(exam_id)}.json"
    if p.exists():
        p.unlink()


def save_json(directory: Path, key: str, data: dict) -> None:
    with _lock:
        (directory / f"{safe_id(key)}.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def load_json(directory: Path, key: str) -> Optional[dict]:
    p = directory / f"{safe_id(key)}.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
