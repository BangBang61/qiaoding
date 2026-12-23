"""开放发现：不给定目标清单，由模型按图型 rubric 判断标什么、标在哪。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import model_name
from .ocr import OcrLine
from .rubrics import figure_type, line_role_label, role_label
from .vision import call_chat, encode_image, parse_json

_PASS_HINTS = (
    "先在内部列出图中可见的房间、设备、管线、门和图例，再按判断标准筛选。",
    "独立判断，不要参考任何上一轮结果；重点检查角落、门口、管线和容易被忽略的设施。",
)


def _ocr_block(lines: list[OcrLine]) -> str:
    return "\n".join(
        f"{line.index}: {line.text} @ ({line.cx:.4f}, {line.cy:.4f})"
        for line in lines if not line.merged_from
    )


def build_drainage_prompt(kind: str, lines: list[OcrLine], pass_index: int = 0) -> str:
    """雨污分流管网图：同时识别管线折线与附属设施点位。"""
    spec = figure_type(kind)
    line_roles = ", ".join(f'"{role}"' for role in spec["line_roles"])
    line_roles_text = "、".join(
        f"{role}({line_role_label(spec, role)})" for role in spec["line_roles"])
    roles = ", ".join(f'"{role}"' for role in spec["roles"])
    roles_text = "、".join(f"{role}({role_label(spec, role)})" for role in spec["roles"])
    hint = _PASS_HINTS[pass_index % len(_PASS_HINTS)]
    ocr_text = _ocr_block(lines)
    return f"""你是厂区平面图识读助手。坐标原点在左上角，x 向右、y 向下，均为 0-1 归一化。
图型：{spec['title']}

判断标准：
{spec['rubric']}

OCR 结果（编号: 文字 @ 归一化中心）：
{ocr_text}

{hint}

要求：
1. 不要照搬示例名称；按图上实际可见内容命名和判断。
2. 管线 lines：每条管线给 points（2~{40} 个归一化 [x,y] 折点），沿图上可见线条按水流方向从起点描到终点/去向；
   role 只能取 {line_roles_text}（对应代码：{line_roles}）。
3. 点位 annotations：每个设施给 x、y；role 只能取 {roles_text}（对应代码：{roles}）。
4. 每个管线/点位必须说明依据 evidence_type：
   - "ocr"：依据某行 OCR 文字，必须在 evidence_ocr 写该行原文；
   - "visual"：依据颜色、线条、形状、管线或房间等可见特征，在 evidence 写清楚；
   - "rule"：图上没有标识，但存在标准布置规律，在 evidence 写规律。
5. 图例、图题、比例尺、道路名、门、绿化带不是标注对象，放入 excluded。
6. 图上没有管线或设施信息时 sufficient 填 false，lines 与 annotations 留空，
   在 gaps 里写清楚缺什么；不要凭图外资料臆造管线走向或位置。
