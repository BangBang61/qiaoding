"""从天地图注记文字识别村名，并用建筑分割模型框出村落建成区范围。

流程：
1. 单独拼接天地图 ``cia`` 注记层（不带影像），用 RapidOCR 识别文字框；
2. 只保留圈层范围内、名字以“村/庄/屯/社区/嘎查”结尾的注记；
3. 以每个村名注记的中心为锚点，拉取 z18 ``img`` 影像，交给建筑分割
   模型（与 :mod:`extraction` 共用 ``MAP_EXTRACT_MODEL`` / 提取器）；
4. 取锚点附近的建筑多边形外包矩形，向外留少量边距，作为该村的范围框。

模型、瓦片或 OCR 缺失/失败时由调用方降级为不画框，不影响地图出图。
所有坐标在模块内部先换算到画布像素，输出时再转回 GCJ-02，与
:func:`map_render.render_location_map` 的 ``polygons`` 参数一致。
"""
from __future__ import annotations

import logging
import math
import os
import re
from typing import Callable, Sequence

from .extraction import (
    ExtractionProvider,
    build_provider,
    extract_candidates,
)
from .map_tiles import (
    TiandituTiles,
    lonlat_to_pixel,
    meters_per_pixel,
    pixel_to_lonlat,
    wgs84_to_gcj02,
)

LOGGER = logging.getLogger(__name__)

DEFAULT_PATCH_PX = 512
DEFAULT_RANGE_M = 200.0
DEFAULT_PAD_M = 15.0
DEFAULT_OCR_SCALE = 2
DEFAULT_MIN_AREA_M2 = 60.0

_VILLAGE_SUFFIXES = ("村民委员会", "村委会", "居民委员会", "居委会")
_VILLAGE_RE = re.compile(r"^[一-鿿A-Za-z0-9·]{1,10}(村|庄|屯|社区|嘎查)$")

