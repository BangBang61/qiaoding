"""运行目录里的厂界/地块多边形：读入并统一到目标坐标系。

自动位置图默认只画中心点位与圈层；要得到“多块厂区各自红框 + 企业名”
的效果，需要地块矢量。本模块从运行目录读取 GeoJSON 或简单 JSON，
转成 :func:`app.figures.mapfig.map_figure.render_map` 接受的
``polygons`` 结构。

支持的输入
----------
1. GeoJSON ``FeatureCollection`` / ``Feature`` / 几何对象（标准约定为
   WGS-84，未写 ``datum`` 时按 WGS-84 处理）::

       {"type": "FeatureCollection", "features": [
          {"type": "Feature",
           "properties": {"name": "××有限公司"},
           "geometry": {"type": "Polygon",
                        "coordinates": [[[lng, lat], ...]]}}]}

2. 简单 JSON（可整份或逐块声明 ``datum``，默认 ``wgs84``）::

       {"datum": "gcj02",
        "polygons": [{"name": "××有限公司",
                      "coords": [[lng, lat], ...],
                      "color": "#d6201c", "width": 6}]}

3. 上述 ``polygons`` 的裸列表。

文件名默认在运行目录（``plans/<run_id>``）下按 :data:`BOUNDARY_FILES`
顺序查找；``MAP_FIGURE_POLYGONS`` 可指定任意路径（相对路径先按运行
目录解析）。``MAP_FIGURE_MAX_POLYGONS`` 控制最多叠加多少块，默认 50。

只取每个多边形的外环；坐标列顺序统一为 ``[lng, lat]``。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

from .map_tiles import gcj02_to_wgs84, wgs84_to_gcj02

BOUNDARY_FILES = (
    "site-boundaries.geojson",
    "site-boundaries.json",
    "map-polygons.geojson",
    "map-polygons.json",
    "厂区边界.geojson",
    "厂区边界.json",
    "boundaries.geojson",
    "boundaries.json",
)
# 自动提取的非厂界建筑候选；单独作为背景标注层，不参与厂界判定。
CANDIDATE_FILES = ("building-candidates.geojson", "building-candidates.json")
DEFAULT_DATUM = "wgs84"
DEFAULT_MAX_POLYGONS = 50

_NAME_KEYS = ("name", "名称", "企业名称", "公司名称", "company", "title", "label")


def _read_json(path: Path) -> Any:
    try:
        # utf-8-sig 兼容 Windows 下带 BOM 的 GeoJSON。
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _normalize_datum(value) -> str | None:
    if not isinstance(value, str):
        return None
    datum = value.strip().lower()
    if datum in {"wgs84", "wgs-84", "cgcs2000"}:
        return "wgs84"
    if datum in {"gcj02", "gcj-02"}:
        return "gcj02"
    return None


def _color(value) -> tuple[int, ...] | None:
    """把 ``#RRGGBB[AA]``、``r,g,b[,a]`` 或数值列表统一成 RGBA 元组。"""
    if isinstance(value, (list, tuple)):
        numbers = [_num(item) for item in value]
        if len(numbers) in (3, 4) and all(number is not None for number in numbers):
            channels = [max(0, min(255, int(number))) for number in numbers]
            return tuple(channels + ([255] if len(channels) == 3 else []))
        return None
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("#"):
            digits = text[1:]
            if len(digits) in (6, 8):
                try:
                    channels = [int(digits[i:i + 2], 16) for i in range(0, len(digits), 2)]
                except ValueError:
                    return None
                return tuple(channels + ([255] if len(channels) == 3 else []))
        parts = [part for part in re.split(r"[,，\s]+", text) if part]
        if len(parts) in (3, 4):
            numbers = [_num(part) for part in parts]
            if all(number is not None for number in numbers):
                channels = [max(0, min(255, int(number))) for number in numbers]
                return tuple(channels + ([255] if len(channels) == 3 else []))
    return None


def _first_text(source: dict, keys) -> str:
    for key in keys:
        value = source.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _is_position(value) -> bool:
    return (isinstance(value, (list, tuple)) and len(value) >= 2
            and _num(value[0]) is not None and _num(value[1]) is not None)


def _rings(coords) -> list[list]:
    """按嵌套深度取出外环：兼容单环、环列表和多边形列表。"""
    if not isinstance(coords, (list, tuple)) or not coords:
        return []
    first = coords[0]
    if _is_position(first):
        return [list(coords)]
    if not isinstance(first, (list, tuple)) or not first:
        return []
    if _is_position(first[0]):
        return [list(first)]
    rings = []
    for polygon in coords:
        if (isinstance(polygon, (list, tuple)) and polygon
                and isinstance(polygon[0], (list, tuple)) and polygon[0]
                and _is_position(polygon[0][0])):
            rings.append(list(polygon[0]))
    return rings


def _convert_ring(ring, source_datum: str, target_datum: str) -> list[list[float]]:
    converted = []
    for point in ring:
        if not _is_position(point):
            continue
        lng, lat = float(point[0]), float(point[1])
        if source_datum != target_datum:
            if source_datum == "gcj02":
                lng, lat = gcj02_to_wgs84(lng, lat)
            else:
                lng, lat = wgs84_to_gcj02(lng, lat)
        converted.append([lng, lat])
    return converted


