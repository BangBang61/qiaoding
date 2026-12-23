"""固定图件：按文档类型和图题直接使用随包图片，不调用自动规划。

对应条目写在 ``fixed-figures-v1.json``；导出时把匹配的图件占位替换为固定 PNG，
并复用 figures 索引的插图、清理与字节校验流程。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

from app.figures.contracts import RENDERED, find_placeholders
from app.figures.paths import artifact_path

_BASE = Path(__file__).resolve().parent
_REGISTRY = _BASE / 'fixed-figures-v1.json'
_CAPTION_RE = re.compile(r'^图\s*(\d+(?:\s*[.\-－—]\s*\d+)*)')


def _norm(text: str) -> str:
    return re.sub(r'[\s【】〔〕:：,，、。；;（）()\-－—]+', '', str(text or ''))


def load_registry(path: str | Path | None = None) -> list[dict]:
    """读取并校验固定图件注册表；图片路径必须位于 figures 包目录内。"""
    source = Path(path) if path else _REGISTRY
    data = json.loads(source.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or not isinstance(data.get('figures'), list):
        raise ValueError('fixed figure registry requires a figures list')
    entries = []
    for entry in data['figures']:
        if not isinstance(entry, dict):
            raise ValueError('fixed figure entry must be an object')
        for field in ('id', 'document_type', 'title', 'image'):
            if not isinstance(entry.get(field), str) or not entry[field].strip():
                raise ValueError(f'fixed figure entry requires {field}')
        image = (_BASE / entry['image']).resolve()
        if not image.is_relative_to(_BASE.resolve()) or not image.is_file():
            raise ValueError(f"fixed figure image missing: {entry['image']}")
        entries.append({**entry, '_image_path': image})
    return entries


def fixed_figures_for(document_type: str | None) -> list[dict]:
    if not document_type:
        return []
    return [entry for entry in load_registry() if entry['document_type'] == document_type]


def prepare_fixed_figures(markdown: str, document_type: str | None,
                          figures_dir: str | Path) -> tuple[str, list[dict]]:
    """返回（去掉固定图占位后的 markdown，固定图记录列表）。

    固定图会先把随包 PNG 复制到运行目录 ``figures/png/``，记录可直接并入
    ``figures/index.json``；剩余非固定图占位仍交给自动图件流程。
    """
    specs = fixed_figures_for(document_type)
    text = str(markdown or '')
    if not specs:
        return text, []
    lines = text.splitlines()
    placeholders = find_placeholders(text)
    records: list[dict] = []
    skip_lines: set[int] = set()
    for placeholder in placeholders:
        key = _norm(placeholder.title)
        spec = next((item for item in specs
                     if _norm(item['title']) == key
                     or (len(key) >= 4 and (key in _norm(item['title']) or _norm(item['title']) in key))),
                    None)
        if spec is None:
            continue
        asset: Path = spec['_image_path']
        digest = hashlib.sha256(asset.read_bytes()).hexdigest()
        figure_id = placeholder.figure_id or spec['id']
        target = artifact_path(Path(figures_dir), Path('png') / f'{figure_id}.png')
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(asset, target)
        caption = placeholder.caption or spec.get('caption') or ''
        caption_number = placeholder.caption_number
        if not caption_number:
            match = _CAPTION_RE.match(caption)
            if match:
                caption_number = re.sub(r'\s+', '', match.group(1)).replace('－', '-').replace('—', '-')
        records.append({
            'figure_id': figure_id,
            'title': placeholder.title or spec['title'],
            'kind': 'fixed',
            'status': RENDERED,
            'placeholder': placeholder.placeholder,
            'caption': caption,
            'caption_number': caption_number,
            'spec_file': None,
            'png_file': f'png/{figure_id}.png',
            'note': spec.get('note') or '固定图件',
            'error': None,
            'extra': {
                'fixed': True,
                'source': {'image_sha256': digest, 'filename': asset.name},
            },
            'review_status': 'approved',
            'frozen_version': None,
        })
        for index, line in enumerate(lines):
            if placeholder.placeholder and placeholder.placeholder in line:
                skip_lines.add(index)
    filtered = '\n'.join(line for index, line in enumerate(lines) if index not in skip_lines)
    return filtered, records


def merge_fixed_records(index: dict | None, fixed_records: list[dict]) -> dict:
    """把固定图记录并入图件索引，覆盖同一占位/图题的旧自动规划记录。"""
    result = dict(index or {'version': 1, 'figures': []})
    figures = list(result.get('figures') or [])
    if not fixed_records:
        result['figures'] = figures
        return result
    placeholders = {record['placeholder'] for record in fixed_records}
    titles = {_norm(record['title']) for record in fixed_records}
    figures = [
        record for record in figures
        if not (record.get('placeholder') in placeholders
                or _norm(record.get('title') or '') in titles)
    ]
    figures.extend(fixed_records)
    result['figures'] = figures
    result['fixed_figures'] = [record['figure_id'] for record in fixed_records]
    return result


__all__ = ['load_registry', 'fixed_figures_for', 'prepare_fixed_figures', 'merge_fixed_records']
