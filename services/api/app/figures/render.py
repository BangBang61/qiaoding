"""把合并后的结构图 JSON 画成 300dpi PNG（Pillow，无外部绘图依赖）。

坐标全部来自模板或扩展槽公式；本模块不接受调用方坐标。
"""
from __future__ import annotations

import copy
import math
from pathlib import Path

from PIL import Image, ImageDraw

from app.figures.fonts import load_font

DESIGN_W, DESIGN_H = 1000, 1400
SS = 3.0                     # 超采样倍数
FINAL_WIDTH = 1654           # 14cm @ 300dpi
FILL = "#E9EFF7"
STROKE = "#222222"
TEXT = "#111111"
LINE_W = 2.0                 # 设计单位
ARROW_L = 15.0               # 设计单位
ARROW_W = 6.5

# 字号/框高自适应：模型文案往往比模板默认文案长，固定字号会挤出框外。
# 先按折行估算全局缩小字号，再在相邻节点的间距内加高框（逐项保底）。
FIT_MIN_SCALE = 0.5
FIT_MIN_FONT = 8
FIT_MIN_EXTRA_H = 32
FIT_STEPS = tuple(round(1.0 - 0.05 * step, 2) for step in range(11))

try:  # Pillow >= 9.1
    _LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # pragma: no cover - 旧版 Pillow
    _LANCZOS = Image.LANCZOS


def _scale_geometry(merged: dict, scale: float) -> dict:
    """把设计坐标整体放大到超采样画布；字号/线宽在绘制时单独乘 scale。"""
    data = copy.deepcopy(merged)
    for node in data["nodes"]:
        node["xy"] = [node["xy"][0] * scale, node["xy"][1] * scale]
        node["w"] *= scale
        node["h"] *= scale
    for edge in data["edges"]:
        if "points" in edge:
            edge["points"] = [[p[0] * scale, p[1] * scale] for p in edge["points"]]
        if "label_xy" in edge:
            edge["label_xy"] = [edge["label_xy"][0] * scale, edge["label_xy"][1] * scale]
    for extra in data.get("extras", []):
        extra["xy"] = [extra["xy"][0] * scale, extra["xy"][1] * scale]
        extra["w"] *= scale
        extra["h"] *= scale
    return data


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_w: float) -> list[str]:
    lines: list[str] = []
    for para in text.split("\n"):
        if not para:
            lines.append("")
            continue
        current = ""
        for char in para:
            trial = current + char
            if draw.textlength(trial, font=font) <= max_w or not current:
                current = trial
            else:
                lines.append(current)
                current = char
        lines.append(current)
    return lines


def _draw_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    cx: float,
    cy: float,
    font,
    max_w: float,
    fill: str = TEXT,
) -> None:
    lines = _wrap(draw, text, font, max_w)
    line_h = font.size * 1.28
    total_h = line_h * len(lines)
    y = cy - total_h / 2 + line_h / 2
    for line in lines:
        draw.text((cx, y), line, font=font, fill=fill, anchor="mm")
        y += line_h


def _measure_height(draw: ImageDraw.ImageDraw, text: str, size: int, max_w: float) -> float:
    """估算文案在给定字号/框宽下的排版高度（含少量内边距）。"""
    font = load_font(max(1, int(size)))
    lines = _wrap(draw, text, font, max_w)
    return len(lines) * font.size * 1.28 + 8


def _choose_scale(draw, items, base: int, max_w_of, cap_of) -> float:
    """选择能塞进各自高度上限的最大全局字号比例；返回设计字号的比例。"""
    for scale in FIT_STEPS:
        if scale < FIT_MIN_SCALE - 1e-9:
            break
        size = max(FIT_MIN_FONT, int(round(base * scale)))
        if all(_measure_height(draw, item["text"], size, max_w_of(item)) <= cap_of(item)
               for item in items):
            return scale
    return FIT_MIN_SCALE


def _node_caps(nodes) -> dict[int, float]:
    """每个节点允许的最大框高：与纵向相邻节点间距留 8 设计单位。"""
    caps: dict[int, float] = {}
    for node in nodes:
        cap = math.inf
        for other in nodes:
            if other is node:
                continue
            if abs(other["xy"][0] - node["xy"][0]) >= (node["w"] + other["w"]) / 2:
                continue
            gap = abs(other["xy"][1] - node["xy"][1])
            if 0 < gap < cap:
                cap = gap - 8
        caps[id(node)] = cap
    return caps


