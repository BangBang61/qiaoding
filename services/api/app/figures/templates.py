"""固定图型模板的读取与摘要。"""
from __future__ import annotations

import json
from pathlib import Path
import re

TEMPLATE_DIR = Path(__file__).parent / "templates"
_TEMPLATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


class TemplateError(ValueError):
    """模板不存在或结构不合法。"""


def load_template(template_id: str) -> dict:
    if not _TEMPLATE_ID_RE.fullmatch(template_id):
        raise TemplateError(f"非法模板 id：{template_id!r}")
    path = TEMPLATE_DIR / f"{template_id}.json"
    if not path.is_file():
        raise TemplateError(f"模板不存在：{template_id}")
    with path.open(encoding="utf-8") as handle:
        template = json.load(handle)
    required = ("id", "kind", "canvas") if template.get("kind") in {"tree", "graph"} else ("id", "nodes", "edges", "canvas")
    for key in required:
        if key not in template:
            raise TemplateError(f"模板 {template_id} 缺少字段 {key}")
    if template["id"] != template_id:
        raise TemplateError(f"模板文件名与 id 不一致：{template_id} / {template['id']}")
    return template


def template_summary(template: dict) -> dict:
    """给 LLM 的结构信息：只给槽位和允许的边，不给坐标。"""
    if template.get("kind") == "tree":
        return {
            "template_id": template["id"],
            "title": template.get("title", ""),
            "kind": "tree",
            "box": template.get("box", {}),
            "rules": template.get("rules", {}),
            "node_contract": {
                "nodes": [{"id": "string", "text": "string", "parent": "string|null"}],
                "note": "有且只有一个 parent=null 的根节点；其余节点引用已存在的父节点。",
            },
        }
    if template.get("kind") == "graph":
        return {
            "template_id": template["id"],
            "title": template.get("title", ""),
            "kind": "graph",
            "box": template.get("box", {}),
            "rules": template.get("rules", {}),
            "node_contract": {
                "nodes": [{"id": "string", "text": "string", "span": "1|2|3"}],
                "edges": [{"from": "string", "to": "string"}],
                "note": "允许多个入口（无入边），如多条并行产线/独立链条各自起点；不得成环；所有节点可达。",
            },
        }
    return {
        "template_id": template["id"],
        "title": template.get("title", ""),
        "slots": [
            {"slot": node["slot"], "default_text": node["text"], "shape": node["shape"]}
            for node in template["nodes"]
        ],
        "allowed_edges": [
            {"from": edge["from"], "to": edge["to"], "label": edge.get("label", "")}
            for edge in template["edges"]
        ],
        "expansions": [
            {
                "anchor": item["anchor"],
                "side": item["side"],
                "max": item["max"],
                "default_items": item.get("default_items", []),
            }
            for item in template.get("expansions", [])
        ],
        "rules": template.get("rules", {}),
    }
