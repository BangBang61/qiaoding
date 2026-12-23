"""Page quality checks, second-pass OCR and optional content-addressed cache."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Literal

from pydantic import BaseModel, Field

CACHE_VERSION = 'ocr-recovery-4'
COMPANY = re.compile(r'[\u3400-\u9fff]{2,}(?:有限公司|有限责任公司|股份公司)')


class _CachedLine(BaseModel):
    text: str
    confidence: float = Field(default=1, ge=0, le=1)
    boxes: list[list[list[float]]] | None = None


class _RawLine(BaseModel):
    text: str
    confidence: float = Field(ge=0, le=1)
    box: list[tuple[float, float]] = Field(min_length=4, max_length=4)


class _TesseractAttempt(BaseModel):
    engine: Literal['tesseract']
    text: str
    error: str | None = None


class _RapidAttempt(BaseModel):
    engine: Literal['rapidocr']
    rows: list[_RawLine]
    reasons: list[str]


class _CachedResult(BaseModel):
    version: str
    engine: Literal['tesseract', 'rapidocr']
    lines: list[_CachedLine]
    attempts: list[_TesseractAttempt | _RapidAttempt] = Field(min_length=1)
    issues: list[tuple[str, str]]


_RAPID_LOCAL = threading.local()


def _rapid_threads():
    raw = os.environ.get('PDF_OCR_RAPID_THREADS', '').strip()
    if raw:
        try:
            return max(1, min(8, int(raw)))
        except ValueError:
            pass
    from .pdf import _ocr_workers
    workers = _ocr_workers()
    return max(1, min(4, (os.cpu_count() or 4) // max(1, workers)))


def _get_rapid_engine():
    """惰性初始化并按线程复用 RapidOCR 引擎。

    旧实现每页都 spawn 一个 ``ocr_worker`` 子进程、重新 import rapidocr 并重载
    模型，每页白白多花 2~3 秒。页面并行时多个线程会同时兜底识别，因此按线程
    各持有一个引擎（与 DOCX 图片 OCR 的线程模型一致），线程内复用不再重复加载
    模型；intra_op 线程数随页面并发自动缩小，避免 8 核上线程超额订阅。
    """
    engine = getattr(_RAPID_LOCAL, 'engine', None)
    if engine is None:
        from .pdf import PdfError, _ocr_workers
        inter_threads = 2 if _ocr_workers() == 1 else 1
        try:
            from rapidocr_onnxruntime import RapidOCR
            engine = RapidOCR(intra_op_num_threads=_rapid_threads(),
                              inter_op_num_threads=inter_threads)
        except Exception as exc:
            raise PdfError('ocr_failed', f'本地 RapidOCR 初始化失败（{type(exc).__name__}）。') from exc
        _RAPID_LOCAL.engine = engine
    return engine


def cache_key_for(samples, rect_text, page_number):
    """内容寻址缓存键：与旧实现一致（基于渲染后的像素与页面元数据）。"""
    return hashlib.sha256(CACHE_VERSION.encode() + str(rect_text).encode()
                          + str(page_number).encode()
                          + os.environ.get('TESSERACT_COMMAND', '').encode()
                          + os.environ.get('TESSDATA_PREFIX', '').encode()
                          + samples).hexdigest()


def _rapid_lines(samples, width, height, channels):
    from .pdf import PdfError
    import numpy as np
    image = np.frombuffer(samples, dtype=np.uint8).reshape(height, width, channels)
    try:
        result, _ = _get_rapid_engine()(image)
    except PdfError:
        raise
    except Exception as exc:
        raise PdfError('ocr_failed', f'本地 RapidOCR 补识别失败（{type(exc).__name__}）。') from exc
    return [{'text': row[1], 'confidence': float(row[2]),
             'box': [list(map(float, point)) for point in row[0]]} for row in (result or [])]


def _layout(rows):
    """Group boxes on the same baseline, preserving horizontal cell separation."""
    groups = []
    for row in sorted(rows, key=lambda r: min(p[1] for p in r['box'])):
        ys = [p[1] for p in row['box']]
        center, height = (max(ys) + min(ys)) / 2, max(ys) - min(ys)
        target = next((g for g in reversed(groups) if abs(g['center'] - center)
                       < min(g['height'], height) * 0.45), None)
        if target is None:
            target = {'center': center, 'height': height, 'cells': []}
            groups.append(target)
        target['cells'].append(row)
    lines = []
    for group in groups:
        cells = sorted(group['cells'], key=lambda r: min(p[0] for p in r['box']))
        lines.append({'text': '\t'.join(r['text'] for r in cells),
                      'confidence': min(r['confidence'] for r in cells),
                      'boxes': [r['box'] for r in cells]})
    return lines


def recognize_page(task):
    """OCR one rendered page: ``(page_number, samples, width, height, channels, rect_text, cache_key)``.

    Only pixel buffers and plain values cross the worker-thread boundary; PyMuPDF
    page rendering stays in the caller thread.
    """
    from .pdf import _ocr_samples, PdfError
    page_number, samples, width, height, channels, rect_text, cache_key = task
    cache_root = os.environ.get('PDF_OCR_CACHE_DIR')
    cache = None
    cached = None
    if cache_root:
        if cache_key is None:
            cache_key = cache_key_for(samples, rect_text, page_number)
        cache = Path(cache_root) / f'{cache_key}.json'
        try:
            value = json.loads(cache.read_text(encoding='utf8'))
            checked = _CachedResult.model_validate(value)
            if checked.version == CACHE_VERSION and checked.attempts[0].engine == 'tesseract':
                # Reapply current quality rules to cached raw engine outputs.
                # New checks need not rerun unchanged recognition attempts.
                cached = checked.model_dump(exclude_none=True)
        except (OSError, ValueError, KeyError, TypeError):
            pass
    first_error = None
    try:
        if cached:
            attempt = cached['attempts'][0]
            first = attempt['text']
            if attempt.get('error'):
                first_error = PdfError(attempt['error'], '首次 OCR 失败（缓存记录）。')
        else:
            first = _ocr_samples(samples, width, height, channels)
    except PdfError as exc:
        first, first_error = '', exc
    clean = re.sub(r'\s+', '', first)
    chinese = len(re.findall(r'[\u3400-\u9fff]', clean))
    company = bool(COMPANY.search(clean))
    explicit_identity = bool(re.search(
        r'(?:企业名称|公司名称|建设单位(?:名称|[（(〈]盖章[）)〉])?)[:：][_＿—\-]*'
        + COMPANY.pattern, clean))
    reasons = []
    if first_error:
        reasons.append(first_error.code)
    if len(clean) < 80 and not company:
        reasons.append('sparse_text')
    if clean and chinese / len(clean) < 0.6:
        reasons.append('garbled_text')
    if chinese and len(re.findall(r'[A-Za-z]', clean)) / chinese > 0.05:
        reasons.append('mixed_latin_review')
    if page_number < 2 and not explicit_identity:
        reasons.append('identity_missing')
    value = {'version': CACHE_VERSION, 'engine': 'tesseract',
             'lines': [{'text': t} for t in first.splitlines() if t.strip()],
             'attempts': [{'engine': 'tesseract', 'text': first}], 'issues': []}
    if first_error:
        value['attempts'][0]['error'] = first_error.code
    if reasons:
        try:
            previous = next((a for a in cached['attempts'] if a.get('engine') == 'rapidocr'), None) if cached else None
            rows = previous['rows'] if previous is not None else _rapid_lines(
                samples, width, height, channels)
            value['attempts'].append({'engine': 'rapidocr', 'rows': rows, 'reasons': reasons})
            second_chinese = sum(len(re.findall(r'[\u3400-\u9fff]', row['text'])) for row in rows)
            if rows and chinese > 20 and second_chinese < chinese * 0.8:
                value['issues'].append(['ocr_fallback_no_improvement', '补识别可读中文覆盖明显下降，保留首次结果，两路原文供复核。'])
            elif rows:
                value['engine'], value['lines'] = 'rapidocr', _layout(rows)
                value['issues'].append(['ocr_fallback_used', '低质量页面已使用本地第二引擎补识别；两路结果保留待核查。'])
                if any(len(line.get('boxes', [])) > 1 for line in value['lines']):
                    value['issues'].append(['ocr_table_layout_uncertain', '已保留同排文字框及间隔；复杂表格、空白格和跨行关系未确认，不自动推断为结构化台账。'])
            else:
                if first_error:
                    raise first_error
                value['issues'].append(['ocr_fallback_failed', '补识别未读出文字，保留首次结果。'])
        except (PdfError, OSError, ValueError) as exc:
            if first_error:
                raise first_error from exc
            value['issues'].append(['ocr_fallback_failed', f'补识别失败（{getattr(exc, "code", type(exc).__name__)}），保留首次结果。'])
    text = '\n'.join(line['text'] for line in value['lines'])
    if page_number == 0 and not COMPANY.search(re.sub(r'\s+', '', text)):
        value['issues'].append(['ocr_identity_missing', '首页未识别到完整企业名称，请对照原图核实，不能用上传参数代替原文证据。'])
    for line in value['lines']:
        if line.get('confidence', 1) < 0.9:
            value['issues'].append(['ocr_low_confidence', '存在低置信度文字，需对照原页核实。'])
        if re.search(r'\d{4}\s*年\s*\d{1,2}\s*月\s*\d+(?!\d)(?!\s*日)', line['text']):
            value['issues'].append(['ocr_date_ambiguous', '日期末尾存在未带“日”的数字，可能混入印章或线条；不得补成完整日期。'])
    # Failed recovery is deliberately not cached, so a retry can recover it.
    if cache and not any(code == 'ocr_fallback_failed' for code, _ in value['issues']):
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf8', dir=cache.parent,
                                             suffix='.tmp', delete=False) as stream:
                json.dump(value, stream, ensure_ascii=False)
                temp = Path(stream.name)
            os.replace(temp, cache)
        except OSError:
            pass  # Cache availability must not change extraction correctness.
    return value


def recognize(page):
    """单页入口（兼容调用方）：在主线程渲染并识别。"""
    from .pdf import render_ocr_page
    samples, width, height, channels, rect_text, page_number = render_ocr_page(page)
    key = (cache_key_for(samples, rect_text, page_number)
           if os.environ.get('PDF_OCR_CACHE_DIR') else None)
    return recognize_page((page_number, samples, width, height, channels, rect_text, key))
