"""Bounded PDF parsing and local Tesseract OCR with page-level provenance."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from .schemas import Block, Issue, ParsedReport, TableCell, TableData, TableRow

MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PAGES = 300
OCR_TARGET_DPI = 300
OCR_MAX_EDGE = 3508


class PdfError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def _ocr_workers():
    """扫描页并发上限；未配置时按 CPU 数取 1..4 路。"""
    raw = os.environ.get('PDF_OCR_WORKERS', '').strip()
    if raw:
        try:
            return max(1, min(16, int(raw)))
        except ValueError:
            pass
    return max(1, min(4, os.cpu_count() or 1))


def _tesseract_command():
    command = os.environ.get('TESSERACT_COMMAND') or shutil.which('tesseract')
    if not command and os.name == 'nt':
        installed = Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'Tesseract-OCR' / 'tesseract.exe'
        if installed.is_file():
            command = str(installed)
    if not command:
        raise PdfError('ocr_unavailable', '扫描 PDF 需要安装 Tesseract 和 chi_sim、eng 语言包，或配置 TESSERACT_COMMAND。')
    return command


def render_page_pixmap(page):
    """按 OCR 目标 DPI 渲染页面；同一页只渲染一次，供两路 OCR 共用。"""
    import pymupdf
    scale = min(OCR_TARGET_DPI / 72, OCR_MAX_EDGE / max(page.rect.width, page.rect.height))
    return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)


def render_ocr_page(page):
    """在调用线程渲染页面像素，供工作线程做 OCR（PyMuPDF 对象不跨线程使用）。"""
    pixmap = render_page_pixmap(page)
    return (pixmap.samples, pixmap.width, pixmap.height, pixmap.n,
            str(page.rect), page.number)


def _ocr_samples(samples, width, height, channels=3):
    command = _tesseract_command()
    from PIL import Image
    mode = {1: 'L', 3: 'RGB', 4: 'RGBA'}.get(channels, 'RGB')
    with tempfile.TemporaryDirectory(prefix='pdf-ocr-') as tmp:
        image = Path(tmp) / 'page.png'
        Image.frombytes(mode, (width, height), samples).save(str(image), format='PNG')
        try:
            args = [command, str(image), 'stdout', '-l', 'chi_sim+eng', '--psm', '3']
            user_data = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'tesseract' / 'tessdata'
            if not os.environ.get('TESSDATA_PREFIX') and (user_data / 'chi_sim.traineddata').is_file():
                args.extend(['--tessdata-dir', str(user_data)])
            # Page-level parallelism already uses multiple processes; keep one
            # OpenMP thread per Tesseract subprocess to avoid oversubscription.
            env = None
            if _ocr_workers() > 1 and not os.environ.get('OMP_THREAD_LIMIT'):
                env = {**os.environ, 'OMP_THREAD_LIMIT': '1'}
            result = subprocess.run(args,
                capture_output=True, timeout=90, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                env=env)
        except subprocess.TimeoutExpired as exc:
            raise PdfError('ocr_timeout', '单页 OCR 超时，请拆分文件后重试。') from exc
        except OSError as exc:
            raise PdfError('ocr_unavailable', '无法启动 Tesseract，请检查安装配置。') from exc
        if result.returncode:
            raise PdfError('ocr_failed', 'OCR 失败，请检查 Tesseract 的 chi_sim 和 eng 语言包。')
        return result.stdout.decode('utf-8', errors='replace')


def _ocr_pixmap(pixmap):
    return _ocr_samples(pixmap.samples, pixmap.width, pixmap.height, pixmap.n)


def _ocr_page(page, pixmap=None):
    if pixmap is None:
        pixmap = render_page_pixmap(page)
    return _ocr_pixmap(pixmap)


def parse_pdf(filename, content):
    if len(content) > MAX_PDF_BYTES:
        raise PdfError('pdf_too_large', 'PDF 超过 50 MiB 限制。')
    if not content.startswith(b'%PDF-'):
        raise PdfError('invalid_pdf', '文件不是有效 PDF。')
    try:
        import pymupdf
    except ImportError as exc:
        raise PdfError('pdf_backend_unavailable', '请安装 PyMuPDF 以解析 PDF。') from exc
    try:
        doc = pymupdf.open(stream=content, filetype='pdf')
    except Exception as exc:
        raise PdfError('invalid_pdf', 'PDF 损坏或无法读取。') from exc
    blocks, issues = [], []
    total = 0
    with doc:
        if doc.needs_pass:
            raise PdfError('pdf_encrypted', '请先解除 PDF 密码保护。')
        if not 0 < len(doc) <= MAX_PAGES:
            raise PdfError('pdf_page_limit', 'PDF 必须包含 1 至 300 页，请拆分后上传。')
        frames = []
        for number, page in enumerate(doc, 1):
            native_tables = []
            table_detection_failed = False
            try:
                native_tables = [table.extract() for table in page.find_tables().tables]
            except Exception:
                table_detection_failed = True
            text = page.get_text('text', sort=True).strip()
            method = 'text'
            # Raster content may coexist with a short selectable header/footer.
            images = page.get_image_info()
            large_scan = any(pymupdf.Rect(image['bbox']).get_area() >= page.rect.get_area() * 0.5 for image in images)
            if large_scan or (not text and images):
                method = 'ocr'
                text = ''
            frames.append({'number': number, 'method': method, 'text': text,
                           'native_tables': native_tables,
                           'table_detection_failed': table_detection_failed,
                           'images_present': bool(images), 'recognition': None})
        ocr_numbers = [frame['number'] for frame in frames if frame['method'] == 'ocr']
        if ocr_numbers:
            from .ocr_recovery import cache_key_for, recognize_page
            workers = _ocr_workers()
            cache_enabled = bool(os.environ.get('PDF_OCR_CACHE_DIR'))

            def prepare(number):
                samples, width, height, channels, rect_text, page_no = render_ocr_page(
                    doc[number - 1])
                key = cache_key_for(samples, rect_text, page_no) if cache_enabled else None
                return (page_no, samples, width, height, channels, rect_text, key)

            if workers > 1 and len(ocr_numbers) > 1:
                recognized = {}
                with ThreadPoolExecutor(max_workers=min(workers, len(ocr_numbers))) as pool:
                    # Render in the main thread (PyMuPDF is single-threaded); the
                    # thread pool only runs OCR on rendered pixel buffers.
                    for start in range(0, len(ocr_numbers), workers):
                        chunk = ocr_numbers[start:start + workers]
                        tasks = [prepare(number) for number in chunk]
                        outcomes = list(pool.map(recognize_page, tasks))
                        recognized.update(zip(chunk, outcomes))
            else:
                recognized = {number: recognize_page(prepare(number))
                              for number in ocr_numbers}
            for frame in frames:
                if frame['number'] in recognized:
                    frame['recognition'] = recognized[frame['number']]
        for frame in frames:
            number = frame['number']
            method = frame['method']
            recognition = frame['recognition']
            native_tables = frame['native_tables']
            if frame['table_detection_failed']:
                issues.append(Issue(code='pdf_table_detection_failed', message=f'第 {number} 页表格检测失败。', affects_completeness=True))
            if method == 'ocr':
                text = '\n'.join(line['text'] for line in recognition['lines'])
            else:
                text = frame['text']
                if frame['images_present']:
                    issues.append(Issue(code='pdf_images_unrecognized', message=f'第 {number} 页含未识别的局部图片。', affects_completeness=True))
            page_blocks = []
            rows = []
            # OCR inserts spaces between individual Chinese characters.
            text = re.sub(r'(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])', '', text) if method == 'ocr' else text
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            from app.enterprise_facts.registry import match_field
            for line_index, line in enumerate(lines):
                line = line.strip()
                if not line:
                    continue
                block_id = f'page-{number}-line-{len(page_blocks)+1}'
                # Explicit key/value pairs are preserved as a form for existing rules.
                pair = (re.split(r'\t+', line) if method == 'ocr' and '\t' in line
                        else re.split(r'[:：]\s*|\t+| {2,}', line, maxsplit=1))
                if len(pair) == 1 and match_field('company', line) and line_index + 1 < len(lines):
                    value = lines[line_index + 1]
                    if not match_field('company', value):
                        pair = [line, value]
                if recognition and recognition['engine'] == 'rapidocr' and '\t' in line:
                    # Baseline boxes are not table cells: a missing middle cell
                    # must never shift a later value under an unrelated header.
                    # Only explicit two-cell company/project forms are safe here.
                    label = pair[0].strip().rstrip(':：')
                    known = match_field('company', label) or match_field('projects', label)
                    if len(pair) != 2 or not known or any(match_field(c, pair[1]) for c in ('company', 'projects')):
                        pair = []
                if len(pair) >= 2 and all(value.strip() for value in pair):
                    rows.append(TableRow(cells=[TableCell(cell_id=f'p{number}-r{len(rows)+1}-c{i}',
                        text=value.strip(), grid_column=i) for i, value in enumerate(pair)]))
                position = {'page': number, 'extraction': method}
                if recognition:
                    position['ocr_engine'] = recognition['engine']
                    source = recognition['lines'][line_index]
                    if 'boxes' in source:
                        position['ocr_bbox'] = json.dumps(source['boxes'])
                        position['ocr_confidence'] = str(source['confidence'])
                        position['ocr_coordinate_space'] = 'rendered_pixels_long_edge_max_3508'
                    if not page_blocks:
                        position['ocr_attempts'] = json.dumps(recognition['attempts'], ensure_ascii=False)
                page_blocks.append(Block(block_id=block_id, order=0, kind='paragraph', text=line,
                    position=position))
            if method == 'text' and native_tables:
                for table_index, data in enumerate(native_tables, 1):
                    table_id = f'page-{number}-table-{table_index}'
                    table_rows = [TableRow(cells=[TableCell(cell_id=f'{table_id}-r{ri}-c{ci}',
                        text=(value or '').replace('\n', ' '), grid_column=ci)
                        for ci, value in enumerate(row)]) for ri, row in enumerate(data)]
                    page_blocks.append(Block(block_id=table_id, order=0, kind='table',
                        text='\n'.join('\t'.join(c.text for c in row.cells) for row in table_rows),
                        table=TableData(table_id=table_id, rows=table_rows),
                        position={'page': number, 'extraction': method}))
            if rows:
                table_id = f'page-{number}-form'
                page_blocks.append(Block(block_id=table_id, order=0, kind='table', text='\n'.join(
                    '\t'.join(c.text for c in row.cells) for row in rows), table=TableData(table_id=table_id, rows=rows),
                    position={'page': number, 'extraction': method}))
            if method == 'ocr':
                for code, message in dict(recognition['issues']).items():
                    issues.append(Issue(code=code, block_ids=[b.block_id for b in page_blocks],
                        message=f'第 {number} 页：{message}', affects_completeness=True))
                issues.append(Issue(code='ocr_review_required', block_ids=[b.block_id for b in page_blocks],
                    message=f'第 {number} 页使用 OCR，文字及表格结构需要人工核查。', affects_completeness=True))
            if not page_blocks:
                issues.append(Issue(code='pdf_page_empty', message=f'第 {number} 页未识别到文字。', affects_completeness=True))
            for block in page_blocks:
                block.order = len(blocks) + 1
                total += len(block.text)
                if total > 1_000_000:
                    raise PdfError('pdf_text_limit', 'PDF 提取文字超过 100 万字符。')
                blocks.append(block)
    return ParsedReport(document_id=hashlib.sha256(content).hexdigest(), filename=filename,
        parser_version='pdf-1.1', blocks=blocks, issues=issues)
