"""位置类地图附图的确定性 spec 组装。

图件流水线把「地理位置图」「周边环境敏感目标分布图」「周边关系图」这类
图题交给本模块：不调用模型，直接读取运行目录里的厂址坐标和丰图受体结果，
生成 ``kind == "map"`` 的 spec，再由 :mod:`app.figures.mapfig` 拉天地图瓦片出图。

“周边关系图”与“敏感目标分布图”共用同一套数据，但意图不同：敏感目标图以
企业为中心画默认 1 km 圈层；周边关系图是厂区近景，默认 z18、不画圈层，靠自动
提取的厂界/建筑候选 + ``building-labels.json``/受体中的周边企业名标注四邻。

坐标来源与坐标系
----------------
- ``plans/<run_id>/company-location.json``：统一位置解析产物，优先于冻结事实；
  其中的地理编码点自带坐标系（GCJ-02），报告厂址坐标默认 **WGS-84/CGCS2000**。
- ``plans/<run_id>/receptor-lookup.json``：丰图 POI，中心与点位均为 **GCJ-02**，
  同一份数据内部一致，优先使用。
- ``plans/<run_id>/frozen-facts.json`` 的 ``base_pack``：报告提取的厂址经纬度，
  通常为 **WGS-84/CGCS2000**。仅在没有受体结果时退回中心点，不叠加点位。

厂界/地块红框
-------------
运行目录（``plans/<run_id>``）下放 ``site-boundaries.geojson``（或
``map-polygons.json`` 等，见 :data:`app.figures.mapfig.boundaries.BOUNDARY_FILES`），
就会自动读入并在底图上叠加红色厂界多边形和企业名称。文件可手工整理，
也可由外部 GIS 数据导出；坐标为 WGS-84 时自动转换到 spec 坐标系。

自动提取只把**包含企业中心点**的候选写入厂界文件；其余屋顶候选写到
``building-candidates.geojson``，作为橙色背景层标注，名称优先取
``building-labels.json``，其次取受体结果里的周边企业 POI。候选不是厂界，
报告使用前仍须人工审定。

环境变量
--------
``MAP_FIGURE_RADIUS_M``   默认圈层半径，默认 1000
``MAP_FIGURE_MAX_POINTS`` 图上最多标注的受体点数，默认 30
``MAP_FIGURE_VILLAGE_BOXES`` 1=用 OCR 识别底图村名并由建筑分割模型框出
                          村落范围（默认 0）；``MAP_FIGURE_VILLAGE_PATCH``（512）、
                          ``MAP_FIGURE_VILLAGE_RANGE_M``（200）、
                          ``MAP_FIGURE_VILLAGE_PAD_M``（15）、
                          ``MAP_FIGURE_VILLAGE_MIN_AREA_M2``（60）、
                          ``MAP_FIGURE_VILLAGE_OCR_SCALE``（2）可调参数
``MAP_FIGURE_DRAW_POINTS`` 是否叠加受体点位图钉，默认 0（不标，只放大天地图自带村庄名）
``MAP_FIGURE_SIZE``       画布尺寸上限，默认 ``3200x2200``
``MAP_FIGURE_ZOOM``       缩放级别；位置图默认 14，受体图按圈层半径自动选取（不小于 14）
``MAP_FIGURE_FIT_SITE``   位置图按中心厂界自适应画布，默认 1
``MAP_FIGURE_SITE_MARGIN`` 厂界长边占画面宽度的倍数，默认 6
``MAP_FIGURE_SITE_MIN_PX`` 自适应画布的最小宽度，默认 1100
``MAP_FIGURE_DATUM``      仅厂址坐标兜底时的坐标系，默认 ``wgs84``
``MAP_FIGURE_POLYGONS``   厂界文件路径；留空时按运行目录文件名自动查找
``MAP_FIGURE_MAX_POLYGONS`` 最多叠加的厂界块数，默认 50
``MAP_EXTRACT_ENABLED``   为 1 且没有厂界文件时，规划前用企业中心坐标自动
                          提取建筑候选并写入 ``site-boundaries.geojson``
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path
from typing import Any

from app.figures.contracts import MAP_KEYWORDS
from app.figures.mapfig import build_spec
from app.figures.mapfig.boundaries import load_boundaries, load_candidates
from app.figures.mapfig.extraction import label_candidates, maybe_extract_boundaries
from app.figures.mapfig.map_tiles import meters_per_pixel

DEFAULT_RADIUS_M = 1000
DEFAULT_MAX_POINTS = 30
DEFAULT_SIZE = (3200, 2200)
RECEPTOR_ZOOM = 14
# 受体图按圈层自动提高缩放级别时的画布短边下限（像素）：半径缩到 1 km 时
# 若仍用 z14，画布只有几百像素，比例尺、注记会挤成一团。
RECEPTOR_MIN_SHORT_PX = 800
LOCATION_ZOOM = 14
RELATION_ZOOM = 18
# 周边关系图在既没有厂界也没有具名邻厂时的兜底画布；有几何数据时按
# 中心厂区 + 具名邻厂外包自动计算大小。
RELATION_FALLBACK_SIZE = (1100, 1300)
RELATION_PADDING = 1.03
# 敏感目标分布图按圈层半径（及已选点位）自动定画布，留出圈层与标注边距。
RECEPTOR_PADDING = 1.12

# 受体图上没有定位价值的 POI，避免把“其他”类杂项都标到图上。
_SKIP_CATEGORIES = {"其他"}

_INTEREST_KEYWORDS = ("敏感目标", "受体")
_RELATION_KEYWORDS = ("周边关系",)


def is_map_title(title: str) -> bool:
    """图题是否属于本模块可直接出图的位置类地图。"""
    return any(keyword in (title or "") for keyword in MAP_KEYWORDS)


def _env_int(name: str, default: int, *, minimum: int = 1, maximum: int = 100000) -> int:
    try:
        value = int(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def _env_size() -> tuple[int, int]:
    raw = os.getenv("MAP_FIGURE_SIZE", "").strip().lower()
    match = re.fullmatch(r"(\d{3,5})\s*[x×*]\s*(\d{3,5})", raw)
    if not match:
        return DEFAULT_SIZE
    width, height = int(match.group(1)), int(match.group(2))
    return width, height


def _env_float(name: str, default: float, *, minimum: float, maximum: float) -> float:
    try:
        value = float(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return value if minimum <= value <= maximum else default


def _polygon_bbox(polygons: list[dict]) -> tuple[float, float, float, float] | None:
    """多边形坐标并集的外包框 ``(min_lng, min_lat, max_lng, max_lat)``。"""
    points = [point for polygon in polygons
              for point in polygon.get("coords") or ()
              if isinstance(point, (list, tuple)) and len(point) >= 2]
    if not points:
        return None
    lngs = [float(point[0]) for point in points]
    lats = [float(point[1]) for point in points]
    return min(lngs), min(lats), max(lngs), max(lats)


def _fit_site_size(configured: tuple[int, int], polygons: list[dict],
                   center: tuple[float, float], zoom: int) -> tuple[tuple[int, int], str]:
    """位置图按中心厂界自适应画布：厂界长边约占画面宽度的 1/margin。

    ``MAP_FIGURE_SIZE`` 是上限；厂界很小而缩放级别不够时，用
    ``MAP_FIGURE_SITE_MIN_PX`` 保住最小像素宽度。受体图不参与此逻辑，
    保留圈层所需的固定画布。
    """
    if not _env_int("MAP_FIGURE_FIT_SITE", 1, minimum=0, maximum=1):
        return configured, ""
    bbox = _polygon_bbox(polygons)
    if bbox is None:
        return configured, ""
    min_lng, min_lat, max_lng, max_lat = bbox
    lat = (min_lat + max_lat) / 2.0
    width_m = (max_lng - min_lng) * 111320.0 * max(0.1, math.cos(math.radians(lat)))
    height_m = (max_lat - min_lat) * 110540.0
    long_m = max(width_m, height_m)
    if long_m < 20.0:
        return configured, ""
    margin = _env_float("MAP_FIGURE_SITE_MARGIN", 6.0, minimum=2.0, maximum=20.0)
    min_px = _env_int("MAP_FIGURE_SITE_MIN_PX", 1100, minimum=400, maximum=5000)
    mpp = meters_per_pixel(center[1], zoom)
    if mpp <= 0:
        return configured, ""
    target_width = long_m * margin / mpp
    configured_w, configured_h = configured
    width = max(1, min(configured_w, max(min_px, int(round(target_width)))))
    height = max(1, int(round(width * configured_h / configured_w)))
    if (width, height) == configured:
        return configured, ""
    return (width, height), f"按中心厂区自适应画布 {width}x{height}"


def _receptor_zoom(radius_m: int, center: tuple[float, float],
                   configured: tuple[int, int]) -> int:
    """敏感目标图按圈层半径选缩放级别：圈层短边不足 ``RECEPTOR_MIN_SHORT_PX``
    时逐级放大，避免 1 km 圈层在 z14 下只画出几百像素的小图。
    不缩小到 ``RECEPTOR_ZOOM`` 以下，保持原有大半径圈层行为。"""
    target = min(float(min(configured)), float(RECEPTOR_MIN_SHORT_PX))
    short_cap = float(min(configured))
    zoom = RECEPTOR_ZOOM
    while zoom < 20:
        mpp = meters_per_pixel(float(center[1]), zoom)
        if mpp <= 0:
            return RECEPTOR_ZOOM
        need = 2.0 * float(radius_m) * RECEPTOR_PADDING / mpp
        if min(need, short_cap) >= target:
            return zoom
        zoom += 1
    return zoom


def _fit_receptor_size(configured: tuple[int, int], center: tuple[float, float],
                       zoom: int, radius_m: int, points: list[dict]) -> tuple[tuple[int, int], str]:
    """敏感目标图按圈层半径与点位范围自动定画布。

    需求是“以企业为中心、N km 圈层”；画布只需在保持 ``MAP_FIGURE_SIZE``
    宽高比的前提下刚好容纳圈层（及开启点位时的点位范围），多留
    ``RECEPTOR_PADDING`` 边距，避免圈层在固定大画布里只占一小块。
    配置的 ``MAP_FIGURE_SIZE`` 仍作为上限。
    """
    mpp = meters_per_pixel(center[1], zoom)
    if mpp <= 0:
        return configured, ""
    half_m = max(float(radius_m), 0.0)
    lat = float(center[1])
    kx = 111320.0 * max(0.1, math.cos(math.radians(lat)))
    ky = 110540.0
    for point in points or ():
        try:
            dx = (float(point["lng"]) - float(center[0])) * kx
            dy = (float(point["lat"]) - float(center[1])) * ky
        except (KeyError, TypeError, ValueError):
            continue
        half_m = max(half_m, math.hypot(dx, dy))
    if half_m <= 0:
        return configured, ""
    need = 2.0 * half_m * RECEPTOR_PADDING / mpp
    cfg_w, cfg_h = configured
    if cfg_w >= cfg_h:
        height = need
        width = height * cfg_w / cfg_h
    else:
        width = need
        height = width * cfg_h / cfg_w
    width = max(2, min(cfg_w, int(math.ceil(width))) // 2 * 2)
    height = max(2, min(cfg_h, int(math.ceil(height))) // 2 * 2)
    scope = f"{radius_m} m 圈层" if half_m == float(radius_m) else f"{int(round(half_m))} m 范围"
    return (width, height), f"敏感目标图画布 z{zoom}，{width}x{height}（按 {scope}自适应）"


def _fit_relation_size(configured: tuple[int, int], site_polygons: list[dict],
                       candidates: list[dict], center: tuple[float, float],
                       zoom: int) -> tuple[tuple[int, int], str]:
    """周边关系图按中心厂区与具名邻厂外包自动定画布。

    画布始终以企业点位为中心（渲染器把中心点画在画面正中），所以分别取
    四周离中心最远的距离，乘以留白系数后换算成像素；再用
    ``MAP_FIGURE_SITE_MIN_PX`` 保底、``MAP_FIGURE_SIZE`` 封顶。
    没有厂界/具名邻厂时退回 ``RELATION_FALLBACK_SIZE``。
    """
    points = [
        point
        for polygon in [*site_polygons,
                        *(poly for poly in candidates if poly.get("name"))]
        for point in (polygon.get("coords") or ())
        if isinstance(point, (list, tuple)) and len(point) >= 2
    ]
    if not points:
        width = min(configured[0], RELATION_FALLBACK_SIZE[0])
        height = min(configured[1], RELATION_FALLBACK_SIZE[1])
        return (width, height), f"周边关系近景画布 z{zoom}，{width}x{height}（无厂界数据，用兜底尺寸）"
    mpp = meters_per_pixel(center[1], zoom)
    if mpp <= 0:
        return configured, ""
    lat = float(center[1])
    kx = 111320.0 * max(0.1, math.cos(math.radians(lat)))
    ky = 110540.0
    dx = [(float(point[0]) - float(center[0])) * kx for point in points]
    dy = [(float(point[1]) - float(center[1])) * ky for point in points]
    # 企业点位固定在画布中心，按各方向最大偏移（而不是整体外包宽高）定尺寸。
    half_w = max(max(abs(min(dx)), abs(max(dx))), 1.0) * RELATION_PADDING
    half_h = max(max(abs(min(dy)), abs(max(dy))), 1.0) * RELATION_PADDING
    min_px = _env_int("MAP_FIGURE_SITE_MIN_PX", 1100, minimum=400, maximum=5000)
    width = max(min_px, int(math.ceil(2.0 * half_w / mpp)))
    height = max(min_px, int(math.ceil(2.0 * half_h / mpp)))
    width = min(width, configured[0]) // 2 * 2
    height = min(height, configured[1]) // 2 * 2
    return ((width, height),
            f"周边关系近景画布 z{zoom}，{width}x{height}（按厂区与邻厂范围自适应）")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _radius_from_title(title: str, default: int) -> int:
    """图题里写了 3km/5000米 就按图题，否则用默认半径。"""
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:km|千米|公里)", title or "", re.I)
    if match:
        return max(100, int(float(match.group(1)) * 1000))
    match = re.search(r"(\d{3,5})\s*(?:m|米)", title or "", re.I)
    if match:
        return max(100, int(match.group(1)))
    return default


def _default_radius() -> int:
    """敏感目标图默认圈层半径（``MAP_FIGURE_RADIUS_M``，默认 1 km）。

    不再跟随丰图检索半径：受体数据仍按检索半径（默认 5 km）落盘，
    图面只画企业附近 1 km 圈层，画点位时按圈层半径裁剪。
    """
    return _env_int("MAP_FIGURE_RADIUS_M", DEFAULT_RADIUS_M,
                    minimum=100, maximum=100000)


def _legacy_company_location(run_root: Path) -> dict | None:
    """旧兜底：直接从冻结事实的经纬度取值；候选冲突或缺失时返回 None。"""
    frozen = _read_json(run_root / "frozen-facts.json")
    pack = frozen.get("base_pack") if isinstance(frozen, dict) else None
    if not isinstance(pack, dict):
        return None
    try:
        from app.generation.coordinate_recovery import (
            company_fields_from_pack,
            coordinate_value,
        )
    except ImportError:  # pragma: no cover - figures 可独立使用
        return None
    company = pack.get("company")
    if not isinstance(company, dict) or not company:
        company = company_fields_from_pack(pack)
    lng, _ = coordinate_value(company.get("longitude"), "company.longitude")
    lat, _ = coordinate_value(company.get("latitude"), "company.latitude")
    if lng is None or lat is None:
        return None
    return {"lng": float(lng), "lat": float(lat), "datum": "wgs84", "source": "facts"}


def _company_location(run_root: Path) -> dict | None:
    """统一位置解析：run 产物 company-location.json 优先，其次冻结事实
    （结构化坐标 → 源文件原文坐标）；允许本地解析，不做联网地理编码。"""
    try:
        from app.company_location import (
            artifact_point,
            load_artifact,
            resolve_project_point,
            source_from_frozen,
        )
    except ImportError:  # pragma: no cover - figures 可独立使用
        return _legacy_company_location(run_root)
    point = artifact_point(load_artifact(run_root))
    if point is not None:
        return {
            "lng": point["lng"],
            "lat": point["lat"],
            "datum": point.get("datum") or "wgs84",
            "source": point.get("source") or "facts",
        }
    frozen = _read_json(run_root / "frozen-facts.json")
    if not isinstance(frozen, dict):
        return None
    point = resolve_project_point(source_from_frozen(frozen), allow_network=False)
    if point is None:
        return None
    return {
        "lng": float(point["lng"]),
        "lat": float(point["lat"]),
        "datum": point.get("datum") or "wgs84",
        "source": point.get("source") or "facts",
    }


def _company_coordinates(run_root: Path) -> tuple[float, float] | None:
    """兼容旧调用：只要中心坐标。"""
    point = _company_location(run_root)
    if point is None:
        return None
    return float(point["lng"]), float(point["lat"])


def _company_name(run_root: Path) -> str:
    """从冻结事实取企业名称，用于自动厂界标注。"""
    frozen = _read_json(run_root / "frozen-facts.json")
    pack = frozen.get("base_pack") if isinstance(frozen, dict) else None
    if not isinstance(pack, dict):
        return ""
    values = []
    company = pack.get("company")
    if isinstance(company, dict):
        values.extend([company.get("name"), company.get("company_name")])
    values.extend([pack.get("target_subject_name"), pack.get("company_name")])
    try:
        from app.generation.coordinate_recovery import company_fields_from_pack
    except ImportError:  # pragma: no cover - figures 可独立使用
        field = None
    else:
        field = company_fields_from_pack(pack).get("name")
    if isinstance(field, dict):
        values.append(field.get("value"))
    elif isinstance(field, str):
        values.append(field)
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _receptor_location(run_root: Path) -> dict | None:
    payload = _read_json(run_root / "receptor-lookup.json")
    if not isinstance(payload, dict):
        return None
    location = payload.get("location")
    if not isinstance(location, dict):
        return None
    lng, lat = _number(location.get("lng")), _number(location.get("lat"))
    if lng is None or lat is None:
        return None
    rows = payload.get("rows")
    return {
        "lng": lng,
        "lat": lat,
        "rows": rows if isinstance(rows, list) else [],
    }


def _distance(row: dict) -> float:
    value = _number(row.get("distance_m"))
    return value if value is not None else float("inf")


def _select_points(rows: list, limit: int, max_distance_m: float | None = None) -> list[dict]:
    """按距离取最近的受体点，去重并跳过无坐标/“其他”类；可限制在圈层半径内。"""
    ordered = sorted(
        (row for row in rows if isinstance(row, dict)),
        key=_distance,
    )
    seen: set[str] = set()
    points: list[dict] = []
    for row in ordered:
        name = str(row.get("name") or "").strip()
        lng, lat = _number(row.get("lng")), _number(row.get("lat"))
        category = str(row.get("category") or "").strip()
        if not name or lng is None or lat is None or category in _SKIP_CATEGORIES:
            continue
        if max_distance_m is not None and _distance(row) > max_distance_m:
            continue
        key = re.sub(r"\s+", "", name)
        if key in seen:
            continue
        seen.add(key)
        points.append({"name": name, "lng": lng, "lat": lat})
        if len(points) >= limit:
            break
    return points


def build_map_spec(title: str, run_root: str | Path) -> tuple[dict | None, str]:
    """按图题与运行目录数据组装地图 spec，返回 ``(spec, note)``。

    无厂址坐标时返回 ``(None, 原因)``，由规划器保留占位。
    """
    if not is_map_title(title):
        return None, "图题不是位置类地图"
    run_root = Path(run_root)
    relation_figure = any(keyword in title for keyword in _RELATION_KEYWORDS)
    receptor_figure = (any(keyword in title for keyword in _INTEREST_KEYWORDS)
                       and not relation_figure)
    radius = _radius_from_title(title, _default_radius())
    receptor = _receptor_location(run_root)
    if receptor is not None:
        center = (receptor["lng"], receptor["lat"])
        datum = "gcj02"
        draw_points = bool(_env_int("MAP_FIGURE_DRAW_POINTS", 0, minimum=0, maximum=1))
        points = (_select_points(
            receptor["rows"], _env_int("MAP_FIGURE_MAX_POINTS", DEFAULT_MAX_POINTS),
            max_distance_m=radius)
            if receptor_figure and draw_points else [])
        source_note = "由丰图受体坐标自动生成"
    else:
        point = _company_location(run_root)
        center = (point["lng"], point["lat"]) if point is not None else None
        if point is not None and point.get("source") in {"facts", "source_text"}:
            # 报告厂址坐标默认 WGS-84；仍允许 MAP_FIGURE_DATUM 显式覆盖。
            override = os.getenv("MAP_FIGURE_DATUM", "").strip().lower()
            datum = override or point.get("datum") or "wgs84"
        else:
            # 统一位置产物里的地理编码点已标明坐标系（GCJ-02），不再套用覆盖值。
            datum = (point or {}).get("datum") or "wgs84"
        points = []
        source_note = "按报告厂址坐标生成"
    if center is None:
        return None, "缺少厂址坐标，地图保留占位"

    extract_note = maybe_extract_boundaries(
        run_root, center, datum, company_name=_company_name(run_root))
    site_polygons, boundary_note = load_boundaries(run_root, target_datum=datum)
    candidate_polygons: list[dict] = []
    candidate_note = ""
    if not os.getenv("MAP_FIGURE_POLYGONS", "").strip():
        candidate_polygons, candidate_note = load_candidates(
            run_root, target_datum=datum)
        if candidate_polygons:
            label_candidates(run_root, candidate_polygons, target_datum=datum)
    # 候选层先画、厂界后画，保证企业红框压在候选橙框之上。
    polygons = candidate_polygons + site_polygons
    size = _env_size()
    if relation_figure:
        default_zoom = RELATION_ZOOM
    elif receptor_figure:
        # 半径较小时自动提高缩放级别，避免 1 km 圈层画布过小。
        default_zoom = _receptor_zoom(radius, center, size)
    else:
        default_zoom = LOCATION_ZOOM
    zoom = _env_int("MAP_FIGURE_ZOOM", default_zoom, minimum=1, maximum=20)
    size_note = ""
    if relation_figure:
        # 周边关系图是厂区近景：不画圈层，画布按中心厂区与具名邻厂
        # 的包围范围自动计算；厂界/建筑候选与邻厂名称都来自运行目录，不调用模型。
        size, size_note = _fit_relation_size(
            size, site_polygons, candidate_polygons, center, zoom)
    elif receptor_figure:
        # 敏感目标图按圈层半径（及已选点位）自动定画布，保持配置宽高比。
        size, size_note = _fit_receptor_size(size, center, zoom, radius, points)
    elif site_polygons:
        # 位置图以企业厂界为取景基准；受体图仍按圈层范围取景。
        size, size_note = _fit_site_size(size, site_polygons, center, zoom)
    named_site = any(poly.get("name") for poly in site_polygons)
    center_label = ("" if relation_figure and named_site else "项目位置")
    style: dict = {}
    village_boxes_on = bool(
        receptor_figure and _env_int("MAP_FIGURE_VILLAGE_BOXES", 0, minimum=0, maximum=1))
    if village_boxes_on:
        style["village_boxes"] = True
    spec = build_spec(
        center[0], center[1],
        radius_m=radius,
        datum=datum,
        zoom=zoom,
        size=size,
        center_label=center_label,
        polygons=polygons,
        points=points,
        style=style or None,
    )
    if relation_figure:
        # 周边关系图不画圈层，靠厂界与邻厂名称表达相对方位。
        spec["rings_m"] = []
    elif not receptor_figure:
        # 位置图只标项目位置，不画圈层。
        spec["rings_m"] = []
        spec["style"]["show_north"] = False
    detail = [source_note]
    if relation_figure:
        detail.append("周边关系近景，标注四邻厂界/企业")
    else:
        detail.append(f"{len(points)} 个点位" if points else "无受体点位")
    if extract_note:
        detail.append(extract_note)
    if candidate_note:
        detail.append(candidate_note)
    if boundary_note:
        detail.append(boundary_note)
    if size_note:
        detail.append(size_note)
    return spec, f"{'，'.join(detail)}；待人工审定"
