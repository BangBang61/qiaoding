"""deepseek-flash 多模态落点：图片 + OCR 清单 → 归一化坐标。"""

from __future__ import annotations

import base64
import io
import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from .config import api_base, api_key, model_name
from .ocr import OcrLine


class VisionError(RuntimeError):
    """模型不可用或返回不可解析的结果。异常文本不包含请求头或密钥。"""


def encode_image(path: str | Path, max_edge: int = 1600) -> tuple[str, tuple[int, int]]:
    image = Image.open(path).convert("RGB")
    width, height = image.size
    scale = min(1.0, max_edge / max(width, height))
    if scale < 1.0:
        image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))),
                             Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=88)
    data = base64.b64encode(buffer.getvalue()).decode("ascii")
    return "data:image/jpeg;base64," + data, image.size


def build_prompt(targets: list[dict], lines: list[OcrLine]) -> str:
    ocr_text = "\n".join(
        f"{line.index}: {line.text} @ ({line.cx:.4f}, {line.cy:.4f})"
        for line in lines if not line.merged_from
    )
    return f"""你是厂区平面图识读助手。坐标原点在左上角，x 向右、y 向下，均为 0-1 归一化。
图是一张厂区平面布置图，可能带黑色边缘、图例、道路名和设备名。

目标清单：
{json.dumps(targets, ensure_ascii=False)}

OCR 结果（编号: 文字 @ 归一化中心）：
{ocr_text}

要求：
1. OCR 文字与目标明确匹配时，source 填 "ocr"，ocr_text 填实际匹配的 OCR 文字，x/y 用 OCR 中心。
2. OCR 无法覆盖的目标，用图像判断真实位置，source 填 "vision"，给出归一化 x/y。
3. 完全无法判断时 source 填 "unresolved"，x/y 填 null。
4. 图例（如“重点防渗”“废气走向”）、图题、道路名、门、比例尺都不是风险点，不要落在这些位置。
5. 不得新增目标、不得改名、不得输出解释性段落。
6. 只输出 JSON：
{{"placements":[{{"id":"目标id","name":"目标名","source":"ocr|vision|unresolved","ocr_text":null,"x":0.0,"y":0.0,"confidence":0.0,"reason":"一句话理由"}}]}}"""


def _post(payload: dict, *, timeout: float = 180.0) -> dict:
    key = api_key()
    if not key:
        raise VisionError("未配置 DEEPSEEK_API_KEY")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    url = api_base() + "/chat/completions"
    attempts = [
        payload,
        {k: v for k, v in payload.items() if k not in ("thinking", "response_format")},
    ]
    last: httpx.Response | None = None
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        for body in attempts:
            try:
                response = client.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                raise VisionError(f"模型请求失败：{type(exc).__name__}") from exc
            last = response
            if response.status_code == 200:
                return response.json()
            if response.status_code not in (400, 422):
                break
    status = last.status_code if last is not None else "unknown"
    raise VisionError(f"模型请求失败：HTTP {status}")


def _parse_json(content: str) -> dict:
    text = (content or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
        raise VisionError("模型返回的不是有效 JSON") from exc


def _validate(data: dict, targets: list[dict]) -> list[dict]:
    placements = data.get("placements")
    if not isinstance(placements, list):
        raise VisionError("模型 JSON 缺少 placements 数组")
    allowed = {t["id"]: t for t in targets}
    cleaned: list[dict] = []
    for item in placements:
        if not isinstance(item, dict) or item.get("id") not in allowed:
            continue
        source = str(item.get("source") or "unresolved").lower()
        if source not in ("ocr", "vision", "unresolved"):
            source = "unresolved"
        x, y = item.get("x"), item.get("y")
        if source != "unresolved":
            try:
                x, y = float(x), float(y)
            except (TypeError, ValueError):
                x = y = None
            if x is None or y is None or not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                source, x, y = "unresolved", None, None
        else:
            x = y = None
        try:
            confidence = max(0.0, min(1.0, float(item.get("confidence"))))
        except (TypeError, ValueError):
            confidence = 0.0
        cleaned.append({
            "id": item["id"],
            "name": allowed[item["id"]]["name"],
            "source": source,
            "ocr_text": (str(item.get("ocr_text")).strip()
                         if item.get("ocr_text") not in (None, "") else None),
            "x": x, "y": y,
            "confidence": round(confidence, 3),
            "reason": str(item.get("reason") or "").strip()[:200],
        })
    return cleaned


def call_chat(payload: dict, *, timeout: float = 180.0) -> dict:
    """供开放发现复用的原始调用入口。"""
    return _post(payload, timeout=timeout)


def parse_json(content: str) -> dict:
    """供开放发现复用的 JSON 解析入口。"""
    return _parse_json(content)


def propose(targets: list[dict], lines: list[OcrLine], image_path: str | Path,
            *, model: str | None = None, max_edge: int = 1600,
            timeout: float = 180.0) -> dict[str, Any]:
    """调用多模态模型，返回 ``{"placements", "usage", "model", "raw"}``。"""
    data_url, api_size = encode_image(image_path, max_edge=max_edge)
    name = model_name(model)
    payload = {
        "model": name,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": build_prompt(targets, lines)},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }],
        "max_tokens": 4000,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "thinking": {"type": "disabled"},
    }
    response = _post(payload, timeout=timeout)
    try:
        message = response["choices"][0]["message"]
        content = message.get("content") or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionError("模型响应结构不符合预期") from exc
    data = _parse_json(content)
    return {
        "placements": _validate(data, targets),
        "usage": response.get("usage") or {},
        "model": name,
        "api_image_size": list(api_size),
        "raw": content,
    }
