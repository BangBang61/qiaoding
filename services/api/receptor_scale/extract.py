"""Strict JSON extraction over DeepSeek Search results."""
from __future__ import annotations

import json
import re
from typing import Any

import httpx

from .config import Settings
from .models import ReceptorQuery

KIND_RULES = {
    "village": "村庄：常住人口或户籍人口（人）；户数不是人数；尽量给年份。",
    "residential": "居民区：常住人口或户籍人口（人）；户数不是人数；尽量给年份。",
    "school": "学校/幼儿园：在校学生数或在园幼儿数（人）；不是招生数、不是设计容量、不是教职工数。",
    "enterprise": "企业：职工人数/从业人数/参保人数均可作为规模，优先“城镇职工基本医疗保险参保人数”，其次“从业人数/职工人数”；多个年份优先最新年份。",
    "river": "河流：长度（km）或流域面积（km²），不是人数。",
    "reservoir": "水库：总库容（万m³）或占地面积（亩），不是人数。",
    "other": "按搜索结果中最明确的规模指标抽取，并写明 metric。",
}

SYSTEM_TEMPLATE = """你是企业应急预案的受体规模核对员。只输出一个 JSON 对象，不要解释。
不得编造：只有提供的搜索结果明确支持时才能填数值，否则 found=false。
口径：
{rules}
- 同名但不在目标县/镇的受体必须排除。
- zero 字段：仅当确认目标受体（地址在目标县/镇）的规模数值明确为 0（如年报显示“参保 0 人”“从业 0 人”）时输出 zero=true；查不到、无数据、地址不符、招聘网站区间、户数等都不是 zero，zero 一律 false。
- current_plan_value 只用于对比，不得作为抽取依据。
输出 schema：
{{"found":true,"value":0,"zero":false,"unit":"","metric":"","year":null,"source_url":"","confidence":"high|medium|low","reason":""}}
confidence：gov.cn/统计局且有年份=high；权威聚合站且有年份=medium；商业地名库或无年份=low。"""


def build_query(query: ReceptorQuery) -> str:
    if query.query:
        return query.query
    name, county, town = query.name, query.county, query.town or ""
    if query.kind == "village":
        return f"{county} {town} {name} 人口 OR 户数".strip()
    if query.kind == "residential":
        return f"{county} {name} 小区 人口 OR 户数".strip()
    if query.kind == "school":
        return f'"{name}" 在校学生 OR 在园幼儿 OR 学生数'
    if query.kind == "enterprise":
        return f'"{name}" 参保人数 OR 职工人数 OR 从业人数'
    if query.kind == "river":
        return f'"{name}" 长度 OR 流域面积'
    if query.kind == "reservoir":
        return f'"{name}" 库容 OR 面积'
    return f'"{name}" {county}'


def _data_year(result: dict) -> int:
    text = str(result.get("title") or "") + " " + str(result.get("content") or "")[:400]
    match = re.search(r"(20\d{2})\s*年?(?:度)?(?:报告|报)", text)
    return int(match.group(1)) if match else 0


def select_results(kind: str, results: list[dict], limit: int = 4) -> tuple[list[dict], int]:
    if kind == "enterprise":
        ordered = sorted(results, key=lambda r: (_data_year(r), r.get("authority") or -1,
                                                 str(r.get("date") or "")), reverse=True)[:limit]
        return ordered, 2500
    ordered = sorted(results, key=lambda r: (r.get("authority") or -1,
                                             str(r.get("date") or ""),
                                             r.get("rerank_score") or 0), reverse=True)[:limit]
    return ordered, 2000


def _chat(settings: Settings, messages: list[dict], *, json_mode: bool = True) -> str:
    body = {
        "model": settings.chat_model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": 900,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    response = httpx.post(settings.base_url + "/chat/completions", json=body,
                          timeout=settings.timeout,
                          headers={"Authorization": f"Bearer {settings.api_key}"})
    if response.status_code == 400 and json_mode:
        return _chat(settings, messages, json_mode=False)
    response.raise_for_status()
    return response.json()["choices"][0]["message"]["content"].strip()


def _parse_json(content: str) -> dict | None:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _invalid_for_kind(kind: str, metric: str) -> str | None:
    metric = metric or ""
    if kind in {"village", "residential"} and "户" in metric and "人口" not in metric:
        return "规模为户数，不是人数"
    if kind == "school" and any(word in metric for word in ("招生", "容量", "规划", "教职工", "教师")):
        return "规模不是在校学生数"
    return None


_CROSS_PLACE_HINTS = ("非目标", "其他市", "其他县", "其他区", "无关", "不位于", "不属于",
                      "排除", "地址不符", "不在目标", "不能用于", "不可能属于")


def _cross_place(reason: str) -> bool:
    return any(hint in (reason or "") for hint in _CROSS_PLACE_HINTS)


