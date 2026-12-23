"""雨污分流管网图渲染：在厂区底图上画管线（含流向箭头）、设施符号、标签和图例。

渲染类型：
- 管线 lines：rain（蓝，雨水）、sewage（红，污水）、accident（橙虚线，事故废水）、other（灰虚线）；
- 符号 annotations：valve（阀门）、outlet（排口）、gutter（雨水槽/沟）、pool（池体）、
  manhole（检查井）、other（其他设施）；
- 线和符号都带名称标签，右下角自动生成图例（直接画进 PNG，不依赖 Word 文本框）。

坐标沿用 planpoint spec 的 0-1 归一化约定；先 2 倍超采样绘制再缩回原图尺寸。
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

from app.figures.fonts import load_font

SUPERSAMPLE = 2

# 管线样式：颜色、线宽（相对 1600px 宽底图的像素）、虚线（实线为 None）
LINE_STYLES: dict[str, dict] = {
    "rain": {"color": (31, 119, 180), "label": "雨水管线", "width": 4.5, "dash": None},
    "sewage": {"color": (192, 57, 43), "label": "污水管线", "width": 4.5, "dash": None},
    "accident": {"color": (230, 126, 34), "label": "事故废水管线", "width": 4.5, "dash": (12, 7)},
    "other": {"color": (127, 140, 141), "label": "其他管线", "width": 4.0, "dash": (9, 6)},
}
SYMBOL_STYLES: dict[str, dict] = {
    "valve": {"color": (192, 57, 43), "label": "阀门"},
    "outlet": {"color": (31, 119, 180), "label": "排口"},
    "gutter": {"color": (41, 128, 185), "label": "雨水槽/沟"},
    "pool": {"color": (22, 160, 133), "label": "池体"},
    "berm": {"color": (121, 85, 72), "label": "围堰"},
    "manhole": {"color": (90, 90, 90), "label": "检查井"},
    "other": {"color": (90, 90, 90), "label": "设施"},
}

_INFER_COLORS = (
    (("事故", "消防", "应急"), "accident"),
    (("雨水", "雨污", "明沟", "水槽"), "rain"),
    (("污水", "废水", "化粪池"), "sewage"),
)


def _infer_role(text: str) -> str | None:
    for words, role in _INFER_COLORS:
        if any(word in (text or "") for word in words):
            return role
    return None


def _line_style(item: dict) -> dict:
    role = str(item.get("role") or "other")
    if role == "other":
        inferred = _infer_role(str(item.get("name") or ""))
        if inferred:
            role = inferred
    return LINE_STYLES.get(role, LINE_STYLES["other"])


def _symbol_role(item: dict) -> str:
    role = str(item.get("role") or "other")
    return role if role in SYMBOL_STYLES else "other"


def _symbol_color(item: dict, role: str) -> tuple[int, int, int]:
    if role in ("outlet", "gutter", "pool"):
        inferred = _infer_role(str(item.get("name") or ""))
        if inferred and inferred in LINE_STYLES:
            return LINE_STYLES[inferred]["color"]
    return SYMBOL_STYLES[role]["color"]


def _points_px(points: list, width: int, height: int) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for point in points or []:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        try:
            x, y = float(point[0]), float(point[1])
        except (TypeError, ValueError):
            continue
        out.append((x * width, y * height))
    return out


def _draw_dashed_segment(draw: ImageDraw.ImageDraw, p0: tuple[float, float],
                         p1: tuple[float, float], color, width: int,
                         dash: tuple[float, float]) -> None:
    on, off = dash
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length <= 0 or on <= 0:
        return
    ux, uy = dx / length, dy / length
    pos = 0.0
    while pos < length:
        end = min(length, pos + on)
        draw.line([(p0[0] + ux * pos, p0[1] + uy * pos),
                   (p0[0] + ux * end, p0[1] + uy * end)], fill=color, width=width)
        pos += on + off


def _draw_polyline(draw: ImageDraw.ImageDraw, pts: list[tuple[float, float]],
                   color, width: int, dash: tuple[float, float] | None) -> None:
    if len(pts) < 2:
        return
    if dash:
        for p0, p1 in zip(pts, pts[1:]):
            _draw_dashed_segment(draw, p0, p1, color, width, dash)
        return
    draw.line(pts, fill=color, width=width, joint="curve")
    radius = width / 2.0
    for x, y in (pts[0], pts[-1]):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=color)


def _draw_arrow(draw: ImageDraw.ImageDraw, pts: list[tuple[float, float]],
                color, width: int) -> None:
    if len(pts) < 2:
        return
    end = pts[-1]
    prev = None
    for candidate in reversed(pts[:-1]):
        if math.hypot(end[0] - candidate[0], end[1] - candidate[1]) >= max(4.0, width * 1.6):
            prev = candidate
            break
    if prev is None:
        prev = pts[-2]
    dx, dy = end[0] - prev[0], end[1] - prev[1]
    length = math.hypot(dx, dy)
    if length <= 0:
        return
    angle = math.atan2(dy, dx)
    size = max(width * 3.0, 14.0)
    spread = 0.46
    left = (end[0] - size * math.cos(angle - spread), end[1] - size * math.sin(angle - spread))
    right = (end[0] - size * math.cos(angle + spread), end[1] - size * math.sin(angle + spread))
    draw.polygon([end, left, right], fill=color)


def _line_midpoint(pts: list[tuple[float, float]]) -> tuple[float, float]:
    if not pts:
        return (0.0, 0.0)
    segments = list(zip(pts, pts[1:]))
    total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in segments)
    if total <= 0:
        return pts[0]
    half = total / 2.0
    acc = 0.0
    for a, b in segments:
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg > 0 and acc + seg >= half:
            t = (half - acc) / seg
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
        acc += seg
    return pts[-1]


def _draw_symbol(draw: ImageDraw.ImageDraw, cx: float, cy: float,
                 role: str, color, r: float) -> None:
    line_w = max(2, int(round(r * 0.22)))
    halo = r * 1.5
    draw.ellipse((cx - halo, cy - halo, cx + halo, cy + halo), fill=(255, 255, 255, 255))
    if role == "valve":
        w, h = r * 1.0, r * 0.72
        for poly in (
            [(cx - w, cy - h), (cx - w, cy + h), (cx, cy)],
            [(cx + w, cy - h), (cx + w, cy + h), (cx, cy)],
        ):
            draw.polygon(poly, fill=(255, 255, 255, 255))
            draw.line(poly + [poly[0]], fill=color, width=line_w, joint="curve")
        draw.line([(cx, cy), (cx, cy - r * 1.15)], fill=color, width=line_w)
        draw.line([(cx - r * 0.55, cy - r * 1.15), (cx + r * 0.55, cy - r * 1.15)],
                  fill=color, width=line_w)
    elif role == "outlet":
        draw.ellipse((cx - r * 0.9, cy - r * 0.9, cx + r * 0.9, cy + r * 0.9),
                     fill=(255, 255, 255, 255), outline=color, width=line_w)
        draw.ellipse((cx - r * 0.32, cy - r * 0.32, cx + r * 0.32, cy + r * 0.32), fill=color)
        ax1 = cx + r * 1.75
        draw.line([(cx + r * 0.9, cy), (ax1, cy)], fill=color, width=line_w)
        draw.polygon([(ax1 + r * 0.4, cy), (ax1 - r * 0.15, cy - r * 0.38),
                      (ax1 - r * 0.15, cy + r * 0.38)], fill=color)
    elif role == "gutter":
        pts = [(cx - r * 0.85, cy - r * 0.8), (cx - r * 0.85, cy + r * 0.8),
               (cx + r * 0.85, cy + r * 0.8), (cx + r * 0.85, cy - r * 0.8)]
        draw.line(pts, fill=color, width=line_w, joint="curve")
        draw.line([(cx - r * 1.15, cy - r * 0.8), (cx - r * 0.55, cy - r * 0.8)],
                  fill=color, width=line_w)
        draw.line([(cx + r * 0.55, cy - r * 0.8), (cx + r * 1.15, cy - r * 0.8)],
                  fill=color, width=line_w)
    elif role == "pool":
        draw.rounded_rectangle((cx - r * 1.15, cy - r * 0.8, cx + r * 1.15, cy + r * 0.8),
                               radius=r * 0.3, fill=(224, 247, 241, 255),
                               outline=color, width=line_w)
        thin = max(1, line_w // 2)
        draw.line([(cx - r * 0.65, cy), (cx + r * 0.65, cy)], fill=color, width=thin)
        draw.line([(cx - r * 0.45, cy + r * 0.35), (cx + r * 0.45, cy + r * 0.35)],
                  fill=color, width=thin)
    elif role == "berm":
        # 梯形坝体 + 斜线填充：围堰/挡水坎
        pts = [(cx - r * 1.25, cy + r * 0.75), (cx - r * 0.65, cy - r * 0.75),
               (cx + r * 0.65, cy - r * 0.75), (cx + r * 1.25, cy + r * 0.75)]
        draw.polygon(pts, fill=(255, 248, 225, 255))
        draw.line(pts + [pts[0]], fill=color, width=line_w, joint="curve")
        thin = max(1, line_w // 2)
        for offset in (-0.45, 0.0, 0.45):
            draw.line([(cx + r * offset - r * 0.18, cy + r * 0.55),
                       (cx + r * offset + r * 0.18, cy - r * 0.55)],
                      fill=color, width=thin)
    elif role == "manhole":
        draw.ellipse((cx - r * 0.7, cy - r * 0.7, cx + r * 0.7, cy + r * 0.7),
                     fill=(255, 255, 255, 255), outline=color, width=line_w)
        draw.line([(cx - r * 0.35, cy), (cx + r * 0.35, cy)],
                  fill=color, width=max(1, line_w // 2))
    else:
        draw.ellipse((cx - r * 0.55, cy - r * 0.55, cx + r * 0.55, cy + r * 0.55),
                     fill=color, outline=(255, 255, 255, 255), width=max(1, line_w // 2))


def _rect_overlap(a, b, margin: float = 0.0) -> bool:
    return not (a[2] + margin < b[0] or b[2] + margin < a[0]
                or a[3] + margin < b[1] or b[3] + margin < a[1])


def _place_label(draw: ImageDraw.ImageDraw, text: str, anchor: tuple[float, float],
                 font, occupied: list[tuple[float, float, float, float]],
                 canvas_size: tuple[int, int], color=(17, 17, 17, 255),
                 force: bool = False) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    width, height = canvas_size
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    pad_x, pad_y = font.size * 0.25, font.size * 0.16
    gap = font.size * 0.35
    x, y = anchor
    candidates = [
        (x + gap, y - th / 2),
        (x - gap - tw, y - th / 2),
        (x - tw / 2, y - gap - th),
        (x - tw / 2, y + gap),
        (x + gap, y - th - gap * 0.4),
        (x - gap - tw, y - th - gap * 0.4),
    ]
    chosen = None
    for cx, cy in candidates:
        rect = (cx - pad_x, cy - pad_y, cx + tw + pad_x, cy + th + pad_y)
        if rect[0] < 2 or rect[1] < 2 or rect[2] > width - 2 or rect[3] > height - 2:
            continue
        if any(_rect_overlap(rect, other, 2.0) for other in occupied):
            continue
        chosen = (cx, cy, rect)
        break
    if chosen is None:
        if not force:
            return None
        cx, cy = candidates[0]
        rect = (cx - pad_x, cy - pad_y, cx + tw + pad_x, cy + th + pad_y)
        chosen = (cx, cy, rect)
    cx, cy, rect = chosen
    occupied.append(rect)
    draw.rounded_rectangle(rect, radius=pad_y * 1.4, fill=(255, 255, 255, 235))
    draw.text((cx, cy - bbox[1]), text, font=font, fill=color)
    return rect


def _legend_entries(spec: dict) -> tuple[list[dict], list[dict]]:
    """按实际出现的角色生成图例条目，固定顺序。"""
    lines = spec.get("lines") if isinstance(spec.get("lines"), list) else []
    annotations = spec.get("annotations") if isinstance(spec.get("annotations"), list) else []
    line_roles = []
    for item in lines:
        style = _line_style(item if isinstance(item, dict) else {})
        if style not in line_roles:
            line_roles.append(style)
    line_labels = spec.get("line_labels") or {}
    ordered_lines = []
    for role in ("rain", "sewage", "accident", "other"):
        style = LINE_STYLES[role]
        if style not in line_roles:
            continue
        if line_labels.get(role):
            style = {**style, "label": str(line_labels[role])}
        ordered_lines.append(style)
    symbol_roles = []
    for item in annotations:
        if not isinstance(item, dict):
            continue
        role = _symbol_role(item)
        if role not in symbol_roles:
            symbol_roles.append(role)
    ordered_symbols = [role for role in
                       ("valve", "outlet", "gutter", "pool", "berm", "manhole", "other")
                       if role in symbol_roles]
    return ordered_lines, ordered_symbols


def draw_drainage(base_path: str | Path, spec: dict, out_path: str | Path) -> Path:
    """在底图上画雨污管线、设施符号、标签和图例，保存为 PNG。"""
    base = Image.open(base_path).convert("RGB")
    scale = SUPERSAMPLE
    canvas = base.resize((base.width * scale, base.height * scale), Image.LANCZOS)
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    width, height = canvas.size
    # unit：1 个“1600px 宽底图设计像素”对应的画布像素（含超采样）
    unit = max(1.0, max(base.size) / 1600.0) * scale

    label_font = load_font(max(10, int(round(15 * unit))))
    line_font = load_font(max(9, int(round(13 * unit))))
    legend_font = load_font(max(10, int(round(14 * unit))))
    occupied: list[tuple[float, float, float, float]] = []

    # 1) 管线：白色描边打底 + 彩色线 + 箭头
    lines = spec.get("lines") if isinstance(spec.get("lines"), list) else []
    line_geometry: list[tuple[dict, list[tuple[float, float]], dict]] = []
    for item in lines:
        if not isinstance(item, dict):
            continue
        pts = _points_px(item.get("points") or [], width, height)
        if len(pts) < 2:
            continue
        style = _line_style(item)
        line_geometry.append((item, pts, style))
    for item, pts, style in line_geometry:
        line_w = max(2, int(round(style["width"] * unit)))
        casing = (255, 255, 255, 230)
        _draw_polyline(draw, pts, casing, line_w + max(2, int(round(2.0 * unit))), None)
    for item, pts, style in line_geometry:
        line_w = max(2, int(round(style["width"] * unit)))
        dash = style.get("dash")
        dash_px = ((dash[0] * unit, dash[1] * unit) if dash else None)
        _draw_polyline(draw, pts, style["color"] + (255,), line_w, dash_px)
        _draw_arrow(draw, pts, style["color"] + (255,), line_w)

    # 2) 设施符号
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
        color = _symbol_color(item, role)
        cx, cy = x * width, y * height
        _draw_symbol(draw, cx, cy, role, color + (255,), symbol_radius)
        symbol_positions.append((item, cx, cy, role, color))

    # 3) 图例几何（先算出占位，让标签避开；最后再绘制在图面最上层）
    legend_lines, legend_symbols = _legend_entries(spec)
    role_labels = spec.get("role_labels") or {}
    legend_texts = ([style["label"] for style in legend_lines]
                    + [str(role_labels.get(role) or SYMBOL_STYLES[role]["label"])
                       for role in legend_symbols])
    max_label_w = max((draw.textlength(t, font=legend_font) for t in legend_texts), default=0.0)
    legend_rect = _legend_geometry(width, height, legend_font, len(legend_lines),
                                   len(legend_symbols), max_label_w, unit)
    if legend_rect is not None:
        occupied.append(legend_rect)

    # 4) 标签：先管线名，再符号名
    midpoint_anchors: dict[int, tuple[float, float]] = {}
    for item, pts, style in line_geometry:
        mid = _line_midpoint(pts)
        midpoint_anchors[id(item)] = mid
    for item, pts, style in line_geometry:
        name = str(item.get("name") or style["label"])
        mid = midpoint_anchors[id(item)]
        _place_label(draw, name, mid, line_font, occupied, (width, height),
                     color=(style["color"][0] // 2, style["color"][1] // 2,
                            style["color"][2] // 2, 255))
    for item, cx, cy, role, color in symbol_positions:
        name = str(item.get("name") or role_labels.get(role) or SYMBOL_STYLES[role]["label"])
        _place_label(draw, name, (cx, cy), label_font, occupied, (width, height))

    # 5) 图例
    if legend_rect is not None:
        _draw_legend(draw, legend_rect, legend_lines, legend_symbols,
                     legend_font, unit=unit, symbol_labels=role_labels)

    composited = Image.alpha_composite(canvas.convert("RGBA"), layer).convert("RGB")
    composited = composited.resize(base.size, Image.LANCZOS)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    composited.save(out)
    return out


def _legend_rows(line_count: int, symbol_count: int) -> int:
    return line_count + symbol_count


def _legend_geometry(width: int, height: int, font,
                     line_count: int, symbol_count: int,
                     max_label_w: float,
                     unit: float) -> tuple[float, float, float, float] | None:
    rows = _legend_rows(line_count, symbol_count)
    if rows == 0:
        return None
    row_h = font.size * 1.9
    pad = font.size * 0.6
    sample_w = font.size * 2.4
    gap = font.size * 0.5
    title_h = font.size * 1.7
    panel_w = pad * 2 + sample_w + gap + max(max_label_w, font.size * 2.0)
    panel_h = pad * 2 + title_h + rows * row_h
    margin = max(4.0, 0.018 * width)
    x0 = width - margin - panel_w
    y0 = height - margin - panel_h
    if x0 < 0 or y0 < 0:
        return None
    return (x0, y0, x0 + panel_w, y0 + panel_h)


def _draw_legend(draw: ImageDraw.ImageDraw,
                 rect: tuple[float, float, float, float],
                 line_styles: list[dict], symbol_roles: list[str],
                 font, *, unit: float,
                 symbol_labels: dict | None = None) -> None:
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
    for style in line_styles:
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
        _draw_arrow(draw, [(sx0, cy), (sx1, cy)], color, width)
        label_bbox = draw.textbbox((0, 0), style["label"], font=font)
        draw.text((sx1 + gap, cy - (label_bbox[3] - label_bbox[1]) / 2.0 - label_bbox[1]),
                  style["label"], font=font, fill=(17, 17, 17, 255))
        cursor_y += row_h
    for role in symbol_roles:
        cy = cursor_y + row_h / 2.0
        cx = x0 + pad + sample_w / 2.0
        style = SYMBOL_STYLES[role]
        _draw_symbol(draw, cx, cy, role, style["color"] + (255,), 8.5 * unit)
        label = str((symbol_labels or {}).get(role) or style["label"])
        label_bbox = draw.textbbox((0, 0), label, font=font)
        draw.text((x0 + pad + sample_w + gap,
                   cy - (label_bbox[3] - label_bbox[1]) / 2.0 - label_bbox[1]),
                  label, font=font, fill=(17, 17, 17, 255))
        cursor_y += row_h
