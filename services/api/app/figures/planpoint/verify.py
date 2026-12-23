"""开放发现的校验：证据绑定、图例/文字拒绝、两遍一致性、充分性。"""

from __future__ import annotations

import math
import re

from .match import find_text_lines, normalize
from .ocr import OcrLine
from .perceive import LineSegment, snap_to_lines
from .place import inside, legend_boxes, ocr_position, text_boxes
from .place import _shares_bigram
from .rubrics import LINE_ROLE_LABELS, figure_type

_LEGEND_NAMES = ("重点防渗", "废气走向", "污水走向", "污水排口", "图例", "比例尺")
# 雨污分流图里“污水走向/雨水排口/污水排口”本身就是管线或设施，
# 只把图例说明、图题、比例尺类文字排除。
_DRAINAGE_FORBIDDEN = ("重点防渗", "废气走向", "图例", "比例尺")
_DOOR_NAMES = {"门", "大门", "厂门", "西门", "东门", "南门", "北门"}
_DOOR_ALLOWED_KINDS = ("evacuation", "rescue")
# 有向路线图型：两遍方向相反时需要翻转并标待复核。
_DIRECTIONAL_LINE_KINDS = ("evacuation", "rescue", "accident_water")
_DIRECTION_LABELS = {
    "evacuation": "疏散方向",
    "rescue": "进厂方向",
    "accident_water": "导流方向",
}
_ROAD_PATTERN = re.compile(r"(路|街|大道|国道|高速|匝道)$|^[GS]\d{2,4}$", re.IGNORECASE)
_PAREN = re.compile(r"[（(][^）)]*[）)]")
MIN_LINE_LENGTH = 0.03


def _forbidden_name(text: str | None, kind: str | None = None) -> str | None:
    normalized = normalize(text or "")
    if not normalized:
        return None
    legend_names = (_DRAINAGE_FORBIDDEN if kind in ("drainage", "accident_water")
                    else _LEGEND_NAMES)
    if any(normalize(word) in normalized for word in legend_names):
        return "图例/比例尺"
    # 疏散路线图里的出口/大门/楼梯口、救援路线图里的大门/入口本身就是要
    # 标注的对象，不按“门”排除。
    if kind not in _DOOR_ALLOWED_KINDS and normalized in {normalize(word) for word in _DOOR_NAMES}:
        return "门"
    # 救援路线图需要引用厂外道路名说明外部来向（如“由××路进厂”），不按道路排除。
    if kind != "rescue" and _ROAD_PATTERN.search(normalized):
        return "道路"
    return None


def _base_name(name: str) -> str:
    return _PAREN.sub("", name or "").strip()


def _distance(a: dict, b: dict) -> float:
    return math.hypot(float(a["x"]) - float(b["x"]), float(a["y"]) - float(b["y"]))


def _nudge_from_text(x: float, y: float,
                     boxes: list[tuple[float, float, float, float]]) -> tuple[float, float] | None:
    """物资点落在房间名上时，挪到文字框右侧空白处；仍无处可放则返回 None。"""
    for box in boxes:
        if not inside(x, y, box, 0.004):
            continue
        nx = box[2] + 0.015
        if nx > 0.98:
            nx = box[0] - 0.015
        if nx < 0.02:
            return None
        ny = (box[1] + box[3]) / 2
        if any(inside(nx, ny, other, 0.004) for other in boxes):
            return None
        return nx, ny
    return None


