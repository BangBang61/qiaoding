"""天地图 WMTS 栅格瓦片：拉取、缓存、拼接。

天地图影像/注记的瓦片矩阵集 ``w`` 就是标准 Web Mercator 切片（z/x/y，256 px），
可以直接按 slippy map 数学拼接。底层基准是 CGCS2000（≈WGS-84），而丰图地理
编码返回的是 GCJ-02，两者相差 100~600 m；**拼图前必须把点坐标换成 WGS-84**，
否则点位不压在厂区上。转换见 :func:`gcj02_to_wgs84`。

密钥从环境变量 ``TIANDITU_TK`` 读取，不要写进代码或提交。底图（``img``）
瓦片完整率低于 ``TIANDITU_TILE_MIN_RATE``（默认 0.8）时拼接抛错，交由上层
降级占位，避免静默输出灰底图。
"""
from __future__ import annotations

import io
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from PIL import Image

from app.company_location import gcj02_to_wgs84, wgs84_to_gcj02

TILE_SIZE = 256
MAX_LAT = 85.05112878

# 天地图图层：img=影像底图（jpg），cia=影像注记（png，透明背景）
LAYER_FORMAT = {"img": "jpg", "cia": "png"}

# 底图图层（卫星影像）；其瓦片完整率低于阈值时整张图按失败处理，而不是静默输出灰底。
BASE_LAYER = "img"
DEFAULT_MIN_TILE_RATE = 0.8


# --------------------------------------------------------------------------
# Web Mercator 切片数学
# --------------------------------------------------------------------------
def lonlat_to_pixel(lng: float, lat: float, zoom: int, tile_size: int = TILE_SIZE) -> tuple[float, float]:
    """经纬度 → 世界像素坐标（原点在左上）。"""
    lat = max(min(lat, MAX_LAT), -MAX_LAT)
    world = tile_size * (2 ** zoom)
    x = (lng + 180.0) / 360.0 * world
    sin_lat = math.sin(math.radians(lat))
    y = (0.5 - math.log((1 + sin_lat) / (1 - sin_lat)) / (4 * math.pi)) * world
    return x, y


def pixel_to_lonlat(px: float, py: float, zoom: int, tile_size: int = TILE_SIZE) -> tuple[float, float]:
    world = tile_size * (2 ** zoom)
    lng = px / world * 360.0 - 180.0
    n = math.pi - 2.0 * math.pi * py / world
    lat = math.degrees(math.atan(math.sinh(n)))
    return lng, lat


def meters_per_pixel(lat: float, zoom: int, tile_size: int = TILE_SIZE) -> float:
    return 156543.03392804097 * math.cos(math.radians(lat)) / (2 ** zoom) * (tile_size / 256.0)


# --------------------------------------------------------------------------
# 瓦片源
# --------------------------------------------------------------------------
def default_cache_dir() -> Path:
    """瓦片缓存目录：``MAP_TILE_CACHE`` 优先，否则跟随 ``DATA_DIR``。

    容器内 ``DATA_DIR=/data``，缓存落在命名卷 plan-data 的 ``/data/map-cache``，
    与生成的预案数据一起持久化；本地可显式设置 ``MAP_TILE_CACHE``。
    """
    env = os.getenv("MAP_TILE_CACHE", "").strip()
    if env:
        return Path(env)
    return Path(os.getenv("DATA_DIR", "data").strip() or "data") / "map-cache"


