"""Scan source DOCX figures and captions, then apply deterministic reuse gates.

This module is the stage-A prototype for reusable images: it does not decide
the final insertion by itself. It scans both lists independently, attaches
evidence (size, hash, section, OCR text), and labels each image as
high / medium / low / reject. The caller (or a later agent step) maps a
generated placeholder to an accepted image; code still performs insertion.

Run:
    python -m app.figures.source_scan --docx FILE --out DIR --target-name NAME
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
import re
import tempfile
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from docx import Document
from docx.oxml.ns import qn
from PIL import Image

from app.figures.source_refs import paragraph_image_refs, rasterize_emf

SCAN_VERSION = "source-figures-v1"
OCR_MAX_EDGE = 2400
MIN_WIDTH = 400
MIN_HEIGHT = 300
MIN_BYTES = 20_000
MAX_ASPECT = 8.0
LOW_OCR_CONFIDENCE = 0.35

CAPTION_SCAN_RE = re.compile(
    r"^(?P<prefix>附\s*)?图\s*(?P<number>\d+(?:\s*[.\-－—]\s*\d+)*)\s*[:：]?\s*(?P<label>.*?)\s*$"
)
HEADING_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百0-9]+[章节篇部分]|[一二三四五六七八九十]+[、.．]|\d{1,2}[、.．])"
)
COMPANY_RE = re.compile(
    r"[㐀-鿿A-Za-z0-9（）()·&.\-]{2,}(?:有限责任公司|股份有限公司|有限公司|分公司|公司|厂)"
)
YEAR_RE = re.compile(r"(?:19|20)\d{2}")

# Type -> keywords. OCR text and caption labels both use this dictionary.
TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("photo", ("元道经纬相机", "经纬相机", "现场拍照", "拍照", "水印", "海拔")),
    ("screenshot", ("备案证明", "审批监管平台", "在线审批", "项目代码", "网页", "截图")),
    ("planning", ("国土空间", "控制线", "用地", "管控单元", "规划分区")),
    ("process", ("工艺流程", "工艺流程图", "生产工序", "物料平衡", "水平衡", "走向")),
    ("structure", ("结构示意", "工作原理", "原理图", "结构图")),
    ("layout", ("平面布置", "厂区平面", "总平面", "车间", "仓库", "罐区", "建构筑物", "门卫")),
    ("pipeline", ("雨水管网", "污水管网", "管网", "检查井", "排放口", "管线", "雨污", "雨污分流")),
    ("accident_water", ("事故废水收集", "事故废水导流", "收集和导流", "收集与导流", "围堰", "导流沟")),
    ("receptors", ("周边关系", "敏感目标", "环境风险受体", "周边受体", "保护目标", "方位", "距离")),
    ("location", ("地理位置", "区位图", "项目位置", "行政区", "坐标")),
    ("evacuation", ("疏散路线", "疏散", "集合点", "风向标")),
    ("rescue", ("救援路线", "进厂路线", "救援通道", "引导点")),
    ("risk", ("风险源分布", "风险单元", "危险物质")),
)
TYPE_LABELS = {
    "photo": "现场照片",
    "screenshot": "网页/文件截图",
    "planning": "国土空间规划",
    "process": "工艺流程图",
    "structure": "结构示意/原理图",
    "layout": "厂区平面布置",
    "pipeline": "管网/排水",
    "accident_water": "事故废水收集导流",
    "receptors": "周边敏感目标",
    "location": "地理位置",
    "evacuation": "疏散路线",
    "rescue": "救援路线",
    "risk": "风险源分布",
    "unknown": "未识别",
}
REUSE_TYPES = {"layout", "pipeline", "accident_water", "receptors", "location",
               "evacuation", "rescue", "risk"}


def _types(text: str) -> set[str]:
    text = text or ""
    return {kind for kind, words in TYPE_RULES if any(word in text for word in words)}


def _type_label(types: Iterable[str]) -> str:
    values = [TYPE_LABELS.get(kind, kind) for kind in sorted(types)]
    return "、".join(values) if values else TYPE_LABELS["unknown"]


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("　", " ")).strip()


def _paragraph_text(element) -> str:
    return _clean("".join(element.xpath(".//w:t/text()")))


def _heading(element) -> bool:
    style = " ".join(element.xpath("./w:pPr/w:pStyle/@w:val")).lower()
    return "heading" in style or "标题" in style


def _load_engine(intra_op_num_threads: int = 4, inter_op_num_threads: int = 2):
    from rapidocr_onnxruntime import RapidOCR
    return RapidOCR(intra_op_num_threads=intra_op_num_threads,
                    inter_op_num_threads=inter_op_num_threads)


_SCAN_OCR_LOCAL = threading.local()


def _ocr_workers() -> int:
    raw = os.environ.get('FIGURE_SCAN_OCR_WORKERS', '').strip()
    if raw:
        try:
            return max(1, min(8, int(raw)))
        except ValueError:
            pass
    return max(1, min(4, os.cpu_count() or 1))


def _ocr_threads(workers: int) -> int:
    raw = os.environ.get('FIGURE_SCAN_OCR_THREADS', '').strip()
    if raw:
        try:
            return max(1, min(8, int(raw)))
        except ValueError:
            pass
    return max(1, min(4, (os.cpu_count() or 4) // max(1, workers)))


def _thread_engine(threads: int):
    engine = getattr(_SCAN_OCR_LOCAL, 'engine', None)
    if engine is None:
        engine = _load_engine(intra_op_num_threads=threads,
                              inter_op_num_threads=2 if threads >= 4 else 1)
        _SCAN_OCR_LOCAL.engine = engine
    return engine


def _cached_ocr(digest: str) -> dict | None:
    """Reuse text already recognized during DOCX extraction for the same bytes."""
    try:
        from ..reference_library.docx_ocr import cached_entry
    except Exception:
        return None
    entry = cached_entry(digest)
    if not entry or entry.get("status") not in {"ok", "low_confidence", "no_text"}:
        return None
    return {
        "status": "no_text" if entry.get("status") == "no_text" else "ok",
        "text": entry.get("text", ""),
        "confidence": entry.get("avg_confidence", 0.0),
        "lines": entry.get("lines", []),
        "reused": True,
    }


def _ocr(engine, blob: bytes) -> dict:
    if engine is None:
        return {"status": "unavailable", "text": "", "confidence": 0.0, "lines": []}
    try:
        with Image.open(io.BytesIO(blob)) as image:
            image = image.convert("RGB")
            width, height = image.size
            if max(width, height) > OCR_MAX_EDGE:
                scale = OCR_MAX_EDGE / max(width, height)
                image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))),
                                     Image.Resampling.LANCZOS)
            with tempfile.TemporaryDirectory(prefix="figure-ocr-") as tmp:
                path = Path(tmp) / "image.png"
                image.save(path, format="PNG")
                result, _ = engine(str(path))
    except Exception as exc:
        return {"status": "failed", "error": type(exc).__name__,
                "text": "", "confidence": 0.0, "lines": []}
    lines = []
    for row in result or []:
        if len(row) < 3:
            continue
        lines.append({"text": str(row[1]).strip(), "confidence": float(row[2])})
    text = " ".join(line["text"] for line in lines if line["text"])
    confidence = (sum(line["confidence"] for line in lines) / len(lines)) if lines else 0.0
    return {"status": "ok", "text": text, "confidence": round(confidence, 4), "lines": lines}


def _scan_captions(paragraphs: list) -> list[dict]:
    captions = []
    section = ""
    for index, element in enumerate(paragraphs):
        text = _paragraph_text(element)
        if not text:
            continue
        if _heading(element) or HEADING_RE.match(text):
            section = text
        match = CAPTION_SCAN_RE.match(text)
        if not match:
            continue
        number = f"{'附图' if match.group('prefix') else '图'}{match.group('number').strip()}"
        label = re.sub(r"〔[^〕]*〕", "", _clean(match.group("label"))).strip()
        if not label:
            continue
        captions.append({
            "caption_id": f"cap-{index}",
            "paragraph_index": index,
            "section": section,
            "number": number,
            "label": label,
            "text": text,
            "types": sorted(_types(label)),
        })
    return captions


def _section_map(paragraphs: list) -> list[str]:
    sections: list[str] = []
    section = ""
    for element in paragraphs:
        text = _paragraph_text(element)
        if text and (_heading(element) or HEADING_RE.match(text)):
            section = text
        sections.append(section)
    return sections


def _nearby_text(paragraphs: list, index: int, span: int = 2) -> str:
    values = []
    for offset in range(1, span + 1):
        for position in (index - offset, index + offset):
            if 0 <= position < len(paragraphs):
                text = _paragraph_text(paragraphs[position])
                if text:
                    values.append(text)
                    break
    return " | ".join(values)


def _first_text(paragraphs: list, index: int, direction: int, image_indices: set[int],
                tiny_indices: set[int], span: int = 4) -> int | None:
    """First meaningful paragraph in one direction, skipping tiny marker images."""
    positions = range(index + direction, index + direction * (span + 1), direction)
    for position in positions:
        if not 0 <= position < len(paragraphs):
            return None
        if position in tiny_indices:
            continue
        if position in image_indices:
            return None
        if _paragraph_text(paragraphs[position]):
            return position
    return None


def _caption_near(paragraphs: list, index: int, captions_by_index: dict[int, dict],
                  image_indices: set[int], tiny_indices: set[int]) -> dict | None:
    before = _first_text(paragraphs, index, -1, image_indices, tiny_indices)
    if before is not None and before in captions_by_index:
        return captions_by_index[before]
    after = _first_text(paragraphs, index, 1, image_indices, tiny_indices)
    if after is None or after not in captions_by_index:
        return None
    # A caption after an image usually belongs to the image below it, not this one.
    probe = after + 1
    while probe < len(paragraphs) and probe <= after + 3:
        if probe in tiny_indices:
            probe += 1
            continue
        if probe in image_indices:
            return None
        if _paragraph_text(paragraphs[probe]):
            break
        probe += 1
    return captions_by_index[after]


def _quality(width: int, height: int, size: int) -> dict:
    flags = []
    if width < MIN_WIDTH or height < MIN_HEIGHT or size < MIN_BYTES:
        flags.append("tiny")
    if height and (width / height > MAX_ASPECT or height / width > MAX_ASPECT):
        flags.append("extreme_aspect")
    return {"flags": flags, "tiny": "tiny" in flags}


def _subject(text: str, target_names: list[str]) -> dict:
    names = sorted(set(COMPANY_RE.findall(text or "")))
    known = {name for name in target_names if name}
    if any(name in known for name in names):
        return {"status": "ok", "names": names}
    if names:
        return {"status": "review", "names": names}
    return {"status": "unknown", "names": []}


def _timeliness(text: str, as_of: str | None) -> dict:
    years = sorted({int(year) for year in YEAR_RE.findall(text or "")})
    if not years:
        return {"status": "unknown", "years": []}
    if as_of:
        cutoff = int(str(as_of)[:4]) - 3
        if max(years) < cutoff:
            return {"status": "stale", "years": years}
    return {"status": "current", "years": years}


def _content(caption: dict | None, ocr_types: set[str]) -> dict:
    expected = set(caption["types"]) if caption else set()
    if expected and ocr_types:
        if expected & ocr_types:
            return {"status": "match", "expected": sorted(expected), "observed": sorted(ocr_types)}
        return {"status": "conflict", "expected": sorted(expected), "observed": sorted(ocr_types)}
    if ocr_types:
        return {"status": "inferred", "expected": [], "observed": sorted(ocr_types)}
    return {"status": "unknown", "expected": sorted(expected), "observed": []}


def _decision(image: dict) -> tuple[str, list[str]]:
    if image["quality"]["tiny"]:
        return "reject", ["tiny"]
    if image.get("duplicate_of"):
        return "reject", ["duplicate"]
    observed = set(image["content"]["observed"])
    expected = set(image["content"]["expected"])
    if image["content"]["status"] == "conflict":
        return "reject", ["content_conflict"]
    if observed & {"photo", "screenshot"}:
        return "reject", ["photo_or_screenshot"]
    if "planning" in observed or "planning" in expected:
        return "reject", ["not_plan_content"]
    if (observed | expected) & {"process", "structure"}:
        return "medium", ["structural_reuse_candidate"]
    if not (observed | expected) & REUSE_TYPES:
        return "low", ["unknown_type"]
    if image["quality"]["flags"]:
        return "medium", [*image["quality"]["flags"], "quality_review"]
    if image["caption"] and image["content"]["status"] == "match":
        if image["ocr"]["status"] == "ok" and image["ocr"]["confidence"] < LOW_OCR_CONFIDENCE:
            return "medium", ["low_ocr_confidence"]
        if image["subject"]["status"] == "review":
            return "medium", ["foreign_company_name"]
        if image["timeliness"]["status"] == "stale":
            return "medium", ["stale"]
        return "high", []
    if image["caption"] and image["content"]["status"] in {"inferred", "unknown"}:
        return "medium", ["caption_without_ocr_confirmation"]
    if not image["caption"] and observed & REUSE_TYPES:
        return "medium", ["no_caption_but_type_inferred"]
    return "low", ["no_specific_caption"]


def _pair_by_type(images: list[dict], captions: list[dict]) -> list[dict]:
    """Pair still-unmapped images and captions only when their types intersect."""
    used_captions = {image["caption"]["caption_id"] for image in images if image.get("caption")}
    used_images = {image["image_id"] for image in images if image.get("caption")}
    free_captions = [caption for caption in captions
                     if caption["caption_id"] not in used_captions and caption["types"]]
    free_images = [image for image in images
                   if image["image_id"] not in used_images
                   and image["decision"] != "reject"
                   and (image["content"]["observed"] or image["content"]["expected"])]
    mappings = []
    for image in free_images:
        image_types = set(image["content"]["observed"]) | set(image["content"]["expected"])
        candidates = [caption for caption in free_captions
                      if set(caption["types"]) & image_types]
        if len(candidates) != 1:
            continue
        caption = candidates[0]
        free_captions.remove(caption)
        mappings.append({
            "image_id": image["image_id"],
            "caption_id": caption["caption_id"],
            "caption": caption["text"],
            "confidence": "medium",
            "signals": ["type_match", "order"],
        })
    return mappings


def scan_docx(content: bytes, filename: str, *, target_names: list[str] | None = None,
              ocr: bool = True, as_of: str | None = None) -> dict:
    target_names = [name for name in (target_names or []) if name]
    document = Document(io.BytesIO(content))
    paragraphs = list(document.element.body.iter(qn("w:p")))
    captions = _scan_captions(paragraphs)
    sections = _section_map(paragraphs)
    use_ocr = ocr
    document_hash = hashlib.sha1(content).hexdigest()
    entries: list[dict] = []
    for index, element in enumerate(paragraphs):
        for reference in paragraph_image_refs(element):
            relationship = document.part.rels.get(reference) if reference else None
            if relationship is None or relationship.is_external:
                continue
            part = relationship.target_part
            name = str(part.partname).lower()
            blob = part.blob
            if name.endswith(('.emf', '.wmf')):
                # Visio/OLE previews are EMF/WMF; use the rasterized PNG so the
                # scan hash matches the source-catalog's ``image_sha256``.
                try:
                    blob, width, height = rasterize_emf(blob)
                except Exception:
                    continue
                image_format = "PNG"
            else:
                try:
                    with Image.open(io.BytesIO(blob)) as image:
                        width, height, image_format = image.width, image.height, image.format
                except Exception:
                    continue
            entries.append({
                "index": index, "reference": reference, "blob": blob,
                "width": width, "height": height, "format": image_format,
                "tiny": width < MIN_WIDTH or height < MIN_HEIGHT or len(blob) < MIN_BYTES,
            })
    image_indices = {entry["index"] for entry in entries if not entry["tiny"]}
    tiny_indices = {entry["index"] for entry in entries if entry["tiny"]}
    captions_by_index = {caption["paragraph_index"]: caption for caption in captions}
    images: list[dict] = []
    seen: dict[str, str] = {}
    plans = []
    pending: dict[str, bytes] = {}
    ocr_results: dict[str, dict] = {}
    for entry in entries:
        index = entry["index"]
        blob = entry["blob"]
        digest = hashlib.sha256(blob).hexdigest()
        duplicate_of = seen.get(digest)
        seen.setdefault(digest, f"p{index}:{entry['reference']}")
        caption = (None if entry["tiny"] else
                   _caption_near(paragraphs, index, captions_by_index,
                                 image_indices, tiny_indices))
        plans.append((entry, digest, duplicate_of, caption))
        if duplicate_of or entry["tiny"] or not use_ocr:
            continue
        cached = _cached_ocr(digest)
        if cached is not None:
            ocr_results[digest] = cached
        elif digest not in pending:
            pending[digest] = blob
    if pending:
        workers = _ocr_workers()
        threads = _ocr_threads(workers)

        def recognize(item):
            digest, blob = item
            return digest, _ocr(_thread_engine(threads), blob)

        items = list(pending.items())
        if workers > 1 and len(items) > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(items))) as pool:
                for digest, result in pool.map(recognize, items):
                    ocr_results[digest] = result
        else:
            for digest, result in map(recognize, items):
                ocr_results[digest] = result
    for entry, digest, duplicate_of, caption in plans:
        index = entry["index"]
        blob = entry["blob"]
        if duplicate_of:
            ocr_result = {"status": "skipped_duplicate", "text": "", "confidence": 0.0, "lines": []}
        elif entry["tiny"]:
            ocr_result = {"status": "skipped_tiny", "text": "", "confidence": 0.0, "lines": []}
        elif not use_ocr:
            ocr_result = {"status": "disabled", "text": "", "confidence": 0.0, "lines": []}
        else:
            ocr_result = ocr_results[digest]
        ocr_types = _types(ocr_result.get("text", ""))
        item = {
            "image_id": f"{document_hash}:{index}:{entry['reference']}",
            "paragraph_index": index,
            "section": sections[index] if index < len(sections) else "",
            "nearby_text": _nearby_text(paragraphs, index),
            "sha256": digest,
            "format": entry["format"],
            "width": entry["width"],
            "height": entry["height"],
            "bytes": len(blob),
            "duplicate_of": duplicate_of,
            "caption": caption,
            "ocr": ocr_result,
            "content": _content(caption, ocr_types),
            "quality": _quality(entry["width"], entry["height"], len(blob)),
            "subject": _subject(f"{caption['text'] if caption else ''} {ocr_result.get('text', '')}",
                                target_names),
            "timeliness": _timeliness(f"{caption['text'] if caption else ''} "
                                      f"{ocr_result.get('text', '')}", as_of),
            "description": "",
        }
        item["decision"], item["reasons"] = _decision(item)
        kinds = set(item["content"]["observed"]) | set(item["content"]["expected"])
        item["candidate_captions"] = [] if caption or not kinds else [
            {"caption_id": candidate["caption_id"], "text": candidate["text"],
             "paragraph_index": candidate["paragraph_index"], "types": candidate["types"]}
            for candidate in captions if set(candidate["types"]) & kinds
        ][:5]
        item["description"] = "；".join(filter(None, [
            caption["label"] if caption else "",
            _type_label(kinds),
        ]))
        images.append(item)
    mappings = [{
        "image_id": image["image_id"],
        "caption_id": image["caption"]["caption_id"],
        "caption": image["caption"]["text"],
        "confidence": "high" if image["decision"] == "high" else "medium",
        "signals": ["adjacent_caption"],
    } for image in images if image.get("caption") and image["decision"] in {"high", "medium"}]
    mappings.extend(_pair_by_type(images, captions))
    summary = Counter(image["decision"] for image in images)
    return {
        "version": SCAN_VERSION,
        "document": {"filename": filename, "sha256": hashlib.sha256(content).hexdigest()},
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "target_names": target_names,
        "captions": captions,
        "images": images,
        "mappings": mappings,
        "summary": {
            "images": len(images),
            "captions": len(captions),
            "mappings": len(mappings),
            "high": summary.get("high", 0),
            "medium": summary.get("medium", 0),
            "low": summary.get("low", 0),
            "reject": summary.get("reject", 0),
        },
    }


def render_markdown(result: dict) -> str:
    summary = result["summary"]
    lines = [
        f"# 图件扫描报告：{result['document']['filename']}",
        "",
        f"图片 {summary['images']} 张，图题 {summary['captions']} 条，候选映射 {summary['mappings']} 条。",
        f"判定：high {summary['high']}、medium {summary['medium']}、"
        f"low {summary['low']}、reject {summary['reject']}。",
        "",
        "## 图片清单",
        "",
        "| # | 段落 | 尺寸 | 图题 | 图题类型 | OCR 类型 | 主体 | 质量 | 判定 | 原因 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for index, image in enumerate(result["images"], 1):
        caption = image["caption"]["text"] if image["caption"] else "—"
        expected = _type_label(set(image["content"]["expected"]))
        observed = _type_label(set(image["content"]["observed"]))
        quality = "、".join(image["quality"]["flags"]) or "ok"
        lines.append(
            f"| {index} | p{image['paragraph_index']} | {image['width']}×{image['height']} | "
            f"{caption} | {expected} | {observed} | "
            f"{image['subject']['status']} | {quality} | {image['decision']} | "
            f"{'、'.join(image['reasons']) or '—'} |"
        )
    lines += ["", "## 图题清单", "", "| # | 图号 | 标题 | 段落 | 类型 |", "|---|---|---|---|---|"]
    for index, caption in enumerate(result["captions"], 1):
        lines.append(
            f"| {index} | {caption['number']} | {caption['label']} | "
            f"p{caption['paragraph_index']} | {_type_label(set(caption['types']))} |"
        )
    lines += ["", "## 未配对的候选（需人工/Agent 确认）", "",
              "| 图片 | 尺寸 | OCR 类型 | 候选图题 |", "|---|---|---|---|"]
    for index, image in enumerate(result["images"], 1):
        if not image.get("candidate_captions"):
            continue
        candidates = "；".join(
            f"{candidate['text']}（p{candidate['paragraph_index']}）"
            for candidate in image["candidate_captions"])
        lines.append(
            f"| #{index} p{image['paragraph_index']} | {image['width']}×{image['height']} | "
            f"{_type_label(set(image['content']['observed']))} | {candidates} |"
        )
    lines += ["", "## 候选映射", "", "| 图片 | 图题 | 置信度 | 信号 |", "|---|---|---|---|"]
    by_id = {image["image_id"]: image for image in result["images"]}
    for mapping in result["mappings"]:
        image = by_id.get(mapping["image_id"], {})
        lines.append(
            f"| {image.get('width', '?')}×{image.get('height', '?')} | "
            f"{mapping['caption']} | {mapping['confidence']} | "
            f"{'、'.join(mapping['signals'])} |"
        )
    lines += ["", "## OCR 文本（前 300 字）", ""]
    for index, image in enumerate(result["images"], 1):
        text = (image["ocr"].get("text") or "").strip()
        if text:
            lines.append(f"- #{index}：{text[:300]}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="source-scan", description="扫描 DOCX 图件并输出可复用判定")
    parser.add_argument("--docx", action="append", required=True, help="可重复指定多个 DOCX")
    parser.add_argument("--out", required=True, help="输出目录")
    parser.add_argument("--target-name", action="append", default=[], help="目标企业全称，可重复")
    parser.add_argument("--as-of", default=None, help="资料时点 YYYY-MM-DD")
    parser.add_argument("--no-ocr", action="store_true", help="只做扫描，不跑 OCR")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for path in args.docx:
        source = Path(path)
        result = scan_docx(source.read_bytes(), source.name,
                           target_names=args.target_name, ocr=not args.no_ocr, as_of=args.as_of)
        stem = source.stem
        (out / f"{stem}.json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (out / f"{stem}.md").write_text(render_markdown(result), encoding="utf-8")
        print(f"{source.name}: {result['summary']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