def validate_pass(kind: str, annotations: list[dict], lines: list[OcrLine],
                  width: int, excluded: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """校验一遍输出；返回 ``(保留标注, 被拒绝项)``。"""
    kept: list[dict] = []
    dropped: list[dict] = []
    legends = legend_boxes(lines)
    texts = text_boxes(lines)
    excluded_names = {normalize(item.get("text") or "")
                      for item in (excluded or []) if item.get("text")}
    for item in annotations:
        item = dict(item)
        if normalize(item.get("name") or "") in excluded_names:
            dropped.append({**item, "drop_reason": "模型自己列为排除项"})
            continue
        forbidden = (_forbidden_name(item.get("name"), kind)
                     or _forbidden_name(item.get("evidence_ocr"), kind))
        if forbidden:
            dropped.append({**item, "drop_reason": f"{forbidden}不是标注对象"})
            continue
        if kind == "risk" and any(word in (item.get("name") or "")
                                  for word in ("空压机", "压缩空气")):
            dropped.append({**item, "drop_reason": "压缩空气机不属于环境风险源"})
            continue
        if item.get("evidence_type") == "ocr":
            hits = find_text_lines(
                lines, item.get("evidence_ocr") or item.get("name") or "",
                (float(item["x"]), float(item["y"])))
            if hits:
                line = hits[0]
                x, y, _ = ocr_position(line, item.get("name") or line.text, lines, width)
                item.update(x=x, y=y, ocr_index=line.index, evidence_ocr=line.text)
                literal = _shares_bigram(item.get("name") or "", line.text)
                item["review"] = "ok" if literal else "review"
                if not literal:
                    item["note"] = "OCR 依据是通用名称，需人工确认"
            else:
                item["review"] = "review"
                item["note"] = "OCR 依据未在识别结果中找到"
        else:
            if any(inside(item["x"], item["y"], box, 0.02) for box in legends):
                dropped.append({**item, "drop_reason": "落在图例上"})
                continue
            if any(inside(item["x"], item["y"], box, 0.006) for box in texts):
                nudged = (_nudge_from_text(item["x"], item["y"], texts)
                          if kind == "materials" else None)
                if nudged is None:
                    dropped.append({**item, "drop_reason": "压在文字标签上"})
                    continue
                item["x"], item["y"] = nudged
                item["note"] = "原落点压字，已移到文字框右侧"
            item["review"] = "review"
            item["note"] = ("按标准布置规律推断" if item.get("evidence_type") == "rule"
                            else "模型视觉定位")
        if not item.get("evidence"):
            item["review"] = "review"
            item["note"] = (item.get("note") or "") + "；缺少证据说明"
        kept.append(item)
    return kept, dropped


# 疏散路线是“从起点到终点”的有向折线，两遍方向相反时不能当同一路线直接合并。
def _reverse_if_flipped(points: list[list[float]], reference: list[list[float]]) -> tuple[list[list[float]], bool]:
    if len(points) < 2 or len(reference) < 2:
        return points, False
    same = (math.hypot(points[0][0] - reference[0][0], points[0][1] - reference[0][1])
            + math.hypot(points[-1][0] - reference[-1][0], points[-1][1] - reference[-1][1]))
    flipped = (math.hypot(points[-1][0] - reference[0][0], points[-1][1] - reference[0][1])
               + math.hypot(points[0][0] - reference[-1][0], points[0][1] - reference[-1][1]))
    if flipped < same:
        return list(reversed(points)), True
    return points, False


def _merge_pair(a: dict, b: dict) -> dict:
    primary, secondary = (a, b) if a["confidence"] >= b["confidence"] else (b, a)
    merged = dict(primary)
    merged["agreement"] = "both"
    merged["id"] = a.get("id") or b.get("id")
    merged["confidence"] = round(max(a["confidence"], b["confidence"]), 3)
    merged["evidence"] = "；".join(x for x in (a.get("evidence"), b.get("evidence")) if x)[:240]
    if a["role"] != b["role"]:
        merged["review"] = "review"
        merged["note"] = (merged.get("note") or "") + "；两遍角色不一致"
    if _distance(a, b) > 0.03:
        merged["review"] = "review"
        merged["note"] = (merged.get("note") or "") + "；两遍坐标差异较大"
    return merged


def merge_passes(a_annotations: list[dict], b_annotations: list[dict]) -> list[dict]:
    """按位置匹配两遍结果；同一位置角色不同也合并，标 review。"""
    used: set[int] = set()
    merged: list[dict] = []
    for a in a_annotations:
        best = None
        best_dist = 1e9
        for index, b in enumerate(b_annotations):
            if index in used:
                continue
            distance = _distance(a, b)
            if distance < 0.05 and distance < best_dist:
                best, best_dist = index, distance
        if best is not None:
            used.add(best)
            merged.append(_merge_pair(a, b_annotations[best]))
        else:
            item = dict(a)
            item["agreement"] = "single"
            item["review"] = "review"
            item["note"] = (item.get("note") or "") + "；仅一遍识别到"
            merged.append(item)
    for index, b in enumerate(b_annotations):
        if index in used:
            continue
        item = dict(b)
        item["agreement"] = "single"
        item["review"] = "review"
        item["note"] = (item.get("note") or "") + "；仅一遍识别到"
        merged.append(item)
    # 同角色、同位置去重
    deduped: list[dict] = []
    for item in sorted(merged, key=lambda x: -x["confidence"]):
        if any(other["role"] == item["role"] and _distance(other, item) < 0.02
               for other in deduped):
            continue
        deduped.append(item)
    return deduped


def aggregate_process(annotations: list[dict]) -> list[dict]:
    """同一产污工序的多台同类设备合并成一个区域点。"""
    grouped: dict[str, list[dict]] = {}
    rest: list[dict] = []
    for item in annotations:
        if item.get("role") == "process":
            key = _base_name(item.get("name"))
            if key:
                grouped.setdefault(key, []).append(item)
                continue
        rest.append(item)
    for key, items in grouped.items():
        if len(items) == 1:
            rest.append(items[0])
            continue
        base = max(items, key=lambda item: item.get("confidence") or 0)
        rest.append({
            **base,
            "x": round(sum(item["x"] for item in items) / len(items), 6),
            "y": round(sum(item["y"] for item in items) / len(items), 6),
            "name": key if key.endswith("区") else key + "区",
            "confidence": round(max(item.get("confidence") or 0 for item in items), 3),
            "evidence": "；".join(item.get("evidence") or "" for item in items)[:240],
            "agreement": "both" if any(item.get("agreement") == "both"
                                       for item in items) else "single",
            "review": "ok" if all(item.get("review") == "ok" for item in items) else "review",
            "note": ((base.get("note") or "") + f"；由 {len(items)} 个同类设备合并").strip("；"),
        })
    return rest


_MERGE_RADII = {
    "process": 0.12,
    "treatment": 0.10,
    "storage": 0.04,
    "hazardous_storage": 0.04,
    "spill_control": 0.05,
    "other": 0.05,
    "fire": 0.04,
    "first_aid": 0.04,
    "ppe": 0.04,
    "spill": 0.04,
    "lighting": 0.04,
    "assembly": 0.05,
    "exit": 0.04,
    "warning": 0.06,
    "windsock": 0.04,
}


def merge_nearby(annotations: list[dict]) -> list[dict]:
    """同角色、位置很近的标注合并，解决同一设施被标两次的问题。"""
    result: list[dict] = []
    used: set[int] = set()
    for index, first in enumerate(annotations):
        if index in used:
            continue
        used.add(index)
        group = [first]
        radius = _MERGE_RADII.get(first.get("role"), 0.04)
        for other_index in range(index + 1, len(annotations)):
            if other_index in used:
                continue
            other = annotations[other_index]
            if other.get("role") != first.get("role"):
                continue
            if _distance(first, other) <= radius:
                used.add(other_index)
                group.append(other)
        if len(group) == 1:
            result.append(first)
            continue
        base = max(group, key=lambda item: item.get("confidence") or 0)
        if first.get("role") == "treatment":
            with_da = [item for item in group if "DA" in (item.get("name") or "").upper()]
            if with_da:
                base = max(with_da, key=lambda item: (len(item.get("name") or ""),
                                                      item.get("confidence") or 0))
        names = list(dict.fromkeys(item.get("name") or "" for item in group if item.get("name")))
        name = base.get("name") or (names[0] if names else "")
        if len(names) > 1 and first.get("role") == "process":
            name = "/".join(names)[:40]
        result.append({
            **base,
            "x": round(sum(item["x"] for item in group) / len(group), 6),
            "y": round(sum(item["y"] for item in group) / len(group), 6),
            "name": name,
            "confidence": round(max(item.get("confidence") or 0 for item in group), 3),
            "evidence": "；".join(item.get("evidence") or "" for item in group)[:240],
            "agreement": "both" if all(item.get("agreement") == "both" for item in group) else "single",
            "review": "ok" if all(item.get("review") == "ok" for item in group) else "review",
            "note": ((base.get("note") or "") + f"；由 {len(group)} 个相邻标注合并").strip("；"),
        })
    return result


def merge_cross_role(annotations: list[dict], radius: float = 0.03) -> list[dict]:
    """不同角色但位置几乎重合的标注合并，避免一个位置画两个点。"""
    result: list[dict] = []
    used: set[int] = set()
    for index, first in enumerate(annotations):
        if index in used:
            continue
        used.add(index)
        group = [first]
        for other_index in range(index + 1, len(annotations)):
            if other_index in used:
                continue
            other = annotations[other_index]
            if _distance(first, other) <= radius:
                used.add(other_index)
                group.append(other)
        if len(group) == 1:
            result.append(first)
            continue
        base = max(group, key=lambda item: item.get("confidence") or 0)
        result.append({
            **base,
            "x": round(sum(item["x"] for item in group) / len(group), 6),
            "y": round(sum(item["y"] for item in group) / len(group), 6),
            "confidence": round(max(item.get("confidence") or 0 for item in group), 3),
            "evidence": "；".join(item.get("evidence") or "" for item in group)[:240],
            "agreement": "both" if all(item.get("agreement") == "both" for item in group) else "single",
            "review": "ok" if all(item.get("review") == "ok" for item in group) else "review",
            "note": ((base.get("note") or "") + f"；由 {len(group)} 个重叠标注合并").strip("；"),
        })
    return result


def ensure_unique_ids(annotations: list[dict]) -> list[dict]:
    seen: dict[str, int] = {}
    for item in annotations:
        original = str(item.get("id") or "a")
        seen[original] = seen.get(original, 0) + 1
        if seen[original] > 1:
            item["id"] = f"{original}-{seen[original]}"
    return annotations


def facts_gaps(facts: dict | None, annotations: list[dict]) -> list[str]:
    if not facts:
        return []
    roles = {item["role"] for item in annotations}
    gaps = []
    if facts.get("wastes") and "hazardous_storage" not in roles:
        gaps.append("事实中存在危险废物，但图上未识别到危险物质储存点")
    if facts.get("warehouses") and "storage" not in roles:
        gaps.append("事实中存在仓库，但图上未识别到物料储存点")
    if facts.get("environmental_facilities") and "treatment" not in roles:
        gaps.append("事实中存在环保设施，但图上未识别到治理设施")
    return gaps


def _line_points(raw) -> list[list[float]]:
    points: list[list[float]] = []
    if not isinstance(raw, list):
        return points
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        try:
            x, y = float(item[0]), float(item[1])
        except (TypeError, ValueError):
            continue
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            continue
        if points and math.hypot(points[-1][0] - x, points[-1][1] - y) < 0.002:
            continue
        points.append([round(x, 6), round(y, 6)])
        if len(points) >= 40:
            break
    return points


def _line_length(points: list[list[float]]) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(points, points[1:]))


