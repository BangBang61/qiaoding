"""天地图影像建筑候选提取：可插拔模型 + 掩膜多边形化 + 坐标反算。

这是“候选轮廓提取”的接口骨架，用于替代人工勾绘厂区红框的**第一步**：

1. 按中心点拉取天地图 ``img`` 影像瓦片并拼接（不叠加 ``cia`` 注记，
   避免路名、村名干扰模型）；
2. 交给 :class:`ExtractionProvider` 推理，得到建筑/厂区二值掩膜；
3. 掩膜转多边形（OpenCV 轮廓 + 简化），按面积过滤；
4. 像素坐标反算成 WGS-84 经纬度；
5. 输出 GeoJSON，可直接作为 ``site-boundaries.geojson`` 交给
   :mod:`app.figures.mapfig.boundaries` 渲染红框。

模型本身不在本模块内：默认的 :class:`OnnxSegmentationProvider` 只约定
输入输出格式，需要把训练好的分割模型（PaddleSeg、U-Net、DeepLab 等导出
为 ONNX）放到 ``MAP_EXTRACT_MODEL`` 指定的路径。测试和离线演示用
:class:`RectangleProvider`，它不依赖模型。

坐标系
------
天地图瓦片基准是 WGS-84/CGCS2000，提取结果直接是 WGS-84，不需要
GCJ-02 转换；写出的 GeoJSON 未声明 ``datum``，:mod:`boundaries` 默认按
WGS-84 读取。

用法::

    from app.figures.mapfig.extraction import extract_candidates, write_candidates

    result = extract_candidates((117.633882, 37.576695), zoom=18)
    write_candidates(result, "plans/<run_id>/site-boundaries.geojson",
                     name="××有限公司")

命令行::

    python -m app.figures.mapfig.extraction \\
        --lng 117.633882 --lat 37.576695 --zoom 18 --out candidates.geojson

推荐预设
--------
``OnnxSegmentationProvider.dinov3_buildings()`` 对应开源的
``geobase/dinov3s-buildings``：256×256 输入、ImageNet 归一化、
256 窗口 / 192 步长滑窗、阈值 0.4371。用
``scripts/download_extract_model.py`` 下载模型后配置::

    MAP_EXTRACT_PROVIDER=dinov3-buildings
    MAP_EXTRACT_MODEL=<下载后的 model.onnx 路径>

注意：输出是“建筑候选”，不等于宗地/厂界；进入正式报告前必须人工审定。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, Sequence

from PIL import Image, ImageDraw

from app.storage import atomic_json

from .boundaries import find_boundary_file
from .map_tiles import (
    TiandituTiles,
    gcj02_to_wgs84,
    lonlat_to_pixel,
    meters_per_pixel,
    pixel_to_lonlat,
    wgs84_to_gcj02,
)

DEFAULT_ZOOM = 18
DEFAULT_SIZE = (1024, 1024)
DEFAULT_MIN_AREA_M2 = 200.0
DEFAULT_SIMPLIFY_PX = 2.0
DEFAULT_MAX_POLYGONS = 50

# 中心点所在候选之外的建筑候选；只作底图标注，不是厂界。
BUILDING_CANDIDATES_FILE = "building-candidates.geojson"
# 人工补标：{"datum": "wgs84", "points": [{"name": "...", "lng": ..., "lat": ...}]}
BUILDING_LABELS_FILE = "building-labels.json"
# 自动匹配企业名时，POI 落在多边形外时允许的最近距离。
LABEL_MATCH_RADIUS_M = 50.0
_EARTH_RADIUS_M = 6371008.8


@dataclass
class CandidatePolygon:
    """一块候选范围；坐标是 WGS-84 ``[lng, lat]``。"""

    coords: list[list[float]]
    area_m2: float
    confidence: float | None = None
    name: str = ""


@dataclass
class ExtractionResult:
    polygons: list[CandidatePolygon] = field(default_factory=list)
    provider: str = ""
    note: str = ""


class ExtractionProvider(Protocol):
    """建筑/厂区提取器接口。

    ``infer`` 接收拼接好的 RGBA 影像，返回与影像同尺寸的掩膜：
    ``PIL.Image``（L 模式）或 numpy 数组均可，非 0 像素视为建筑。
    """

    name: str

    def infer(self, image: Image.Image) -> Any:  # pragma: no cover - 协议
        ...


class RectangleProvider:
    """测试/演示用提取器：按像素矩形返回掩膜，不依赖模型。"""

    name = "rectangle"

    def __init__(self, rects: Sequence[tuple[int, int, int, int]]):
        self.rects = list(rects)

    def infer(self, image: Image.Image) -> Image.Image:
        mask = Image.new("L", image.size, 0)
        draw = ImageDraw.Draw(mask)
        for rect in self.rects:
            draw.rectangle(tuple(int(value) for value in rect), fill=255)
        return mask


class OnnxSegmentationProvider:
    """ONNX 建筑/厂区分割模型。

    约定（与常见遥感分割模型一致，可按模型覆盖）：

    - 输入：``NCHW`` float32，RGB，缩放到 ``input_size``，按 ``mean/std``
      归一化；
    - 输出：``(1, C, H, W)`` 或 ``(1, 1, H, W)``；多类时按通道做 softmax
      后取 ``building_class``，单通道时概率直接用、logits 自动 sigmoid；
    - 后处理：严格大于 ``threshold`` 视为建筑。

    ``sliding_window=True`` 时按 ``input_size`` 开窗、``stride`` 步长逐块
    推理，概率图累加平均后再阈值化；适合“小窗口训练、整幅影像推理”的
    模型。关闭时保持旧行为：整图缩放后一次推理。

    模型路径优先级：构造参数 > ``MAP_EXTRACT_MODEL`` 环境变量。
    模型缺失或依赖未安装时在 ``infer`` 阶段抛出 RuntimeError，不影响
    图件流水线的其他部分。

    现成模型预设见 :meth:`dinov3_buildings`。
    """

    name = "onnx"

    def __init__(
        self,
        model_path: str | Path | None = None,
        *,
        input_size: tuple[int, int] = (512, 512),
        mean: tuple[float, float, float] = (0.5, 0.5, 0.5),
        std: tuple[float, float, float] = (0.5, 0.5, 0.5),
        threshold: float = 0.5,
        providers: Sequence[str] = ("CPUExecutionProvider",),
        sliding_window: bool = False,
        stride: int | None = None,
        building_class: int = 0,
    ):
        self.model_path = Path(model_path or os.getenv("MAP_EXTRACT_MODEL", "").strip())
        self.input_size = (int(input_size[0]), int(input_size[1]))
        self.mean = mean
        self.std = std
        self.threshold = float(threshold)
        self.ort_providers = list(providers)
        self.sliding_window = bool(sliding_window)
        self.stride = int(stride) if stride else max(1, int(min(self.input_size) * 3 / 4))
        self.building_class = int(building_class)
        self._session = None

    @classmethod
    def dinov3_buildings(cls, model_path: str | Path | None = None,
                         **overrides) -> "OnnxSegmentationProvider":
        """HOT/Geobase 的 DINOv3 建筑轮廓预设。

        模型：``geobase/dinov3s-buildings`` 的 ``onnx/model.onnx``；
        256×256 输入、ImageNet 归一化、256 窗口 / 192 步长滑窗、
        默认阈值 0.4371。训练数据不含中国，国内厂区需先小样本验证；
        模型许可 CC-BY-4.0，骨干 DINOv3 另有许可。
        """
        params = {
            "input_size": (256, 256),
            "mean": (0.485, 0.456, 0.406),
            "std": (0.229, 0.224, 0.225),
            "threshold": 0.4371,
            "sliding_window": True,
            "stride": 192,
            # 实测三类输出：0=建筑，1=道路/边界，2=背景。
            "building_class": 0,
        }
        params.update(overrides)
        return cls(model_path, **params)

    def _load(self):
        if not self.model_path or not self.model_path.is_file():
            raise RuntimeError(
                "未配置建筑提取模型：请把 ONNX 模型放到 MAP_EXTRACT_MODEL 指定的路径")
        try:
            import onnxruntime as ort
        except ImportError as exc:  # pragma: no cover - 取决于部署环境
            raise RuntimeError("缺少 onnxruntime，无法运行建筑提取模型") from exc
        self._session = ort.InferenceSession(
            str(self.model_path), providers=self.ort_providers)

    def _input_name(self) -> str:
        return self._session.get_inputs()[0].name

    def preprocess(self, image: Image.Image):
        import numpy as np

        resized = image.convert("RGB").resize(self.input_size, Image.BILINEAR)
        array = np.asarray(resized, dtype=np.float32) / 255.0
        array = (array - np.asarray(self.mean, dtype=np.float32)) / np.asarray(
            self.std, dtype=np.float32)
        return np.ascontiguousarray(array.transpose(2, 0, 1)[None, ...])

    def _probability(self, output):
        """模型输出 -> 二维建筑概率图。

        多通道输出按通道做 softmax，取 ``building_class``；单通道输出
        直接当概率用，logits 自动 sigmoid。
        """
        import numpy as np

        array = np.asarray(output, dtype=np.float32).squeeze()
        if array.ndim == 3:
            if array.shape[0] > 1:
                shifted = array - array.max(axis=0, keepdims=True)
                exp = np.exp(shifted)
                probabilities = exp / exp.sum(axis=0, keepdims=True)
                index = (self.building_class
                         if 0 <= self.building_class < probabilities.shape[0] else 0)
                return probabilities[index]
            array = array[0]
        if array.size == 0:
            return array
        if float(array.min()) < 0.0 or float(array.max()) > 1.0:
            array = 1.0 / (1.0 + np.exp(-array))
        return array

    def _predict(self, tile: Image.Image):
        import numpy as np

        output = self._session.run(None, {self._input_name(): self.preprocess(tile)})[0]
        probability = self._probability(output)
        width, height = self.input_size
        if probability.shape != (height, width):
            resized = Image.fromarray(np.ascontiguousarray(probability, dtype=np.float32))
            probability = np.asarray(
                resized.resize((width, height), Image.BILINEAR), dtype=np.float32)
        return probability

    @staticmethod
    def _positions(size: int, tile: int, stride: int) -> list[int]:
        """滑窗起点，保证最后一块贴住边缘。"""
        if size <= tile:
            return [0]
        positions = list(range(0, size - tile + 1, stride))
        if positions[-1] != size - tile:
            positions.append(size - tile)
        return positions

    def _infer_sliding(self, image: Image.Image) -> Image.Image:
        import numpy as np

        width, height = image.size
        tile_w, tile_h = self.input_size
        probability = np.zeros((height, width), dtype=np.float32)
        weight = np.zeros((height, width), dtype=np.float32)
        for y in self._positions(height, tile_h, self.stride):
            for x in self._positions(width, tile_w, self.stride):
                box = (x, y, min(x + tile_w, width), min(y + tile_h, height))
                crop = image.crop(box)
                if crop.size != (tile_w, tile_h):
                    padded = Image.new("RGB", (tile_w, tile_h), (128, 128, 128))
                    padded.paste(crop.convert("RGB"), (0, 0))
                    crop = padded
                predicted = self._predict(crop)
                crop_w, crop_h = box[2] - box[0], box[3] - box[1]
                probability[y:y + crop_h, x:x + crop_w] += predicted[:crop_h, :crop_w]
                weight[y:y + crop_h, x:x + crop_w] += 1.0
        probability /= np.maximum(weight, 1.0)
        mask = (probability > self.threshold).astype(np.uint8) * 255
        return Image.fromarray(np.ascontiguousarray(mask))

    def postprocess(self, output, size: tuple[int, int]) -> Image.Image:
        import numpy as np

        probability = self._probability(output)
        if probability.size == 0:
            return Image.new("L", size, 0)
        # logits 经 sigmoid 后 0 对应 0.5，用严格大于避免整幅背景被判为建筑。
        mask = (probability > self.threshold).astype(np.uint8) * 255
        result = Image.fromarray(np.ascontiguousarray(mask))
        if result.size != size:
            result = result.resize(size, Image.NEAREST)
        return result

    def infer(self, image: Image.Image):
        if self._session is None:
            self._load()
        if self.sliding_window:
            return self._infer_sliding(image)
        output = self._session.run(None, {self._input_name(): self.preprocess(image)})[0]
        return self.postprocess(output, image.size)


_PROVIDER_ALIASES = {"dinov3-buildings", "dinov3_buildings", "dinov3"}


def build_provider(name: str) -> ExtractionProvider:
    """按名称构造提取器：``dinov3-buildings`` 或通用 ``onnx``。"""
    key = (name or "onnx").strip().lower()
    if key in _PROVIDER_ALIASES:
        return OnnxSegmentationProvider.dinov3_buildings()
    if key == "onnx":
        return OnnxSegmentationProvider()
    raise ValueError(
        f"不支持的建筑提取器：{name}（可选：dinov3-buildings、onnx）")


def provider_from_env() -> ExtractionProvider:
    """按 ``MAP_EXTRACT_PROVIDER`` 选择提取器；默认通用 ``onnx``。"""
    return build_provider(os.getenv("MAP_EXTRACT_PROVIDER", "").strip() or "onnx")


def _mask_array(mask) -> Any:
    import numpy as np

    array = np.asarray(mask)
    if array.ndim == 3:
        array = array[..., 0]
    return array


def _mask_to_pixels(mask, *, min_area_px: float, simplify_px: float) -> list[list[tuple[float, float]]]:
    """掩膜 -> 像素多边形；过滤小碎块，Douglas-Peucker 简化。"""
    import cv2
    import numpy as np

    binary = (_mask_array(mask) > 0).astype(np.uint8)
    contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    polygons = []
    for contour in contours:
        if cv2.contourArea(contour) < min_area_px:
            continue
        if simplify_px > 0:
            contour = cv2.approxPolyDP(contour, float(simplify_px), True)
        if len(contour) < 3:
            continue
        points = [(float(point[0][0]), float(point[0][1])) for point in contour]
        polygons.append(points)
    return polygons


def _polygon_area_m2(points: Sequence[tuple[float, float]], mpp: float) -> float:
    """鞋带公式算像素面积，再按米/像素换算。"""
    area = 0.0
    for index, (x1, y1) in enumerate(points):
        x2, y2 = points[(index + 1) % len(points)]
        area += x1 * y2 - x2 * y1
    return abs(area) / 2.0 * mpp * mpp


def extract_candidates(
    center: tuple[float, float],
    *,
    datum: str = "wgs84",
    zoom: int = DEFAULT_ZOOM,
    size: tuple[int, int] = DEFAULT_SIZE,
    provider: ExtractionProvider | None = None,
    tiles: TiandituTiles | None = None,
    min_area_m2: float = DEFAULT_MIN_AREA_M2,
    simplify_px: float = DEFAULT_SIMPLIFY_PX,
    max_polygons: int = DEFAULT_MAX_POLYGONS,
) -> ExtractionResult:
    """在 ``center`` 周边提取建筑候选多边形。

    ``center`` 的坐标系由 ``datum`` 指定（``wgs84`` 或 ``gcj02``）；
    天地图瓦片是 WGS-84，GCJ-02 输入会先转换再拉图。丰图受体坐标是
    GCJ-02，报告厂址坐标通常是 WGS-84，传错会整体偏移约 500 米。
    ``size`` 是拼接影像的像素尺寸，默认 z=18 时约 250×250 米，按需放大。
    ``provider`` 省略时读取 ``MAP_EXTRACT_PROVIDER``。返回的候选坐标
    统一是 WGS-84，名称留空。
    """
    if datum not in {"wgs84", "gcj02"}:
        raise ValueError(f"不支持的坐标系：{datum}")
    lng, lat = float(center[0]), float(center[1])
    if datum == "gcj02":
        lng, lat = gcj02_to_wgs84(lng, lat)
    width, height = int(size[0]), int(size[1])
    if width <= 0 or height <= 0:
        raise ValueError("size 必须是正整数像素尺寸")

    client = tiles or TiandituTiles()
    image = client.stitch(lng, lat, zoom, width, height, layers=("img",))

    extractor = provider or provider_from_env()
    mask = extractor.infer(image)

    mpp = meters_per_pixel(lat, zoom)
    min_area_px = max(1.0, float(min_area_m2) / (mpp * mpp))
    pixel_polygons = _mask_to_pixels(
        mask, min_area_px=min_area_px, simplify_px=float(simplify_px))

    # 画布左上角对应的世界像素，用于把局部像素反算成经纬度。
    cx, cy = lonlat_to_pixel(lng, lat, zoom)
    ox, oy = cx - width / 2.0, cy - height / 2.0

    candidates = []
    for points in pixel_polygons:
        coords = []
        for px, py in points:
            poly_lng, poly_lat = pixel_to_lonlat(px + ox, py + oy, zoom)
            coords.append([poly_lng, poly_lat])
        area = _polygon_area_m2(points, mpp)
        if area < min_area_m2:
            continue
        candidates.append(CandidatePolygon(
            coords=coords, area_m2=round(area, 1)))

    candidates.sort(key=lambda item: item.area_m2, reverse=True)
    candidates = candidates[:max(1, int(max_polygons))]
    note = (f"天地图影像 z{zoom}，提取候选 {len(candidates)} 块"
            f"（≥{min_area_m2:g} m²），需人工审定")
    return ExtractionResult(polygons=candidates, provider=extractor.name, note=note)


def write_candidates(result: ExtractionResult, out_path: str | Path,
                     *, name: str = "", properties: dict | None = None) -> Path:
    """把候选写成 GeoJSON，可直接作为 ``site-boundaries.geojson`` 使用。

    ``properties`` 会合并进每个 Feature 的 properties，用于候选层样式
    （例如 ``{"color": "#e67e22", "width": 3}``）。
    """
    features = []
    for candidate in result.polygons:
        ring = [[float(lng), float(lat)] for lng, lat in candidate.coords]
        if ring and ring[0] != ring[-1]:
            ring.append(list(ring[0]))
        feature_properties = {
            "kind": "building_candidate",
            "source": result.provider,
            "area_m2": candidate.area_m2,
        }
        if properties:
            feature_properties.update(properties)
        if candidate.name or name:
            feature_properties["name"] = candidate.name or name
        if candidate.confidence is not None:
            feature_properties["confidence"] = candidate.confidence
        features.append({
            "type": "Feature",
            "properties": feature_properties,
            "geometry": {"type": "Polygon", "coordinates": [ring]},
        })
    payload = {"type": "FeatureCollection", "features": features}
    path = Path(out_path)
    atomic_json(path, payload)
    return path


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _env_number(name: str, default, cast):
    try:
        return cast(os.getenv(name, "").strip() or default)
    except (TypeError, ValueError):
        return default


def _env_size(default: tuple[int, int]) -> tuple[int, int]:
    raw = os.getenv("MAP_EXTRACT_SIZE", "").strip().lower()
    match = re.fullmatch(r"(\d{2,5})\s*[x×*]\s*(\d{2,5})", raw)
    return (int(match.group(1)), int(match.group(2))) if match else default


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def _point_in_ring(lng: float, lat: float, ring: Sequence[Sequence[float]]) -> bool:
    """射线法判断点是否在多边形内；ring 为 ``[lng, lat]`` 序列。"""
    inside = False
    count = len(ring)
    for index in range(count):
        x1, y1 = float(ring[index][0]), float(ring[index][1])
        x2, y2 = float(ring[(index + 1) % count][0]), float(ring[(index + 1) % count][1])
        if ((y1 > lat) != (y2 > lat)) and (
                lng < (x2 - x1) * (lat - y1) / (y2 - y1) + x1):
            inside = not inside
    return inside


def _centroid(ring: Sequence[Sequence[float]]) -> tuple[float, float]:
    return (sum(float(point[0]) for point in ring) / len(ring),
            sum(float(point[1]) for point in ring) / len(ring))


def _distance_m(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _label_datum(value) -> str:
    text = str(value or "wgs84").strip().lower()
    return "gcj02" if text in {"gcj02", "gcj-02"} else "wgs84"


def _label_items(payload) -> list[dict]:
    """兼容 ``points`` / ``labels`` 列表和裸列表。"""
    if isinstance(payload, list):
        items = payload
    elif isinstance(payload, dict):
        items = payload.get("points") or payload.get("labels") or []
    else:
        items = []
    return [item for item in items if isinstance(item, dict)]


def _labels_from_run(run_root: Path) -> list[dict]:
    """读取 ``building-labels.json`` 与受体结果里的周边企业，统一到 WGS-84。"""
    labels: list[dict] = []
    seen: set[tuple[str, int, int]] = set()

    def add(name, lng, lat, datum: str):
        lng_value, lat_value = _number(lng), _number(lat)
        name = str(name or "").strip()
        if not name or lng_value is None or lat_value is None:
            return
        if datum == "gcj02":
            lng_value, lat_value = gcj02_to_wgs84(lng_value, lat_value)
        key = (name, round(lng_value * 1e5), round(lat_value * 1e5))
        if key in seen:
            return
        seen.add(key)
        labels.append({"name": name, "lng": lng_value, "lat": lat_value})

    manual = _read_json(run_root / BUILDING_LABELS_FILE)
    default_datum = _label_datum(manual.get("datum") if isinstance(manual, dict) else None)
    for item in _label_items(manual):
        add(item.get("name"), item.get("lng", item.get("lon")),
            item.get("lat", item.get("latitude")), _label_datum(item.get("datum") or default_datum))

    receptors = _read_json(run_root / "receptor-lookup.json")
    rows = receptors.get("rows") if isinstance(receptors, dict) else None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("category") or "") not in {"周边企业", "物流仓储"}:
            continue
        add(row.get("name"), row.get("lng"), row.get("lat"), "gcj02")
    return labels


def _match_label(ring: Sequence[Sequence[float]], labels: Sequence[dict]) -> str:
    """按“点在多边形内优先、否则最近点 50 m”给候选配企业名。"""
    if not labels:
        return ""
    cx, cy = _centroid(ring)
    inside: list[tuple[float, str]] = []
    nearest: tuple[float, str] | None = None
    for label in labels:
        distance = _distance_m(cx, cy, label["lng"], label["lat"])
        if _point_in_ring(label["lng"], label["lat"], ring):
            inside.append((distance, label["name"]))
        if nearest is None or distance < nearest[0]:
            nearest = (distance, label["name"])
    if inside:
        return min(inside)[1]
    if nearest is not None and nearest[0] <= LABEL_MATCH_RADIUS_M:
        return nearest[1]
    return ""


def label_candidates(run_root: str | Path, polygons: Sequence[dict],
                     *, target_datum: str = "wgs84") -> int:
    """给已落盘的候选多边形补企业名（人工标签优先于受体 POI）。

    候选文件可能早于 ``building-labels.json`` 生成；每次规划图件时按当前
    标签重新匹配一次，不需要重新跑模型。返回命名成功的多边形数。
    """
    labels = _labels_from_run(Path(run_root))
    if not labels:
        return 0
    if target_datum == "gcj02":
        converted = []
        for label in labels:
            lng, lat = wgs84_to_gcj02(label["lng"], label["lat"])
            converted.append({**label, "lng": lng, "lat": lat})
        labels = converted
    named = 0
    for polygon in polygons:
        coords = polygon.get("coords")
        if not coords:
            continue
        name = _match_label(coords, labels)
        if name:
            polygon["name"] = name
            named += 1
    return named


def maybe_extract_boundaries(
    run_root: str | Path,
    center: tuple[float, float],
    datum: str = "wgs84",
    *,
    company_name: str = "",
    provider: ExtractionProvider | None = None,
    tiles: TiandituTiles | None = None,
) -> str:
    """图件规划前调用：开关打开且没有厂界文件时，自动提取候选并落盘。

    只在候选里选**包含中心点的那一块**作为临时厂界，写入
    ``site-boundaries.geojson``（带 ``company_name``）；其余候选写入
    ``building-candidates.geojson``，按 ``building-labels.json`` 和
    ``receptor-lookup.json`` 的周边企业 POI 尽量匹配企业名。找不到包含
    中心点的候选时不写厂界，避免把整片园区当成企业厂区。

    仅在 ``MAP_EXTRACT_ENABLED=1`` 时执行；已有 ``site-boundaries.geojson``
    或配置了 ``MAP_FIGURE_POLYGONS`` 时不覆盖人工数据。任何失败都只返回
    说明文字，不抛出异常，避免影响图件规划。

    可选环境变量：``MAP_EXTRACT_ZOOM``（默认 18）、``MAP_EXTRACT_SIZE``
    （默认 1024x1024）、``MAP_EXTRACT_MIN_AREA_M2``（默认 200）。
    """
    if not _env_flag("MAP_EXTRACT_ENABLED"):
        return ""
    run_root = Path(run_root)
    if os.getenv("MAP_FIGURE_POLYGONS", "").strip():
        return "已配置 MAP_FIGURE_POLYGONS，跳过自动提取"
    if find_boundary_file(run_root) is not None:
        return "已有人工厂界文件，跳过自动提取"
    try:
        result = extract_candidates(
            center,
            datum=datum,
            zoom=_env_number("MAP_EXTRACT_ZOOM", DEFAULT_ZOOM, int),
            size=_env_size(DEFAULT_SIZE),
            provider=provider,
            tiles=tiles,
            min_area_m2=_env_number(
                "MAP_EXTRACT_MIN_AREA_M2", DEFAULT_MIN_AREA_M2, float),
        )
    except Exception as exc:  # noqa: BLE001 - 自动提取失败不能影响出图
        return f"自动提取厂界失败：{type(exc).__name__}: {str(exc)[:120]}"
    if not result.polygons:
        return "自动提取未得到候选厂界，保留占位"

    center_wgs = ((center[0], center[1]) if datum == "wgs84"
                  else gcj02_to_wgs84(float(center[0]), float(center[1])))
    labels = _labels_from_run(run_root)
    for candidate in result.polygons:
        if not candidate.name:
            candidate.name = _match_label(candidate.coords, labels)

    site_index = next(
        (index for index, candidate in enumerate(result.polygons)
         if _point_in_ring(center_wgs[0], center_wgs[1], candidate.coords)),
        None,
    )
    candidates_note = ""
    if site_index is not None:
        site = result.polygons[site_index]
        # 企业自身地块只认企业名；企业名缺失时宁可不标，也不拿邻居 POI 顶替。
        site.name = company_name.strip()
        write_candidates(
            ExtractionResult(polygons=[site], provider=result.provider),
            run_root / "site-boundaries.geojson", name=site.name)
        others = [candidate for index, candidate in enumerate(result.polygons)
                  if index != site_index]
        named = sum(1 for candidate in others if candidate.name)
        if others:
            write_candidates(
                ExtractionResult(polygons=others, provider=result.provider),
                run_root / BUILDING_CANDIDATES_FILE,
                properties={"color": "#e67e22", "width": 3})
            candidates_note = (
                f"其余 {len(others)} 块候选写入 {BUILDING_CANDIDATES_FILE}"
                f"（{named} 块匹配到企业名）")
        else:
            candidates_note = "没有其他候选"
        return (f"自动提取：已把包含中心点的候选（{site.area_m2:g} m²）作为临时厂界"
                f"写入 site-boundaries.geojson；{candidates_note}；需人工审定")

    write_candidates(
        ExtractionResult(polygons=result.polygons, provider=result.provider),
        run_root / BUILDING_CANDIDATES_FILE,
        properties={"color": "#e67e22", "width": 3})
    return ("自动提取没有找到包含中心点的建筑，未生成临时厂界；"
            f"候选已写入 {BUILDING_CANDIDATES_FILE}，需人工选定厂界")


def _parse_size(raw: str) -> tuple[int, int]:
    parts = raw.lower().replace("×", "x").replace("*", "x").split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("尺寸格式应为 宽x高，例如 1024x1024")
    return int(parts[0]), int(parts[1])


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从天地图影像提取建筑候选并写出 GeoJSON（骨架，需自备模型）")
    parser.add_argument("--lng", type=float, required=True, help="中心经度")
    parser.add_argument("--lat", type=float, required=True, help="中心纬度")
    parser.add_argument("--datum", choices=("wgs84", "gcj02"), default="wgs84",
                        help="中心点坐标系；丰图受体坐标用 gcj02")
    parser.add_argument("--zoom", type=int, default=DEFAULT_ZOOM)
    parser.add_argument("--size", type=_parse_size, default=DEFAULT_SIZE,
                        help="拼接影像尺寸，默认 1024x1024")
    parser.add_argument("--provider", choices=("dinov3-buildings", "onnx"),
                        default=None,
                        help="提取器；留空读取 MAP_EXTRACT_PROVIDER")
    parser.add_argument("--min-area-m2", type=float, default=DEFAULT_MIN_AREA_M2)
    parser.add_argument("--simplify-px", type=float, default=DEFAULT_SIMPLIFY_PX)
    parser.add_argument("--max-polygons", type=int, default=DEFAULT_MAX_POLYGONS)
    parser.add_argument("--name", default="", help="写入所有候选的名称（可选）")
    parser.add_argument("--out", required=True, help="输出 GeoJSON 路径")
    args = parser.parse_args(argv)

    result = extract_candidates(
        (args.lng, args.lat), datum=args.datum, zoom=args.zoom, size=args.size,
        provider=build_provider(args.provider) if args.provider else None,
        min_area_m2=args.min_area_m2, simplify_px=args.simplify_px,
        max_polygons=args.max_polygons)
    path = write_candidates(result, args.out, name=args.name)
    print(result.note)
    print(path)
    return 0


if __name__ == "__main__":  # pragma: no cover - 手动运行
    raise SystemExit(main())
