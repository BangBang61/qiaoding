"""生成过程监视与用量统计。

运行目录产物：
- ``stage-times.jsonl``：逐行事件（run_start / stage_start / stage_finish / run_end），
  记录每个阶段的开始、结束、耗时、状态与 WeKnora 回传的 token 用量。
- ``usage-summary.json``：聚合后的 token 用量与耗时（WeKnora 写作调用 +
  运行目录 ``model-calls.jsonl`` 中其余 DeepSeek 调用）。

只统计 token 与耗时，不配置模型单价时不折算金额。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from app.storage import atomic_json

STAGE_TIMES_FILENAME = 'stage-times.jsonl'
USAGE_SUMMARY_FILENAME = 'usage-summary.json'

WEKNORA_TOKEN_KEYS = (
    'prompt_tokens', 'completion_tokens', 'total_tokens',
    'cached_tokens', 'cache_read_tokens', 'cache_write_tokens', 'cache_miss_tokens',
)
OTHER_TOKEN_KEYS = ('input_tokens', 'output_tokens', 'total_tokens')


def iso_time(epoch: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if epoch is None else epoch).astimezone().isoformat(
        timespec='milliseconds')


def merge_token_usages(usages, keys=WEKNORA_TOKEN_KEYS) -> dict | None:
    """把多次调用的 token 计数相加；没有可计数用量时返回 None。"""
    merged: dict[str, int] = {}
    for usage in usages:
        if not isinstance(usage, dict):
            continue
        for key in keys:
            value = usage.get(key)
            if type(value) is int and value >= 0:
                merged[key] = merged.get(key, 0) + value
    if not merged:
        return None
    if 'total_tokens' not in merged and 'prompt_tokens' in keys and 'completion_tokens' in keys:
        if 'prompt_tokens' in merged or 'completion_tokens' in merged:
            merged['total_tokens'] = merged.get('prompt_tokens', 0) + merged.get('completion_tokens', 0)
    return merged


def append_event(root, event: dict) -> None:
    """向 stage-times.jsonl 追加一行事件（仅供监视与统计，不参与正文）。"""
    path = Path(root) / STAGE_TIMES_FILENAME
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, allow_nan=False)
    with path.open('a', encoding='utf-8') as handle:
        handle.write(line + '\n')


def read_events(root) -> list[dict]:
    path = Path(root) / STAGE_TIMES_FILENAME
    if not path.is_file():
        return []
    events = []
    try:
        raw = path.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            events.append(item)
    return events


def _token_count(usage, key):
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else 0


def _other_model_calls(root: Path) -> dict:
    path = root / 'model-calls.jsonl'
    summary = {
        'calls': 0, 'usage_reported_calls': 0, 'usage_unavailable_calls': 0,
        'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0,
        'elapsed_s': 0.0, 'by_purpose': {},
    }
    if not path.is_file():
        return summary
    try:
        lines = path.read_text(encoding='utf-8', errors='ignore').splitlines()
    except OSError:
        return summary
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            call = json.loads(line)
        except ValueError:
            continue
        if not isinstance(call, dict):
            continue
        summary['calls'] += 1
        purpose = str(call.get('purpose') or 'other')[:60]
        bucket = summary['by_purpose'].setdefault(
            purpose, {'calls': 0, 'input_tokens': 0, 'output_tokens': 0,
                      'total_tokens': 0, 'usage_unavailable_calls': 0, 'elapsed_s': 0.0})
        bucket['calls'] += 1
        usage = call.get('usage')
        if isinstance(usage, dict) and any(
                type(usage.get(key)) is int and usage[key] >= 0 for key in OTHER_TOKEN_KEYS):
            summary['usage_reported_calls'] += 1
            for key in OTHER_TOKEN_KEYS:
                value = _token_count(usage, key)
                summary[key] += value
                bucket[key] += value
            if ('total_tokens' not in usage and 'input_tokens' in usage
                    and 'output_tokens' in usage):
                computed = _token_count(usage, 'input_tokens') + _token_count(usage, 'output_tokens')
                summary['total_tokens'] += computed
                bucket['total_tokens'] += computed
        else:
            summary['usage_unavailable_calls'] += 1
            bucket['usage_unavailable_calls'] += 1
        elapsed = call.get('elapsed_seconds')
        if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) and elapsed >= 0:
            summary['elapsed_s'] += float(elapsed)
            bucket['elapsed_s'] += float(elapsed)
    summary['elapsed_s'] = round(summary['elapsed_s'], 3)
    for bucket in summary['by_purpose'].values():
        bucket['elapsed_s'] = round(bucket['elapsed_s'], 3)
    return summary


def build_usage_summary(root, run_id, document_type, title=None) -> dict:
    root = Path(root)
    events = [event for event in read_events(root) if event.get('event') == 'stage_finish']
    weknora_totals = {key: 0 for key in ('prompt_tokens', 'completion_tokens', 'total_tokens',
                                         'cached_tokens', 'cache_read_tokens', 'cache_write_tokens')}
    stages = []
    calls = 0
    unavailable_stages = 0
    agent_duration_ms = 0.0
    for event in events:
        usage = event.get('usage') if isinstance(event.get('usage'), dict) else None
        stage_calls = event.get('usage_calls') if type(event.get('usage_calls')) is int else (
            1 if usage else 0)
        calls += stage_calls
        for key in weknora_totals:
            weknora_totals[key] += _token_count(usage, key)
        raw_ms = event.get('agent_duration_ms')
        if isinstance(raw_ms, (int, float)) and not isinstance(raw_ms, bool) and raw_ms >= 0:
            agent_duration_ms += float(raw_ms)
        if stage_calls and usage is None:
            unavailable_stages += 1
        row = {
            'stage': event.get('stage'), 'direction': event.get('direction') or '',
            'name': event.get('name') or '', 'status': event.get('status'),
            'duration_s': event.get('duration_s'),
            'usage_calls': stage_calls,
            'usage_status': 'reported' if usage else ('unavailable' if stage_calls else 'none'),
            'model_id': event.get('model_id'),
            'prompt_tokens': _token_count(usage, 'prompt_tokens'),
            'completion_tokens': _token_count(usage, 'completion_tokens'),
            'total_tokens': _token_count(usage, 'total_tokens'),
        }
        if event.get('error'):
            row['error'] = event['error']
        stages.append(row)
    other = _other_model_calls(root)
    weknora_section = {
        'calls': calls, **weknora_totals,
        'agent_duration_ms': round(agent_duration_ms, 1),
        'usage_unavailable_stages': unavailable_stages,
        'stages': stages,
    }
    total = {
        'prompt_tokens': weknora_section['prompt_tokens'] + other['input_tokens'],
        'completion_tokens': weknora_section['completion_tokens'] + other['output_tokens'],
        'total_tokens': weknora_section['total_tokens'] + other['total_tokens'],
    }
    return {
        'run_id': run_id,
        'document_type': document_type,
        'title': title,
        'updated_at': iso_time(),
        'weknora': weknora_section,
        'other_model_calls': other,
        'total': total,
        'cost': None,
        'cost_note': '未配置模型单价，仅统计 token 用量与耗时，不折算金额。',
    }


def write_usage_summary(root, run_id, document_type, title=None) -> dict:
    summary = build_usage_summary(root, run_id, document_type, title=title)
    atomic_json(Path(root) / USAGE_SUMMARY_FILENAME, summary)
    return summary
