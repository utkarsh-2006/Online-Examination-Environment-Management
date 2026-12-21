# Exam Ingestion Studio — container image (used by Render; works on any Docker host)
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    EXAMFORGE_DATA=/data \
    EXAMFORGE_WORKERS=1 \
    EXAMFORGE_OCR_DET_SIDE=1280 \
    EXAMFORGE_MAX_OCR_PAGES=5 \
    EXAMFORGE_MAX_PDF_PAGES=60 \
    EXAMFORGE_MAX_PROCESS_SECONDS=300
# memory limit: read from the container's cgroup (Render: 512 MB); set EXAMFORGE_MEMORY_LIMIT_MB to override

# opencv-python (needed by RapidOCR for scanned PDFs) loads libGL and glib at import time
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt

COPY backend backend
COPY frontend frontend
RUN mkdir -p /data

EXPOSE 10000
# Render sets PORT; default to 10000 elsewhere. One process: jobs are tracked in memory.
CMD ["sh", "-c", "exec uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port ${PORT:-10000} --proxy-headers --forwarded-allow-ips='*'"]
