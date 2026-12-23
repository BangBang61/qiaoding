"""联网补充企业所在县/镇的区域自然概况（2.3 自然概况的 6 个区域背景项）。

任务级、只算一次：区域背景只依赖县/镇，随 facts 提取一起落盘并缓存；生成阶段只读。
检索走 DeepSeek 全家桶 API 的 ``deepseek_web_search`` 工具（chat-completions），让模型
搜索并合成 6 项事实，而非从原始搜索结果里做启发式挑选——后者无法可靠区分「目标县的
具体值」与「列了全省区县的全国表」或「信阳/阳信」这类串名。结果作为 ``source_materials``
注入（topic=自然环境，供第 2 章选取），同时落 ``regional-profile.json`` 供人工核对。

不覆盖、不编造：搜索失败或来源不足时返回空，绝不影响 facts 提取本身。
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from urllib.parse import urlparse

from .web_search import SearchSettings, extract_json, search_deepseek

PROFILE_VERSION = "regional-profile-v5"
ARTIFACT = "regional-profile.json"
SUBJECT_TOPICS = ["自然环境", "环境质量与功能区"]

# 2.3 自然概况里「区域背景、全县/全镇一致」的 6 项；厂址特性（地理位置/地表水/水文地质）不在此列。
REGIONAL_ITEMS = [
    {"key": "landform", "label": "地形地貌"},
    {"key": "geology", "label": "地质构造"},
    {"key": "climate", "label": "气候气象"},
    {"key": "soil", "label": "土壤"},
    {"key": "vegetation", "label": "植被"},
    {"key": "seismic", "label": "地震"},
]

_SYNTHESIS_PROMPT = """请联网检索「{location}」的区域自然概况，输出严格 JSON（不要代码块、不要多余文字）：
{{"items":[
{{"key":"landform","label":"地形地貌","text":"一句话","url":"来源URL"}},
{{"key":"geology","label":"地质构造","text":"一句话","url":"来源URL"}},
{{"key":"climate","label":"气候气象","text":"年均气温/年降水/主导风向","url":"来源URL"}},
{{"key":"soil","label":"土壤","text":"一句话","url":"来源URL"}},
{{"key":"vegetation","label":"植被","text":"一句话","url":"来源URL"}},
{{"key":"seismic","label":"地震","text":"抗震设防烈度+峰值加速度","url":"来源URL"}}
]}}