def _extra_caps(extras) -> dict[int, float]:
    """每个扩展框允许的最大高度：到同锚点下一项的间距留 6 设计单位。"""
    groups: dict[str, list[dict]] = {}
    for extra in extras:
        groups.setdefault(extra["anchor"], []).append(extra)
    caps: dict[int, float] = {}
    for group in groups.values():
        group.sort(key=lambda item: item["xy"][1])
        for index, extra in enumerate(group):
            if index + 1 < len(group):
                caps[id(extra)] = group[index + 1]["xy"][1] - extra["xy"][1] - 6
            else:
                caps[id(extra)] = math.inf
    return caps


def _fit_entry(draw, item, *, base: int, scale: float, cap: float, max_w: float,
               min_h: int = 0) -> None:
    size = max(FIT_MIN_FONT, int(round(base * scale)))
    need = _measure_height(draw, item["text"], size, max_w)
    while need > cap and size > FIT_MIN_FONT:
        size -= 1
        need = _measure_height(draw, item["text"], size, max_w)
    item["font"] = size
    target = need if not math.isfinite(cap) else min(need, cap)
    item["h"] = max(int(math.ceil(item.get("h", 0))), int(math.ceil(target)), min_h)


def fit_layout(merged: dict) -> dict:
    """不改变模板坐标，按文案自动缩字号、在相邻间距内加高文本框。"""
    data = copy.deepcopy(merged)
    base_normal = int(data.get("font", {}).get("normal", 24) or 24)
    base_small = int(data.get("font", {}).get("small", 20) or 20)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    nodes = data["nodes"]
    extras = data.get("extras", [])
    node_caps = _node_caps(nodes)
    extra_caps = _extra_caps(extras)
    normal_scale = _choose_scale(draw, nodes, base_normal,
                                 lambda node: max(node["w"] - 24, 10),
                                 lambda node: node_caps[id(node)])
    extra_scale = _choose_scale(draw, extras, base_small,
                                lambda extra: max(extra["w"] - 18, 10),
                                lambda extra: extra_caps[id(extra)])
    for node in nodes:
        _fit_entry(draw, node, base=base_normal, scale=normal_scale,
                   cap=node_caps[id(node)], max_w=max(node["w"] - 24, 10))
    for extra in extras:
        _fit_entry(draw, extra, base=base_small, scale=extra_scale,
                   cap=extra_caps[id(extra)], max_w=max(extra["w"] - 18, 10),
                   min_h=FIT_MIN_EXTRA_H)
    font = dict(data.get("font", {}))
    font["normal"] = max(FIT_MIN_FONT, int(round(base_normal * normal_scale)))
    font["small"] = max(FIT_MIN_FONT, int(round(base_small * extra_scale)))
    data["font"] = font
    return data


def _box(node: dict) -> tuple[float, float, float, float]:
    x, y = node["xy"]
    w, h = node["w"], node["h"]
    return x - w / 2, y - h / 2, x + w / 2, y + h / 2


def _anchor(node: dict, side: str) -> tuple[float, float]:
    left, top, right, bottom = _box(node)
    x, y = node["xy"]
    if side == "left":
        return left, y
    if side == "right":
        return right, y
    if side == "top":
        return x, top
    if side == "bottom":
        return x, bottom
    raise ValueError(side)


def _edge_points(edge: dict, nodes: dict[str, dict]) -> list[tuple[float, float]]:
    if edge.get("route") == "poly":
        return [tuple(point) for point in edge["points"]]
    src, dst = nodes[edge["from"]], nodes[edge["to"]]
    if edge.get("route") == "h":
        if dst["xy"][0] >= src["xy"][0]:
            return [_anchor(src, "right"), _anchor(dst, "left")]
        return [_anchor(src, "left"), _anchor(dst, "right")]
    # 默认纵向
    if dst["xy"][1] >= src["xy"][1]:
        return [_anchor(src, "bottom"), _anchor(dst, "top")]
    return [_anchor(src, "top"), _anchor(dst, "bottom")]


def _arrow(draw: ImageDraw.ImageDraw, points: list[tuple[float, float]], scale: float) -> None:
    x1, y1 = points[-2]
    x2, y2 = points[-1]
    length = math.hypot(x2 - x1, y2 - y1)
    if length == 0:
        return
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    head_l = ARROW_L * scale
    head_w = ARROW_W * scale
    end = (x2 - ux * head_l * 0.85, y2 - uy * head_l * 0.85)
    draw.line(points[:-1] + [end], fill=STROKE, width=int(LINE_W * scale), joint="curve")
    base = (x2 - ux * head_l, y2 - uy * head_l)
    left = (base[0] + uy * head_w, base[1] - ux * head_w)
    right = (base[0] - uy * head_w, base[1] + ux * head_w)
    draw.polygon([(x2, y2), left, right], fill=STROKE)