def _estimate_fallback(settings: Settings, kind: str, name: str,
                       results: list[dict], reason: str) -> tuple[float, str] | None:
    """宽松估算人数（仅在查不到直接人数时兜底，且排除跨县/镇同名来源）。

    - 居民区/村庄：户数 × 户均人口
    - 村庄：面积（亩）× 每亩人口
    返回 (人数, 依据) 或 None。
    """
    if kind not in ("residential", "village") or _cross_place(reason):
        return None

    # 1) 户数 → 人数：reason 已由模型核对目标，可信；原文只在名字出现在附近时兜底。
    households = None
    matches = re.findall(r"(\d{2,5})\s*户", reason)
    if matches:
        households = max(int(x) for x in matches)
    else:
        for r in results:
            content = str(r.get("content") or r.get("summary") or "")
            for m in re.finditer(r"(\d{2,5})\s*户", content):
                window = content[max(0, m.start() - 80):m.start()]
                if name and name in window:
                    households = max(households or 0, int(m.group(1)))
    if households and households <= 5000:
        if kind == "residential":
            people = households * settings.household_size * settings.occupancy_rate
            return round(people), f"规划{households}户×{settings.household_size:g}×入住率{settings.occupancy_rate:g}"
        return round(households * settings.household_size), f"{households}户×{settings.household_size:g}"

    # 2) 村庄：面积 → 人数
    if kind == "village":
        core = re.sub(r"(村|庄|社区|新村)$", "", name or "").strip() or (name or "")
        for r in results:
            content = str(r.get("content") or r.get("summary") or "")
            for m in re.finditer(r"(?:耕地|村域面积|辖区面积|总面积)[^。；]{0,30}?"
                                 r"(\d+(?:\.\d+)?)\s*余?\s*亩", content):
                area = float(m.group(1))
                if not 20 <= area <= 1500:
                    continue
                window = content[max(0, m.start() - 120):m.start()]
                if (core and core in window) or (name and name in window):
                    return round(area * settings.people_per_mu), f"耕地{area:g}亩×{settings.people_per_mu}"
    return None


def extract_scale(settings: Settings, query: ReceptorQuery,
                  results: list[dict]) -> dict[str, Any]:
    ordered, limit = select_results(query.kind, results)
    payload = {
        "name": query.name,
        "kind": query.kind,
        "county": query.county,
        "town": query.town,
        "current_plan_value": query.current_value,
        "results": [
            {"title": r.get("title"), "url": r.get("url"), "date": r.get("date"),
             "authority": r.get("authority"),
             "content": (r.get("content") or r.get("summary") or "")[:limit]}
            for r in ordered
        ],
    }
    system = SYSTEM_TEMPLATE.format(rules=KIND_RULES.get(query.kind, KIND_RULES["other"]))
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]
    raw = _chat(settings, messages)
    data = _parse_json(raw)
    if data is None:
        repair = [
            {"role": "system", "content": "把下面的内容整理成合法 JSON，只输出 JSON：\n" + system},
            {"role": "user", "content": raw},
        ]
        data = _parse_json(_chat(settings, repair))
    if data is None:
        return {"found": False, "value": None, "unit": "", "metric": "",
                "year": None, "source_url": "", "confidence": "low",
                "reason": "模型输出非 JSON"}

    try:
        value = float(data.get("value"))
    except (TypeError, ValueError):
        value = None
    # 明确查到 0（如年报“参保 0 人”）：区别于“查不到”，单独标记给调用方剔除/写 0。
    zero_value = bool(data.get("zero"))
    if not zero_value and query.kind == "enterprise":
        reason_raw = str(data.get("reason") or "")
        if not any(w in reason_raw for w in ("排除", "地址不符", "不在目标", "非目标",
                                             "不匹配", "不能用于", "不属于", "不可能属于", "同名")):
            zero_value = bool(re.search(r"(参保|从业|职工|社保)[^。；，]{0,20}"
                                        r"(记为0人|认定为0人|为0人|即0人|是0人)", reason_raw))
    found = bool(data.get("found")) and value is not None and value > 0
    metric = str(data.get("metric") or "").strip()
    reason = str(data.get("reason") or "").strip()
    if found:
        invalid = _invalid_for_kind(query.kind, metric)
        if invalid:
            found = False
            reason = (reason + "；" if reason else "") + invalid
    if not found:
        value = None

    confidence = str(data.get("confidence") or "low").lower()
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
    year = data.get("year")
    source_url = str(data.get("source_url") or "")
    title, authority, date = "", None, None
    for result in ordered:
        if source_url and result.get("url") == source_url:
            title = str(result.get("title") or "")
            authority = result.get("authority")
            date = result.get("date")
            break
    if found and authority is not None and int(authority) <= 1:
        confidence = "low"
    if found and query.kind in {"village", "residential", "school"} and not year:
        confidence = "low"

    estimated = False
    value_basis = ""
    if not found and not zero_value and settings.allow_estimate:
        est = _estimate_fallback(settings, query.kind, query.name, results, reason)
        if est is not None:
            found = True
            value = est[0]
            estimated = True
            value_basis = est[1]
            if "入住率" in value_basis:
                metric = "规划户数×户均×入住率估算"
            elif "户" in value_basis:
                metric = "户数×户均人口估算"
            else:
                metric = "面积×每亩人口估算"
            confidence = "low"
            year = None
            source_url = ""
            title = ""
            authority = None
            date = None

    return {
        "found": found,
        "value": value if found else None,
        "zero_value": zero_value,
        "estimated": estimated,
        "value_basis": value_basis,
        "unit": str(data.get("unit") or ""),
        "metric": metric,
        "year": year,
        "source_url": source_url,
        "title": title,
        "authority": authority,
        "date": date,
        "confidence": confidence,
        "reason": reason,
    }
