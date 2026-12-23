"""落点解析：OCR 文字框偏移 + 模型坐标 + 图例/文字防误落。"""

from __future__ import annotations

from dataclasses import dataclass

from .match import Candidate, candidates, core_name, find_text_lines, normalize, pick_duplicate
from .ocr import OcrLine

LEGEND_WORDS = ("重点防渗", "废气走向", "污水走向", "污水排口", "图例")


@dataclass
class Placement:
    target_id: str
    name: str
    method: str              # ocr / vision / unresolved
    x: float | None
    y: float | None
    confidence: float
    ocr_text: str | None
    ocr_index: int | None
    reason: str
    review: str              # ok / review / unresolved

    def to_dict(self) -> dict:
        return {
            "id": self.target_id,
            "name": self.name,
            "method": self.method,
            "x": None if self.x is None else round(self.x, 6),
            "y": None if self.y is None else round(self.y, 6),
            "confidence": round(self.confidence, 3),
            "ocr_text": self.ocr_text,
            "ocr_index": self.ocr_index,
            "reason": self.reason,
            "review": self.review,
        }


def _shares_bigram(a: str, b: str) -> bool:
    a, b = normalize(a), normalize(b)
    if not a or not b:
        return False
    if len(a) <= 2 or len(b) <= 2:
        return a in b or b in a
    return any(a[i:i + 2] in b for i in range(len(a) - 1)) or \
        any(b[i:i + 2] in a for i in range(len(b) - 1))


def _merge_suffix(line: OcrLine, target: str, lines: list[OcrLine]) -> tuple[float, float, float, float]:
    """把紧跟其后的短后缀合并进来，例如「成品暂存」+「区」。"""
    core = core_name(target)
    for lower in lines:
        if lower is line or lower.cy <= line.cy or len(lower.text) > 3:
            continue
        gap = lower.y0 - line.y1
        if gap < -0.2 * line.height or gap > 0.9 * max(line.height, lower.height):
            continue
        overlap = min(line.x1, lower.x1) - max(line.x0, lower.x0)
        if overlap <= 0 or overlap / max(1e-6, min(line.width, lower.width)) < 0.4:
            continue
        if normalize(lower.text) not in core:
            continue
        return (min(line.x0, lower.x0), min(line.y0, lower.y0),
                max(line.x1, lower.x1), max(line.y1, lower.y1))
    return line.x0, line.y0, line.x1, line.y1


def ocr_position(line: OcrLine, target: str, lines: list[OcrLine],
                 image_width: int) -> tuple[float, float, tuple[float, float, float, float]]:
    """在文字框右侧放标记，避免压住文字；靠右边界时改放左侧。"""
    x0, y0, x1, y1 = _merge_suffix(line, target, lines)
    offset = max(0.012, 18.0 / max(1, image_width))
    x = x1 + offset
    if x > 0.97:
        x = x0 - offset
    return max(0.0, min(1.0, x)), (y0 + y1) / 2.0, (x0, y0, x1, y1)


def _inside(x: float, y: float, box: tuple[float, float, float, float], margin: float) -> bool:
    x0, y0, x1, y1 = box
    return x0 - margin <= x <= x1 + margin and y0 - margin <= y <= y1 + margin


def _legend_boxes(lines: list[OcrLine]) -> list[tuple[float, float, float, float]]:
    boxes = []
    for line in lines:
        if line.merged_from:
            continue
        if any(word in line.text for word in LEGEND_WORDS):
            boxes.append((line.x0, line.y0, line.x1, line.y1))
    return boxes


def _text_boxes(lines: list[OcrLine], exclude: set[int] | None = None) -> list[tuple[float, float, float, float]]:
    exclude = exclude or set()
    return [(line.x0, line.y0, line.x1, line.y1)
            for line in lines
            if not line.merged_from and line.index not in exclude and len(line.text) >= 2]


def legend_boxes(lines: list[OcrLine]) -> list[tuple[float, float, float, float]]:
    return _legend_boxes(lines)


def text_boxes(lines: list[OcrLine],
               exclude: set[int] | None = None) -> list[tuple[float, float, float, float]]:
    return _text_boxes(lines, exclude)


def inside(x: float, y: float, box: tuple[float, float, float, float],
           margin: float) -> bool:
    return _inside(x, y, box, margin)


def resolve(targets: list[dict], lines: list[OcrLine], proposals: list[dict],
            image_size: tuple[int, int]) -> list[Placement]:
    by_id = {p.get("id"): p for p in proposals if isinstance(p, dict)}
    width, _ = image_size
    legends = _legend_boxes(lines)
    all_text = _text_boxes(lines)
    results: list[Placement] = []

    for target in targets:
        tid = target["id"]
        name = target["name"]
        proposal = by_id.get(tid) or {}
        source = proposal.get("source")
        prefer = None
        if proposal.get("x") is not None and proposal.get("y") is not None:
            prefer = (float(proposal["x"]), float(proposal["y"]))

        cands = candidates(name, lines)
        chosen: Candidate | None = None
        semantic = False

        # 1) 模型明确指向某段 OCR 文字：优先采用该文字框的实际位置。
        if source == "ocr" and proposal.get("ocr_text"):
            hits = find_text_lines(lines, proposal["ocr_text"], prefer)
            if hits:
                hit = hits[0]
                chosen = Candidate(line=hit, score=0.9, exact=False)
                semantic = not _shares_bigram(core_name(name), hit.text)
        # 2) 模型没给 OCR 或给的文字找不到时，用确定性匹配兜底。
        if chosen is None and cands and cands[0].score >= 0.85:
            chosen = pick_duplicate(cands, name, prefer)

        if chosen is not None:
            x, y, box = ocr_position(chosen.line, name, lines, width)
            results.append(Placement(
                target_id=tid, name=name, method="ocr", x=x, y=y,
                confidence=0.99 if chosen.exact else 0.9,
                ocr_text=chosen.line.text, ocr_index=chosen.line.index,
                reason=("OCR 文字直接命中" if chosen.exact else "OCR 文字包含匹配"),
                review="review" if semantic else "ok",
            ))
            continue

        # 3) 模型视觉坐标：必须通过图例/文字防误落校验。
        if source == "vision" and prefer:
            x, y = prefer
            if any(_inside(x, y, box, 0.02) for box in legends):
                results.append(Placement(
                    target_id=tid, name=name, method="unresolved", x=None, y=None,
                    confidence=0.0, ocr_text=None, ocr_index=None,
                    reason="模型落点落在图例区域，已拒绝", review="unresolved",
                ))
                continue
            if any(_inside(x, y, box, 0.008) for box in all_text):
                results.append(Placement(
                    target_id=tid, name=name, method="unresolved", x=None, y=None,
                    confidence=0.0, ocr_text=None, ocr_index=None,
                    reason="模型落点压在文字标签上，已拒绝", review="unresolved",
                ))
                continue
            results.append(Placement(
                target_id=tid, name=name, method="vision", x=x, y=y,
                confidence=float(proposal.get("confidence") or 0.0),
                ocr_text=None, ocr_index=None,
                reason=proposal.get("reason") or "模型视觉定位",
                review="review",
            ))
            continue

        results.append(Placement(
            target_id=tid, name=name, method="unresolved", x=None, y=None,
            confidence=0.0, ocr_text=None, ocr_index=None,
            reason=proposal.get("reason") or "OCR 未命中，模型也未给出可用坐标",
            review="unresolved",
        ))
    return results