def _line(draw: ImageDraw.ImageDraw, points: list[tuple[float, float]], scale: float) -> None:
    draw.line(points, fill=STROKE, width=int(LINE_W * scale), joint="curve")


def _shape(draw: ImageDraw.ImageDraw, node: dict, scale: float) -> None:
    left, top, right, bottom = _box(node)
    width = max(1, int(LINE_W * scale))
    if node["shape"] == "ellipse":
        draw.ellipse([left, top, right, bottom], fill=FILL, outline=STROKE, width=width)
    elif node["shape"] == "diamond":
        x, y = node["xy"]
        draw.polygon(
            [(x, top), (right, y), (x, bottom), (left, y)],
            fill=FILL,
            outline=STROKE,
        )
        draw.line(
            [(x, top), (right, y), (x, bottom), (left, y), (x, top)],
            fill=STROKE,
            width=width,
            joint="curve",
        )
    else:
        draw.rectangle([left, top, right, bottom], fill=FILL, outline=STROKE, width=width)


def _tree_layout(merged: dict) -> tuple[float, float]:
    nodes = {node["id"]: node for node in merged["nodes"]}
    children = {node_id: [] for node_id in nodes}
    for node in merged["nodes"]:
        if node.get("parent"):
            children.setdefault(node["parent"], []).append(node)
    box = merged.get("box", {})
    box_w = float(box.get("w", 220))
    box_h = float(box.get("h", 70))
    hgap = max(26.0, box_w * 0.15)
    vgap = max(60.0, box_h * 1.2)
    margin = 50.0
    cursor = [margin + box_w / 2]
    max_level = 0

    def place(node):
        nonlocal max_level
        kids = children.get(node["id"], [])
        if kids:
            xs = [place(child) for child in kids]
            x = (xs[0] + xs[-1]) / 2
        else:
            x = cursor[0]
            cursor[0] += box_w + hgap
        level = int(node.get("level", 0))
        max_level = max(max_level, level)
        node["xy"] = [x, margin + box_h / 2 + level * (box_h + vgap)]
        node["w"], node["h"] = box_w, box_h
        return x

    place(nodes[merged["root"]])
    canvas = merged.get("canvas", {})
    width = max(float(canvas.get("width", 0)), cursor[0] + margin)
    height = margin * 2 + (max_level + 1) * box_h + max_level * vgap
    return width, height


def render_tree(merged: dict, out_path: str | Path) -> Path:
    """Draw a fixed tree skeleton with a simple leaf-order layout."""
    width, height = _tree_layout(merged)
    canvas_w, canvas_h = max(1, int(width)), max(1, int(height))
    scale = SS
    image = Image.new("RGB", (int(canvas_w * scale), int(canvas_h * scale)), "white")
    draw = ImageDraw.Draw(image)
    nodes = {node["id"]: node for node in merged["nodes"]}

    for node in merged["nodes"]:
        parent = node.get("parent")
        if not parent or parent not in nodes:
            continue
        source, target = nodes[parent], node
        sx, sy = source["xy"][0] * scale, source["xy"][1] * scale
        tx, ty = target["xy"][0] * scale, target["xy"][1] * scale
        top = sy + source["h"] * scale / 2
        bottom = ty - target["h"] * scale / 2
        mid = (top + bottom) / 2
        draw.line([(sx, top), (sx, mid), (tx, mid), (tx, bottom)],
                  fill=STROKE, width=int(LINE_W * scale), joint="curve")

    base_size = int(merged.get("font", {}).get("normal", 22))
    for node in merged["nodes"]:
        x, y = node["xy"][0] * scale, node["xy"][1] * scale
        w, h = node["w"] * scale, node["h"] * scale
        draw.rectangle([x - w / 2, y - h / 2, x + w / 2, y + h / 2],
                       fill=FILL, outline=STROKE, width=int(LINE_W * scale))
        size = max(8, int(round(base_size * scale)))
        max_w = max(10 * scale, w - 24 * scale)
        while size > 8 and _measure_height(draw, node["text"], size, max_w) > h - 8 * scale:
            size -= 1
        _draw_text(draw, node["text"], x, y, load_font(size), max_w)

    final_h = int(image.height * FINAL_WIDTH / image.width)
    image = image.resize((FINAL_WIDTH, final_h), _LANCZOS)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    return _save_png(image, out)


