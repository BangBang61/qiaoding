"""OCR images embedded in a DOCX; the output is review-only source text.

Native paragraphs and tables are left untouched. Only ``word/media/*`` images
are recognized. OCR text becomes candidate evidence and is always marked
``ocr_text_unverified`` downstream; it never turns into a confirmed fact.
"""
from __future__ import annotations

import hashlib
import io
import os
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

MAX_EDGE = 2200
MIN_CONFIDENCE = 0.5

# One engine per thread: onnxruntime sessions are shared safely, but keeping the
# wrapper per thread avoids surprises when two images are recognized at once.
_LOCAL = threading.local()
# digest -> recognized entry, shared across passes so the figure scan can reuse
# text already produced by DOCX extraction instead of OCR-ing every image twice.
_CACHE: dict[str, dict] = {}
_CACHE_LOCK = threading.Lock()


def _workers() -> int:
    try:
        return max(1, min(4, int(os.environ.get("DOCX_OCR_WORKERS", "2"))))
    except ValueError:
        return 2


def _threads() -> int:
    try:
        return max(1, min(8, int(os.environ.get("DOCX_OCR_THREADS", "2"))))
    except ValueError:
        return 2


def _engine():
    engine = getattr(_LOCAL, "engine", None)
    if engine is None:
        from rapidocr_onnxruntime import RapidOCR
        engine = RapidOCR(intra_op_num_threads=_threads(), inter_op_num_threads=1)
        _LOCAL.engine = engine
    return engine


def cached_entry(digest: str) -> dict | None:
    """Return a previously recognized entry for these image bytes, if any."""
    with _CACHE_LOCK:
        entry = _CACHE.get(digest)
    return dict(entry) if entry else None


def _ocr_blob(engine, data: bytes, max_edge: int, min_confidence: float) -> dict:
    from PIL import Image, ImageOps
    import numpy as np

    image = Image.open(io.BytesIO(data))
    image = ImageOps.exif_transpose(image)
    width, height = image.size
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    scale = min(1.0, max_edge / max(width, height)) if max(width, height) else 1.0
    if scale < 1.0:
        image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))))
    result, _ = engine(np.array(image))
    lines = []
    for item in result or []:
        try:
            _, text, score = item
        except (TypeError, ValueError):
            continue
        text = str(text).strip()
        if text:
            lines.append({"text": text, "confidence": round(float(score), 4)})
    average = round(sum(line["confidence"] for line in lines) / len(lines), 4) if lines else 0.0
    entry = {"width": width, "height": height, "text": "\n".join(line["text"] for line in lines),
             "lines": lines, "avg_confidence": average, "status": "ok"}
    if not lines:
        entry["status"] = "no_text"
    elif average < min_confidence:
        entry["status"] = "low_confidence"
    return entry


def ocr_docx_images(content: bytes, *, max_edge: int = MAX_EDGE,
                    min_confidence: float = MIN_CONFIDENCE,
                    max_workers: int | None = None) -> dict[str, dict]:
    """Return ``{part_path: entry}`` for every image stored in ``word/media``.

    Entries carry ``status``: ok / low_confidence / no_text / unsupported_or_failed.
    Duplicate image bytes are recognized once. On engine import failure the
    result contains ``{"__error__": {"error": <type>}}`` so callers can keep
    extracting native text.

    Recognition runs on up to ``DOCX_OCR_WORKERS`` threads (default 2) and every
    result is cached by image hash, so later passes (figure scan) reuse the text.
    """
    results: dict[str, dict] = {}
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        media = sorted(name for name in archive.namelist()
                       if name.startswith("word/media/") and not name.endswith("/"))
        if not media:
            return results
        blobs = {name: archive.read(name) for name in media}
        digests = {name: hashlib.sha256(blobs[name]).hexdigest() for name in media}
        try:
            _engine()
        except Exception as exc:  # missing dependency or model files
            return {"__error__": {"error": type(exc).__name__}}

        pending = []
        for name in media:
            digest = digests[name]
            cached = cached_entry(digest)
            if cached is None:
                pending.append(digest)
        # Keep first-seen order, recognize each unique image once.
        unique = list(dict.fromkeys(pending))
        workers = max(1, min(4, max_workers or _workers()))
        if unique:
            def _one(digest: str) -> tuple[str, dict]:
                # digest -> bytes of the first media part that carries it
                data = blobs[next(n for n in media if digests[n] == digest)]
                try:
                    return digest, _ocr_blob(_engine(), data, max_edge, min_confidence)
                except Exception as exc:  # EMF/WMF, corrupt image, OCR error
                    return digest, {"status": "unsupported_or_failed",
                                    "error": type(exc).__name__, "text": "",
                                    "lines": [], "avg_confidence": 0.0}
            if workers > 1 and len(unique) > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    done = list(pool.map(_one, unique))
            else:
                done = [_one(digest) for digest in unique]
            with _CACHE_LOCK:
                for digest, entry in done:
                    _CACHE[digest] = entry
        for name in media:
            entry = cached_entry(digests[name]) or {
                "status": "unsupported_or_failed", "text": "", "lines": [], "avg_confidence": 0.0}
            results[name] = {**entry, "media": name}
    return results
