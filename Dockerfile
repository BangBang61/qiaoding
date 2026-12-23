FROM python:3.12-slim@sha256:78387bc3881b8273120a12ebe6c1ab22b018ccc2c9adf565ae1ac9b536e184ea AS dependencies
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LANGSMITH_TRACING=false
WORKDIR /workspace
COPY requirements.in requirements.lock ./
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --timeout 120 --retries 8 -r requirements.lock && python -m pip check

FROM dependencies AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 libreoffice-writer libreoffice-draw tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
RUN groupadd --gid 10001 plan && useradd --uid 10001 --gid plan --create-home plan \
    && mkdir -p /data && chown plan:plan /data
COPY --chown=plan:plan services/api/app ./app
COPY --chown=plan:plan services/api/receptor_scale ./receptor_scale
USER plan
ENV DATA_DIR=/data \
    PDF_OCR_CACHE_DIR=/data/pdf-ocr-cache \
    MAP_TILE_CACHE=/data/map-cache
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
