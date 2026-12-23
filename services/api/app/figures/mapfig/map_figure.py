"""地图类附图：影像底图 + 圈层 + 点位/厂界标注。

这是 ``kind == "map"`` 的图件渲染入口，供图件流水线按 spec 调用；
底层拼接与标注复用 :mod:`mapfig.map_tiles` 与 :mod:`mapfig.map_render`。

spec 示例（坐标默认 GCJ-02，与丰图地理编码一致）::

    {
      "kind": "map",
      "center": {"lng": 117.633882, "lat": 37.576695},
      "datum": "gcj02",                 # 报告里的经纬度一般是 wgs84
      "zoom": 14,
      "size": [2200, 1400],
      "rings_m": [5000],
      "center_label": "项目位置",
      "title": "",
      "style": {
        "ring_solid": true,
        "ring_fill": [35, 35, 45, 45],
        "ring_label_angle": 180,
        "ring_unit": "m",
        "scale_position": "right",
        "show_north": false
      },
      "polygons": [{"name": "某公司", "coords": [[lng, lat], ...]}],
      "points": [{"name": "某村", "lng": 0.0, "lat": 0.0}]
    }

坐标约定：``polygons`` / ``points`` 与 ``center`` 使用同一个 ``datum``。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .map_render import render_location_map
from .map_tiles import TiandituTiles, gcj02_to_wgs84, wgs84_to_gcj02

MAP_KIND = "map"

_DATUM_CONVERTERS = {
    "gcj02": lambda lng, lat: (lng, lat),
    "wgs84": wgs84_to_gcj02,
}


def _to_gcj(lng: float, lat: float, datum: str) -> tuple[float, float]:
    convert = _DATUM_CONVERTERS.get(datum)
    if convert is None:
        raise ValueError(f"不支持的坐标系：{datum}")
    return convert(float(lng), float(lat))


def build_spec(center_lng: float, center_lat: float, *,
               radius_m: int = 5000,
               datum: str = "wgs84",
               zoom: int = 14,
               size: tuple[int, int] = (2200, 1400),
               title: str = "",
               center_label: str = "项目位置",
               polygons: list[dict] | None = None,
               points: list[dict] | None = None,
               style: dict | None = None) -> dict[str, Any]:
    """按常用样式组装 spec：单圈层、实线、灰色半透明填充、右侧比例尺。"""
    return {
        "kind": MAP_KIND,
        "center": {"lng": center_lng, "lat": center_lat},
        "datum": datum,
        "zoom": zoom,
        "size": list(size),
        "rings_m": [radius_m],
        "title": title,
        "center_label": center_label,
        "polygons": polygons or [],
        "points": points or [],
        "style": {
            "ring_solid": True,
            "ring_fill": (35, 35, 45, 45),
            "ring_label_angle": 180,
            "ring_unit": "m",
            "scale_position": "right",
            "show_north": False,
            **(style or {}),
        },
    }


def render_map(spec: dict, out_path: str | Path, *, tiles: TiandituTiles | None = None) -> Path:
    """渲染地图类附图；spec 不合法时抛 ValueError，由上层降级为占位。"""
    center = spec.get("center") or {}
    if "lng" not in center or "lat" not in center:
        raise ValueError("map_spec_center_missing")
    size = spec.get("size") or (2200, 1400)
    if len(size) != 2:
        raise ValueError("map_spec_size_invalid")
    datum = spec.get("datum", "gcj02")
    style = dict(spec.get("style") or {})

    center_gcj = _to_gcj(center["lng"], center["lat"], datum)
    polygons = [
        {**poly, "coords": [_to_gcj(lng, lat, datum) for lng, lat in poly.get("coords") or ()]}
        for poly in spec.get("polygons") or ()
    ]
    points = []
    for point in spec.get("points") or ():
        lng, lat = _to_gcj(point["lng"], point["lat"], datum)
        points.append({**point, "lng": lng, "lat": lat})

    return render_location_map(
        center_gcj,
        zoom=int(spec.get("zoom", 14)),
        size=(int(size[0]), int(size[1])),
        title=spec.get("title", ""),
        rings_m=tuple(spec.get("rings_m") or ()),
        center_label=spec.get("center_label", ""),
        points=points,
        polygons=polygons,
        out_path=out_path,
        tiles=tiles,
        show_legend=bool(spec.get("show_legend", False)),
        ring_solid=bool(style.get("ring_solid", False)),
        ring_fill=style.get("ring_fill"),
        ring_label_angle=float(style.get("ring_label_angle", 45.0)),
        ring_unit=style.get("ring_unit", "auto"),
        scale_position=style.get("scale_position", "left"),
        show_north=bool(style.get("show_north", True)),
        village_boxes=bool(style.get("village_boxes", False)),
    )


def wgs84_center(spec: dict) -> tuple[float, float]:
    """返回 spec 中心点的 WGS-84 坐标，便于核对。"""
    center = spec["center"]
    lng, lat = _to_gcj(center["lng"], center["lat"], spec.get("datum", "gcj02"))
    return gcj02_to_wgs84(lng, lat)
