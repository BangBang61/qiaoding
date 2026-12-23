"""Explicit AI-approved bindings from placeholders to source images.

The AI judge only proposes a source caption/image; this module converts the
judgement into a frozen map consumed by ``attach_source_figures``. Insertion
still uses the original image file and is hash-verified after export.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from app.storage import atomic_json

BINDING_VERSION = "figure-bindings-v1"
CAPTION_NUMBER_RE = re.compile(
    r"^(?:附\s*)?图\s*\d+(?:\s*[.\-－—]\s*\d+)*\s*[:：]?\s*"
)
_TAG_RE = re.compile(r"〔[^〕]*〕")
_SPACE_RE = re.compile(r"[\s　]+")
_COMPANY_NAME_RE = re.compile(
    r"[一-龥A-Za-z0-9（）()·]{2,40}(?:有限责任公司|股份有限公司|有限公司|集团|厂|研究院|中心)"
)


def normalize_title(text: str) -> str:
    value = _TAG_RE.sub("", str(text or ""))
    value = CAPTION_NUMBER_RE.sub("", value.strip())
    value = _SPACE_RE.sub("", value)
    return value.strip("：:，,。.;；、")


def _rank(confidence: str | None) -> int:
    return {"high": 3, "medium": 2, "low": 1}.get(str(confidence or ""), 0)


def build_bindings(scan: dict, source_images: list[dict]) -> dict:
    """Map normalized caption title -> verified source image metadata."""
    by_hash = {image.get("image_sha256"): image for image in source_images
               if image.get("image_sha256")}
    captions = {caption["caption_id"]: caption for caption in scan.get("captions", [])}
    bindings: dict[str, dict] = {}
    conflicts: list[str] = []
    for image in scan.get("images", []):
        final = image.get("final_decision")
        if final not in {"high", "medium", "structural_reuse"}:
            continue
        judgement = image.get("ai_judgment") or {}
        caption = image.get("caption") or {}
        caption_text = caption.get("text") or ""
        match_id = judgement.get("match_caption_id")
        if match_id and match_id in captions:
            caption_text = captions[match_id].get("text") or caption_text
        title = normalize_title(caption_text)
        source = by_hash.get(image.get("sha256"))
        if not title or source is None:
            continue
        candidate = {
            "image_id": source.get("image_id"),
            "png_file": source.get("png_file"),
            "image_sha256": source.get("image_sha256"),
            "caption": caption_text,
            "source_filename": source.get("filename"),
            "confidence": judgement.get("confidence"),
            "decision": "structural_reuse" if final == "structural_reuse" else "verbatim",
            "review_status": "pending",
        }
        existing = bindings.get(title)
        if existing is None or _rank(candidate["confidence"]) > _rank(existing["confidence"]):
            if existing is not None:
                conflicts.append(title)
            bindings[title] = candidate
        elif _rank(candidate["confidence"]) == _rank(existing["confidence"]):
            conflicts.append(title)
    return {
        "version": BINDING_VERSION,
        "bindings": bindings,
        "conflicts": sorted(set(conflicts)),
    }


TYPE_RULES = (
    ("layout", ("平面布置", "总平面", "厂区平面")),
    ("accident_water", ("事故废水收集", "事故废水导流", "收集和导流", "收集与导流")),
    ("pipeline", ("管网", "雨水", "污水", "排水", "雨污", "事故废水", "走向")),
    ("receptors", ("受体", "敏感目标", "保护目标", "周边关系")),
    ("location", ("地理位置", "区位", "项目位置")),
    ("evacuation", ("疏散", "集合点")),
    ("rescue", ("救援路线", "救援通道", "进厂路线", "应急车辆路线")),
    ("risk", ("风险源", "风险单元")),
)

# "污水" and "走向" both map to ``pipeline`` above, so a wastewater flow
# diagram can otherwise satisfy an exhaust-gas flow diagram.  Keep the media
# dimensions separate and require the candidate to carry every medium named by
# the target title.
_AIR_TERMS = ("废气", "有组织", "排气筒", "排气口", "DA001", "DA002")
_RAIN_TERMS = ("雨水", "雨污")
_SEWAGE_TERMS = ("污水", "废水", "事故废水", "雨污")
_SURFACE_TERMS = ("地表水",)


def _media_tags(text: str) -> set[str]:
    key = normalize_title(text)
    tags: set[str] = set()
    if any(term in key for term in _AIR_TERMS):
        tags.add("air")
    if any(term in key for term in _RAIN_TERMS):
        tags.add("rain")
    if any(term in key for term in _SEWAGE_TERMS):
        tags.add("sewage")
    if any(term in key for term in _SURFACE_TERMS):
        tags.add("surface")
    return tags


def _media_compatible(target: str, candidate: str) -> bool:
    """Reject bindings that cross air / rain / sewage / surface-water media."""
    target_tags = _media_tags(target)
    if not target_tags:
        # 目标只写了“管网/管线/走向”等未指明介质的词（如排水管网图）时，
        # 不能拿带明确介质标签的来源图（如废气走向图）兜底。
        if _title_types(target) & {"pipeline"}:
            return not _media_tags(candidate)
        return True
    return target_tags <= _media_tags(candidate)


def _title_types(text: str) -> set[str]:
    key = normalize_title(text)
    return {kind for kind, words in TYPE_RULES if any(word in key for word in words)}


def lookup_binding(bindings: dict, title: str) -> dict | None:
    """Exact, unique containment, then unique semantic-type match.

    Every fallback is guarded by ``_media_compatible`` so a wastewater flow
    diagram cannot be used for an exhaust-gas flow diagram (or vice versa).
    """
    key = normalize_title(title)
    if key in bindings:
        return bindings[key]
    if len(key) < 4:
        return None
    candidates = [binding for name, binding in bindings.items()
                  if (key in name or name in key) and _media_compatible(key, name)]
    if len(candidates) == 1:
        return candidates[0]
    kinds = _title_types(key)
    if kinds:
        candidates = [binding for name, binding in bindings.items()
                      if _title_types(name) & kinds and _media_compatible(key, name)]
        if len(candidates) == 1:
            return candidates[0]
    return None


def _company_names(text: str) -> list[str]:
    return [_SPACE_RE.sub("", match.group(0)) for match in _COMPANY_NAME_RE.finditer(text or "")]


def _foreign_company(image: dict, company_name: str | None) -> bool:
    """来源图的语义标签/上下文里出现别的企业名时，视为错绑源图，不覆盖。"""
    if not company_name:
        return False
    target = _SPACE_RE.sub("", company_name)
    names = [*_company_names(image.get("semantic_label") or ""),
             *_company_names(image.get("context") or "")]
    return bool(names) and not any(name in target or target in name for name in names)


def apply_bindings(index: dict, bindings: dict, images: list[dict],
                   *, company_name: str | None = None) -> list[str]:
    """Apply explicit bindings to figure records; return applied figure ids.

    ``company_name`` 传入时，来源图标签/上下文里出现其他企业名的绑定会被跳过，
    避免把别家公司的附图（如模板残留的清源水务图）覆盖到本企业地图类图件上。
    """
    if not bindings:
        return []
    by_id = {image.get("image_id"): image for image in images if image.get("image_id")}
    by_hash = {image.get("image_sha256"): image for image in images
               if image.get("image_sha256")}
    applied = []
    for record in index.get("figures", []):
        binding = lookup_binding(bindings, record.get("title") or "")
        if not binding or record.get("status") == "rendered" and record.get("extra", {}).get("source"):
            continue
        image = by_id.get(binding.get("image_id")) or by_hash.get(binding.get("image_sha256"))
        if image is None:
            continue
        if _foreign_company(image, company_name):
            continue
        record.update(status="rendered", png_file=image["png_file"], review_status="pending")
        extra = record.setdefault("extra", {})
        extra["source"] = dict(image)
        extra["binding"] = {
            "decision": binding.get("decision"),
            "confidence": binding.get("confidence"),
            "caption": binding.get("caption"),
        }
        record["note"] = "AI 映射的来源图，待人工审核"
        record.pop("error", None)
        applied.append(record.get("figure_id", ""))
    return applied


def load_bindings(path: str | Path) -> dict[str, dict]:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    bindings = value.get("bindings")
    if not isinstance(bindings, dict):
        return {}
    return {str(key): item for key, item in bindings.items() if isinstance(item, dict)}


def write_bindings(path: str | Path, bindings: dict) -> None:
    atomic_json(Path(path), bindings)
