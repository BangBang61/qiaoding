"""应急疏散路线图渲染：在厂区底图上画疏散路线（带方向箭头）、点位符号、标签和图例。

渲染类型：
- 路线 lines：main（绿色实线，主疏散路线）、alternate（蓝色虚线，备用疏散路线）、
  other（灰色虚线，其他路线）；折线 points 按疏散方向从起点到终点排列，
  沿线绘制多枚方向箭头（35%、70%、终点），终点箭头最醒目；
- 符号 annotations：assembly（集合点）、exit（出口）、warning（警戒范围）、
  windsock（风向标）、other（其他点位）；
- 路线和符号都带名称标签，右下角自动生成图例（直接画进 PNG，不依赖 Word 文本框）。

坐标沿用 planpoint spec 的 0-1 归一化约定；先 2 倍超采样绘制再缩回原图尺寸。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

from app.figures.fonts import load_font

from .drainage_render import (
    SUPERSAMPLE,
    _draw_dashed_segment,
    _draw_polyline,
    _legend_geometry,
    _line_midpoint,
    _place_label,
    _points_px,
)

# 路线样式：颜色、线宽（相对 1600px 宽底图的像素）、虚线（实线为 None）
ROUTE_STYLES: dict[str, dict] = {
    "main": {"color": (22, 163, 74), "label": "主疏散路线", "width": 5.0, "dash": None},
    "alternate": {"color": (37, 99, 235), "label": "备用疏散路线", "width": 4.5,
                  "dash": (12, 7)},
    "other": {"color": (107, 114, 128), "label": "其他路线", "width": 4.0, "dash": (9, 6)},
}
SYMBOL_STYLES: dict[str, dict] = {
    "assembly": {"color": (22, 163, 74), "label": "集合点"},
    "exit": {"color": (37, 99, 235), "label": "出口"},
    "warning": {"color": (217, 119, 6), "label": "警戒范围"},
    "windsock": {"color": (124, 58, 237), "label": "风向标"},
    "other": {"color": (90, 90, 90), "label": "其他点位"},
}

_INFER_ROUTES = (
    (("备用", "次", "临时"), "alternate"),
    (("主", "疏散", "逃生", "撤离"), "main"),
)


def _route_style(item: dict) -> dict:
    role = str(item.get("role") or "other")
    if role not in ROUTE_STYLES:
        role = "other"
    if role == "other":
        text = str(item.get("name") or "")
        for words, inferred in _INFER_ROUTES:
            if any(word in text for word in words):
                role = inferred
                break
    return ROUTE_STYLES.get(role, ROUTE_STYLES["other"])


def _symbol_role(item: dict) -> str:
    role = str(item.get("role") or "other")
    return role if role in SYMBOL_STYLES else "other"


def _arrowhead(draw: ImageDraw.ImageDraw, tip: tuple[float, float],
               direction: tuple[float, float], color, width: int) -> None:
    length = math.hypot(direction[0], direction[1])
    if length <= 0:
        return
    angle = math.atan2(direction[1], direction[0])
    size = max(width * 3.2, 15.0)
    spread = 0.48
    left = (tip[0] - size * math.cos(angle - spread),
            tip[1] - size * math.sin(angle - spread))
    right = (tip[0] - size * math.cos(angle + spread),
             tip[1] - size * math.sin(angle + spread))
    draw.polygon([tip, left, right], fill=color)


def _point_at_fraction(pts: list[tuple[float, float]],
                       fraction: float) -> tuple[tuple[float, float],
                                                  tuple[float, float]] | None:
    """按弧长取折线上 fraction 处的点和该段方向。"""
    segments = [(a, b) for a, b in zip(pts, pts[1:])]
    total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in segments)
    if total <= 0 or not segments:
        return None
    target = max(0.0, min(1.0, fraction)) * total
    acc = 0.0
    for index, (a, b) in enumerate(segments):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg <= 0:
            continue
        if acc + seg >= target or index == len(segments) - 1:
            t = max(0.0, min(1.0, (target - acc) / seg))
            point = (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
            return point, (b[0] - a[0], b[1] - a[1])
        acc += seg
    return None


def _draw_direction_arrows(draw: ImageDraw.ImageDraw, pts: list[tuple[float, float]],
                           color, width: int) -> None:
    """沿路线在 35%、70%、终点处画方向箭头，明确疏散方向。"""
    drawn: list[tuple[float, float]] = []
    for fraction in (0.35, 0.70, 1.0):
        found = _point_at_fraction(pts, fraction)
        if found is None:
            continue
        point, direction = found
        if any(math.hypot(point[0] - x, point[1] - y) < max(width * 2.0, 10.0)
               for x, y in drawn):
            continue
        _arrowhead(draw, point, direction, color, width)
        drawn.append(point)


def _draw_symbol(draw: ImageDraw.ImageDraw, cx: float, cy: float,
                 role: str, color, r: float) -> None:
    line_w = max(2, int(round(r * 0.22)))
    halo = r * 1.5
    draw.ellipse((cx - halo, cy - halo, cx + halo, cy + halo), fill=(255, 255, 255, 255))
    if role == "assembly":
        # 绿色圆牌 + 白色三角：集合点
        draw.ellipse((cx - r * 1.15, cy - r * 1.15, cx + r * 1.15, cy + r * 1.15),
                     fill=(240, 253, 244, 255), outline=color, width=line_w)
        draw.polygon([(cx, cy - r * 0.68), (cx - r * 0.62, cy + r * 0.45),
                      (cx + r * 0.62, cy + r * 0.45)], fill=color)
    elif role == "exit":
        # 门框 + 向外箭头：出口
        draw.rectangle((cx - r * 0.85, cy - r * 0.95, cx + r * 0.15, cy + r * 0.95),
                       fill=(255, 255, 255, 255), outline=color, width=line_w)
        ax0, ax1 = cx + r * 0.35, cx + r * 1.5
        draw.line([(ax0, cy), (ax1, cy)], fill=color, width=line_w)
        draw.polygon([(ax1 + r * 0.45, cy), (ax1 - r * 0.15, cy - r * 0.42),
                      (ax1 - r * 0.15, cy + r * 0.42)], fill=color)
    elif role == "warning":
        # 黄色警示三角 + 感叹号：警戒范围
        tri = [(cx, cy - r * 1.05), (cx - r * 1.18, cy + r * 0.85),
               (cx + r * 1.18, cy + r * 0.85)]
        draw.polygon(tri, fill=(254, 240, 138, 255))
        draw.line(tri + [tri[0]], fill=color, width=line_w, joint="curve")
        draw.line([(cx, cy - r * 0.45), (cx, cy + r * 0.18)], fill=color,
                  width=max(2, line_w))
        dot = max(1.5, r * 0.14)
        draw.ellipse((cx - dot, cy + r * 0.42 - dot, cx + dot, cy + r * 0.42 + dot),
                     fill=color)
    elif role == "windsock":
        draw.line([(cx - r * 0.75, cy + r * 0.9), (cx - r * 0.75, cy - r * 1.0)],
                  fill=color, width=line_w)
        draw.polygon([(cx - r * 0.75, cy - r * 1.0), (cx + r * 0.95, cy - r * 0.72),
                      (cx + r * 0.6, cy - r * 0.42), (cx - r * 0.75, cy - r * 0.55)],
                     fill=color)
    else:
        draw.ellipse((cx - r * 0.55, cy - r * 0.55, cx + r * 0.55, cy + r * 0.55),
                     fill=color, outline=(255, 255, 255, 255), width=max(1, line_w // 2))


def _legend_entries(spec: dict) -> tuple[list[dict], list[str]]:
    lines = spec.get("lines") if isinstance(spec.get("lines"), list) else []
    annotations = spec.get("annotations") if isinstance(spec.get("annotations"), list) else []
    route_styles = []
    for item in lines:
        style = _route_style(item if isinstance(item, dict) else {})
        if style not in route_styles:
            route_styles.append(style)
    ordered_routes = [ROUTE_STYLES[role] for role in ("main", "alternate", "other")
                      if ROUTE_STYLES[role] in route_styles]
    symbol_roles = []
    for item in annotations:
        if not isinstance(item, dict):
            continue
        role = _symbol_role(item)
        if role not in symbol_roles:
            symbol_roles.append(role)
    ordered_symbols = [role for role in ("assembly", "exit", "warning", "windsock", "other")
                       if role in symbol_roles]
    return ordered_routes, ordered_symbols


def _draw_legend(draw: ImageDraw.ImageDraw,
                 rect: tuple[float, float, float, float],
                 route_styles: list[dict], symbol_roles: list[str],
                 font, *, unit: float) -> None:
    x0, y0, x1, y1 = rect
    draw.rounded_rectangle(rect, radius=font.size * 0.35, fill=(255, 255, 255, 245),
                           outline=(60, 60, 60, 255), width=max(1, int(round(1.2 * unit))))
    row_h = font.size * 1.9
    pad = font.size * 0.6
    sample_w = font.size * 2.4
    gap = font.size * 0.5
    title_h = font.size * 1.7
    bbox = draw.textbbox((0, 0), "图例", font=font)
    draw.text((x0 + pad, y0 + pad - bbox[1]), "图例", font=font, fill=(17, 17, 17, 255))
    cursor_y = y0 + pad + title_h
    for style in route_styles:
        cy = cursor_y + row_h / 2.0
        sx0 = x0 + pad
        sx1 = sx0 + sample_w
        color = style["color"] + (255,)
        width = max(2, int(round(4.0 * unit)))
        dash = style.get("dash")
        if dash:
            _draw_dashed_segment(draw, (sx0, cy), (sx1, cy), color, width,
                                 (dash[0] * unit, dash[1] * unit))
        else:
            draw.line([(sx0, cy), (sx1, cy)], fill=color, width=width)
        _arrowhead(draw, (sx1, cy), (1.0, 0.0), color, width)
        label_bbox = draw.textbbox((0, 0), style["label"], font=font)
        draw.text((sx1 + gap, cy - (label_bbox[3] - label_bbox[1]) / 2.0 - label_bbox[1]),
                  style["label"], font=font, fill=(17, 17, 17, 255))
        cursor_y += row_h
    for role in symbol_roles:
        cy = cursor_y + row_h / 2.0
        cx = x0 + pad + sample_w / 2.0
        style = SYMBOL_STYLES[role]
        _draw_symbol(draw, cx, cy, role, style["color"] + (255,), 8.5 * unit)
        label = style["label"]
        label_bbox = draw.textbbox((0, 0), label, font=font)
        draw.text((x0 + pad + sample_w + gap,
                   cy - (label_bbox[3] - label_bbox[1]) / 2.0 - label_bbox[1]),
                  label, font=font, fill=(17, 17, 17, 255))
        cursor_y += row_h


def draw_evacuation(base_path: str | Path, spec: dict, out_path: str | Path) -> Path:
    """在底图上画疏散路线、方向箭头、点位符号、标签和图例，保存为 PNG。"""
    base = Image.open(base_path).convert("RGB")
    scale = SUPERSAMPLE
    canvas = base.resize((base.width * scale, base.height * scale), Image.LANCZOS)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    width, height = canvas.size
    unit = max(1.0, max(base.size) / 1600.0) * scale

    label_font = load_font(max(10, int(round(15 * unit))))
    line_font = load_font(max(9, int(round(13 * unit))))
    legend_font = load_font(max(10, int(round(14 * unit))))
    occupied: list[tuple[float, float, float, float]] = []

    # 1) 路线：白色描边打底 + 彩色线 + 方向箭头
    lines = spec.get("lines") if isinstance(spec.get("lines"), list) else []
    line_geometry: list[tuple[dict, list[tuple[float, float]], dict]] = []
    for item in lines:
        if not isinstance(item, dict):
            continue
        pts = _points_px(item.get("points") or [], width, height)
        if len(pts) < 2:
            continue
        line_geometry.append((item, pts, _route_style(item)))
    for _item, pts, style in line_geometry:
        line_w = max(2, int(round(style["width"] * unit)))
        casing = (255, 255, 255, 235)
        _draw_polyline(draw, pts, casing, line_w + max(2, int(round(2.5 * unit))), None)
    for _item, pts, style in line_geometry:
        line_w = max(2, int(round(style["width"] * unit)))
        dash = style.get("dash")
        dash_px = ((dash[0] * unit, dash[1] * unit) if dash else None)
        color = style["color"] + (255,)
        _draw_polyline(draw, pts, color, line_w, dash_px)

    # 2) 点位符号
    annotations = spec.get("annotations") if isinstance(spec.get("annotations"), list) else []
    symbol_radius = 12.0 * unit
    symbol_positions: list[tuple[dict, float, float, str, tuple[int, int, int]]] = []
    for item in annotations:
        if not isinstance(item, dict):
            continue
        try:
            x, y = float(item.get("x")), float(item.get("y"))
        except (TypeError, ValueError):
            continue
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            continue
        role = _symbol_role(item)
        color = SYMBOL_STYLES[role]["color"]
        cx, cy = x * width, y * height
        _draw_symbol(draw, cx, cy, role, color + (255,), symbol_radius)
        symbol_positions.append((item, cx, cy, role, color))

    # 2.5) 方向箭头画在符号之上，避免终点箭头被出口/集合点符号遮住
    for _item, pts, style in line_geometry:
        line_w = max(2, int(round(style["width"] * unit)))
        _draw_direction_arrows(draw, pts, style["color"] + (255,), line_w)

    # 3) 图例几何（先占位，标签避开；最后绘制在最上层）
    route_styles, symbol_roles = _legend_entries(spec)
    legend_texts = ([style["label"] for style in route_styles]
                    + [SYMBOL_STYLES[role]["label"] for role in symbol_roles])
    max_label_w = max((draw.textlength(t, font=legend_font) for t in legend_texts), default=0.0)
    legend_rect = _legend_geometry(width, height, legend_font, len(route_styles),
                                   len(symbol_roles), max_label_w, unit)
    if legend_rect is not None:
        occupied.append(legend_rect)

    # 4) 标签：先路线名，再点位名
    for item, pts, style in line_geometry:
        name = str(item.get("name") or style["label"])
        mid = _line_midpoint(pts)
        _place_label(draw, name, mid, line_font, occupied, (width, height),
                     color=(style["color"][0] // 2, style["color"][1] // 2,
                            style["color"][2] // 2, 255))
    for item, cx, cy, role, _color in symbol_positions:
        name = str(item.get("name") or SYMBOL_STYLES[role]["label"])
        _place_label(draw, name, (cx, cy), label_font, occupied, (width, height))

    # 5) 图例
    if legend_rect is not None:
        _draw_legend(draw, legend_rect, route_styles, symbol_roles,
                     legend_font, unit=unit)

    composited = Image.alpha_composite(canvas.convert("RGBA"), layer).convert("RGB")
    composited = composited.resize(base.size, Image.LANCZOS)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    composited.save(out)
    return out
