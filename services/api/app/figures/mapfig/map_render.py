"""在拼接好的卫星底图上叠加标注：中心点位、圈层、比例尺、指北针、图例。

输入坐标统一约定：
- ``center`` / ``points`` 传入 **GCJ-02**（与丰图地理编码、POI 结果一致）；
- 模块内部先转 WGS-84 再换算像素，避免整体偏移。

出图为 300 dpi PNG，供现有多图件绑定流程插入正文。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Iterable, Sequence

from PIL import Image, ImageDraw, ImageFont

from app.figures.fonts import load_font

from .map_tiles import TiandituTiles, gcj02_to_wgs84, lonlat_to_pixel, meters_per_pixel

# 视觉参数
RED = (214, 32, 28, 255)
WHITE = (255, 255, 255, 255)
BLACK = (30, 30, 30, 255)
RING = (230, 0, 0, 210)
GREY = (90, 90, 90, 255)
ATTRIBUTION = "底图 © 国家地理信息公共服务平台 天地图"

SCALE_STEPS_M = (10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)


def _text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str,
          font: ImageFont.FreeTypeFont, fill=WHITE, halo=BLACK, anchor="mm",
          stroke: int = 2) -> None:
    """带描边的文字：卫星底图上白字黑边才看得清。"""
    draw.text(xy, text, font=font, fill=fill, anchor=anchor,
              stroke_width=stroke, stroke_fill=halo)


def _text_rect(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str,
               font: ImageFont.FreeTypeFont, anchor: str, stroke: int = 2):
    return draw.textbbox(xy, text, font=font, anchor=anchor, stroke_width=stroke)


def _overlaps(a, b) -> bool:
    return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])


def _place_label(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str,
                 font: ImageFont.FreeTypeFont, occupied: list, width: int, height: int,
                 prefer_left: bool):
    """给点位名称找不压住已有文字的位置：优先同侧上方，其次换边/下方。"""
    x, y = xy
    if prefer_left:
        candidates = [(x - 14, y, "rm"), (x - 14, y - 24, "rm"),
                      (x + 14, y - 18, "lm"), (x, y + 26, "mm")]
    else:
        candidates = [(x + 14, y, "lm"), (x + 14, y - 24, "lm"),
                      (x - 14, y - 18, "rm"), (x, y + 26, "mm")]
    chosen = candidates[0]
    chosen_rect = None
    for position in candidates:
        rect = _text_rect(draw, position[:2], text, font, position[2])
        inside = 0 <= rect[0] and rect[2] <= width and 0 <= rect[1] and rect[3] <= height
        if inside and not any(_overlaps(rect, other) for other in occupied):
            chosen, chosen_rect = position, rect
            break
    if chosen_rect is None:
        chosen_rect = _text_rect(draw, chosen[:2], text, font, chosen[2])
    occupied.append(chosen_rect)
    return chosen[:2], chosen[2]


def _pin(draw: ImageDraw.ImageDraw, xy: tuple[float, float], r: int = 7) -> None:
    x, y = xy
    draw.ellipse((x - r, y - r, x + r, y + r), fill=RED, outline=WHITE, width=2)
    draw.line((x, y - r, x, y - r * 3), fill=RED, width=2)


def _alpha_shape(canvas: Image.Image, painter) -> None:
    """在独立图层上画形状再合成，才能得到真正的半透明填充（ImageDraw 直接画会覆盖 alpha）。"""
    overlay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    painter(ImageDraw.Draw(overlay))
    canvas.alpha_composite(overlay)


def _ring_circle(canvas: Image.Image, center: tuple[float, float], radius: float,
                 color=RING, width: int = 2, fill=None, dashed: bool = True,
                 dash_deg: float = 4.0, gap_deg: float = 3.0) -> None:
    """圈层：可选半透明填充；实线或虚线描边。"""
    if radius <= 0:
        return
    cx, cy = center
    box = (cx - radius, cy - radius, cx + radius, cy + radius)
    if fill:
        # spec 经 JSON 往返后 ring_fill 变成 list，PIL 只接受 int/tuple。
        if not isinstance(fill, (int, tuple)):
            fill = tuple(int(value) for value in fill)
        _alpha_shape(canvas, lambda d: d.ellipse(box, fill=fill))
    draw = ImageDraw.Draw(canvas)
    if not dashed:
        draw.ellipse(box, outline=color, width=width)
        return
    angle = 0.0
    while angle < 360:
        draw.arc(box, start=angle, end=min(angle + dash_deg, 360), fill=color, width=width)
        angle += dash_deg + gap_deg


def _fmt_ring(meters: int, unit: str = "auto") -> str:
    if unit == "m":
        return f"{meters}米"
    if meters < 1000:
        return f"{meters} m"
    value = round(meters / 1000.0, 1)
    return f"{value:g} km"


def _scale_bar(draw: ImageDraw.ImageDraw, xy: tuple[int, int], mpp: float,
               font: ImageFont.FreeTypeFont, max_px: int = 240, unit: str = "auto") -> None:
    chosen = SCALE_STEPS_M[0]
    for step in SCALE_STEPS_M:
        if step / mpp <= max_px:
            chosen = step
        else:
            break
    length = chosen / mpp
    x0, y0 = xy
    x1 = x0 + length
    tick = 8
    draw.line((x0, y0, x1, y0), fill=WHITE, width=4)
    draw.line((x0, y0, x1, y0), fill=BLACK, width=2)
    for x in (x0, x1):
        draw.line((x, y0 - tick, x, y0 + tick), fill=WHITE, width=4)
        draw.line((x, y0 - tick, x, y0 + tick), fill=BLACK, width=2)
    _text(draw, (x0, y0 + tick + 12), "0", font, anchor="ma")
    _text(draw, (x1, y0 + tick + 12), _fmt_ring(chosen, unit), font, anchor="ma")


def _north_arrow(draw: ImageDraw.ImageDraw, xy: tuple[int, int], size: int,
                 font: ImageFont.FreeTypeFont) -> None:
    x, y = xy
    half = size // 2
    draw.polygon([(x, y - half), (x - half // 2, y + half // 2), (x, y + half // 4),
                  (x + half // 2, y + half // 2)], fill=WHITE, outline=BLACK, width=2)
    _text(draw, (x, y + half + 14), "N", font, anchor="mm", stroke=2)


def _legend(draw: ImageDraw.ImageDraw, xy: tuple[int, int], entries: Sequence[tuple[str, tuple[int, int, int, int]]],
            font: ImageFont.FreeTypeFont) -> None:
    x, y = xy
    line_h = 34
    box_w = 300
    draw.rectangle((x, y, x + box_w, y + line_h * len(entries) + 16), fill=(255, 255, 255, 235), outline=BLACK)
    for i, (label, color) in enumerate(entries):
        cy = y + 20 + i * line_h
        draw.ellipse((x + 14, cy - 6, x + 26, cy + 6), fill=color, outline=WHITE, width=1)
        draw.text((x + 36, cy), label, font=font, fill=BLACK, anchor="lm")


def _rect_hit(start: tuple[float, float], rect: Sequence[float]) -> tuple[float, float] | None:
    """从 ``start`` 指向矩形中心，返回射线与矩形边界的最近交点；起点在框内返回 None。"""
    sx, sy = start
    x0, y0, x1, y1 = (float(value) for value in rect)
    if x0 <= sx <= x1 and y0 <= sy <= y1:
        return None
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    dx, dy = cx - sx, cy - sy
    hits: list[float] = []
    if dx != 0:
        for x in (x0, x1):
            t = (x - sx) / dx
            if t > 0:
                y = sy + t * dy
                if y0 - 1e-6 <= y <= y1 + 1e-6:
                    hits.append(t)
    if dy != 0:
        for y in (y0, y1):
            t = (y - sy) / dy
            if t > 0:
                x = sx + t * dx
                if x0 - 1e-6 <= x <= x1 + 1e-6:
                    hits.append(t)
    if not hits:
        return None
    t = min(hits)
    return sx + t * dx, sy + t * dy


def _distance_line(draw: ImageDraw.ImageDraw, start: tuple[float, float],
                   end: tuple[float, float], *, color=(255, 214, 0, 255),
                   width: int = 3) -> None:
    """带黑边的距离连线（无箭头）。"""
    if math.hypot(end[0] - start[0], end[1] - start[1]) < 2:
        return
    for line_width, line_color in ((width + 3, (0, 0, 0, 255)), (width, color)):
        draw.line((start[0], start[1], end[0], end[1]),
                  fill=line_color, width=line_width)


def _polygon(canvas: Image.Image, xy: Sequence[tuple[float, float]],
             color=RED, width: int = 5, fill=None) -> None:
    """画厂界多边形：粗描边 + 可选半透明填充。"""
    pts = list(xy)
    if len(pts) < 3:
        return
    # spec 经 JSON 往返后颜色变成 list，PIL 只接受 int/tuple。
    if isinstance(color, list):
        color = tuple(int(value) for value in color)
    if isinstance(fill, list):
        fill = tuple(int(value) for value in fill)
    if fill:
        _alpha_shape(canvas, lambda d: d.polygon(pts, fill=fill))
    ImageDraw.Draw(canvas).line(pts + [pts[0]], fill=color, width=width, joint="curve")


def _centroid(xy: Sequence[tuple[float, float]]) -> tuple[float, float]:
    return sum(p[0] for p in xy) / len(xy), sum(p[1] for p in xy) / len(xy)


def render_location_map(
    center_gcj: tuple[float, float],
    *,
    zoom: int = 16,
    size: tuple[int, int] = (2400, 1600),
    title: str = "",
    rings_m: Iterable[int] = (500, 1000, 3000),
    center_label: str = "",
    points: Sequence[dict] = (),
    polygons: Sequence[dict] = (),
    out_path: str | Path,
    dpi: int = 300,
    tiles: TiandituTiles | None = None,
    show_legend: bool = True,
    ring_solid: bool = False,
    ring_fill=None,
    ring_label_angle: float = 45.0,
    ring_unit: str = "auto",
    scale_position: str = "left",
    show_north: bool = True,
    village_boxes: bool = False,
) -> Path:
    """合成一张带标注的卫星位置图。

    ``points`` 每项: ``{"name": str, "lng": float, "lat": float}``，坐标为 GCJ-02。
    ``polygons`` 每项: ``{"name": str, "coords": [(lng, lat), ...]}``，坐标为 GCJ-02；
    可选 ``"color"``、``"fill"``（RGBA 颜色）。
    ``village_boxes=True`` 时用 OCR 识别底图村名并用建筑分割模型框出村落范围，
    失败时静默跳过，不影响出图。
    """
    width, height = size
    client = tiles or TiandituTiles()
    clng, clat = gcj02_to_wgs84(*center_gcj)
    canvas = client.stitch(clng, clat, zoom, width, height, layers=("img", "cia"))
    polygons = list(polygons)
    village_overlays: list[dict] = []
    if village_boxes:
        try:
            from .village_boxes import (
                VILLAGE_COLOR,
                VILLAGE_FILL,
                detect_village_boxes,
            )
            ring_radius = max((float(value) for value in rings_m), default=0.0)
            if ring_radius > 0:
                for box in detect_village_boxes(
                        (clng, clat), zoom=zoom, size=(width, height),
                        radius_m=ring_radius, tiles=client):
                    polygons.append({
                        "name": box["name"],
                        "coords": box["coords"],
                        "color": VILLAGE_COLOR,
                        "fill": VILLAGE_FILL,
                        "width": 4,
                        "label_color": (255, 255, 255, 255),
                        "label_halo": (0, 0, 0, 255),
                    })
                    village_overlays.append({
                        "rect": box.get("bbox_px"),
                        "distance_text": box.get("distance_text") or "",
                    })
        except Exception:  # noqa: BLE001 - 框选失败不能影响地图出图
            import logging
            logging.getLogger(__name__).warning("村落范围框选失败，跳过", exc_info=True)
    draw = ImageDraw.Draw(canvas)

    cx, cy = lonlat_to_pixel(clng, clat, zoom)
    ox, oy = cx - width / 2.0, cy - height / 2.0  # 画布左上角对应的世界像素
    mpp = meters_per_pixel(clat, zoom)

    # 画布缩小取景时同步缩小字号，保持插入 Word 后的物理字高基本一致，
    # 避免厂界自适应画布把标签放大到压满地图。
    font_scale = min(1.0, max(0.55, width / 2400.0))
    title_font = load_font(max(20, int(round(44 * font_scale))))
    label_font = load_font(max(14, int(round(30 * font_scale))))
    small_font = load_font(max(12, int(round(24 * font_scale))))

    # 先给中心点位/图题预留文字区域，点位名称再按需换边，避免压住“项目位置”。
    occupied: list = [(width / 2 - 12, height / 2 - 36, width / 2 + 12, height / 2 + 12)]
    center_label_xy = None
    if center_label:
        center_label_xy = (width / 2, height / 2 - 28)
        occupied.append(_text_rect(draw, center_label_xy, center_label, label_font, "mb"))

    # 厂界多边形：先描边，名称最后画，避免被框线压住
    poly_px: list[tuple[list[tuple[float, float]], dict]] = []
    for poly in polygons:
        pixels = []
        for lng, lat in poly.get("coords") or ():
            plng, plat = gcj02_to_wgs84(float(lng), float(lat))
            px, py = lonlat_to_pixel(plng, plat, zoom)
            pixels.append((px - ox, py - oy))
        if len(pixels) < 3:
            continue
        _polygon(canvas, pixels, color=poly.get("color", RED),
                 width=int(poly.get("width", 6)), fill=poly.get("fill"))
        poly_px.append((pixels, poly))

    # 圈层 + 半径连线（项目位置 -> 圈层外延，标距离）
    for meters in rings_m:
        radius = meters / mpp
        if radius * 2 >= min(width, height):
            continue
        _ring_circle(canvas, (width / 2, height / 2), radius,
                     fill=ring_fill, dashed=not ring_solid)
        ang = math.radians(ring_label_angle)
        ring_text = _fmt_ring(meters, ring_unit)
        ex, ey = width / 2 + radius * math.cos(ang), height / 2 - radius * math.sin(ang)
        draw.line((width / 2, height / 2, ex, ey), fill=RING, width=2)
        mx, my = (width / 2 + ex) / 2.0, (height / 2 + ey) / 2.0
        # 距离标在连线中点一侧，避免压在线上
        nx, ny = math.sin(ang), math.cos(ang)
        lx, ly = mx + nx * 20.0, my + ny * 20.0
        _text(draw, (lx, ly), ring_text, label_font, fill=(255, 80, 60, 255))
        occupied.append(_text_rect(draw, (lx, ly), ring_text, label_font, "mm"))

    # 村落范围连线：从村落框连到项目位置，连线中段标注距离（无箭头）
    for overlay in village_overlays:
        rect = overlay.get("rect")
        text = overlay.get("distance_text")
        if not rect or not text:
            continue
        center_xy = (width / 2.0, height / 2.0)
        edge_xy = _rect_hit(center_xy, rect)
        if edge_xy is None:
            continue
        _distance_line(draw, edge_xy, center_xy)
        dx, dy = center_xy[0] - edge_xy[0], center_xy[1] - edge_xy[1]
        length = math.hypot(dx, dy)
        if length > 1:
            ux, uy = dx / length, dy / length
            mx, my = (edge_xy[0] + center_xy[0]) / 2.0, (edge_xy[1] + center_xy[1]) / 2.0
            lx, ly = mx - uy * 18.0, my + ux * 18.0
            _text(draw, (lx, ly), text, label_font, fill=(255, 220, 60, 255))
            occupied.append(_text_rect(draw, (lx, ly), text, label_font, "mm"))

    # 周边点位
    for p in points:
        plng, plat = gcj02_to_wgs84(float(p["lng"]), float(p["lat"]))
        px, py = lonlat_to_pixel(plng, plat, zoom)
        x, y = px - ox, py - oy
        if not (0 <= x < width and 0 <= y < height):
            continue
        _pin(draw, (x, y), r=6)
        if p.get("name"):
            label_xy, anchor = _place_label(
                draw, (x, y), p["name"], small_font, occupied, width, height,
                prefer_left=x <= width / 2)
            _text(draw, label_xy, p["name"], small_font, fill=WHITE, anchor=anchor)

    # 厂界名称：与中心注记、点位名称一起做简单避让，避免叠字。
    # 粗线（企业厂界）先标，候选建筑后标，避免候选名抢占企业名的位置。
    named_polys = sorted(
        ((pixels, poly) for pixels, poly in poly_px if poly.get("name")),
        key=lambda item: -int(item[1].get("width", 6)))
    for pixels, poly in named_polys:
        label_color = poly.get("label_color", (255, 255, 255, 255))
        label_halo = poly.get("label_halo", (0, 0, 0, 255))
        if isinstance(label_color, list):
            label_color = tuple(int(value) for value in label_color)
        if isinstance(label_halo, list):
            label_halo = tuple(int(value) for value in label_halo)
        cx, cy = _centroid(pixels)
        candidates = (
            (cx, cy, "mm"),
            (cx, cy + 44, "mm"),
            (cx, cy - 44, "mm"),
            (cx, cy + 88, "mm"),
            (cx, cy - 88, "mm"),
            (cx + 24, cy, "lm"),
            (cx - 24, cy, "rm"),
        )
        chosen = candidates[0]
        chosen_rect = None
        best: tuple[int, tuple, tuple] | None = None
        label_text = poly.get("label") or poly["name"]
        for position in candidates:
            rect = _text_rect(draw, position[:2], label_text, label_font, position[2])
            overlaps = sum(1 for other in occupied if _overlaps(rect, other))
            if best is None or overlaps < best[0]:
                best = (overlaps, position, rect)
            if overlaps == 0:
                chosen, chosen_rect = position, rect
                break
        if chosen_rect is None:
            _, chosen, chosen_rect = best  # 实在没有空位时选压得最少的位置
        occupied.append(chosen_rect)
        _text(draw, chosen[:2], label_text, label_font,
              fill=label_color, halo=label_halo, anchor=chosen[2])

    # 中心企业
    _pin(draw, (width / 2, height / 2), r=9)
    if center_label:
        _text(draw, center_label_xy, center_label, label_font,
              fill=(255, 255, 255, 255), anchor="mb")

    # 图题
    if title:
        tw = draw.textlength(title, font=title_font)
        draw.rectangle((width / 2 - tw / 2 - 24, 16, width / 2 + tw / 2 + 24, 16 + 68),
                       fill=(255, 255, 255, 235), outline=BLACK, width=2)
        draw.text((width / 2, 50), title, font=title_font, fill=BLACK, anchor="mm")

    # 比例尺 / 指北针 / 图例 / 出处
    if scale_position == "right":
        _scale_bar(draw, (width - 48 - 240, height - 110), mpp, small_font, max_px=240, unit=ring_unit)
    else:
        _scale_bar(draw, (48, height - 70), mpp, small_font, max_px=240, unit=ring_unit)
    if show_north:
        _north_arrow(draw, (width - 70, 90), 54, small_font)
    if show_legend:
        _legend(draw, (width - 330, height - 130),
                [("企业位置", RED), ("周边敏感点/企业", (255, 140, 0, 255))], small_font)
    _text(draw, (width - 20, height - 18), ATTRIBUTION, small_font,
          fill=(255, 255, 255, 210), halo=(0, 0, 0, 180), anchor="rs", stroke=2)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out, dpi=(dpi, dpi))
    return out