def _line_midpoint(points: list[list[float]]) -> list[float]:
    """按弧长取管线中点；用于两遍结果配对与图例避让。"""
    total = _line_length(points)
    if total <= 0:
        return list(points[0])
    half = total / 2.0
    acc = 0.0
    for a, b in zip(points, points[1:]):
        seg = math.hypot(b[0] - a[0], b[1] - a[1])
        if seg > 0 and acc + seg >= half:
            t = (half - acc) / seg
            return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
        acc += seg
    return list(points[-1])


def validate_lines(kind: str, raw_lines: list[dict], ocr_lines: list[OcrLine],
                   width: int, height: int,
                   excluded: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    """校验管线折线：点坐标、长度、角色、图例/道路排除与 OCR 依据。"""
    spec = figure_type(kind)
    allowed = set(spec.get("line_roles") or ())
    legends = legend_boxes(ocr_lines)
    excluded_names = {normalize(item.get("text") or "")
                      for item in (excluded or []) if item.get("text")}
    kept: list[dict] = []
    dropped: list[dict] = []
    for item in raw_lines or []:
        item = dict(item)
        if normalize(item.get("name") or "") in excluded_names:
            dropped.append({**item, "drop_reason": "模型自己列为排除项"})
            continue
        forbidden = _forbidden_name(item.get("name"), kind)
        if forbidden:
            dropped.append({**item, "drop_reason": f"{forbidden}不是标注对象"})
            continue
        points = _line_points(item.get("points"))
        if len(points) < 2:
            dropped.append({**item, "drop_reason": "管线点数不足"})
            continue
        if _line_length(points) < MIN_LINE_LENGTH:
            dropped.append({**item, "drop_reason": "管线过短"})
            continue
        item["points"] = points
        role = str(item.get("role") or "other").strip()
        if role not in allowed:
            role = "other"
        item["role"] = role
        item["name"] = str(item.get("name") or LINE_ROLE_LABELS.get(role, role)).strip()[:40]
        evidence_type = str(item.get("evidence_type") or "visual").strip().lower()
        if evidence_type not in ("ocr", "visual", "rule"):
            evidence_type = "visual"
        item["evidence_type"] = evidence_type
        evidence_ocr = item.get("evidence_ocr")
        item["evidence_ocr"] = (str(evidence_ocr).strip()
                                if evidence_ocr not in (None, "") else None)
        item["evidence"] = str(item.get("evidence") or "").strip()[:200]
        try:
            item["confidence"] = round(max(0.0, min(1.0, float(item.get("confidence")))), 3)
        except (TypeError, ValueError):
            item["confidence"] = 0.0
        mid = _line_midpoint(points)
        if evidence_type == "ocr":
            hits = find_text_lines(
                ocr_lines, item.get("evidence_ocr") or item.get("name") or "",
                (mid[0], mid[1]))
            if hits:
                line = hits[0]
                item["evidence_ocr"] = line.text
                item["ocr_index"] = line.index
                literal = _shares_bigram(item.get("name") or "", line.text)
                item["review"] = "ok" if literal else "review"
                if not literal:
                    item["note"] = "OCR 依据是通用名称，需人工确认"
            else:
                item["review"] = "review"
                item["note"] = "OCR 依据未在识别结果中找到"
        else:
            if any(inside(mid[0], mid[1], box, 0.02) for box in legends):
                dropped.append({**item, "drop_reason": "落在图例上"})
                continue
            item["review"] = "review"
            item["note"] = ("按标准布置规律推断" if evidence_type == "rule"
                            else "模型视觉定位")
        if not item.get("evidence"):
            item["review"] = "review"
            item["note"] = (item.get("note") or "") + "；缺少证据说明"
        kept.append(item)
    return kept, dropped


def _endpoint_gap(a: list[list[float]], b: list[list[float]]) -> float:
    forward = max(math.hypot(a[0][0] - b[0][0], a[0][1] - b[0][1]),
                  math.hypot(a[-1][0] - b[-1][0], a[-1][1] - b[-1][1]))
    reverse = max(math.hypot(a[0][0] - b[-1][0], a[0][1] - b[-1][1]),
                  math.hypot(a[-1][0] - b[0][0], a[-1][1] - b[0][1]))
    return min(forward, reverse)


def merge_lines(a_lines: list[dict], b_lines: list[dict], kind: str = "drainage") -> list[dict]:
    """按中点位置配对两遍管线/路线结果；方向/角色不一致标 review。"""
    used: set[int] = set()
    merged: list[dict] = []
    b_mids = [_line_midpoint(item["points"]) for item in b_lines]
    for a in a_lines:
        ma = _line_midpoint(a["points"])
        best = None
        best_dist = 1e9
        for index, mb in enumerate(b_mids):
            if index in used:
                continue
            distance = math.hypot(ma[0] - mb[0], ma[1] - mb[1])
            if distance < 0.06 and distance < best_dist:
                best, best_dist = index, distance
        if best is not None:
            used.add(best)
            b = b_lines[best]
            primary, _secondary = ((a, b) if (a.get("confidence") or 0) >= (b.get("confidence") or 0)
                                   else (b, a))
            item = dict(primary)
            item["agreement"] = "both"
            item["id"] = a.get("id") or b.get("id")
            item["confidence"] = round(max(a.get("confidence") or 0,
                                           b.get("confidence") or 0), 3)
            item["evidence"] = "；".join(
                x for x in (a.get("evidence"), b.get("evidence")) if x)[:240]
            notes = []
            feature = "路线" if kind in _DIRECTIONAL_LINE_KINDS else "管线"
            if a.get("role") != b.get("role"):
                notes.append(f"两遍{feature}角色不一致")
            if kind in _DIRECTIONAL_LINE_KINDS:
                _points, flipped = _reverse_if_flipped(b["points"], a["points"])
                if flipped:
                    direction = _DIRECTION_LABELS.get(kind, "路线方向")
                    notes.append(f"两遍{direction}不一致，已标待复核")
            if _endpoint_gap(a["points"], b["points"]) > 0.08 and best_dist > 0.03:
                notes.append(f"两遍{feature}走向差异较大")
            if notes:
                item["review"] = "review"
                item["note"] = ((item.get("note") or "") + "；" + "；".join(notes)).strip("；")
            else:
                item["review"] = ("ok" if a.get("review") == "ok" and b.get("review") == "ok"
                                  else "review")
            merged.append(item)
        else:
            item = dict(a)
            item["agreement"] = "single"
            item["review"] = "review"
            item["note"] = ((item.get("note") or "") + "；仅一遍识别到").strip("；")
            merged.append(item)
    for index, b in enumerate(b_lines):
        if index in used:
            continue
        item = dict(b)
        item["agreement"] = "single"
        item["review"] = "review"
        item["note"] = ((item.get("note") or "") + "；仅一遍识别到").strip("；")
        merged.append(item)
    deduped: list[dict] = []
    for item in sorted(merged, key=lambda x: -(x.get("confidence") or 0)):
        mid = _line_midpoint(item["points"])
        duplicate = False
        for other in deduped:
            if other.get("role") != item.get("role"):
                continue
            omid = _line_midpoint(other["points"])
            if math.hypot(mid[0] - omid[0], mid[1] - omid[1]) < 0.025:
                duplicate = True
                break
        if not duplicate:
            deduped.append(item)
    return deduped


def verify(kind: str, pass_a: dict, pass_b: dict, lines: list[OcrLine],
           image_size: tuple[int, int], facts: dict | None = None,
           color_lines: list[LineSegment] | None = None) -> dict:
    width, height = image_size
    has_lines = bool(figure_type(kind).get("line_roles"))
    kept_a, dropped_a = validate_pass(kind, pass_a.get("annotations") or [], lines,
                                      width, pass_a.get("excluded"))
    kept_b, dropped_b = validate_pass(kind, pass_b.get("annotations") or [], lines,
                                      width, pass_b.get("excluded"))
    lines_a: list[dict] = []
    lines_b: list[dict] = []
    dropped_lines: list[dict] = []
    if has_lines:
        lines_a, drop_la = validate_lines(kind, pass_a.get("lines") or [], lines,
                                          width, height, pass_a.get("excluded"))
        lines_b, drop_lb = validate_lines(kind, pass_b.get("lines") or [], lines,
                                          width, height, pass_b.get("excluded"))
        dropped_lines = drop_la + drop_lb
    annotations = aggregate_process(merge_passes(kept_a, kept_b))
    annotations = merge_cross_role(merge_nearby(annotations))
    annotations = ensure_unique_ids(annotations)
    if color_lines:
        annotations = snap_to_lines(annotations, color_lines, image_size)
    merged_lines = ensure_unique_ids(merge_lines(lines_a, lines_b, kind)) if has_lines else []

    notes: list[str] = []
    gaps = list(dict.fromkeys((pass_a.get("gaps") or []) + (pass_b.get("gaps") or [])))
    sufficient_a = bool(pass_a.get("sufficient"))
    sufficient_b = bool(pass_b.get("sufficient"))
    if not sufficient_a and not sufficient_b:
        sufficient = False
        annotations = []
        merged_lines = []
        notes.append("两遍均判定证据不足，未生成标注")
    elif sufficient_a != sufficient_b:
        sufficient = bool(annotations or merged_lines)
        notes.append("两遍充分性判断不一致，结果需人工复核")
    else:
        sufficient = bool(annotations or merged_lines)
    if not annotations and not merged_lines and sufficient:
        sufficient = False
        notes.append("充分性为真但没有通过校验的标注")

    if kind == "risk":
        gaps.extend(facts_gaps(facts, annotations))
    result = {
        "sufficient": sufficient,
        "reason": pass_a.get("reason") or pass_b.get("reason") or "",
        "annotations": annotations,
        "excluded": (dropped_a + dropped_b + dropped_lines
                     + (pass_a.get("excluded") or []) + (pass_b.get("excluded") or [])),
        "gaps": list(dict.fromkeys(gaps)),
        "notes": notes,
        "passes": {
            "a": {"sufficient": sufficient_a,
                  "annotations": len(pass_a.get("annotations") or []),
                  "gaps": pass_a.get("gaps") or []},
            "b": {"sufficient": sufficient_b,
                  "annotations": len(pass_b.get("annotations") or []),
                  "gaps": pass_b.get("gaps") or []},
        },
    }
    if has_lines:
        result["lines"] = merged_lines
        result["passes"]["a"]["lines"] = len(pass_a.get("lines") or [])
        result["passes"]["b"]["lines"] = len(pass_b.get("lines") or [])
    return result
