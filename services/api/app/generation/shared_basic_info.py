"""任务级共用的「企业基本情况一览表」。

人工编制时，应急预案与风险评估的这张表通常直接复用同一份。这里沿用
编制依据共用的做法：第一份报告生成后把表体冻结到任务目录，后续报告以
``verbatim`` 复用条目插入，保证两份文件逐字一致，而不是各自让模型重写。

只在真正拿到完整表体时落盘；生成失败或只有占位符时保持原状态，由下一
次生成继续尝试。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from app.storage import atomic_json

ARTIFACT = 'basic-info-table.json'
ITEM_ID = 'tbl-generated-basic-info'
TITLE = '企业基本情况一览表'
PROMPT_VERSION = 'shared-basic-info-v1'
_CITATION_RE = re.compile(r'\[EF-[^\]]+\]')
_SEPARATOR_RE = re.compile(r'^:?-{2,}:?$')
_BASIC_LABELS = ('企业名称', '单位名称', '法定代表人', '成立日期')
_CANONICAL_ROWS = (
    '企业名称', '统一社会信用代码', '法定代表人', '成立日期', '厂址',
    '厂区中心坐标', '行业类别', '主要产品及规模', '职工人数', '工作制度',
    '占地面积', '项目总投资', '事故历史',
)
_SYSTEM_PROMPT = (
    '你是企业突发环境事件应急预案和风险评估报告的编制人员。'
    '只输出一张 Markdown 表格，不要解释、不要开场白。'
)


def _path(settings, task_id: str) -> Path:
    return Path(settings.data_dir) / 'enterprise-facts' / str(task_id) / ARTIFACT


def signature(pack) -> str:
    """冻结表的有效范围：同一任务、同一企业、同一事实规则版本。"""
    payload = {
        'task_id': (pack or {}).get('task_id'),
        'enterprise_id': (pack or {}).get('enterprise_id'),
        'schema_version': (pack or {}).get('schema_version'),
        'rules_version': (pack or {}).get('rules_version'),
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _clean_cell(value: str) -> str:
    value = _CITATION_RE.sub('', str(value or ''))
    value = value.replace('**', '').replace('〔表题〕', '')
    value = re.sub(r'\s+', ' ', value).strip()
    return value


def _split_row(line: str) -> list[str]:
    raw = line.strip()
    if raw.startswith('|'):
        raw = raw[1:]
    if raw.endswith('|'):
        raw = raw[:-1]
    return [_clean_cell(cell) for cell in raw.split('|')]


def _table_blocks(markdown: str):
    lines = str(markdown or '').splitlines()
    index = 0
    while index < len(lines):
        if not lines[index].lstrip().startswith('|'):
            index += 1
            continue
        start = index
        while index < len(lines) and lines[index].lstrip().startswith('|'):
            index += 1
        caption = ''
        probe = start - 1
        while probe >= 0 and not lines[probe].strip():
            probe -= 1
        if probe >= 0:
            caption = lines[probe].strip()
        yield start, index, caption, lines[start:index]


def _parse_table(markdown: str):
    """Find the enterprise basic-info table, requiring real labels."""
    best = None
    for _start, _end, caption, block in _table_blocks(markdown):
        rows = [_split_row(line) for line in block]
        rows = [row for row in rows if row and not all(
            _SEPARATOR_RE.match(cell.replace(' ', '')) for cell in row if cell)]
        if len(rows) < 3:
            continue
        width = max(len(row) for row in rows)
        if width < 2:
            continue
        rows = [row + [''] * (width - len(row)) for row in rows]
        header, body = rows[0], rows[1:]
        labels = {row[0] for row in body if row and row[0]}
        score = 0
        if '企业基本情况' in caption:
            score += 10
        if labels & {'企业名称', '单位名称'}:
            score += 5
        if '法定代表人' in labels:
            score += 2
        if '成立日期' in labels:
            score += 1
        if score < 5:
            continue
        candidate = (score, header, [[cell for cell in row] for row in body])
        if best is None or candidate[0] > best[0]:
            best = candidate
    if best is None:
        return None
    return {'header': best[1], 'rows': best[2]}


def load(settings, task_id: str, *, pack=None):
    try:
        data = json.loads(_path(settings, task_id).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('header'), list):
        return None
    if pack is not None and data.get('signature') != signature(pack):
        return None
    return data


def capture(settings, task_id: str, markdown: str, *, pack=None, document_type: str = '') -> dict | None:
    """Freeze the first complete table; never replace an already frozen table."""
    existing = load(settings, task_id, pack=pack)
    if existing is not None:
        return existing
    parsed = _parse_table(markdown)
    if parsed is None:
        return None
    data = {
        'version': 1,
        'signature': signature(pack) if pack is not None else '',
        'task_id': str(task_id),
        'source_document_type': document_type,
        'captured_at': date.today().isoformat(),
        **parsed,
    }
    atomic_json(_path(settings, task_id), data)
    return data


def _query(view: dict) -> str:
    import json
    return '\n'.join([
        '请根据下列企业事实和资料原文，生成一张企业基本情况一览表，供应急预案与风险评估报告共用。',
        '',
        '要求：',
        '1. 表头固定为：| 项目 | 内容 |；不要输出其他列。',
        '2. 行名按以下顺序，能由资料确定的写值；不能确定的整行省略，不得编造。',
        '   行名：' + '、'.join(_CANONICAL_ROWS) + '。',
        '3. 值要简洁，保留原始单位；坐标写度分秒或小数；项目总投资写成“XXXX万元，其中环保投资XX万元”。',
        '4. 只输出 Markdown 表格本身（表头、分隔行、数据行），不要输出表题、说明或数据来源。',
        '5. 资料中的其他企业、历史方案和拟建设施不得当作本企业现状。',
        '',
        '【企业事实与资料】',
        json.dumps(view, ensure_ascii=False, separators=(',', ':')),
    ])


def _response_text(response) -> str:
    content = getattr(response, 'content', response)
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get('text') or ''))
            else:
                parts.append(str(item))
        return ''.join(parts)
    return str(content or '')


def build(settings, task_id: str, pack, model) -> dict | None:
    """Generate the canonical table once per task and freeze it."""
    existing = load(settings, task_id, pack=pack)
    if existing is not None:
        return existing
    if model is None or pack is None:
        return None
    try:
        from app.generation.materials import generation_pack
        view = generation_pack(
            pack, 2,
            shared_budget=getattr(settings, 'fact_shared_char_budget', 8000),
            detail_budget=getattr(settings, 'fact_detail_char_budget', 24000))
    except ValueError:
        return None
    try:
        from langchain_core.messages import HumanMessage, SystemMessage
        response = model.invoke([
            SystemMessage(content=_SYSTEM_PROMPT),
            HumanMessage(content=_query(view)),
        ])
    except Exception:
        return None
    parsed = _parse_table(_response_text(response))
    if parsed is None:
        return None
    data = {
        'version': 1,
        'prompt_version': PROMPT_VERSION,
        'signature': signature(pack),
        'task_id': str(task_id),
        'source_document_type': 'shared',
        'captured_at': date.today().isoformat(),
        **parsed,
    }
    atomic_json(_path(settings, task_id), data)
    return data


def _row_cells(values: list[str]) -> dict:
    return {'cells': [{'text': str(value), 'grid_column': index, 'colspan': 1}
                      for index, value in enumerate(values)]}


def to_item(data: dict, document_type: str = 'emergency_plan') -> dict:
    from .shared_artifacts import basic_info_policy
    policy = basic_info_policy(document_type)
    if policy is None:
        raise ValueError(f'报告类型 {document_type} 未配置企业基本情况表放置策略')
    stage, section = policy.primary_stage, policy.primary_section
    header = list(data.get('header') or [])
    rows = [list(row) for row in (data.get('rows') or [])]
    if not header or not rows:
        raise ValueError('basic_info_table_empty')
    cols = len(header)
    rows = [row + [''] * (cols - len(row)) for row in rows]
    table_rows = [{'cells': [{'text': str(value), 'grid_column': index, 'colspan': 1}
                             for index, value in enumerate(header)]}]
    table_rows.extend(_row_cells(row) for row in rows)
    widths = [4.2, 11.8] if cols == 2 else None
    return {
        'item_id': ITEM_ID,
        'item_type': 'table',
        'title': TITLE,
        'caption': TITLE,
        'caption_number': None,
        'header': header,
        'rows': len(table_rows),
        'cols': cols,
        'table': {'cols': cols, 'rows': table_rows},
        'col_widths_cm': widths,
        'decision': 'verbatim',
        'confidence': 'high',
        'review_status': 'pending',
        'origin': 'generated',
        'filename': '任务级共用企业基本情况表（自动生成）',
        'as_of': data.get('captured_at') or date.today().isoformat(),
        'primary_stage': stage,
        'primary_section': section,
        'primary_section_note': '企业基本情况',
        'placement_status': 'resolved',
        'placement_source': 'human',
        'placement_reason': '任务级共用表：先写先存，两份报告逐字复用',
        'candidate_stages': [2, 3],
        'required_in': [],
        'risks': [],
    }


def item_for(settings, task_id: str, *, pack=None,
             document_type: str = 'emergency_plan') -> dict | None:
    data = load(settings, task_id, pack=pack)
    if data is None:
        return None
    try:
        return to_item(data, document_type)
    except ValueError:
        return None


__all__ = ['ARTIFACT', 'ITEM_ID', 'TITLE', 'capture', 'item_for', 'load', 'signature', 'to_item']