class TiandituTiles:
    """天地图 WMTS 客户端：单瓦片磁盘缓存，避免重复消耗配额。"""

    def __init__(self, tk: str | None = None, cache_dir: Path | str | None = None,
                 timeout: float = 20.0, retries: int = 2, workers: int = 8):
        self.tk = (tk or os.getenv("TIANDITU_TK", "")).strip()
        if not self.tk:
            raise ValueError("tianditu_tk_missing")
        self.cache_dir = Path(cache_dir) if cache_dir else default_cache_dir()
        self.timeout = timeout
        self.retries = retries
        self.workers = max(1, int(workers))
        self._sub = 0
        self.calls = 0
        self.hits = 0
        self._last_stats: dict[str, dict[str, int]] = {}
        try:
            rate = float(os.getenv("TIANDITU_TILE_MIN_RATE", "").strip() or DEFAULT_MIN_TILE_RATE)
        except ValueError:
            rate = DEFAULT_MIN_TILE_RATE
        self.min_tile_rate = min(1.0, max(0.0, rate))

    # -- 单瓦片 ---------------------------------------------------------
    def _cache_path(self, layer: str, z: int, x: int, y: int) -> Path:
        ext = LAYER_FORMAT.get(layer, "png")
        return self.cache_dir / layer / str(z) / str(x) / f"{y}.{ext}"

    def _url(self, layer: str, z: int, x: int, y: int) -> str:
        sub = self._sub % 8
        self._sub += 1
        return (
            f"https://t{sub}.tianditu.gov.cn/{layer}_w/wmts"
            f"?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0"
            f"&LAYER={layer}&STYLE=default&TILEMATRIXSET=w&FORMAT=tiles"
            f"&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&tk={self.tk}"
        )

    def tile_bytes(self, layer: str, z: int, x: int, y: int) -> bytes | None:
        path = self._cache_path(layer, z, x, y)
        if path.is_file():
            self.hits += 1
            return path.read_bytes()
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                    resp = client.get(self._url(layer, z, x, y))
                self.calls += 1
                if resp.status_code != 200:
                    raise RuntimeError(f"tianditu_http_{resp.status_code}")
                body = resp.content
                # 鉴权失败/配额超限时天地图会返回文本而不是图片
                if not body or body[:2] not in (b"\xff\xd8", b"\x89P"):
                    raise RuntimeError("tianditu_not_image")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
                return body
            except Exception as exc:  # noqa: BLE001 - 失败重试后统一返回 None
                last_error = exc
                if attempt < self.retries:
                    time.sleep(0.6 * (attempt + 1))
        if last_error is not None:
            import logging
            logging.getLogger(__name__).warning(
                "天地图瓦片拉取失败 %s/%s/%s/%s: %s", layer, z, x, y, last_error)
        return None

    def tile_image(self, layer: str, z: int, x: int, y: int) -> Image.Image | None:
        body = self.tile_bytes(layer, z, x, y)
        if body is None:
            return None
        try:
            img = Image.open(io.BytesIO(body))
            img.load()
            return img.convert("RGBA")
        except Exception:  # noqa: BLE001
            return None

    # -- 拼接 -----------------------------------------------------------
    def stitch(self, lng: float, lat: float, zoom: int, width: int, height: int,
               layers: tuple[str, ...] = ("img", "cia"),
               max_tiles: int = 400) -> Image.Image:
        """以 (lng, lat)（WGS-84）为中心拼一张 width×height 的底图。

        底图图层（``img``）瓦片完整率低于 ``min_tile_rate`` 时抛
        ``RuntimeError``，让上层把该图件降级为占位，而不是静默输出灰底图。
        """
        cx, cy = lonlat_to_pixel(lng, lat, zoom)
        left, top = cx - width / 2.0, cy - height / 2.0
        tx0, tx1 = int(math.floor(left / TILE_SIZE)), int(math.floor((left + width - 1) / TILE_SIZE))
        ty0, ty1 = int(math.floor(top / TILE_SIZE)), int(math.floor((top + height - 1) / TILE_SIZE))
        n = 2 ** zoom
        if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) * len(layers) > max_tiles:
            raise ValueError(f"tile_budget_exceeded:{width}x{height}@{zoom}")

        coords = [
            (tx, ty)
            for tx in range(tx0, tx1 + 1) if 0 <= tx < n
            for ty in range(ty0, ty1 + 1) if 0 <= ty < n
        ]
        canvas = Image.new("RGBA", (width, height), (240, 240, 240, 255))
        stats: dict[str, dict[str, int]] = {}
        for layer in layers:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                tiles = list(pool.map(
                    lambda xy, _layer=layer: self.tile_image(_layer, zoom, xy[0], xy[1]), coords))
            placed = 0
            for (tx, ty), tile in zip(coords, tiles):
                if tile is None:
                    continue
                placed += 1
                px = int(round(tx * TILE_SIZE - left))
                py = int(round(ty * TILE_SIZE - top))
                if layer == "cia":
                    canvas.alpha_composite(tile, (px, py))
                else:
                    canvas.paste(tile, (px, py))
            stats[layer] = {"ok": placed, "total": len(coords)}
        self._last_stats = stats
        base = stats.get(BASE_LAYER)
        if base and base["total"]:
            import logging
            log = logging.getLogger(__name__)
            if base["ok"] / base["total"] < self.min_tile_rate:
                log.warning("天地图底图瓦片缺失过多 %s/%s（阈值 %s），地图降级占位",
                            base["ok"], base["total"], self.min_tile_rate)
                raise RuntimeError(
                    f"tianditu_base_tiles_incomplete: {base['ok']}/{base['total']}")
            if base["ok"] < base["total"]:
                log.warning("天地图底图瓦片部分缺失 %s/%s", base["ok"], base["total"])
        return canvas


def require_tk() -> str:
    tk = os.getenv("TIANDITU_TK", "").strip()
    if not tk:
        raise RuntimeError("未配置 TIANDITU_TK（天地图服务端密钥）")
    return tk