要求：
1. 必须针对 {location}，注意不要误用「河南信阳」等同名/近名地点。
2. 每项 text 只写该区域事实；气候必须给年均气温/年降水/主导风向，地震必须给设防烈度+峰值加速度。
3. url 必须是本次联网检索返回的真实来源；找不到就 text=""、url=""，禁止编造。"""

_LATEX = re.compile(r"\\[a-zA-Z]+(?:\[[^\]]*\])?(?:\{[^{}]*\})?|\\\(|\\\)|[\\{}]")
_HTML_TAG = re.compile(r"<[^>]+>")


def _clean_text(text: str) -> str:
    text = html.unescape(text or "")
    text = _LATEX.sub("", text)
    text = _HTML_TAG.sub("", text)
    text = re.sub(r"^#{1,6}\s*", "", text)
    text = re.sub(r"[*_]{1,3}", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _location(facts) -> str | None:
    """从 facts 的企业地址解析省/市/县/镇；只发公开行政区划，不发企业内部信息。

    统一走 company_location：建设地点优先，源文件原文与坐标兜底，注册地址最后兜底。
    """
    from app.company_location import jurisdiction_from_facts
    return jurisdiction_from_facts(facts, include_town=True, allow_network=True)


def _host_of(url: str) -> str:
    try:
        return urlparse(url).hostname or ""
    except Exception:
        return ""


def _synthesize(location: str, settings: SearchSettings) -> list[dict]:
    """用 deepseek_web_search 工具联网合成 6 项，返回模型输出的 items。"""
    result = search_deepseek(_SYNTHESIS_PROMPT.format(location=location), settings)
    parsed = extract_json(result.content)
    items = parsed.get("items") if isinstance(parsed, dict) else None
    if not isinstance(items, list):
        raise ValueError("synthesis_items_missing")
    return items


def _cache_path(cache_dir: Path, location: str) -> Path:
    digest = hashlib.sha256(f"{location}|{PROFILE_VERSION}".encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"regional-profile-{digest}.json"


def _load_cache(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def search_regional_profile(location: str, settings: SearchSettings,
                            *, cache_dir: Path | None = None) -> dict:
    """LLM 联网合成 6 项并缓存；返回 {"location","items":[...]}。失败返回空 items。"""
    path = _cache_path(cache_dir, location) if cache_dir else None
    if path and path.exists():
        cached = _load_cache(path)
        if cached:
            return cached
    items = []
    try:
        raw = _synthesize(location, settings)
    except Exception:
        raw = []
    by_key = {item.get("key"): item for item in raw if isinstance(item, dict)}
    for spec in REGIONAL_ITEMS:
        key = spec["key"]
        data = by_key.get(key) or {}
        text = _clean_text(data.get("text") or "")
        url = (data.get("url") or "").strip()
        best, status = None, "empty"
        if text and url:
            best = {"title": spec["label"], "url": url, "site_name": _host_of(url),
                    "date": None, "authority": None, "text": text}
            status = "ok"
        elif text and not url:
            status = "no_source"
        items.append({"key": key, "label": spec["label"], "status": status,
                      "best": best, "results": []})
    result = {"location": location, "version": PROFILE_VERSION, "items": items}
    if path:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
    return result


def build_source_materials(profile: dict, subject_id: str) -> list[dict]:
    """把命中的条目转成 source_material 结构，供第 2 章选取。"""
    out = []
    for item in profile.get("items", []):
        best = item.get("best")
        if not best:
            continue
        identity = hashlib.sha256(f"{item['key']}|{best['url']}".encode("utf-8")).hexdigest()[:16]
        out.append({
            "version": "enterprise-source-materials-v1",
            "material_id": f"regional-{identity}",
            "kind": "paragraph",
            "topics": list(SUBJECT_TOPICS),
            "subject_id": subject_id,
            "as_of": best.get("date") or profile.get("generated_at"),
            "text": f"{item['label']}：{best['text']}",
            "section_path": ["2基本情况", "2.3厂区所在区域自然概况"],
            "table": None,
            "context": [],
            "evidence": [{
                "document_id": f"regional-{identity}",
                "filename": f"联网检索（{best.get('site_name') or '来源'}）：{best.get('url')}",
                "parser_version": "web-search",
                "section_path": [],
                "block_id": f"regional-{identity}",
                "paragraph_id": None,
                "page": None,
                "start": 0,
                "end": len(best["text"]),
                "quote": best["text"],
                "table_id": None,
                "row": None,
                "grid_column": None,
                "cell_id": None,
                "merge_anchor": None,
                "inherited_from": None,
            }],
            "status": "needs_review",
            "issues": ["web_search_supplement"],
            "usage_note": "联网补充的区域背景资料，仅用于自然概况背景描述，需人工核实来源与数值。",
        })
    return out


def render_markdown(profile: dict) -> str:
    lines = ["## 区域自然概况（联网补充，待核实）", ""]
    lines.append(f"来源：DeepSeek 联网检索（{profile.get('location')}），检索日期 {profile.get('generated_at')}。")
    lines.append("")
    for item in profile.get("items", []):
        best = item.get("best")
        if not best:
            continue
        lines.append(f"- **{item['label']}**：{best['text']}（来源：{best.get('site_name') or '未知'}）")
    lines.append("")
    return "\n".join(lines)


def supplement_regional_profile(facts, data_dir: Path, settings: SearchSettings | None = None,
                                *, subject_id: str | None = None) -> dict | None:
    """提取阶段入口：解析县/镇 → LLM 联网合成（缓存）→ 返回 profile + source_materials。

    任何失败返回 None，绝不阻断 facts 提取。
    """
    from datetime import date
    try:
        settings = settings or SearchSettings.from_env()
        location = _location(facts)
        if not location:
            return None
        if subject_id is None:
            subject_id = (getattr(facts, "target_subject_id", None)
                          if not isinstance(facts, dict) else facts.get("target_subject_id"))
            subjects = getattr(facts, "subjects", None) if not isinstance(facts, dict) else facts.get("subjects")
            if not subject_id and subjects:
                first = subjects[0]
                subject_id = first.get("subject_id") if isinstance(first, dict) else getattr(first, "subject_id", None)
        profile = search_regional_profile(location, settings,
                                          cache_dir=data_dir / "regional-profile-cache")
        profile["generated_at"] = date.today().isoformat()
        if not any(item.get("best") for item in profile.get("items", [])):
            return None
        return {
            "profile": profile,
            "source_materials": build_source_materials(profile, subject_id or ""),
        }
    except Exception:
        return None
