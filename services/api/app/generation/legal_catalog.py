"""Task-independent catalog of the full WeKnora legal library.

The shared 编制依据 list is a curated display list: the model may omit standards
that are still valid library entries. Body chapters, however, only need the
cited law to exist in the legal library, so this module lists every document and
chunk in the legal KB and builds a complete “name + version” catalog. Both
reports reuse the same cached catalog.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from app.storage import atomic_json
from .legal_regions import detect_province
from .retrieval import LegalCatalog, _norm_for_match

logger = logging.getLogger(__name__)

CATALOG_VERSION = 'legal-library-catalog-v1'
_DEPRECATED_TITLE = re.compile(r'已废止|禁止引用|不要上传')
_BULLET_PREFIX = re.compile(r'^\s*(?:[-*•]|\d+[.、)])\s*')
_HEADING = re.compile(r'^\s*#')
_SKIP_LINE = re.compile(r'^(?:本文件|以下|数据截止|使用约束|注[:：]|>|\|)')
_DB_PROVINCE = {
    'DB11': '北京', 'DB12': '天津', 'DB13': '河北', 'DB14': '山西',
    'DB15': '内蒙古', 'DB21': '辽宁', 'DB22': '吉林', 'DB23': '黑龙江',
    'DB31': '上海', 'DB32': '江苏', 'DB33': '浙江', 'DB34': '安徽',
    'DB35': '福建', 'DB36': '江西', 'DB37': '山东', 'DB41': '河南',
    'DB42': '湖北', 'DB43': '湖南', 'DB44': '广东', 'DB45': '广西',
    'DB46': '海南', 'DB50': '重庆', 'DB51': '四川', 'DB52': '贵州',
    'DB53': '云南', 'DB54': '西藏', 'DB61': '陕西', 'DB62': '甘肃',
    'DB63': '青海', 'DB64': '宁夏', 'DB65': '新疆',
}


def _cache_key(settings) -> str:
    _, legal_ids = settings.knowledge_base_groups_for_stage(1)
    return hashlib.sha256(json.dumps({
        'version': CATALOG_VERSION,
        'knowledge_bases': sorted(str(kb) for kb in legal_ids),
        'legal_kb_version': getattr(settings, 'legal_kb_version', ''),
    }, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def cache_path(settings) -> Path:
    return Path(settings.data_dir) / 'legal-catalog' / f'{_cache_key(settings)}.json'


def load(settings):
    """读取当前法规库版本对应的全量目录；不存在或损坏返回 None。"""
    path = cache_path(settings)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get('items'), list):
        return None
    if data.get('cache_key') != _cache_key(settings):
        return None
    return data


def _items_from_text(text: str) -> list[str]:
    items = []
    for raw in str(text or '').splitlines():
        line = raw.strip()
        if not line or _HEADING.match(line) or _SKIP_LINE.match(line):
            continue
        # 分块偶尔把多个 bullet 连在一行；先按“- 《”切开。
        for part in re.split(r'\s+(?=-\s*《)', line):
            part = _BULLET_PREFIX.sub('', part.strip()).strip()
            if '《' not in part or '》' not in part:
                continue
            if part.startswith(('本文件', '以下', '数据截止', '使用约束')):
                continue
            items.append(part)
    return items


def _dedupe_items(items: list[str]) -> list[str]:
    if not items:
        return []
    catalog = LegalCatalog.from_items(items, include_all_titles=True)
    if not catalog.entries:
        return []
    # by_title 已按年份保留最新条目；用它作为全量目录的稳定顺序。
    return [entry.item for entry in catalog.by_title.values()]


def build(settings, client, *, force: bool = False):
    """列出法规库全部文档和分块，生成并缓存全量目录。"""
    cached = load(settings)
    if cached is not None and not force:
        return cached
    _, legal_ids = settings.knowledge_base_groups_for_stage(1)
    legal_ids = list(dict.fromkeys(str(kb) for kb in legal_ids))
    if not legal_ids:
        return cached

    raw_items, documents = [], []
    for kb_id in legal_ids:
        try:
            docs = client.list_knowledge(kb_id)
        except Exception as exc:  # noqa: BLE001 - catalog is an enhancement
            logger.warning('法规库文档列表不可用：%s', type(exc).__name__)
            continue
        for doc in docs:
            title = str(doc.get('title') or doc.get('file_name') or '')
            if _DEPRECATED_TITLE.search(title):
                continue
            knowledge_id = str(doc.get('id') or '').strip()
            if not knowledge_id:
                continue
            try:
                chunks = client.list_chunks(knowledge_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning('法规库文档分块不可用：%s', type(exc).__name__)
                continue
            chunks = sorted(
                chunks, key=lambda chunk: (
                    int(chunk.get('chunk_index') or 0),
                    int(chunk.get('seq_id') or 0)))
            text = '\n'.join(str(chunk.get('content') or '') for chunk in chunks)
            doc_items = _items_from_text(text)
            raw_items.extend(doc_items)
            documents.append({'id': knowledge_id, 'title': title,
                              'chunk_count': len(chunks), 'item_count': len(doc_items)})

    items = _dedupe_items(raw_items)
    data = {
        'version': CATALOG_VERSION,
        'cache_key': _cache_key(settings),
        'knowledge_base_ids': legal_ids,
        'documents': documents,
        'items': items,
        'generated_at': datetime.now(timezone.utc).isoformat(),
    }
    atomic_json(cache_path(settings), data)
    return data


def ensure(settings, client=None, *, force: bool = False):
    """优先读缓存；缺缓存且有 client 时构建。构建失败不阻断生成。"""
    cached = load(settings)
    if cached is not None and not force:
        return cached
    if client is None:
        return cached
    try:
        return build(settings, client, force=force)
    except Exception as exc:  # noqa: BLE001
        logger.warning('法规库全量目录构建失败：%s', type(exc).__name__)
        return cached


def items(data) -> list[str]:
    return [str(item) for item in (data or {}).get('items') or [] if str(item).strip()]


def catalog(data):
    values = items(data)
    if not values:
        return None
    return LegalCatalog.from_items(values, include_all_titles=True)


def _item_province(item: str) -> str:
    province = detect_province(item)
    if province:
        return province
    match = re.search(r'\bDB\s*(\d{2})', str(item or ''), re.I)
    return _DB_PROVINCE.get('DB' + match.group(1), '') if match else ''


def filter_items(values: list[str], province: str) -> list[str]:
    """保留全国性条目和企业所在省份的地方条目。"""
    province = str(province or '').strip()
    if not province:
        return list(values)
    result = []
    for item in values:
        where = _item_province(item)
        if where and where != province:
            continue
        result.append(item)
    return result


def reference_text(values: list[str], province: str, max_chars: int = 8000) -> str:
    header = [
        '【法律法规标准引用约束】',
        '本章正文引用法律、法规、规章、标准时，只能使用下列 WeKnora 法规库中的现行条目；'
        '名称、编号、年份必须与法规库逐字一致：',
    ]
    footer = [
        '清单外名称不得出现；确需引用时用“国家有关法律法规”“相关标准”等泛称。',
    ]
    lines = list(header)
    for item in filter_items(values, province):
        line = f'- {item}'
        if len('\n'.join(lines + [line] + footer)) > max_chars:
            lines.append('- （其余条目见法规库）')
            break
        lines.append(line)
    lines.extend(footer)
    return '\n'.join(lines)


__all__ = [
    'CATALOG_VERSION', 'build', 'cache_path', 'catalog', 'ensure',
    'filter_items', 'items', 'load', 'reference_text',
]
