"""视觉感知：彩色线段检测 + 模型落点吸附。

只做确定性图像处理，不调用模型：
- HSV 颜色分割红/品红/蓝/绿；
- 连通域 + 形状过滤，保留细长线，排除色块、圆点、图例；
- HoughLinesP 提取线段，失败时用 PCA 端点兜底；
- 模型标“管线/走向线”时，把点吸附到最近的同色线段。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np

# OpenCV HSV 的 H 范围是 0-179
_COLOR_RANGES = {
    "red": [((0, 10), (100, 80)), ((166, 179), (100, 80))],
    "magenta": [((135, 165), (80, 60))],
    "blue": [((95, 130), (80, 60))],
    "green": [((35, 85), (80, 60))],
}
_COLOR_LABELS = {"red": "红", "magenta": "品红/紫", "blue": "蓝", "green": "绿"}
_COLOR_WORDS = {
    "red": ("红", "red"),
    "magenta": ("紫", "品红", "洋红", "magenta", "purple"),
    "blue": ("蓝", "blue"),
    "green": ("绿", "green"),
}
_LINE_WORDS = ("管线", "管道", "走向", "线路", "输送管", "排口管", "污水管", "废气管", "雨水管")


@dataclass
class LineSegment:
    color: str
    x0: float
    y0: float
    x1: float
    y1: float
    length_px: float

    def to_dict(self) -> dict:
        return {
            "color": self.color,
            "x0": round(self.x0, 6), "y0": round(self.y0, 6),
            "x1": round(self.x1, 6), "y1": round(self.y1, 6),
            "length_px": round(self.length_px, 1),
        }


def _masks(image: np.ndarray) -> dict[str, np.ndarray]:
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    result = {}
    for color, ranges in _COLOR_RANGES.items():
        mask = np.zeros(hsv.shape[:2], dtype=np.uint8)
        for (h0, h1), (s_min, v_min) in ranges:
            lower = np.array([h0, s_min, v_min], dtype=np.uint8)
            upper = np.array([h1, 255, 255], dtype=np.uint8)
            mask |= cv2.inRange(hsv, lower, upper)
        kernel = np.ones((3, 3), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        result[color] = mask
    return result


def _pca_endpoints(points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    mean = points.mean(axis=0)
    centered = points - mean
    _, _, vectors = np.linalg.svd(centered, full_matrices=False)
    direction = vectors[0]
    projected = centered @ direction
    return (mean + direction * projected.min(), mean + direction * projected.max())


def _segments_from_component(component: np.ndarray, color: str,
                             width: int, height: int) -> list[LineSegment]:
    min_length = max(20, int(0.03 * max(width, height)))
    lines = cv2.HoughLinesP(component, 1, np.pi / 180, threshold=20,
                            minLineLength=min_length, maxLineGap=10)
    result: list[LineSegment] = []
    if lines is not None:
        rows = lines.reshape(-1, 4) if lines.ndim == 3 else lines
        for raw in rows:
            x0, y0, x1, y1 = (int(v) for v in raw)
            length = math.hypot(x1 - x0, y1 - y0)
            if length < min_length:
                continue
            result.append(LineSegment(color, x0 / width, y0 / height,
                                      x1 / width, y1 / height, length))
        return result
    ys, xs = np.where(component > 0)
    if len(xs) < 10:
        return result
    start, end = _pca_endpoints(np.stack([xs, ys], axis=1).astype(np.float32))
    length = float(np.linalg.norm(end - start))
    if length >= min_length:
        result.append(LineSegment(color, float(start[0]) / width, float(start[1]) / height,
                                  float(end[0]) / width, float(end[1]) / height, length))
    return result


def _dedupe(segments: list[LineSegment]) -> list[LineSegment]:
    kept: list[LineSegment] = []
    for segment in sorted(segments, key=lambda item: -item.length_px):
        duplicate = False
        for other in kept:
            if other.color != segment.color:
                continue
            angle = abs(math.atan2(segment.y1 - segment.y0, segment.x1 - segment.x0)
                        - math.atan2(other.y1 - other.y0, other.x1 - other.x0))
            angle = min(angle, math.pi - angle)
            if angle > math.radians(5):
                continue
            # 线段中点到另一条线所在直线的距离
            dx, dy = other.x1 - other.x0, other.y1 - other.y0
            norm = math.hypot(dx, dy) or 1e-6
            mx, my = (segment.x0 + segment.x1) / 2, (segment.y0 + segment.y1) / 2
            distance = abs((mx - other.x0) * dy - (my - other.y0) * dx) / norm
            if distance < 0.006:
                duplicate = True
                break
        if not duplicate:
            kept.append(segment)
    return kept


def _near_box(x: float, y: float, boxes: list[tuple[float, float, float, float]],
              margin: float) -> bool:
    return any(x0 - margin <= x <= x1 + margin and y0 - margin <= y <= y1 + margin
               for x0, y0, x1, y1 in boxes)


def _keep_short_segments(segments: list[LineSegment],
                         label_boxes: list[tuple[float, float, float, float]],
                         width: int, height: int) -> list[LineSegment]:
    """短线段只有靠近设施文字或连着长线段时才保留，避免把图例样线当管线。"""
    short_limit = 0.10 * max(width, height)
    long_segments = [segment for segment in segments if segment.length_px >= short_limit]
    kept = []
    for segment in segments:
        if segment.length_px >= short_limit:
            kept.append(segment)
            continue
        endpoints = ((segment.x0, segment.y0), (segment.x1, segment.y1))
        near_label = any(_near_box(x, y, label_boxes, 0.03) for x, y in endpoints)
        near_long = any(
            math.hypot(x * width - other.x0 * width, y * height - other.y0 * height) < 0.02 * max(width, height)
            or math.hypot(x * width - other.x1 * width, y * height - other.y1 * height) < 0.02 * max(width, height)
            for other in long_segments for x, y in endpoints)
        if near_label or near_long:
            kept.append(segment)
    return kept


def detect_color_lines(image_path: str | Path,
                       legend_boxes: Iterable[tuple[float, float, float, float]] = (),
                       label_boxes: Iterable[tuple[float, float, float, float]] = ()) -> list[LineSegment]:
    """检测底图中的彩色细长线；色块、圆点和图例会被过滤掉。

    用“平均厚度 = 面积 / 最长边”区分细线与填充块：直线即使填满外接框，
    厚度仍然很小；填充房间和圆点的厚度会明显偏大。
    """
    # cv2.imread 在 Windows 上读不了含中文的路径，改用 fromfile + imdecode。
    try:
        data = np.fromfile(str(image_path), dtype=np.uint8)
        image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    except (OSError, ValueError):
        image = None
    if image is None:
        return []
    height, width = image.shape[:2]
    legend = [(x0 - 0.01, y0 - 0.01, x1 + 0.01, y1 + 0.01)
              for x0, y0, x1, y1 in legend_boxes]
    # 图例里的颜色样例可能夹在两行图例文字之间，用图例文字的联合外接框整体排除。
    legend_region = None
    if legend:
        legend_region = (min(box[0] for box in legend) - 0.03,
                         min(box[1] for box in legend) - 0.03,
                         max(box[2] for box in legend) + 0.03,
                         max(box[3] for box in legend) + 0.03)
    max_thickness = 0.02 * max(width, height)
    min_length = 0.04 * max(width, height)
    segments: list[LineSegment] = []
    for color, mask in _masks(image).items():
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for index in range(1, count):
            x, y, w, h, area = stats[index]
            if area < 25 or max(w, h) < min_length:
                continue
            if area > 0.15 * width * height:
                continue
            if area / max(1, max(w, h)) > max_thickness:
                continue  # 填充色块或粗圆点
            cx, cy = (x + w / 2) / width, (y + h / 2) / height
            if any(lx0 <= cx <= lx1 and ly0 <= cy <= ly1
                   for lx0, ly0, lx1, ly1 in legend):
                continue
            if legend_region is not None:
                lx0, ly0, lx1, ly1 = legend_region
                bx0, by0, bx1, by1 = x / width, y / height, (x + w) / width, (y + h) / height
                if not (bx1 < lx0 or bx0 > lx1 or by1 < ly0 or by0 > ly1):
                    continue
            component = (labels == index).astype(np.uint8) * 255
            segments.extend(_segments_from_component(component, color, width, height))
    return _keep_short_segments(_dedupe(segments), list(label_boxes), width, height)


def _preferred_colors(text: str) -> set[str]:
    return {color for color, words in _COLOR_WORDS.items()
            if any(word in text.lower() for word in words)}


def _point_segment(px: float, py: float, segment: LineSegment,
                   width: int, height: int) -> tuple[float, float, float]:
    x0, y0 = segment.x0 * width, segment.y0 * height
    x1, y1 = segment.x1 * width, segment.y1 * height
    dx, dy = x1 - x0, y1 - y0
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - x0, py - y0), x0, y0
    t = max(0.0, min(1.0, ((px - x0) * dx + (py - y0) * dy) / length_sq))
    qx, qy = x0 + t * dx, y0 + t * dy
    return math.hypot(px - qx, py - qy), qx, qy


def snap_to_lines(annotations: list[dict], segments: list[LineSegment],
                  image_size: tuple[int, int]) -> list[dict]:
    """把“管线/走向线”类标注吸附到最近的同色线段上。"""
    if not segments:
        return annotations
    width, height = image_size
    limit = 0.08 * math.hypot(width, height)
    for item in annotations:
        name = str(item.get("name") or "")
        text = " ".join(str(item.get(key) or "") for key in ("name", "evidence", "evidence_ocr"))
        # 只有“名称本身是管线”或“视觉/规则标注且证据描述的是管线”才吸附；
        # 设施点即使证据里提到“有管线连接”也不移动。
        if any(word in name for word in _LINE_WORDS):
            pass
        elif item.get("evidence_type") in ("visual", "rule") and any(
                word in text for word in _LINE_WORDS):
            pass
        else:
            continue
        preferred = _preferred_colors(text)
        best = None
        for segment in segments:
            if preferred and segment.color not in preferred:
                continue
            distance, qx, qy = _point_segment(item["x"] * width, item["y"] * height,
                                             segment, width, height)
            if distance <= limit and (best is None or distance < best[0]):
                best = (distance, segment, qx, qy)
        if best is None:
            item["snapped_to_line"] = False
            item["note"] = (item.get("note") or "") + "；未找到可吸附的彩色线段"
            continue
        distance, segment, qx, qy = best
        item["x"] = qx / width
        item["y"] = qy / height
        item["snapped_to_line"] = True
        item["line_color"] = segment.color
        item["snap_distance_px"] = round(distance, 1)
        item["note"] = ((item.get("note") or "")
                        + f"；已吸附到最近的{_COLOR_LABELS.get(segment.color, segment.color)}线段")
    return annotations