7. lines 最多 {spec.get('max_lines', 12)} 条，annotations 最多 {spec['max_annotations']} 个；同一位置不要重复标。
8. 只输出 JSON：
{{"sufficient":true,"reason":"","lines":[{{"id":"l1","role":"rain","name":"雨水管道","points":[[0.0,0.0],[0.5,0.2]],"evidence_type":"ocr|visual|rule","evidence_ocr":null,"evidence":"...","confidence":0.0}}],"annotations":[{{"id":"a1","role":"valve","name":"...","x":0.0,"y":0.0,"evidence_type":"ocr|visual|rule","evidence_ocr":null,"evidence":"...","confidence":0.0}}],"excluded":[{{"text":"...","reason":"..."}}],"gaps":[]}}"""


def build_route_prompt(kind: str, lines: list[OcrLine], pass_index: int = 0) -> str:
    """带方向箭头的路线类图型（疏散路线、救援进厂路线）：识别有向折线与点位符号。"""
    spec = figure_type(kind)
    route = spec.get("prompt") or {}
    route_noun = route.get("route_noun") or "路线"
    route_short = route.get("route_short") or route_noun
    direction_phrase = route.get("direction_phrase") or "行进方向"
    direction_noun = route.get("direction_noun") or "行进方向"
    origin = route.get("origin") or "起点"
    target = route.get("target") or "终点"
    ocr_examples = route.get("ocr_examples") or ""
    visual_features = route.get("visual_features") or "图上已画出的线条、箭头、标志或通道"
    rule_basis = route.get("rule_basis") or "可见结构按路线原则推断"
    missing = route.get("missing_structures") or "任何可判断的结构"
    no_fabricate = route.get("no_fabricate") or "不要凭图外资料臆造图上没有的内容。"
    line_roles = ", ".join(f'"{role}"' for role in spec["line_roles"])
    line_roles_text = "、".join(
        f"{role}({line_role_label(spec, role)})" for role in spec["line_roles"])
    roles = ", ".join(f'"{role}"' for role in spec["roles"])
    roles_text = "、".join(f"{role}({role_label(spec, role)})" for role in spec["roles"])
    hint = _PASS_HINTS[pass_index % len(_PASS_HINTS)]
    ocr_text = _ocr_block(lines)
    return f"""你是厂区平面图识读助手。坐标原点在左上角，x 向右、y 向下，均为 0-1 归一化。
图型：{spec['title']}

判断标准：
{spec['rubric']}

OCR 结果（编号: 文字 @ 归一化中心）：
{ocr_text}

{hint}

要求：
1. 不要照搬示例名称；按图上实际可见内容命名和判断。
2. {route_noun} lines：每条路线给 points（2~40 个归一化 [x,y] 折点），必须按{direction_phrase}从{origin}依次描到{target}，{direction_noun}由 points 顺序决定（起点 → 终点），沿线会自动绘制方向箭头；
   role 只能取 {line_roles_text}（对应代码：{line_roles}）。
3. 点位 annotations：每个点位给 x、y；role 只能取 {roles_text}（对应代码：{roles}）。
4. 每个路线/点位必须说明依据 evidence_type：
   - "ocr"：依据某行 OCR 文字（如“{ocr_examples}”），必须在 evidence_ocr 写该行原文；
   - "visual"：依据图上已画出的{visual_features}等可见特征，在 evidence 写清楚；
   - "rule"：底图未画{route_short}但可根据{rule_basis}，在 evidence 写明起点、终点和走向依据。
5. 图例、图题、比例尺、绿化带、普通设备不是标注对象，放入 excluded。
6. 图上{missing}时 sufficient 填 false，lines 与 annotations 留空，
   在 gaps 里写清楚缺什么；{no_fabricate}
7. lines 最多 {spec.get('max_lines', 16)} 条，annotations 最多 {spec['max_annotations']} 个；同一位置不要重复标。
8. 只输出 JSON：
{{"sufficient":true,"reason":"","lines":[{{"id":"l1","role":"main","name":"...","points":[[0.0,0.0],[0.5,0.2]],"evidence_type":"ocr|visual|rule","evidence_ocr":null,"evidence":"...","confidence":0.0}}],"annotations":[{{"id":"a1","role":"other","name":"...","x":0.0,"y":0.0,"evidence_type":"ocr|visual|rule","evidence_ocr":null,"evidence":"...","confidence":0.0}}],"excluded":[{{"text":"...","reason":"..."}}],"gaps":[]}}"""


def build_evacuation_prompt(kind: str, lines: list[OcrLine], pass_index: int = 0) -> str:
    """兼容入口：疏散路线提示词按通用路线提示词生成。"""
    return build_route_prompt(kind, lines, pass_index)


def build_prompt(kind: str, lines: list[OcrLine], pass_index: int = 0) -> str:
    spec = figure_type(kind)
    if kind == "evacuation" or spec.get("prompt"):
        return build_route_prompt(kind, lines, pass_index)
    if spec.get("line_roles"):
        return build_drainage_prompt(kind, lines, pass_index)
    ocr_text = _ocr_block(lines)
    roles = ", ".join(f'"{role}"' for role in spec["roles"])
    roles_text = "、".join(f"{role}({role_label(spec, role)})" for role in spec["roles"])
    hint = _PASS_HINTS[pass_index % len(_PASS_HINTS)]
    return f"""你是厂区平面图识读助手。坐标原点在左上角，x 向右、y 向下，均为 0-1 归一化。