# 村落范围框样式（RGBA）
VILLAGE_COLOR = (0, 170, 110, 255)
VILLAGE_FILL = (0, 170, 110, 45)


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 100000) -> int:
    try:
        value = int(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def _env_float(name: str, default: float, *, minimum: float = 0.0, maximum: float = 100000.0) -> float:
    try:
        value = float(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def clean_village_name(text: str) -> str:
    """去掉空白、前导符号和“村民委员会”等后缀，返回村名主体。"""
    name = re.sub(r"\s+", "", str(text or "")).lstrip("·•.-—_")
    for suffix in _VILLAGE_SUFFIXES:
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    return name


def is_village_name(name: str) -> bool:
    return bool(_VILLAGE_RE.match(name or ""))


def rapidocr_boxes(image, scale: int = DEFAULT_OCR_SCALE) -> list[dict]:
    """对画布做 OCR，返回 ``[{"box": [x0,y0,x1,y1], "text", "score"}, ...]``。

    注记文字在整幅图上偏小，默认放大 ``scale`` 倍再识别。
    """
    import numpy as np
    from PIL import Image
    from rapidocr_onnxruntime import RapidOCR

    scale = max(1, int(scale))
    scaled = image.convert("RGB")
    if scale > 1:
        scaled = scaled.resize((scaled.width * scale, scaled.height * scale), Image.BICUBIC)
    engine = RapidOCR()
    result, _ = engine(np.asarray(scaled))
    boxes: list[dict] = []
    for item in result or []:
        try:
            polygon, text = item[0], item[1]
            score = float(item[2])
            xs = [float(point[0]) / scale for point in polygon]
            ys = [float(point[1]) / scale for point in polygon]
        except (IndexError, TypeError, ValueError):
            continue
        boxes.append({
            "box": [min(xs), min(ys), max(xs), max(ys)],
            "text": str(text or ""),
            "score": score,
        })
    return boxes


def _default_provider() -> ExtractionProvider:
    name = os.getenv("MAP_EXTRACT_PROVIDER", "").strip() or "dinov3-buildings"
    return build_provider(name)


def _polygon_centroid(points: Sequence[Sequence[float]]) -> tuple[float, float]:
    return (sum(float(point[0]) for point in points) / len(points),
            sum(float(point[1]) for point in points) / len(points))


def distance_text(meters: float) -> str:
    """与项目位置的距离文字：1 km 内写“xxx米”，以上写“x.xx千米”。"""
    if meters < 1000:
        return f"{meters:.0f}米"
    return f"{meters / 1000:.2f}千米"


def detect_village_boxes(
    center_wgs: tuple[float, float],
    *,
    zoom: int,
    size: tuple[int, int],
    radius_m: float,
    tiles: TiandituTiles | None = None,
    provider: ExtractionProvider | None = None,
    ocr_fn: Callable[[object], list[dict]] | None = None,
    patch_px: int | None = None,
    min_area_m2: float | None = None,
    range_m: float | None = None,
    pad_m: float | None = None,
) -> list[dict]:
    """识别圈层内村名并框出村落范围。

    ``center_wgs`` 与 ``zoom`` / ``size`` 对应底图（WGS-84、画布像素）。
    返回 ``[{"name", "coords": [(lng, lat) x4] (GCJ-02), "bbox_px", "buildings",
    "distance_m", "distance_text"}]``，距离按村名注记中心到项目位置计算；
    没有识别到村名或模型失败时返回空列表（不抛异常，失败原因写日志）。
    """
    if radius_m <= 0:
        return []
    lng, lat = float(center_wgs[0]), float(center_wgs[1])
    width, height = int(size[0]), int(size[1])
    patch_px = int(patch_px or _env_int("MAP_FIGURE_VILLAGE_PATCH", DEFAULT_PATCH_PX,
                                        minimum=64, maximum=2048))
    min_area_m2 = float(
        min_area_m2 if min_area_m2 is not None
        else _env_float("MAP_FIGURE_VILLAGE_MIN_AREA_M2", DEFAULT_MIN_AREA_M2))
    range_m = float(
        range_m if range_m is not None
        else _env_float("MAP_FIGURE_VILLAGE_RANGE_M", DEFAULT_RANGE_M,
                        minimum=20.0, maximum=2000.0))
    pad_m = float(
        pad_m if pad_m is not None
        else _env_float("MAP_FIGURE_VILLAGE_PAD_M", DEFAULT_PAD_M,
                        minimum=0.0, maximum=500.0))
    ocr_scale = _env_int("MAP_FIGURE_VILLAGE_OCR_SCALE", DEFAULT_OCR_SCALE,
                         minimum=1, maximum=4)

    client = tiles or TiandituTiles()
    annotation = client.stitch(lng, lat, zoom, width, height, layers=("cia",))
    detected = ocr_fn(annotation) if ocr_fn is not None else rapidocr_boxes(annotation, ocr_scale)

    cx_world, cy_world = lonlat_to_pixel(lng, lat, zoom)
    ox, oy = cx_world - width / 2.0, cy_world - height / 2.0
    mpp = meters_per_pixel(lat, zoom)
    center_px = (width / 2.0, height / 2.0)

    labels: list[dict] = []
    seen: set[str] = set()
    for item in detected or ():
        try:
            name = clean_village_name(item.get("text") or "")
            x0, y0, x1, y1 = (float(value) for value in item.get("box"))
        except (TypeError, ValueError):
            continue
        if not is_village_name(name) or name in seen:
            continue
        px, py = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        distance_m = math.hypot(px - center_px[0], py - center_px[1]) * mpp
        if distance_m > radius_m:
            continue
        label_world_x = px + ox
        label_world_y = py + oy
        label_lng, label_lat = pixel_to_lonlat(label_world_x, label_world_y, zoom)
        seen.add(name)
        labels.append({
            "name": name, "px": px, "py": py,
            "lng": label_lng, "lat": label_lat,
            "distance_m": distance_m,
        })
    if not labels:
        return []

    extractor = provider or _default_provider()
    boxes: list[dict] = []
    for label in labels:
        try:
            result = extract_candidates(
                (label["lng"], label["lat"]),
                datum="wgs84",
                zoom=18,
                size=(patch_px, patch_px),
                provider=extractor,
                tiles=client,
                min_area_m2=min_area_m2,
            )
        except Exception as exc:  # noqa: BLE001 - 单村失败不影响其他村与整张图
            LOGGER.warning("村落范围提取失败 %s: %s", label["name"], exc)
            continue
        pixels: list[tuple[float, float]] = []
        buildings = 0
        for polygon in result.polygons:
            if len(polygon.coords) < 3:
                continue
            centroid_lng, centroid_lat = _polygon_centroid(polygon.coords)
            map_px = []
            for poly_lng, poly_lat in polygon.coords:
                world_x, world_y = lonlat_to_pixel(float(poly_lng), float(poly_lat), zoom)
                map_px.append((world_x - ox, world_y - oy))
            cx, cy = _polygon_centroid(map_px)
            if math.hypot(cx - label["px"], cy - label["py"]) * mpp > range_m:
                continue
            pixels.extend(map_px)
            buildings += 1
        if not pixels:
            continue
        pad_px = pad_m / mpp if mpp > 0 else 0.0
        min_x = max(0.0, min(point[0] for point in pixels) - pad_px)
        min_y = max(0.0, min(point[1] for point in pixels) - pad_px)
        max_x = min(float(width - 1), max(point[0] for point in pixels) + pad_px)
        max_y = min(float(height - 1), max(point[1] for point in pixels) + pad_px)
        if max_x <= min_x or max_y <= min_y:
            continue
        coords = []
        for x, y in ((min_x, min_y), (max_x, min_y), (max_x, max_y), (min_x, max_y)):
            corner_lng, corner_lat = pixel_to_lonlat(x + ox, y + oy, zoom)
            coords.append(wgs84_to_gcj02(corner_lng, corner_lat))
        boxes.append({
            "name": label["name"],
            "coords": coords,
            "bbox_px": [min_x, min_y, max_x, max_y],
            "buildings": buildings,
            "distance_m": round(label["distance_m"], 1),
            "distance_text": distance_text(label["distance_m"]),
        })
    return boxes
