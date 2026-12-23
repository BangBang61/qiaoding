"""地图附图：天地图影像瓦片拼接 + 圈层/点位/厂界标注，输出 300 dpi PNG。

从独立的「地图附图模块」并入图件流水线，与结构图共用
:mod:`app.figures.fonts` 和 ``figures/index.json`` 的 ``kind == "map"`` 记录。

用法::

    from app.figures.mapfig import build_spec, render_map

    spec = build_spec(117.62794, 37.576086, radius_m=5000, datum="wgs84")
    render_map(spec, "out/图11.1-1.png")

天地图密钥从 ``TIANDITU_TK`` 读取；瓦片缓存目录由 ``MAP_TILE_CACHE`` 指定，
未设置时落在 ``DATA_DIR/map-cache``。
"""
from .map_figure import MAP_KIND, build_spec, render_map, wgs84_center
from .map_render import render_location_map
from .map_tiles import (
    TiandituTiles,
    gcj02_to_wgs84,
    meters_per_pixel,
    wgs84_to_gcj02,
)

__all__ = [
    "MAP_KIND",
    "TiandituTiles",
    "build_spec",
    "gcj02_to_wgs84",
    "meters_per_pixel",
    "render_location_map",
    "render_map",
    "wgs84_center",
    "wgs84_to_gcj02",
]
