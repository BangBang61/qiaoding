"""把落点标记画回平面底图（爆炸标 / 五角星 / 圆点）。"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw


def _starburst(draw: ImageDraw.ImageDraw, cx: float, cy: float,
               rx: float, ry: float, spikes: int = 12) -> None:
    points = []
    for index in range(spikes * 2):
        angle = math.pi * 2 * index / (spikes * 2) - math.pi / 2
        scale = 1.0 if index % 2 == 0 else 0.42
        points.append((cx + math.cos(angle) * rx * scale,
                       cy + math.sin(angle) * ry * scale))
    draw.polygon(points, fill=(222, 28, 22, 255), outline=(110, 0, 0, 255))


def _star(draw: ImageDraw.ImageDraw, cx: float, cy: float,
          rx: float, ry: float) -> None:
    points = []
    for index in range(10):
        angle = math.pi * 2 * index / 10 - math.pi / 2
        scale = 1.0 if index % 2 == 0 else 0.42
        points.append((cx + math.cos(angle) * rx * scale,
                       cy + math.sin(angle) * ry * scale))
    draw.polygon(points, fill=(222, 28, 22, 255), outline=(110, 0, 0, 255))


def draw_annotations(base_path: str | Path, annotations: list[dict],
                     marker: str, out_path: str | Path) -> Path:
    """在底图上按归一化坐标画标记；先 2 倍超采样再缩回原尺寸。"""
    base = Image.open(base_path).convert("RGB")
    scale = 2
    canvas = base.resize((base.width * scale, base.height * scale), Image.LANCZOS)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    for item in annotations:
        if item.get("x") is None or item.get("y") is None:
            continue
        cx, cy = item["x"] * canvas.width, item["y"] * canvas.height
        if marker == "material":
            _star(draw, cx, cy, 0.0108 * canvas.width, 0.0150 * canvas.height)
        elif marker == "point":
            r = max(8, int(0.009 * canvas.width))
            draw.ellipse((cx - r, cy - r, cx + r, cy + r),
                         fill=(222, 28, 22, 255), outline=(255, 255, 255, 255), width=3)
        else:
            _starburst(draw, cx, cy, 0.0156 * canvas.width, 0.0213 * canvas.height)
    canvas = Image.alpha_composite(canvas.convert("RGBA"), layer).convert("RGB")
    canvas = canvas.resize(base.size, Image.LANCZOS)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    return out