def _graph_layout(merged: dict) -> tuple[float, float]:
    nodes = {node["id"]: node for node in merged["nodes"]}
    children = {node_id: [] for node_id in nodes}
    for edge in merged["edges"]:
        children[edge["from"]].append(edge["to"])
    box = merged.get("box", {})
    box_w = float(box.get("w", 180))
    box_h = float(box.get("h", 64))
    hgap = max(26.0, box_w * 0.15)
    vgap = max(60.0, box_h * 1.2)
    margin = 50.0
    cursor = [margin]
    placed: dict[str, float] = {}

    def place(node_id: str) -> float:
        if node_id in placed:
            return placed[node_id]
        node = nodes[node_id]
        span = max(1, int(node.get("span", 1)))
        width = box_w * span + hgap * (span - 1)
        kids = children.get(node_id, [])
        if kids:
            xs = [place(child) for child in kids]
            x = (xs[0] + xs[-1]) / 2
        else:
            x = cursor[0] + width / 2
            cursor[0] += width + hgap
        node["xy"] = [x, margin + box_h / 2 + int(node.get("level", 0)) * (box_h + vgap)]
        node["w"], node["h"] = width, box_h
        placed[node_id] = x
        return x

    place(merged["entry"])
    for node_id in nodes:
        if node_id not in placed:
            place(node_id)
    # A shared child (merge) gives multiple parents the same x. Resolve
    # overlaps inside each level before centering the whole drawing.
    levels: dict[int, list[dict]] = {}
    for node in nodes.values():
        levels.setdefault(int(node.get("level", 0)), []).append(node)
    for level_nodes in levels.values():
        level_nodes.sort(key=lambda node: node["xy"][0])
        cursor = None
        for node in level_nodes:
            half = node["w"] / 2
            if cursor is not None and node["xy"][0] - half < cursor:
                node["xy"][0] = cursor + half
            cursor = node["xy"][0] + half + hgap
    min_x = min(node["xy"][0] - node["w"] / 2 for node in nodes.values())
    max_x = max(node["xy"][0] + node["w"] / 2 for node in nodes.values())
    content = max_x - min_x
    canvas = merged.get("canvas", {})
    width = max(float(canvas.get("width", 0)), content + 2 * margin)
    offset = (width - content) / 2 - min_x
    for node in nodes.values():
        node["xy"][0] += offset
    max_level = max(int(node.get("level", 0)) for node in nodes.values())
    height = margin * 2 + (max_level + 1) * box_h + max_level * vgap
    return width, height


def render_graph(merged: dict, out_path: str | Path) -> Path:
    """Draw a DAG with layered positions, variable spans and plain orthogonal lines."""
    width, height = _graph_layout(merged)
    canvas_w, canvas_h = max(1, int(width)), max(1, int(height))
    scale = SS
    image = Image.new("RGB", (int(canvas_w * scale), int(canvas_h * scale)), "white")
    draw = ImageDraw.Draw(image)
    nodes = {node["id"]: node for node in merged["nodes"]}

    for edge in merged["edges"]:
        source = nodes.get(edge["from"])
        target = nodes.get(edge["to"])
        if source is None or target is None:
            continue
        sx, sy = source["xy"][0] * scale, source["xy"][1] * scale
        tx, ty = target["xy"][0] * scale, target["xy"][1] * scale
        top = sy + source["h"] * scale / 2
        bottom = ty - target["h"] * scale / 2
        mid = (top + bottom) / 2
        draw.line([(sx, top), (sx, mid), (tx, mid), (tx, bottom)],
                  fill=STROKE, width=int(LINE_W * scale), joint="curve")

    base_size = int(merged.get("font", {}).get("normal", 20))
    for node in merged["nodes"]:
        x, y = node["xy"][0] * scale, node["xy"][1] * scale
        w, h = node["w"] * scale, node["h"] * scale
        draw.rectangle([x - w / 2, y - h / 2, x + w / 2, y + h / 2],
                       fill=FILL, outline=STROKE, width=int(LINE_W * scale))
        size = max(8, int(round(base_size * scale)))
        max_w = max(10 * scale, w - 24 * scale)
        while size > 8 and _measure_height(draw, node["text"], size, max_w) > h - 8 * scale:
            size -= 1
        _draw_text(draw, node["text"], x, y, load_font(size), max_w)

    final_h = int(image.height * FINAL_WIDTH / image.width)
    image = image.resize((FINAL_WIDTH, final_h), _LANCZOS)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    return _save_png(image, out, crop=False)


