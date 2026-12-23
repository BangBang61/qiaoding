"""把渲染好的 PNG 插入 docx 的图件占位段落。

只替换占位段落，不动图题和正文；找不到占位或没有 PNG 时保留原占位，
由导出流程决定是否降级，不在这里抛错。
"""
from __future__ import annotations

import io
import hashlib
import os
import re
import zipfile
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph
from docx.shared import Cm
from PIL import Image

from app.figures.contracts import CAPTION_RE, has_figure_placeholder, validate_index
from app.figures.paths import artifact_path

_TAG_RE = re.compile(r"〔[^〕]*〕")


def _clear_paragraph(paragraph) -> None:
    for run in list(paragraph.runs):
        run._element.getparent().remove(run._element)


def _load_document(docx_input: bytes | bytearray | str | Path):
    if hasattr(docx_input, "paragraphs") and hasattr(docx_input, "save"):
        return docx_input
    if isinstance(docx_input, (bytes, bytearray)):
        return Document(io.BytesIO(bytes(docx_input)))
    return Document(str(docx_input))


def _clean(text: str) -> str:
    return _TAG_RE.sub("", text or "").strip()


def _normalise_number(number: str) -> str:
    return re.sub(r"[^0-9.\-]", "", number or "").replace("－", "-").replace("—", "-").strip(".-")


def _caption_matches(record: dict, paragraph_text: str, following: list[str]) -> bool:
    caption = _clean(record.get("caption"))
    number = record.get("caption_number") or ""
    texts = [_clean(paragraph_text), *(_clean(text) for text in following)]
    if caption and any(caption in text for text in texts):
        return True
    if number:
        for text in texts:
            match = CAPTION_RE.match(text)
            if match and _normalise_number(match.group("number")) == _normalise_number(number):
                return True
    return False


def _following_paragraph_texts(paragraphs, position: int) -> list[str]:
    """Return the first non-empty paragraph after ``position``.

    Only one paragraph is allowed so that a placeholder without its own caption
    cannot borrow the next figure's caption and insert the wrong image.
    """
    for paragraph in paragraphs[position + 1:]:
        text = paragraph.text.strip()
        if text:
            return [text]
    return []


def _resolve_png(figures_dir: Path, record: dict) -> Path | None:
    value = record.get("png_file")
    if not value:
        return None
    try:
        path = artifact_path(figures_dir, value)
        source = (record.get("extra") or {}).get("source")
        if source is not None:
            if not isinstance(source, dict) or not isinstance(source.get("image_sha256"), str):
                return None
            if hashlib.sha256(path.read_bytes()).hexdigest() != source["image_sha256"]:
                return None
    except (ValueError, OSError, TypeError):
        return None
    return path if path.is_file() else None


def drop_unresolved_figures(docx_input: bytes | bytearray | str | Path,
                            index: dict[str, Any]) -> tuple[bytes, dict]:
    """Remove placeholder paragraphs that were not replaced by an image.

    Unsupported/tree kinds lose both the placeholder line and its caption.
    Real maps and planning failures keep the caption so the figure can be
    supplied by the enterprise or re-planned later.
    """
    validate_index(index)
    document = _load_document(docx_input)
    paragraphs = document.paragraphs
    records = [record for record in index.get("figures", [])
               if (record.get("placeholder") or "").strip()]
    used: set[int] = set()
    report: dict[str, list] = {"removed": [], "captions_kept": []}
    for position, paragraph in enumerate(paragraphs):
        text = paragraph.text.strip()
        if not text or not has_figure_placeholder(text):
            continue
        candidates = [
            (offset, record) for offset, record in enumerate(records)
            if offset not in used
            and (record.get("placeholder") or "").strip() in text
        ]
        if not candidates:
            continue
        following = _following_paragraph_texts(paragraphs, position)
        chosen = next(
            (item for item in candidates if _caption_matches(item[1], text, following)),
            candidates[0] if len(candidates) == 1 else None,
        )
        if chosen is None:
            continue
        offset, record = chosen
        used.add(offset)
        keep_caption = (record.get("kind") not in {"tree", "unsupported", "planpoint"}
                        and record.get("status") != "unsupported")
        caption_paragraph = next(
            (probe for probe in paragraphs[position + 1:] if probe.text.strip()), None)
        parent = paragraph._p.getparent()
        if parent is not None:
            parent.remove(paragraph._p)
        removed_caption = False
        if not keep_caption and caption_paragraph is not None:
            if CAPTION_RE.match(_clean(caption_paragraph.text.strip())):
                caption_parent = caption_paragraph._p.getparent()
                if caption_parent is not None:
                    caption_parent.remove(caption_paragraph._p)
                    removed_caption = True
        report["removed"].append({
            "title": record.get("title"), "kind": record.get("kind"),
            "status": record.get("status"), "caption_removed": removed_caption,
        })
        if keep_caption:
            report["captions_kept"].append(record.get("title"))
    stream = io.BytesIO()
    document.save(stream)
    return stream.getvalue(), report


