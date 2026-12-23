"""平面图落点接入后端图件流水线：底图发现、分析出 spec、叠加渲染。

底图来源按优先级：
1. ``PLANPOINT_BASE_IMAGE`` 指向的文件；
2. ``figures/planpoint/base.*``（此前已暂存的底图）；
3. 运行目录 ``plans/<run_id>/`` 下的 ``plan-base.*`` / ``planpoint-base.*`` /
   ``平面底图.*`` / ``厂区平面图.*``；
4. ``figures/source-catalog.json`` 中语义为“总平面/平面布置”的来源图；
5. 企业资料目录 ``<DATA_DIR>/enterprise-facts/<task_id>/reuse-figures/``
   下 source-catalog 中的“总平面/平面布置”来源图。

找到的底图会复制到 ``figures/planpoint/base.<ext>``，spec 只引用该目录内
的相对路径，保证图件产物不越界、可随运行目录整体迁移。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from PIL import Image

from app.figures.contracts import CAPTION_RE
from app.figures.paths import artifact_path
from app.figures.planpoint import config
from app.figures.planpoint.discover import discover
from app.figures.planpoint.ocr import merge_adjacent, run_ocr
from app.figures.planpoint.perceive import detect_color_lines
from app.figures.planpoint.place import legend_boxes, text_boxes
from app.figures.planpoint.render import draw_annotations
from app.figures.planpoint.rubrics import figure_type
from app.figures.planpoint.verify import verify

_BASE_STEMS = ("plan-base", "planpoint-base", "平面底图", "厂区平面图")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff")
_LAYOUT_WORDS = ("总平面", "平面布置", "厂区平面")


def _is_image(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in _IMAGE_SUFFIXES


def _image_candidates(directory: Path) -> Path | None:
    if not directory.is_dir():
        return None
    for stem in _BASE_STEMS:
        for suffix in _IMAGE_SUFFIXES:
            candidate = directory / f"{stem}{suffix}"
            if _is_image(candidate):
                return candidate
    return None


def _is_layout_label(label: str) -> bool:
    cleaned = CAPTION_RE.sub(lambda match: match.group("label"), label or "")
    return any(word in cleaned for word in _LAYOUT_WORDS)


def _catalog_layout_images(catalog_dir: Path) -> list[Path]:
    """读取 source-catalog.json，返回语义为厂区平面布置图的来源图片。"""
    path = catalog_dir / "source-catalog.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    images = data.get("images") if isinstance(data, dict) else None
    if not isinstance(images, list):
        return []
    found: list[Path] = []
    for item in images:
        if not isinstance(item, dict):
            continue
        label = str(item.get("semantic_label") or item.get("caption") or "")
        if not _is_layout_label(label):
            continue
        relative = item.get("png_file")
        if not isinstance(relative, str) or not relative:
            continue
        try:
            candidate = artifact_path(catalog_dir, relative)
        except ValueError:
            continue
        if _is_image(candidate):
            found.append(candidate)
    return sorted(found)


def _source_catalog_dirs(figures_dir: Path, data_dir=None, task_id=None) -> list[Path]:
    dirs = [figures_dir]
    if data_dir and task_id:
        dirs.append(Path(data_dir) / "enterprise-facts" / str(task_id) / "reuse-figures")
    return dirs


def find_base_image(figures_dir: str | Path, *, data_dir=None, task_id=None) -> Path | None:
    """按优先级查找厂区平面底图；找不到返回 None（保留占位）。"""
    base = Path(figures_dir)
    override = config.base_image_override()
    if override:
        candidate = Path(override).expanduser()
        if _is_image(candidate):
            return candidate
    staged = base / "planpoint"
    if staged.is_dir():
        for candidate in sorted(staged.iterdir()):
            if candidate.name.startswith("base.") and _is_image(candidate):
                return candidate
    run_root_hit = _image_candidates(base.parent)
    if run_root_hit is not None:
        return run_root_hit
    for catalog_dir in _source_catalog_dirs(base, data_dir=data_dir, task_id=task_id):
        hits = _catalog_layout_images(catalog_dir)
        if hits:
            return hits[0]
    return None


def prepare_base_image(figures_dir: str | Path, *, data_dir=None, task_id=None) -> tuple[str, str] | None:
    """找到并暂存底图到 ``figures/planpoint/base.<ext>``，返回 (相对路径, sha256)。"""
    base = Path(figures_dir)
    source = find_base_image(base, data_dir=data_dir, task_id=task_id)
    if source is None:
        return None
    payload = source.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    suffix = source.suffix.lower() if source.suffix.lower() in _IMAGE_SUFFIXES else ".png"
    relative = f"planpoint/base{suffix}"
    target = artifact_path(base, relative)
    if not (target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest):
        target.parent.mkdir(parents=True, exist_ok=True)
        for old in target.parent.glob("base.*"):
            if old != target:
                old.unlink(missing_ok=True)
        target.write_bytes(payload)
    return relative, digest


def _image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def analyze_planpoint(kind: str, base_relative: str, figures_dir: str | Path, *,
                      lines=None, passes: int | None = None, discover_fn=None,
                      ocr_engine=None, model: str | None = None,
                      max_edge: int | None = None, timeout: float | None = None) -> dict:
    """对底图跑 OCR + 开放发现 + 校验，返回可序列化的 planpoint spec。

    ``lines`` / ``discover_fn`` / ``ocr_engine`` 便于离线测试注入；生产默认
    使用 RapidOCR 和 deepseek-flash 多模态。模型异常由调用方降级为占位。
    """
    spec_cfg = figure_type(kind)
    base_dir = Path(figures_dir)
    base_path = artifact_path(base_dir, base_relative)
    if not _is_image(base_path):
        raise FileNotFoundError("planpoint_base_missing")

    if lines is None:
        size, raw_lines = run_ocr(base_path, engine=ocr_engine)
        lines = merge_adjacent(raw_lines)
    else:
        lines = list(lines)
        size = _image_size(base_path)

    color_lines = detect_color_lines(
        base_path, legend_boxes(lines), label_boxes=text_boxes(lines))
    discover_call = discover_fn or discover
    count = max(1, min(3, int(passes if passes is not None else config.passes())))
    results: list[dict] = []
    for index in range(count):
        result = discover_call(
            kind, lines, base_path, pass_index=index, model=model,
            max_edge=max_edge if max_edge is not None else config.max_edge(),
            timeout=timeout if timeout is not None else config.timeout(),
        )
        if not isinstance(result, dict):
            raise TypeError("planpoint discovery result must be a mapping")
        result = dict(result)
        result["pass"] = index + 1
        results.append(result)

    pass_a = results[0]
    pass_b = results[1] if len(results) > 1 else results[0]
    verdict = verify(kind, pass_a, pass_b, lines, size, facts=None,
                     color_lines=color_lines)
    notes = list(verdict.get("notes") or [])
    if count == 1:
        notes.append("只跑了一遍，未做两遍一致性校验")

    annotations = verdict.get("annotations") or []
    line_specs = verdict.get("lines") or []
    ok_count = (sum(1 for item in annotations if item.get("review") == "ok")
                + sum(1 for item in line_specs if item.get("review") == "ok"))
    total = len(annotations) + len(line_specs)
    has_lines = bool(spec_cfg.get("line_roles"))
    marker = spec_cfg.get("marker") or "hazard"
    stats = {
        "annotations": total,
        "auto_ok": ok_count,
        "review": total - ok_count,
    }
    if has_lines:
        stats["lines"] = len(line_specs)
        stats["symbols"] = len(annotations)
    spec = {
        "kind": "planpoint",
        "figure_type": kind,
        "title": spec_cfg.get("title") or kind,
        "marker": marker,
        "base": base_relative,
        "base_sha256": hashlib.sha256(base_path.read_bytes()).hexdigest(),
        "image_size": [int(size[0]), int(size[1])],
        "sufficient": bool(verdict.get("sufficient")),
        "reason": verdict.get("reason") or "",
        "annotations": annotations,
        "excluded": (verdict.get("excluded") or [])[:20],
        "gaps": verdict.get("gaps") or [],
        "notes": notes,
        "passes": verdict.get("passes") or {},
        "ocr_line_count": len([line for line in lines if not line.merged_from]),
        "color_lines": [segment.to_dict() for segment in color_lines][:50],
        "model": config.model_name(model),
        "stats": stats,
    }
    if has_lines:
        spec["lines"] = line_specs
    return spec


def render_planpoint_spec(spec: dict, out_path: str | Path) -> Path:
    """按 spec 中的标注把标记叠加到底图，输出 PNG（供 ``render()`` 分派）。"""
    out = Path(out_path)
    resolved_out = out.resolve()
    base_relative = str(spec.get("base") or "")
    if not base_relative:
        raise ValueError("planpoint spec 缺少底图路径")
    # render_index 固定写到 figures/png/<figure_id>.png；兼容直接写到 figures 下。
    roots = [resolved_out.parents[1], resolved_out.parent]
    base_path = None
    for root in roots:
        try:
            candidate = artifact_path(root, base_relative)
        except ValueError:
            continue
        if candidate.is_file():
            base_path = candidate
            break
    if base_path is None:
        raise FileNotFoundError("planpoint_base_missing")
    if (spec.get("figure_type") in ("drainage", "accident_water")
            or spec.get("marker") in ("drainage", "accident_water")):
        from app.figures.planpoint.drainage_render import draw_drainage
        return draw_drainage(base_path, spec, out)
    if spec.get("figure_type") == "evacuation" or spec.get("marker") == "evacuation":
        from app.figures.planpoint.evacuation_render import draw_evacuation
        return draw_evacuation(base_path, spec, out)
    if spec.get("figure_type") == "rescue" or spec.get("marker") == "rescue":
        from app.figures.planpoint.rescue_render import draw_rescue
        return draw_rescue(base_path, spec, out)
    annotations = spec.get("annotations") if isinstance(spec.get("annotations"), list) else []
    marker = str(spec.get("marker") or "hazard")
    return draw_annotations(base_path, annotations, marker, out)