def _style(source: dict) -> dict:
    style = {}
    color = _color(source.get("color"))
    if color:
        style["color"] = color
    fill = _color(source.get("fill"))
    if fill:
        style["fill"] = fill
    width = _num(source.get("width"))
    if width is not None:
        style["width"] = max(1, min(20, int(width)))
    label_color = _color(source.get("label_color"))
    if label_color:
        style["label_color"] = label_color
    label_halo = _color(source.get("label_halo"))
    if label_halo:
        style["label_halo"] = label_halo
    return style


def _polygons_from_item(item, default_datum: str, target_datum: str) -> list[dict]:
    if not isinstance(item, dict):
        return []
    props = item.get("properties") if isinstance(item.get("properties"), dict) else {}
    source = dict(props)
    for key in ("name", "datum", "coords", "coordinates", "color", "fill", "width",
                "label_color", "label_halo"):
        if key in item and key not in source:
            source[key] = item[key]

    geometry = item.get("geometry") if isinstance(item.get("geometry"), dict) else item
    coords = geometry.get("coordinates")
    if coords is None:
        coords = source.get("coords", source.get("coordinates"))
    rings = _rings(coords)
    if not rings:
        return []

    datum = _normalize_datum(source.get("datum")) or default_datum
    name = _first_text(source, _NAME_KEYS)
    style = _style(source)

    polygons = []
    for index, ring in enumerate(rings):
        converted = _convert_ring(ring, datum, target_datum)
        if len(converted) < 3:
            continue
        polygon = {"coords": converted}
        # 多部件地块共用名称时只标一次，避免同一名字叠画。
        if name and index == 0:
            polygon["name"] = name
        polygon.update(style)
        polygons.append(polygon)
    return polygons


def _iter_items(payload) -> Iterator[Any]:
    if isinstance(payload, list):
        yield from payload
        return
    if not isinstance(payload, dict):
        return
    for key in ("features", "polygons"):
        if isinstance(payload.get(key), list):
            yield from payload[key]
            return
    yield payload


def _payload_datum(payload) -> str:
    if isinstance(payload, dict):
        return _normalize_datum(payload.get("datum")) or DEFAULT_DATUM
    return DEFAULT_DATUM


def find_boundary_file(run_root: str | Path) -> Path | None:
    """按默认文件名查找运行目录里的厂界文件（不含环境变量覆盖）。"""
    base = Path(run_root)
    for name in BOUNDARY_FILES:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return None


def find_candidate_file(run_root: str | Path) -> Path | None:
    """查找自动提取的建筑候选文件（背景标注层，不是厂界）。"""
    base = Path(run_root)
    for name in CANDIDATE_FILES:
        candidate = base / name
        if candidate.is_file():
            return candidate
    return None


def _locate(run_root: Path) -> tuple[Path | None, str]:
    override = os.getenv("MAP_FIGURE_POLYGONS", "").strip()
    if override:
        candidate = Path(override)
        if not candidate.is_absolute():
            candidate = run_root / candidate
        if candidate.is_file():
            return candidate, ""
        return None, f"指定的厂界文件不存在：{override}"
    return find_boundary_file(run_root), ""


def _max_polygons() -> int:
    try:
        value = int(str(os.getenv("MAP_FIGURE_MAX_POLYGONS", "")).strip()
                    or DEFAULT_MAX_POLYGONS)
    except ValueError:
        return DEFAULT_MAX_POLYGONS
    return max(1, min(500, value))


def load_boundaries(run_root: str | Path, *, target_datum: str = DEFAULT_DATUM
                    ) -> tuple[list[dict], str]:
    """读取运行目录的厂界文件，返回 ``(polygons, note)``。

    ``polygons`` 的坐标已转换到 ``target_datum``，可直接放进 map spec；
    没有文件时返回空列表，文件存在但不可用时 note 说明原因。
    """
    target = _normalize_datum(target_datum) or DEFAULT_DATUM
    path, problem = _locate(Path(run_root))
    if path is None:
        return [], problem
    payload = _read_json(path)
    if payload is None:
        return [], f"厂界文件无法解析：{path.name}"

    default_datum = _payload_datum(payload)
    limit = _max_polygons()
    polygons: list[dict] = []
    for item in _iter_items(payload):
        polygons.extend(_polygons_from_item(item, default_datum, target))
        if len(polygons) >= limit:
            polygons = polygons[:limit]
            break
    if not polygons:
        return [], f"厂界文件没有有效多边形：{path.name}"
    return polygons, f"叠加厂界 {len(polygons)} 块（{path.name}）"


def load_candidates(run_root: str | Path, *,
                    target_datum: str = DEFAULT_DATUM
                    ) -> tuple[list[dict], str]:
    """读取 ``building-candidates.geojson`` 背景标注层。

    与 :func:`load_boundaries` 分开：候选不是厂界，样式和名称由文件属性
    决定；没有文件时返回空列表且不产生提示。
    """
    target = _normalize_datum(target_datum) or DEFAULT_DATUM
    path = find_candidate_file(run_root)
    if path is None:
        return [], ""
    payload = _read_json(path)
    if payload is None:
        return [], f"候选建筑文件无法解析：{path.name}"

    default_datum = _payload_datum(payload)
    limit = _max_polygons()
    polygons: list[dict] = []
    for item in _iter_items(payload):
        polygons.extend(_polygons_from_item(item, default_datum, target))
        if len(polygons) >= limit:
            polygons = polygons[:limit]
            break
    if not polygons:
        return [], f"候选建筑文件没有有效多边形：{path.name}"
    return polygons, f"叠加候选建筑 {len(polygons)} 块（{path.name}）"