def _save_png(image, out_path, *, crop=True):
    """Trim uniform white margins when the diagram benefits from it."""
    try:
        from PIL import ImageChops
        background = Image.new("RGB", image.size, "white")
        bbox = ImageChops.difference(image.convert("RGB"), background).getbbox()
        if bbox and crop:
            pad = 24
            image = image.crop((max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                                min(image.width, bbox[2] + pad),
                                min(image.height, bbox[3] + pad)))
    except Exception:
        pass
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out, dpi=(300, 300))
    return out


def render(merged: dict, out_path: str | Path) -> Path:
    """把 merged 结构渲染成 PNG，返回输出路径。

    ``kind == "map"`` 的 spec 交给天地图地图附图渲染器；其余结构图在渲染前
    先做 ``fit_layout``：模型文案比模板默认文案长时，自动缩小字号并在
    相邻间距内加高文本框，保证自动出图也能读。
    """
    if merged.get("kind") == "map":
        from app.figures.mapfig import render_map
        return render_map(merged, out_path)
    if merged.get("kind") == "planpoint":
        from app.figures.planpoint.integration import render_planpoint_spec
        return render_planpoint_spec(merged, out_path)
    if merged.get("layout") == "graph" or merged.get("kind") == "graph":
        return render_graph(merged, out_path)
    if merged.get("layout") == "tree" or merged.get("kind") == "tree":
        return render_tree(merged, out_path)
    fitted = fit_layout(merged)
    canvas_w, canvas_h = fitted["canvas"]["width"], fitted["canvas"]["height"]
    scale = SS
    width, height = int(canvas_w * scale), int(canvas_h * scale)
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    data = _scale_geometry(fitted, scale)

    nodes = {node["slot"]: node for node in data["nodes"]}
    font_cfg = data.get("font", {})
    default_normal = int(font_cfg.get("normal", 24))
    default_small = int(font_cfg.get("small", 20))
    label_font = load_font(max(1, int(round(default_small * scale))))

    # 1) 主流程连线
    for edge in data["edges"]:
        _arrow(draw, _edge_points(edge, nodes), scale)

    # 2) 扩展槽连线：锚点 -> 汇流线，汇流线 -> 各子项
    extras_by_anchor: dict[str, list[dict]] = {}
    for extra in data["extras"]:
        extras_by_anchor.setdefault(extra["anchor"], []).append(extra)

    for anchor, extras in extras_by_anchor.items():
        anchor_node = nodes[anchor]
        side = extras[0]["side"]
        anchor_pt = _anchor(anchor_node, side)
        bus_x = anchor_pt[0] - 60 * scale if side == "left" else anchor_pt[0] + 60 * scale
        _arrow(draw, [anchor_pt, (bus_x, anchor_pt[1])], scale)

        ys = [extra["xy"][1] for extra in extras]
        _line(draw, [(bus_x, min(ys)), (bus_x, max(ys))], scale)
        for extra in extras:
            if side == "left":
                box_right = extra["xy"][0] + extra["w"] / 2
                _line(draw, [(bus_x, extra["xy"][1]), (box_right, extra["xy"][1])], scale)
            else:
                box_left = extra["xy"][0] - extra["w"] / 2
                _line(draw, [(bus_x, extra["xy"][1]), (box_left, extra["xy"][1])], scale)

    # 3) 节点
    for node in data["nodes"]:
        _shape(draw, node, scale)
        node_font = load_font(max(1, int(round(node.get("font", default_normal) * scale))))
        _draw_text(draw, node["text"], node["xy"][0], node["xy"][1], node_font,
                   node["w"] - 24 * scale, TEXT)

    # 4) 扩展节点
    for extra in data["extras"]:
        _shape(draw, {**extra, "shape": "rect"}, scale)
        extra_font = load_font(max(1, int(round(extra.get("font", default_small) * scale))))
        _draw_text(draw, extra["text"], extra["xy"][0], extra["xy"][1], extra_font,
                   extra["w"] - 18 * scale, TEXT)

    # 5) 边标签
    for edge in data["edges"]:
        label = edge.get("label")
        if not label:
            continue
        lx, ly = edge.get("label_xy", (0, 0))
        _draw_text(draw, label, lx, ly, label_font, 80 * scale, TEXT)

    final_h = int(height * FINAL_WIDTH / width)
    image = image.resize((FINAL_WIDTH, final_h), _LANCZOS)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    return _save_png(image, out)


def render_spec(spec: dict, out_path: str | Path) -> Path:
    """兼容入口：spec 即 merged 结构。"""
    return render(spec, out_path)