def _fit_width_cm(png: Path, width_cm: float, max_height_cm: float) -> float:
    """Keep the image inside the page: cap width so height stays under the limit."""
    if not max_height_cm or max_height_cm <= 0:
        return width_cm
    try:
        with Image.open(png) as image:
            pixel_w, pixel_h = image.size
    except (OSError, ValueError):
        return width_cm
    if not pixel_w or not pixel_h:
        return width_cm
    if width_cm * pixel_h / pixel_w > max_height_cm:
        return max_height_cm * pixel_w / pixel_h
    return width_cm


def insert_index(
    docx_input: bytes | bytearray | str | Path,
    index: dict[str, Any],
    figures_dir: str | Path,
    width_cm: float = 16.0,
    max_height_cm: float = 23.0,
    output: str | Path | None = None,
) -> bytes:
    """按占位文本逐条替换为图片，返回新的 docx 字节。"""
    validate_index(index)
    base = Path(figures_dir)
    records = [
        record for record in index.get("figures", [])
        if record.get("status") == "rendered" and _resolve_png(base, record) is not None
    ]
    document = _load_document(docx_input)
    paragraphs = document.paragraphs
    used: set[int] = set()
    inserted = 0

    for position, paragraph in enumerate(paragraphs):
        text = paragraph.text.strip()
        if not text:
            continue
        candidates = [
            (offset, record) for offset, record in enumerate(records)
            if offset not in used
            and (record.get("placeholder") or "").strip()
            and (record.get("placeholder") or "").strip() in text
        ]
        if not candidates:
            continue
        following = _following_paragraph_texts(paragraphs, position)
        chosen = next(
            (item for item in candidates if _caption_matches(item[1], text, following)),
            None,
        )
        if chosen is None:
            # Legacy indexes may omit captions; match by placeholder order alone
            # rather than inserting a figure whose caption belongs elsewhere.
            chosen = next(
                (item for item in candidates if not _clean(item[1].get("caption"))),
                None,
            )
        if chosen is None:
            continue
        offset, record = chosen
        png = _resolve_png(base, record)
        if png is None:
            continue
        _clear_paragraph(paragraph)
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.paragraph_format.keep_with_next = True
        paragraph.add_run().add_picture(
            str(png), width=Cm(_fit_width_cm(png, width_cm, max_height_cm)))
        source = (record.get('extra') or {}).get('source')
        source_notes = os.environ.get('REUSE_SOURCE_NOTES', '0').strip().lower() in {
            '1', 'true', 'yes'}
        if isinstance(source, dict) and source_notes:
            details = ['来源资料：' + str(source.get('filename') or '文件名未记录')]
            if source.get('caption'):
                details.append('原图题：' + str(source['caption']))
            if source.get('material_as_of'):
                details.append('资料时间：' + str(source['material_as_of']))
            details.append('来源图待人工审核；历史资料时效及现状适用性待确认')
            element = OxmlElement('w:p')
            paragraph._p.addnext(element)
            note = Paragraph(element, paragraph._parent)
            note.add_run('；'.join(details))
            note.paragraph_format.keep_with_next = True
        used.add(offset)
        inserted += 1

    output_bytes = io.BytesIO()
    document.save(output_bytes)
    data = output_bytes.getvalue()
    if output is not None:
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    # 找不到占位或未出图时不影响导出；调用方可通过 index 状态列出待制作图件。
    return data


def count_missing(index: dict[str, Any], figures_dir: str | Path) -> list[str]:
    """返回没有成功出图的 figure_id，供交付说明使用。"""
    base = Path(figures_dir)
    missing = []
    for record in index.get("figures", []):
        if record.get("status") != "rendered" or _resolve_png(base, record) is None:
            missing.append(record.get("figure_id", ""))
    return missing


def _docx_bytes(docx_input) -> bytes:
    if isinstance(docx_input, (bytes, bytearray)):
        return bytes(docx_input)
    if hasattr(docx_input, "save"):
        stream = io.BytesIO()
        docx_input.save(stream)
        return stream.getvalue()
    return Path(docx_input).read_bytes()


def media_hashes(docx_input) -> dict[str, str]:
    """Return SHA-256 for every embedded media part in a docx package."""
    data = _docx_bytes(docx_input)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {
            name: hashlib.sha256(archive.read(name)).hexdigest()
            for name in archive.namelist()
            if name.startswith("word/media/")
        }


def verify_inserted_images(docx_input, index: dict[str, Any]) -> dict[str, Any]:
    """Prove that inserted source images kept their original bytes.

    python-docx embeds the image part as-is for PNG/JPEG; this check compares
    the media-part hashes with the source hash recorded in the figure index.
    A mismatch means the export re-encoded or replaced the image.
    """
    embedded = set(media_hashes(docx_input).values())
    expected = []
    for record in index.get("figures", []):
        source = (record.get("extra") or {}).get("source")
        if isinstance(source, dict) and source.get("image_sha256"):
            expected.append((record.get("figure_id", ""), source["image_sha256"]))
    verified = [figure_id for figure_id, digest in expected if digest in embedded]
    missing = [figure_id for figure_id, digest in expected if digest not in embedded]
    return {
        "expected": len(expected),
        "verified": len(verified),
        "missing": missing,
        "media_part_count": len(embedded),
    }
