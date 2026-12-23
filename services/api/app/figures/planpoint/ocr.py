"""RapidOCR 封装：保留文字框，供落点与审计使用。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw

DEFAULT_MIN_SCORE = 0.5


@dataclass
class OcrLine:
    index: int
    text: str
    score: float
    box: list[list[float]]          # 四个角点，像素坐标
    cx: float                       # 归一化中心
    cy: float
    x0: float
    y0: float
    x1: float
    y1: float
    merged_from: list[int] = field(default_factory=list)

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def to_dict(self) -> dict:
        return {
            "index": self.index,
            "text": self.text,
            "score": round(self.score, 4),
            "box": self.box,
            "cx": round(self.cx, 6),
            "cy": round(self.cy, 6),
            "x0": round(self.x0, 6),
            "y0": round(self.y0, 6),
            "x1": round(self.x1, 6),
            "y1": round(self.y1, 6),
            "merged_from": list(self.merged_from),
        }


def _line_from_box(index: int, text: str, score: float,
                   box: Iterable[Iterable[float]], width: int, height: int) -> OcrLine:
    points = [[float(x), float(y)] for x, y in box]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    return OcrLine(
        index=index, text=text, score=float(score),
        box=[[round(x, 2), round(y, 2)] for x, y in points],
        cx=((x0 + x1) / 2.0) / width,
        cy=((y0 + y1) / 2.0) / height,
        x0=x0 / width, y0=y0 / height, x1=x1 / width, y1=y1 / height,
    )


def run_ocr(image_path: str | Path, *, min_score: float = DEFAULT_MIN_SCORE,
            engine=None) -> tuple[tuple[int, int], list[OcrLine]]:
    """识别图片文字，返回 ``(宽, 高)`` 和按从上到下排序的文字行。"""
    import numpy as np
    from rapidocr_onnxruntime import RapidOCR

    image = Image.open(image_path).convert("RGB")
    width, height = image.size
    engine = engine or RapidOCR()
    result, _ = engine(np.array(image))
    lines: list[OcrLine] = []
    for item in result or []:
        try:
            box, text, score = item
        except (TypeError, ValueError):
            continue
        text = str(text).strip()
        if not text or float(score) < min_score:
            continue
        lines.append(_line_from_box(0, text, score, box, width, height))
    lines.sort(key=lambda line: (round(line.cy, 3), line.cx))
    for index, line in enumerate(lines):
        line.index = index
    return (width, height), lines


def merge_adjacent(lines: list[OcrLine], *, max_suffix_chars: int = 3,
                   max_total_chars: int = 12) -> list[OcrLine]:
    """把上下紧邻的短后缀合并成一行，例如「成品暂存」+「区」。

    只合并短后缀，避免把「灌装机」「分散机」这类并列设备名错误合并。
    返回原始行 + 合并行；合并行编号从 1000 起，便于审计时区分。
    """
    merged: list[OcrLine] = []
    seen: set[tuple[str, int, int]] = set()
    for upper in lines:
        for lower in lines:
            if upper is lower or lower.cy <= upper.cy:
                continue
            gap = lower.y0 - upper.y1
            if gap < -0.2 * upper.height or gap > 0.9 * max(upper.height, lower.height):
                continue
            overlap = min(upper.x1, lower.x1) - max(upper.x0, lower.x0)
            if overlap <= 0 or overlap / max(1e-6, min(upper.width, lower.width)) < 0.4:
                continue
            if len(lower.text) > max_suffix_chars:
                continue
            text = upper.text + lower.text
            if len(text) > max_total_chars:
                continue
            key = (text, round(upper.x0, 3), round(lower.y1, 3))
            if key in seen:
                continue
            seen.add(key)
            xs = [upper.x0, lower.x0]
            ys = [upper.y0, lower.y0]
            merged.append(OcrLine(
                index=1000 + len(merged),
                text=text,
                score=min(upper.score, lower.score),
                box=[],
                cx=(max(upper.x1, lower.x1) + min(xs)) / 2.0,
                cy=(max(upper.y1, lower.y1) + min(ys)) / 2.0,
                x0=min(xs), y0=min(ys),
                x1=max(upper.x1, lower.x1), y1=max(upper.y1, lower.y1),
                merged_from=[upper.index, lower.index],
            ))
    return lines + merged


def save_debug(image_path: str | Path, lines: list[OcrLine],
               out_path: str | Path, used: Iterable[int] = ()) -> Path:
    """画 OCR 审计图：绿色=全部文字框，蓝色=被目标使用的文字框。"""
    from .render import load_font

    used_set = set(used)
    image = Image.open(image_path).convert("RGB")
    draw = ImageDraw.Draw(image)
    font = load_font(max(12, image.width // 90))
    for line in lines:
        if line.merged_from:
            continue
        x0, y0, x1, y1 = line.x0 * image.width, line.y0 * image.height, \
            line.x1 * image.width, line.y1 * image.height
        color = (30, 90, 220) if line.index in used_set else (30, 170, 90)
        draw.rectangle((x0, y0, x1, y1), outline=color, width=2)
        draw.text((x0, max(0, y0 - font.size - 2)), f"{line.index}:{line.text}",
                  font=font, fill=color, stroke_width=2, stroke_fill=(255, 255, 255))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out)
    return out
