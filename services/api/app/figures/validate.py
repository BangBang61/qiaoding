"""模板 + LLM 补丁的合并与确定性校验。

设计与原型一致：主干结构、允许的边和扩展槽由模板固定；LLM 只提交文案、
边标签和扩展项。模型输出里的任何坐标字段都会被拒绝。
"""
from __future__ import annotations

from collections import deque

_FORBIDDEN_PATCH_KEYS = {"xy", "x", "y", "w", "h", "points", "label_xy"}


class FlowError(ValueError):
    """模板或补丁不合法。"""


def _reject_coordinates(value, path: str = "patch") -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _FORBIDDEN_PATCH_KEYS:
                raise FlowError(f"{path} 不得包含坐标/尺寸字段：{key}")
            _reject_coordinates(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_coordinates(item, f"{path}[{index}]")


def apply_patch(template: dict, patch: dict) -> dict:
    """把补丁合并进模板，返回可渲染的 merged 结构（不校验）。"""
    _reject_coordinates(patch)
    if patch.get("template_id") != template.get("id"):
        raise FlowError(
            f"补丁 template_id={patch.get('template_id')!r} 与模板 id={template.get('id')!r} 不一致"
        )

    slots = {node["slot"]: node for node in template["nodes"]}
    texts = patch.get("texts") or {}
    unknown = set(texts) - set(slots)
    if unknown:
        raise FlowError(f"texts 含未知 slot：{sorted(unknown)}")

    nodes = []
    for node in template["nodes"]:
        item = dict(node)
        item["text"] = texts.get(node["slot"], node["text"])
        item["kind"] = "main"
        nodes.append(item)

    edges = [dict(edge) for edge in template["edges"]]
    edge_index = {(edge["from"], edge["to"]): edge for edge in edges}
    for override in patch.get("edge_labels") or []:
        key = (override.get("from"), override.get("to"))
        if key not in edge_index:
            raise FlowError(f"edge_labels 指向模板中不存在的边：{key}")
        edge_index[key]["label"] = override.get("label")

    expansions = {item["anchor"]: item for item in template.get("expansions", [])}
    extras = []
    for group in patch.get("extras") or []:
        anchor = group.get("anchor")
        if anchor not in expansions:
            raise FlowError(f"extras 指向未配置扩展槽的锚点：{anchor!r}")
        items = group.get("items") or []
        rule = expansions[anchor]
        if len(items) > rule["max"]:
            raise FlowError(f"锚点 {anchor} 最多 {rule['max']} 个扩展节点，实际 {len(items)}")
        for order, text in enumerate(items, start=1):
            extras.append(_extra_item(anchor, order, text, rule))

    # 模板自带默认扩展项：patch 未覆盖该锚点时保留。
    covered = {group.get("anchor") for group in patch.get("extras") or []}
    for anchor, rule in expansions.items():
        if anchor in covered:
            continue
        for order, text in enumerate(rule.get("default_items") or [], start=1):
            extras.append(_extra_item(anchor, order, text, rule))

    return {
        "id": template["id"],
        "title": template.get("title", ""),
        "canvas": template["canvas"],
        "font": template.get("font", {}),
        "nodes": nodes,
        "edges": edges,
        "extras": extras,
    }


def _extra_item(anchor: str, order: int, text: str, rule: dict) -> dict:
    return {
        "id": f"extra-{anchor}-{order}",
        "kind": "extra",
        "anchor": anchor,
        "side": rule["side"],
        "order": order,
        "text": text,
        "xy": [rule["x"], rule["y0"] + (order - 1) * rule["dy"]],
        "w": rule["box"]["w"],
        "h": rule["box"]["h"],
    }


def validate(merged: dict, template: dict) -> None:
    """确定性校验：结构、边、判断分支、可达性、文案长度。"""
    nodes = {node["slot"]: node for node in template["nodes"]}
    node_ids = set(nodes)

    for node in merged["nodes"]:
        text = (node.get("text") or "").strip()
        if not text:
            raise FlowError(f"节点 {node['slot']} 文案为空")
        max_chars = template.get("rules", {}).get("max_text_chars", 40)
        for line in text.split("\n"):
            if len(line) > max_chars:
                raise FlowError(f"节点 {node['slot']} 单行超过 {max_chars} 字：{line!r}")

    for edge in merged["edges"]:
        if edge["from"] not in node_ids or edge["to"] not in node_ids:
            raise FlowError(f"边端点不存在：{edge['from']} -> {edge['to']}")

    # 判断节点必须有成对的 Y/N 出边（允许多条同标签，如样板的两个 Y）。
    required_labels = set(template.get("rules", {}).get("require_decision_labels", []))
    for node in template["nodes"]:
        if node["shape"] != "diamond":
            continue
        labels = {edge.get("label") for edge in merged["edges"] if edge["from"] == node["slot"]}
        missing = required_labels - labels
        if missing:
            raise FlowError(f"判断节点 {node['slot']} 缺少分支标签：{sorted(missing)}")

    # 主流程必须从 start 可达。
    if "start" not in node_ids:
        raise FlowError("模板缺少 start 节点")
    graph: dict[str, list[str]] = {slot: [] for slot in node_ids}
    for edge in merged["edges"]:
        graph[edge["from"]].append(edge["to"])
    seen, queue = {"start"}, deque(["start"])
    while queue:
        for nxt in graph[queue.popleft()]:
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    unreachable = node_ids - seen
    if unreachable:
        raise FlowError(f"主流程存在不可达节点：{sorted(unreachable)}")

    max_chars = template.get("rules", {}).get("max_text_chars", 40)
    for extra in merged["extras"]:
        text = (extra.get("text") or "").strip()
        if not text:
            raise FlowError(f"扩展节点 {extra['id']} 文案为空")
        if len(text) > max_chars:
            raise FlowError(f"扩展节点 {extra['id']} 超过 {max_chars} 字：{text!r}")


def merge_and_validate(template: dict, patch: dict) -> dict:
    merged = apply_patch(template, patch)
    validate(merged, template)
    return merged


def apply_tree_patch(template: dict, patch: dict) -> dict:
    """Merge model-provided nodes into the tree contract (no coordinates)."""
    _reject_coordinates(patch)
    if patch.get("template_id") != template.get("id"):
        raise FlowError(
            f"补丁 template_id={patch.get('template_id')!r} 与模板 id={template.get('id')!r} 不一致"
        )
    raw_nodes = patch.get("nodes")
    if raw_nodes is None:
        raw_nodes = template.get("default_nodes", [])
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise FlowError("树形图缺少 nodes")
    nodes = []
    for node in raw_nodes:
        if not isinstance(node, dict):
            raise FlowError("nodes 的每一项必须是对象")
        node_id = str(node.get("id") or "").strip()
        text = str(node.get("text") or "").strip()
        parent = node.get("parent")
        parent = str(parent).strip() if parent is not None else None
        parent = parent or None
        if not node_id or not text:
            raise FlowError("每个节点必须有非空 id 和 text")
        nodes.append({"id": node_id, "text": text, "parent": parent})
    known = {node["id"] for node in nodes}
    if len(known) != len(nodes):
        raise FlowError("节点 id 必须唯一")
    edges = patch.get("edges") or []
    if edges:
        incoming = {}
        for edge in edges:
            if not isinstance(edge, dict):
                raise FlowError("edges 的每一项必须是对象")
            source = str(edge.get("from") or "").strip()
            target = str(edge.get("to") or "").strip()
            if not source or not target or source not in known or target not in known:
                raise FlowError("edges 必须引用已存在的节点")
            if target in incoming and incoming[target] != source:
                raise FlowError("树形图每个节点只能有一个父节点")
            incoming[target] = source
        for node in nodes:
            if not node["parent"] and node["id"] in incoming:
                node["parent"] = incoming[node["id"]]
    return {
        "id": template["id"],
        "title": template.get("title", ""),
        "kind": "tree",
        "layout": "tree",
        "canvas": template["canvas"],
        "font": template.get("font", {}),
        "box": template.get("box", {}),
        "nodes": nodes,
        "rules": template.get("rules", {}),
    }


def validate_tree(merged: dict, template: dict) -> None:
    """Validate a dynamic tree and assign levels for rendering."""
    nodes = merged.get("nodes") or []
    if not nodes:
        raise FlowError("树形图没有节点")
    by_id = {}
    for node in nodes:
        if node["id"] in by_id:
            raise FlowError(f"节点 id 重复：{node['id']}")
        by_id[node["id"]] = node
    rules = template.get("rules", {})
    max_nodes = rules.get("max_nodes", 30)
    max_chars = rules.get("max_text_chars", 24)
    max_children = rules.get("max_children", 8)
    max_depth = rules.get("max_depth", 4)
    if len(nodes) > max_nodes:
        raise FlowError(f"节点数 {len(nodes)} 超过上限 {max_nodes}")
    for node in nodes:
        parent = node.get("parent")
        if parent and parent not in by_id:
            raise FlowError(f"节点 {node['id']} 的父节点不存在：{parent!r}")
        if parent == node["id"]:
            raise FlowError(f"节点 {node['id']} 不能以自身为父节点")
    roots = [node["id"] for node in nodes if not node.get("parent")]
    if len(roots) != 1:
        raise FlowError("树形图必须有且只有一个根节点（parent=null）")
    root = roots[0]
    children = {node["id"]: [] for node in nodes}
    for node in nodes:
        parent = node.get("parent")
        if not parent:
            continue
        if parent not in by_id:
            raise FlowError(f"节点 {node['id']} 的父节点不存在：{parent!r}")
        if parent == node["id"]:
            raise FlowError(f"节点 {node['id']} 不能以自身为父节点")
        children[parent].append(node["id"])
    for node_id, kids in children.items():
        if len(kids) > max_children:
            raise FlowError(f"节点 {node_id} 子节点超过 {max_children} 个")
    levels = {root: 0}
    queue = [root]
    while queue:
        parent = queue.pop(0)
        for child in children[parent]:
            if child in levels:
                continue
            levels[child] = levels[parent] + 1
            queue.append(child)
    unreachable = set(by_id) - set(levels)
    if unreachable:
        raise FlowError(f"树形结构存在不可达节点：{sorted(unreachable)}")
    for node in nodes:
        node["level"] = levels[node["id"]]
        text = (node.get("text") or "").strip()
        if not text:
            raise FlowError(f"节点 {node['id']} 文案为空")
        for line in text.split("\n"):
            if len(line) > max_chars:
                raise FlowError(f"节点 {node['id']} 单行超过 {max_chars} 字：{line!r}")
        if node["level"] >= max_depth:
            raise FlowError(f"节点 {node['id']} 超过最大层级 {max_depth}")
    merged["root"] = root


def merge_tree_and_validate(template: dict, patch: dict) -> dict:
    merged = apply_tree_patch(template, patch)
    validate_tree(merged, template)
    return merged


def apply_graph_patch(template: dict, patch: dict) -> dict:
    """Merge model-provided nodes/edges into the flow-graph contract."""
    _reject_coordinates(patch)
    if patch.get("template_id") != template.get("id"):
        raise FlowError(
            f"补丁 template_id={patch.get('template_id')!r} 与模板 id={template.get('id')!r} 不一致"
        )
    raw_nodes = patch.get("nodes")
    if raw_nodes is None:
        raw_nodes = template.get("default_nodes", [])
        raw_edges = patch.get("edges") or template.get("default_edges", [])
    else:
        raw_edges = patch.get("edges") or []
    if not isinstance(raw_nodes, list) or not raw_nodes:
        raise FlowError("流程图缺少 nodes")
    nodes = []
    for node in raw_nodes:
        if not isinstance(node, dict):
            raise FlowError("nodes 的每一项必须是对象")
        node_id = str(node.get("id") or "").strip()
        text = str(node.get("text") or "").strip()
        span = node.get("span", 1)
        try:
            span = int(span)
        except (TypeError, ValueError):
            raise FlowError(f"节点 {node_id or '?'} 的 span 必须是整数")
        if not node_id or not text:
            raise FlowError("每个节点必须有非空 id 和 text")
        nodes.append({"id": node_id, "text": text, "span": span})
    known = {node["id"] for node in nodes}
    if len(known) != len(nodes):
        raise FlowError("节点 id 必须唯一")
    if not isinstance(raw_edges, list):
        raise FlowError("edges 必须是数组")
    edges = []
    seen = set()
    for edge in raw_edges:
        if not isinstance(edge, dict):
            raise FlowError("edges 的每一项必须是对象")
        source = str(edge.get("from") or "").strip()
        target = str(edge.get("to") or "").strip()
        if not source or not target or source not in known or target not in known:
            raise FlowError("edges 必须引用已存在的节点")
        if source == target:
            raise FlowError("edges 不允许自环")
        if (source, target) in seen:
            raise FlowError("edges 不允许重复")
        seen.add((source, target))
        edges.append({"from": source, "to": target})
    return {
        "id": template["id"],
        "title": template.get("title", ""),
        "kind": "graph",
        "layout": "graph",
        "canvas": template["canvas"],
        "font": template.get("font", {}),
        "box": template.get("box", {}),
        "nodes": nodes,
        "edges": edges,
        "rules": template.get("rules", {}),
    }


def validate_graph(merged: dict, template: dict) -> None:
    """Validate a DAG, assign levels and ensure a single reachable entry."""
    nodes = merged.get("nodes") or []
    edges = merged.get("edges") or []
    if not nodes:
        raise FlowError("流程图没有节点")
    rules = template.get("rules", {})
    max_nodes = rules.get("max_nodes", 40)
    max_edges = rules.get("max_edges", 60)
    max_chars = rules.get("max_text_chars", 60)
    max_span = rules.get("max_span", 3)
    if len(nodes) > max_nodes:
        raise FlowError(f"节点数 {len(nodes)} 超过上限 {max_nodes}")
    if len(edges) > max_edges:
        raise FlowError(f"边数 {len(edges)} 超过上限 {max_edges}")
    by_id = {}
    for node in nodes:
        if node["id"] in by_id:
            raise FlowError(f"节点 id 重复：{node['id']}")
        by_id[node["id"]] = node
        text = (node.get("text") or "").strip()
        if not text:
            raise FlowError(f"节点 {node['id']} 文案为空")
        for line in text.split("\n"):
            if len(line) > max_chars:
                raise FlowError(f"节点 {node['id']} 单行超过 {max_chars} 字：{line!r}")
        if not 1 <= int(node.get("span", 1)) <= max_span:
            raise FlowError(f"节点 {node['id']} 的 span 必须在 1..{max_span}")
    indegree = {node_id: 0 for node_id in by_id}
    children = {node_id: [] for node_id in by_id}
    for edge in edges:
        if edge["from"] not in by_id or edge["to"] not in by_id:
            raise FlowError("edges 必须引用已存在的节点")
        indegree[edge["to"]] += 1
        children[edge["from"]].append(edge["to"])
    entries = [node_id for node_id, degree in indegree.items() if degree == 0]
    if not entries:
        raise FlowError("流程图存在环：没有入口节点")
    # 允许多入口 DAG：工艺流程图等天然有多条并行链（各产线、废水线各自独立）。
    # 拓扑排序从全部入口出发，仍要求整体无环、每个节点可达。
    queue = list(entries)
    order = []
    degrees = dict(indegree)
    while queue:
        node_id = queue.pop(0)
        order.append(node_id)
        for child in children[node_id]:
            degrees[child] -= 1
            if degrees[child] == 0:
                queue.append(child)
    if len(order) != len(nodes):
        raise FlowError("流程图存在环或不可达节点")
    levels = {node_id: 0 for node_id in entries}
    for node_id in order:
        for child in children[node_id]:
            levels[child] = max(levels.get(child, 0), levels[node_id] + 1)
    for node in nodes:
        node["level"] = levels[node["id"]]
    # 渲染器从第一个入口开始布局，其余入口由 _graph_layout 的未放置兜底处理。
    merged["entry"] = entries[0]


def merge_graph_and_validate(template: dict, patch: dict) -> dict:
    merged = apply_graph_patch(template, patch)
    validate_graph(merged, template)
    return merged
