"""Task-bound original images, copied without inventing spatial information."""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from PIL import Image

from app.enterprise_facts.source_catalog import load_source_catalog, _inside
from app.figures.bindings import apply_bindings
from app.figures.contracts import CAPTION_RE, validate_index
from app.figures.paths import artifact_path
from app.figures.source_refs import paragraph_image_refs, rasterize_emf
from app.storage import atomic_json

MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_PART_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
# 与 source_scan 保持同一“小图”口径：风玫瑰、图标等不参与来源图绑定。
MIN_SOURCE_WIDTH = 400
MIN_SOURCE_HEIGHT = 300
MIN_SOURCE_BYTES = 20_000
def _tiny_refs(document, paragraphs: list) -> set[str]:
    tiny: set[str] = set()
    for paragraph in paragraphs:
        for ref in paragraph_image_refs(paragraph):
            rel = document.part.rels.get(ref)
            if rel is None or rel.is_external:
                continue
            part = rel.target_part
            name = str(part.partname).lower()
            if name.endswith(('.emf', '.wmf')):
                continue  # 矢量图按内容判断，不按像素尺寸
            blob = part.blob
            try:
                with Image.open(io.BytesIO(blob)) as image:
                    width, height = image.size
            except Exception:
                continue
            if width < MIN_SOURCE_WIDTH or height < MIN_SOURCE_HEIGHT or len(blob) < MIN_SOURCE_BYTES:
                tiny.add(ref)
    return tiny


def _has_meaningful_image(paragraph, tiny: set[str]) -> bool:
    return any(ref not in tiny for ref in paragraph_image_refs(paragraph))


class SourceImageLimitError(ValueError):
    """A source exceeds bounded image extraction resource limits."""

# Conservative type aliases: image order and filenames never influence matching.
_TYPES = {
    'layout': ('总平面', '平面布置'),
    'location': ('地理位置', '区位图'),
    'receptors': ('周边环境风险受体', '周边受体'),
    'rain': ('雨水管网',),
    'sewage': ('污水管网',),
    'supplies': ('应急物资分布',),
    'evacuation': ('疏散路线',),
    'rescue': ('救援路线', '进厂路线', '救援通道'),
    'risk': ('风险源分布',),
    'wastewater': ('事故废水走向',),
    'drainage': ('雨污分流', '雨污路线', '雨污管网', '雨污管线'),
    'accident_water': ('事故废水收集', '事故废水导流', '收集和导流', '收集与导流'),
    'response': ('应急响应程序', '响应程序图'),
}


def _normal(text):
    return re.sub(r'[\W_\d]+', '', CAPTION_RE.sub(lambda m: m.group('label'), text or ''))


def _types(text):
    return {kind for kind, words in _TYPES.items() if any(w in text for w in words)}


def _extract(content, doc, base):
    if len(content) > MAX_ARCHIVE_BYTES:
        raise SourceImageLimitError('compressed_source_too_large')
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        parts = archive.infolist()
        if (len(parts) > 2048 or sum(p.file_size for p in parts) > MAX_UNCOMPRESSED_BYTES
                or any(p.file_size > MAX_PART_BYTES for p in parts)):
            raise SourceImageLimitError('docx_decompression_limit')
    document = Document(io.BytesIO(content))
    paragraphs = list(document.element.body.iter(qn('w:p')))
    texts = [''.join(p.xpath('.//w:t/text()')).strip() for p in paragraphs]
    tiny = _tiny_refs(document, paragraphs)
    section = ''
    images = []
    for position, paragraph in enumerate(paragraphs):
        text = texts[position]
        style = paragraph.xpath('./w:pPr/w:pStyle/@w:val')
        if text and (style and ('heading' in style[0].lower() or '标题' in style[0])):
            section = text
        refs = paragraph_image_refs(paragraph)
        if not refs:
            continue
        adjacent = []
        for direction in (1, -1):
            for offset in range(1, 4):
                other = position + direction * offset
                if not 0 <= other < len(paragraphs):
                    break
                # 小图标/风玫瑰不打断图题邻接关系。
                if _has_meaningful_image(paragraphs[other], tiny):
                    break
                candidate = texts[other]
                if candidate:
                    # A preceding caption belongs to the previous meaningful
                    # image, not to this one; ignore only-tiny image paragraphs.
                    if (direction == -1 and CAPTION_RE.match(candidate) and other > 0
                            and _has_meaningful_image(paragraphs[other - 1], tiny)):
                        break
                    adjacent.append(candidate)
                    break
        captions = [s for s in [text, *adjacent] if CAPTION_RE.match(s)]
        caption = captions[0] if len(captions) == 1 else ''
        context = text or section
        # Conflicting adjacent captions deliberately provide no semantic label.
        label = caption or (context if not captions else '')
        for ref in refs:
            if ref in tiny:
                continue
            rel = document.part.rels.get(ref)
            if rel is None or rel.is_external:
                continue
            part = rel.target_part
            name = str(part.partname).lower()
            blob = part.blob
            try:
                if name.endswith(('.emf', '.wmf')):
                    data, width, height = rasterize_emf(blob)
                    # image_sha256 必须与 png_file 的实际字节一致，否则插入器
                    # 的字节校验会把这图判为“未插入”；原 EMF 哈希单独保留。
                    digest = hashlib.sha256(data).hexdigest()
                    relative = f'source-images/{digest}.png'
                    target = artifact_path(base, relative)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    length = len(data)
                    original_digest = hashlib.sha256(blob).hexdigest()
                else:
                    with Image.open(io.BytesIO(blob)) as image:
                        if image.width * image.height > MAX_IMAGE_PIXELS:
                            raise SourceImageLimitError('image_pixel_limit')
                        width, height = image.size
                        image.verify()
                        fmt = image.format
                    ext = {'PNG':'png','JPEG':'jpg','GIF':'gif','BMP':'bmp','TIFF':'tiff'}.get(fmt)
                    if ext is None:
                        continue
                    digest = hashlib.sha256(blob).hexdigest()
                    relative = f'source-images/{digest}.{ext}'
                    target = artifact_path(base, relative)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(blob)
                    length = len(blob)
                    original_digest = digest
            except Exception:
                # 单张来源图损坏或矢量转换失败，不影响其他图。
                continue
            images.append({'image_id': f"{doc['document_id']}:{position}:{ref}",
                           'document_id':doc['document_id'], 'source_sha256':doc['sha256'],
                           'filename':doc['filename'], 'archive_path':doc['archive_path'],
                           'material_as_of':doc.get('material_as_of'),
                           'caption':caption, 'context':context, 'semantic_label':label,
                           'image_sha256':digest, 'original_sha256':original_digest,
                           'png_file':relative,
                           'width':width, 'height':height, 'bytes':length,
                           'review_status':'pending'})
    return images


