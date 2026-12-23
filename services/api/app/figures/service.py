"""图件编排：规划 -> 渲染 -> 插入 docx。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.figures.contracts import (
    NEEDS_REVIEW, PLACEHOLDER, RENDERED, has_figure_placeholder, validate_index,
)
from app.figures.insert import insert_index as _insert_index
from app.figures.planner import plan_figures
from app.figures.paths import artifact_path
from app.figures.render import render
from app.storage import atomic_json

__all__ = [
    "ensure_figures",
    "insert_index",
    "load_index",
    "plan_figures",
    "render_index",
]


def load_index(figures_dir: str | Path) -> dict[str, Any] | None:
    """读取 ``figures/index.json``；不存在时返回 None。"""
    base = Path(figures_dir)
    path = artifact_path(base, "index.json")
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as handle:
        index = json.load(handle)
    validate_index(index)
    for record in index.get("figures", []):
        for field in ("spec_file", "png_file"):
            if record.get(field):
                artifact_path(base, record[field])
    return index


def render_index(index_or_dir: dict[str, Any] | str | Path,
                 figures_dir: str | Path | None = None) -> dict[str, Any]:
    """渲染索引中所有已规划的结构化图件，写 PNG 并回写状态。

    单张图渲染失败时只把该图降级为占位，不影响其他图或整篇导出。
    """
    if isinstance(index_or_dir, (str, Path)):
        base = Path(figures_dir or index_or_dir)
        index = load_index(index_or_dir)
        if index is None:
            raise FileNotFoundError(f"没有图件索引：{Path(index_or_dir) / 'index.json'}")
    else:
        index = validate_index(index_or_dir)
        if figures_dir is None:
            raise ValueError("传入索引对象时必须提供 figures_dir")
        base = Path(figures_dir)

    for record in index.get("figures", []):
        record.setdefault("review_status", "pending")
        if record.get("status") not in (NEEDS_REVIEW, "planned"):
            continue
        spec_file = record.get("spec_file")
        if not spec_file:
            record["status"] = PLACEHOLDER
            record["error"] = "缺少图件规格文件"
            continue
        try:
            spec_path = artifact_path(base, spec_file)
            png_path = artifact_path(base, Path("png") / f"{record['figure_id']}.png")
            if record.get("png_file"):
                artifact_path(base, record["png_file"])
            with spec_path.open(encoding="utf-8") as handle:
                spec = json.load(handle)
            render(spec, png_path)
            record["png_file"] = str(png_path.relative_to(base.resolve())).replace("\\", "/")
            record["status"] = RENDERED
            record.pop("error", None)
        except Exception as exc:  # noqa: BLE001 - 单张图失败要降级而不是中断导出
            record["status"] = PLACEHOLDER
            record["png_file"] = None
            record["error"] = f"{type(exc).__name__}: 图件渲染失败"
            record["note"] = (record.get("note") or "") + "；渲染失败，保留占位"

    atomic_json(artifact_path(base, "index.json"), index)
    return index


def ensure_figures(
    markdown: str,
    figures_dir: str | Path,
    *,
    model=None,
    knowledge_base_ids: list[str] | tuple[str, ...] = (),
    max_calls: int = 20,
    default_patch: dict | None = None,
    kind_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """确保图件已规划并渲染：缺 ``index.json`` 时先规划，再渲染待渲染项。

    已有索引不会重复规划（幂等，可反复在导出路径调用）。没有图件占位时
    返回空索引，不写盘。
    """
    base = Path(figures_dir)
    index = load_index(base)
    if index is None:
        if not has_figure_placeholder(markdown):
            return {"version": 1, "figures": []}
        index = plan_figures(
            markdown,
            out_dir=base,
            model=model,
            knowledge_base_ids=knowledge_base_ids,
            max_calls=max_calls,
            default_patch=default_patch,
            kind_map=kind_map,
        )
    return render_index(index, base)


def insert_index(
    docx_input: bytes | bytearray | str | Path,
    index: dict[str, Any],
    figures_dir: str | Path,
    width_cm: float = 16.0,
    max_height_cm: float = 23.0,
    output: str | Path | None = None,
) -> bytes:
    """把索引中已渲染的图插入 docx（兼容 bytes 与路径输入）。"""
    return _insert_index(docx_input, index, figures_dir, width_cm=width_cm,
                         max_height_cm=max_height_cm, output=output)