图型：{spec['title']}

判断标准：
{spec['rubric']}

OCR 结果（编号: 文字 @ 归一化中心）：
{ocr_text}

{hint}

要求：
1. 不要照搬示例名称；按图上实际可见内容命名和判断。
2. 每个标注必须说明依据 evidence_type：
   - "ocr"：依据某行 OCR 文字，必须在 evidence_ocr 写该行原文；
   - "visual"：依据颜色、形状、房间、设备、管线等可见特征，在 evidence 写清楚；
   - "rule"：图上没有标识，但存在标准布置规律（主要用于应急物资），在 evidence 写规律。
3. 图例、图题、道路名、门、比例尺、绿化带不是标注对象，放入 excluded。
4. 如果这张底图的信息不足以判断该图型，sufficient 填 false，annotations 留空，
   在 gaps 里写清楚缺什么（例如“无排口标识”），不要臆造。
5. 最多 {spec['max_annotations']} 个标注；同一位置不要重复标。
6. 角色只能取：{roles_text}（对应代码：{roles}）。
7. 只输出 JSON：
{{"sufficient":true,"reason":"","annotations":[{{"id":"a1","role":"other","name":"...","x":0.0,"y":0.0,"evidence_type":"ocr|visual|rule","evidence_ocr":null,"evidence":"...","confidence":0.0}}],"excluded":[{{"text":"...","reason":"..."}}],"gaps":[]}}"""


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if 0.0 <= number <= 1.0 else None


def _clean_points(raw) -> list[list[float]]:
    points: list[list[float]] = []
    if not isinstance(raw, list):
        return points
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        x, y = _number(item[0]), _number(item[1])
        if x is None or y is None:
            continue
        if points and abs(points[-1][0] - x) < 1e-4 and abs(points[-1][1] - y) < 1e-4:
            continue
        points.append([round(x, 6), round(y, 6)])
        if len(points) >= 40:
            break
    return points


def _clean_annotations(data: dict, spec: dict) -> tuple[list[dict], list[dict], list[str]]:
    allowed_roles = set(spec["roles"])
    raw_annotations = data.get("annotations")
    annotations = []
    used_ids: set[str] = set()
    if isinstance(raw_annotations, list):
        for index, item in enumerate(raw_annotations):
            if not isinstance(item, dict):
                continue
            x, y = _number(item.get("x")), _number(item.get("y"))
            if x is None or y is None:
                continue
            raw_id = str(item.get("id") or f"a{index + 1}")
            annotation_id = raw_id
            suffix = 2
            while annotation_id in used_ids:
                annotation_id = f"{raw_id}-{suffix}"
                suffix += 1
            used_ids.add(annotation_id)
            role = str(item.get("role") or "other").strip()
            if role not in allowed_roles:
                role = "other"
            evidence_type = str(item.get("evidence_type") or "visual").strip().lower()
            if evidence_type not in ("ocr", "visual", "rule"):
                evidence_type = "visual"
            evidence_ocr = item.get("evidence_ocr")
            evidence_ocr = str(evidence_ocr).strip() if evidence_ocr not in (None, "") else None
            try:
                confidence = max(0.0, min(1.0, float(item.get("confidence"))))
            except (TypeError, ValueError):
                confidence = 0.0
            annotations.append({
                "id": annotation_id,
                "role": role,
                "name": str(item.get("name") or role_label(spec, role)).strip()[:40],
                "x": x, "y": y,
                "evidence_type": evidence_type,
                "evidence_ocr": evidence_ocr,
                "evidence": str(item.get("evidence") or "").strip()[:200],
                "confidence": round(confidence, 3),
            })
    annotations.sort(key=lambda a: -a["confidence"])
    annotations = annotations[:spec["max_annotations"]]
    excluded = []
    for item in data.get("excluded") or []:
        if isinstance(item, dict) and item.get("text"):
            excluded.append({"text": str(item["text"])[:60],
                             "reason": str(item.get("reason") or "")[:120]})
    gaps = [str(g)[:120] for g in (data.get("gaps") or []) if str(g).strip()]
    return annotations, excluded, gaps


def _clean_drainage(data: dict, spec: dict) -> dict:
    annotations, excluded, gaps = _clean_annotations(data, spec)
    allowed_line_roles = set(spec.get("line_roles") or ())
    lines: list[dict] = []
    used_ids: set[str] = set()
    raw_lines = data.get("lines")
    if isinstance(raw_lines, list):
        for index, item in enumerate(raw_lines):
            if not isinstance(item, dict):
                continue
            points = _clean_points(item.get("points"))
            if len(points) < 2:
                continue
            raw_id = str(item.get("id") or f"l{index + 1}")
            line_id = raw_id
            suffix = 2
            while line_id in used_ids:
                line_id = f"{raw_id}-{suffix}"
                suffix += 1
            used_ids.add(line_id)
            role = str(item.get("role") or "other").strip()
            if role not in allowed_line_roles:
                role = "other"
            evidence_type = str(item.get("evidence_type") or "visual").strip().lower()
            if evidence_type not in ("ocr", "visual", "rule"):
                evidence_type = "visual"
            evidence_ocr = item.get("evidence_ocr")
            evidence_ocr = str(evidence_ocr).strip() if evidence_ocr not in (None, "") else None
            try:
                confidence = max(0.0, min(1.0, float(item.get("confidence"))))
            except (TypeError, ValueError):
                confidence = 0.0
            lines.append({
                "id": line_id,
                "role": role,
                "name": str(item.get("name") or line_role_label(spec, role)).strip()[:40],
                "points": points,
                "evidence_type": evidence_type,
                "evidence_ocr": evidence_ocr,
                "evidence": str(item.get("evidence") or "").strip()[:200],
                "confidence": round(confidence, 3),
            })
    lines.sort(key=lambda item: -item["confidence"])
    lines = lines[:int(spec.get("max_lines") or 12)]
    return {
        "sufficient": bool(data.get("sufficient")) and bool(annotations or lines),
        "reason": str(data.get("reason") or "")[:200],
        "annotations": annotations,
        "lines": lines,
        "excluded": excluded,
        "gaps": gaps,
    }


def _clean(data: dict, kind: str) -> dict:
    spec = figure_type(kind)
    if spec.get("line_roles"):
        return _clean_drainage(data, spec)
    annotations, excluded, gaps = _clean_annotations(data, spec)
    sufficient = bool(data.get("sufficient")) and bool(annotations)
    return {
        "sufficient": sufficient,
        "reason": str(data.get("reason") or "")[:200],
        "annotations": annotations,
        "excluded": excluded,
        "gaps": gaps,
    }


def discover(kind: str, lines: list[OcrLine], image_path: str | Path, *,
             pass_index: int = 0, model: str | None = None,
             max_edge: int = 1600, timeout: float = 180.0) -> dict[str, Any]:
    """跑一遍开放发现，返回清理后的 JSON 和原始响应。"""
    data_url, api_size = encode_image(image_path, max_edge=max_edge)
    name = model_name(model)
    payload = {
        "model": name,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": build_prompt(kind, lines, pass_index)},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "max_tokens": 6000 if figure_type(kind).get("line_roles") else 4000,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
    }
    response = call_chat(payload, timeout=timeout)
    message = response["choices"][0]["message"]
    content = message.get("content") or ""
    cleaned = _clean(parse_json(content), kind)
    cleaned.update({
        "model": name,
        "usage": response.get("usage") or {},
        "api_image_size": list(api_size),
        "raw": content,
    })
    return cleaned


def save_raw(payload: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