def build_source_figure_catalog(data_dir, task_id: str, figures_dir) -> dict:
    """Extract images only from hash/path-verified registered target originals."""
    base = Path(figures_dir)
    source = load_source_catalog(data_dir, task_id, cache_dir=artifact_path(base, 'source-cache'))
    result = {'version':1, 'task_id':task_id, 'source_version':source['version'], 'images':[],
              'coverage':{'issues':list(source['coverage']['issues'])}}
    root = Path(data_dir) / 'enterprise-facts' / task_id
    for doc in source['documents']:
        try:
            path = _inside(root, doc['archive_path'])
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != doc['sha256']:
                raise ValueError('source_hash_mismatch')
            if Path(doc['filename']).suffix.lower() != '.docx':
                result['coverage']['issues'].append({'code':'source_image_format_unsupported', 'document_id':doc['document_id'], 'detail':'仅支持 DOCX 来源图；DOC/PDF 等格式未提取'})
                continue
            result['images'].extend(_extract(content, doc, base))
        except Exception as exc:
            result['coverage']['issues'].append({'code':'source_image_extraction_failed', 'document_id':doc['document_id'], 'detail':type(exc).__name__})
    result['coverage']['status'] = 'incomplete' if result['coverage']['issues'] else 'available'
    result['coverage']['image_count'] = len(result['images'])
    atomic_json(artifact_path(base, 'source-catalog.json'), result)
    return result


def attach_source_figures(index: dict, data_dir, task_id: str, figures_dir,
                          *, bindings: dict | None = None,
                          company_name: str | None = None) -> dict:
    """Attach AI bindings first, then unique semantic matches.

    Explicit bindings come from the judged source scan and always point at a
    hash-verified original image. Unbound placeholders keep the old semantic
    behaviour; missing or ambiguous ones remain placeholders.
    """
    validate_index(index)
    catalog = build_source_figure_catalog(data_dir, task_id, figures_dir)
    index['source_coverage'] = catalog['coverage']
    applied = apply_bindings(index, bindings or {}, catalog['images'],
                             company_name=company_name)
    if applied:
        index['bindings_applied'] = applied
    for record in index.get('figures', []):
        if (record.get('extra') or {}).get('binding'):
            continue
        title = record.get('title') or ''
        kinds = _types(title)
        candidates = []
        for image in catalog['images']:
            label = image['semantic_label']
            if label and ((_normal(title) and _normal(title) == _normal(label)) or (kinds and kinds == _types(label))):
                candidates.append(image)
        extra = record.setdefault('extra', {})
        if extra.pop('source', None) is not None:
            record.update(status='placeholder', png_file=None)
        if not candidates and record.get('kind') == 'planpoint' and record.get('status') == 'rendered':
            # 平面图落点已用企业底图自动生成叠加层，不算“缺少来源图”。
            extra['source_match'] = {'status': 'overlay_generated', 'candidate_ids': []}
            continue
        extra['source_match'] = {'status':'matched' if len(candidates)==1 else 'ambiguous' if candidates else 'missing', 'candidate_ids':[c['image_id'] for c in candidates]}
        if len(candidates) == 1:
            image = candidates[0]
            record.update(status='rendered', png_file=image['png_file'], review_status='pending')
            extra['source'] = dict(image)
            record['note'] = '原始资料来源图，待人工审核；历史资料时效及现状适用性待确认'
            record.pop('error', None)
        elif candidates:
            record['note'] = '来源图语义匹配存在歧义，未自动选择；待人工审核'
    atomic_json(artifact_path(Path(figures_dir), 'index.json'), index)
    return index
