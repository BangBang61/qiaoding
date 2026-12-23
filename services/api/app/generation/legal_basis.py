"""Shared 编制依据 list, generated once and reused verbatim by both reports.

Which section consumes the list, and whether a report produces it from its own
chapter or builds it on the spot, is declared per document type in
``shared_artifacts`` — not branched here. Whichever report runs first wins; the
other one reuses the cached artifact. The artifact is stored per enterprise
task at ``data/enterprise-facts/<task_id>/legal-basis.json``; the cache key
includes requirements, knowledge bases, agent and retrieval context, so any
change rebuilds it.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from app.storage import atomic_json
from .legal_regions import detect_province, province_regulation_issue
from .retrieval import (
    LegalCatalog, _legal_source_issue, legal_names, retrieve, retrieval_prompt)
from .stages import get_stage, load_requirements

logger = logging.getLogger(__name__)

PROMPT_VERSION = 'legal-basis-v3'
ARTIFACT = 'legal-basis.json'

# 共用产物按“分组 + 条目”存储，渲染时再套用各文档自己的编号：
# 应急预案 1.2 生成 1.2.1/1.2.2，风险评估 2.2 生成 2.2.1/2.2.2。
GROUP_LAWS = '国家、地方有关法律、法规、规章'
GROUP_STANDARDS = '标准、规范、规程'
_CATCH_ALL = '其他相关'

_KB_MARKER = re.compile(r'[\[〔【]KB[^\]〕】\s]+[\]〕】]')
_META_LINE = re.compile(r'^\s*(?:参考来源|参考文献|参考资料来源|资料来源)')
_DECLINED = re.compile(r'^\s*〔参考资料未采用〕')
_TITLE_LINE = re.compile(r'^\s*(?:〔[^〕]+〕\s*)?(?:#{1,6}\s*)?\d+\.2\s*编制依据\s*$')
_BULLET = re.compile(r'^\s*[-*•]\s+')
_ITEM_NUMBER = re.compile(r'^\s*(?:\d+[）)\.、]\s*|[-*•]\s*)')
_STANDARD_CODE = re.compile(r'^[A-Z]{2,5}\d*(?:/T)?\s*\d')
# 标准条目也可能写成“《标准名称》（HJ 941—2018）”，编号不在行首；
# 归类时同样必须识别为标准，否则会被塞进法规小节。
_STANDARD_CODE_ANY = re.compile(
    r'(?:^|[（(【\[])\s*[A-Z]{2,5}\d*(?:/T)?\s*\d')
# 编制的分组小标题由模型决定：支持 1.2.1、一、、（一） 等常见写法，
# 也兼容加粗和 Markdown 井号；注入共用条目时保留模型原样写的标题。
_SUB_HEADING = re.compile(
    r'^\s*(?:〔[^〕]+〕\s*)?(?:\*\*)?(?:#{1,6}\s*)?'
    r'(?P<number>\d+\.\d+\.\d+[、.．]?|[一二三四五六七八九十]+、'
    r'|[（(][一二三四五六七八九十]+[）)])\s*(?P<title>.+?)\s*$')

# 生成链路沿用应急预案阶段 01 的「编制依据」要求片段：
# 1.2 条目规则 + 「法律条规检索结果输出格式」整段。
_FORMAT_HEADING = '## 法律条规检索结果输出格式'

_BASIS_HEADING = re.compile(
    r'^(?P<indent>\s*)(?P<tag>〔(?:章标题|节标题|小节标题)〕\s*)?'
    r'(?P<hashes>#{1,6}\s*)?(?P<number>\d+\.2)\s*编制依据.*$')
_SECTION_HEADING = re.compile(
    r'^\s*(?:〔(?:章标题|节标题|小节标题|板块标题)〕|#{1,6}\s+\S'
    r'|第[一二三四五六七八九十\d]+章|\d+\.\d+(?:\.\d+)*\s+\S)')
_NUMBERED_HEADING = re.compile(
    r'^\s*(?:〔[^〕]+〕\s*)?(?:#{1,6}\s*)?(?P<number>\d+(?:\.\d+)+)')
_CHAPTER_HEADING = re.compile(
    r'^\s*(?:〔章标题〕\s*)?第(?P<number>[一二三四五六七八九十\d]+)章')
_CHINESE_NUMBERS = {'一': 1, '二': 2, '三': 3, '四': 4, '五': 5,
                    '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
_HEADING_TAG = re.compile(
    r'^\s*(?:〔(?:章标题|节标题|小节标题|板块标题)〕|#{1,6}\s+\S)')


def _subheading_title(line: str) -> str | None:
    """返回模型写的小标题文字（去掉编号、标签和加粗），不是小标题则返回 None。"""
    match = _SUB_HEADING.match(str(line or ''))
    if not match:
        return None
    title = match.group('title').strip().strip('*').strip()
    return title or None


def _title_key(value: str) -> str:
    """小标题匹配键：忽略空白、标点和书名号差异。"""
    return re.sub(r'[\s　、，,。.．:：;；()（）《》]+', '', str(value or ''))


def _title_kind(value: str) -> str | None:
    """小标题类别：标准类与法规类。标题被改写时按类别对应，避免错位。"""
    text = str(value or '')
    # 法规词优先：「法律、法规、规章及规范性文件」含「规范」，不能据此判成标准类。
    if re.search(r'法律|法规|规章|条例|规范性文件', text):
        return 'law'
    if re.search(r'标准|规范|规程|导则|指南', text):
        return 'standard'
    if re.search(r'规定|办法|制度|文件', text):
        return 'law'
    return None


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False)


def _hash(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _province_text(pack) -> str:
    """收集有界的地址线索，用于识别企业所在省级行政区。"""
    parts = [str(pack.get('enterprise_name') or ''), str(pack.get('scope_note') or '')]
    for entry in (pack.get('entities') or [])[:300]:
        if isinstance(entry, dict) and entry.get('name'):
            parts.append(str(entry['name']))
    modules = (pack.get('writing_materials') or {}).get('modules') or []
    for module in modules[:20]:
        for fact in (module.get('facts') or [])[:80]:
            if isinstance(fact, dict):
                value = fact.get('value') or fact.get('raw')
                if value:
                    parts.append(str(value))
    return '\n'.join(parts)


def context_from_pack(pack) -> dict:
    """与 prepare_plan 使用同一份企业上下文，保证检索与缓存键一致。"""
    if not pack:
        return {}
    context = {'entities': pack.get('entities', []), 'materials': [
        {'name': entry['name']} for entry in pack.get('entities', [])
        if entry.get('entity_type') == 'materials' and entry.get('name')]}
    context.update({key: pack[key] for key in ('industry', 'risk_types') if key in pack})
    province = ''
    try:
        from app.company_location import admin_from_pack
        admin = admin_from_pack(pack, allow_network=False) or {}
        province = detect_province(admin.get('province') or '')
    except Exception:
        province = ''
    if not province:
        province = detect_province(_province_text(pack))
    if province:
        context['province'] = province
    return context


def _context_key(enterprise_context) -> list[str]:
    context = enterprise_context or {}
    terms = []
    for key in ('industry', 'materials', 'risk_types'):
        values = context.get(key, [])
        for value in values if isinstance(values, list) else [values]:
            term = value.get('name') if isinstance(value, dict) else value
            if isinstance(term, str) and term.strip():
                terms.append(f'{key}:{term.strip()[:100]}')
    province = context.get('province')
    if isinstance(province, str) and province.strip():
        terms.append(f'province:{province.strip()[:40]}')
    return sorted(set(terms))


def _cache_path(settings, task_id) -> Path:
    return Path(settings.data_dir) / 'enterprise-facts' / str(task_id) / ARTIFACT


def cache_key(settings, enterprise_context=None) -> str:
    # 编制依据只取法律法规标准库；不再把案例库纳入缓存键，旧缓存随之失效。
    _, legal_ids = settings.knowledge_base_groups_for_stage(1)
    return _hash({
        'prompt': PROMPT_VERSION,
        'requirements': load_requirements(get_stage(1, 'emergency_plan')),
        'legal_kb': list(legal_ids),
        # 法规库文档在同一 KB 内被替换时 ID 不变，需要显式版本号让缓存失效。
        'legal_kb_version': getattr(settings, 'legal_kb_version', ''),
        'context': _context_key(enterprise_context),
        'agent': settings.agent_id_for_document('emergency_plan'),
    })


def load(settings, task_id):
    try:
        data = json.loads(_cache_path(settings, task_id).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get('text'), str) else None


def current(settings, task_id, *, enterprise_context=None):
    """仅在缓存与当前配置一致时返回产物，否则视为不可用。"""
    data = load(settings, task_id)
    if not data or data.get('cache_key') != cache_key(settings, enterprise_context):
        return None
    province = str((enterprise_context or {}).get('province') or '')
    if province_regulation_issue(_items_text(data), province):
        return None
    return data


def _basis_requirements(text: str) -> str:
    """只取需求文档里的 1.2 条目规则和格式说明，避免喂入整章无关内容。"""
    picked = []
    in_format = False
    for line in str(text or '').splitlines():
        stripped = line.strip()
        if re.match(r'^-?\s*1\.2\s*编制依据', stripped):
            picked.append(stripped.lstrip('- ').strip())
        if stripped.startswith(_FORMAT_HEADING):
            in_format = True
            continue
        if in_format:
            if stripped.startswith('## '):
                break
            if stripped:
                picked.append(stripped.lstrip('- ').strip())
    return '\n'.join(dict.fromkeys(picked))


def _sanitize(text: str) -> str:
    lines = []
    for line in str(text or '').splitlines():
        stripped = line.strip()
        if _META_LINE.match(stripped):
            # 参考来源在末尾，其后的编号清单不属于编制依据。
            break
        if not stripped or _DECLINED.match(stripped):
            continue
        if _TITLE_LINE.match(stripped):
            continue
        cleaned = _BULLET.sub('', line)
        cleaned = _KB_MARKER.sub('', cleaned)
        cleaned = re.sub(r'^\s*〔[^〕]+〕\s*', '', cleaned)
        cleaned = re.sub(r'^\s*#{1,6}\s*', '', cleaned).rstrip()
        if cleaned:
            lines.append(cleaned)
    return '\n'.join(lines).strip()


def _clean_item(line: str) -> str:
    """去掉项目符号、条目序号、引用标记和标题标签，返回纯条目文本。"""
    cleaned = _BULLET.sub('', line)
    cleaned = _KB_MARKER.sub('', cleaned)
    cleaned = re.sub(r'^\s*〔[^〕]+〕\s*', '', cleaned)
    cleaned = re.sub(r'^\s*#{1,6}\s*', '', cleaned)
    cleaned = _ITEM_NUMBER.sub('', cleaned)
    return cleaned.strip()


def _is_standard(text: str) -> bool:
    """标准条目：编号在行首（HJ 941—2018《…》）或在括号内（《…》（HJ 941—2018））。"""
    return bool(_STANDARD_CODE.match(text) or _STANDARD_CODE_ANY.search(text))


def _is_item(text: str) -> bool:
    """只接受法规/标准条目，挡掉模型输出的“综合应急预案”“1 总则”等前言。"""
    return ('《' in text or _is_standard(text)
            or text.startswith(_CATCH_ALL))


def parse_items(text: str) -> list[str]:
    """从模型回答或章节正文中提取法规条目，保持顺序并去重。"""
    items: list[str] = []
    seen: set[str] = set()
    for line in str(text or '').splitlines():
        stripped = line.strip()
        if _META_LINE.match(stripped):
            break
        if not stripped or _DECLINED.match(stripped) or _TITLE_LINE.match(stripped):
            continue
        cleaned = _clean_item(line)
        if not cleaned or not _is_item(cleaned) or cleaned in seen:
            continue
        seen.add(cleaned)
        items.append(cleaned)
    return items


def group_items(items: list[str]) -> list[dict]:
    """按内容把条目归入法规/标准两组，兜底条目附在最后一组末尾。"""
    laws: list[str] = []
    standards: list[str] = []
    catch_all: list[str] = []
    for item in items:
        if item.startswith(_CATCH_ALL):
            catch_all.append(item)
        elif _is_standard(item):
            standards.append(item)
        else:
            laws.append(item)
    groups: list[dict] = []
    if laws:
        groups.append({'title': GROUP_LAWS, 'items': laws})
    if standards:
        groups.append({'title': GROUP_STANDARDS, 'items': standards})
    if catch_all:
        if not groups:
            groups.append({'title': GROUP_LAWS, 'items': catch_all})
        else:
            groups[-1]['items'].extend(catch_all)
    return groups


def _normalize_groups(groups: list[dict]) -> list[dict]:
    """兜底条目统一移到最后一组末尾，保证它始终是“末条”。"""
    tail: list[str] = []
    normalized: list[dict] = []
    for group in groups:
        items = []
        for item in group.get('items') or []:
            (tail if str(item).startswith(_CATCH_ALL) else items).append(str(item))
        if items:
            normalized.append({'title': str(group.get('title') or ''), 'items': items})
    if tail:
        if normalized:
            normalized[-1]['items'].extend(tail)
        else:
            normalized.append({'title': GROUP_LAWS, 'items': tail})
    return normalized


def groups_from_text(text: str) -> list[dict]:
    """优先按正文里的 1.2.1/一、 等小标题分组；没有小标题时按内容归类。"""
    groups: list[dict] = []
    current = None
    for line in str(text or '').splitlines():
        title = _subheading_title(line)
        if title:
            current = {'title': title, 'items': []}
            groups.append(current)
            continue
        cleaned = _clean_item(line)
        if cleaned and _is_item(cleaned) and current is not None:
            current['items'].append(cleaned)
    cleaned_groups = []
    for group in groups:
        items = list(dict.fromkeys(group['items']))
        if items:
            cleaned_groups.append({'title': group['title'], 'items': items})
    if cleaned_groups:
        return _normalize_groups(cleaned_groups)
    return _normalize_groups(group_items(parse_items(text)))


def groups_of(data) -> list[dict]:
    """读取产物中的分组；兼容只有 text 的旧缓存。"""
    groups = data.get('groups') if isinstance(data, dict) else None
    if isinstance(groups, list):
        cleaned = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            title = str(group.get('title') or '').strip()
            items = [str(item).strip() for item in (group.get('items') or [])
                     if str(item).strip()]
            if title and items:
                cleaned.append({'title': title, 'items': items})
        if cleaned:
            return _normalize_groups(cleaned)
    return groups_from_text((data or {}).get('text', ''))


def _items_text(data) -> str:
    groups = groups_of(data)
    if groups:
        return '\n'.join(item for group in groups for item in group['items'])
    return str((data or {}).get('text') or '')


def render_groups(groups: list[dict], number: str) -> str:
    """按文档小节号渲染分组标题；每个分组内的条目重新从 1）开始编号。"""
    lines: list[str] = []
    for index, group in enumerate(groups, 1):
        lines.append(f'〔小节标题〕{number}.{index} {group["title"]}')
        for counter, item in enumerate(group['items'], 1):
            lines.append(f'{counter}）{item}')
    return '\n'.join(lines)


def section_text(data, number: str) -> str:
    """返回可直接替换进指定小节的文本；number 如 1.2 / 2.2。"""
    groups = groups_of(data)
    if groups and number:
        return render_groups(groups, number)
    return str((data or {}).get('text') or '')


def _build_query(requirements: str, audit: dict) -> str:
    return '\n'.join([
        '请只撰写《突发环境事件应急预案》第一章 1.2「编制依据」的条目列表。',
        '只输出条目本身，每行一条；不要输出标题、开场白、说明、参考文献或“参考来源”。',
        '',
        '【编制依据要求】',
        _basis_requirements(requirements),
        '',
        retrieval_prompt(audit),
    ])


def build(settings, task_id, client, *, enterprise_context=None):
    """按应急预案链路生成一次编制依据；失败返回 None，由调用方回退。"""
    agent_id = settings.agent_id_for_document('emergency_plan')
    _, legal_ids = settings.knowledge_base_groups_for_stage(1)
    legal_ids = list(legal_ids)
    if not agent_id or not legal_ids:
        return None
    stage = get_stage(1, 'emergency_plan')
    requirements = load_requirements(stage)
    # 编制依据只检索法律法规标准库，避免案例库中的其他企业预案被抄入。
    audit = retrieve(client, stage, '', [],
                     enterprise_context=enterprise_context, legal_kb_ids=legal_ids)
    if not audit.get('has_legal_sources'):
        return None
    province = str((enterprise_context or {}).get('province') or '')
    query = _build_query(requirements, audit)
    if province:
        query += (f'\n【地域约束】企业位于{province}；只引用全国性法律法规和'
                  f'{province}的地方性法规，不得引用其他省、自治区、直辖市的地方性法规。')
    text = ''
    items: list[str] = []
    for attempt in range(2):
        session = client.create_session(title='阶段01 编制依据（共用）')
        # 法规检索已在上方 retrieve() 用短 query 完成并注入提示词；
        # agent-chat 不重复触发 WeKnora 内部检索。
        result = client.agent_chat(session, query, agent_id, [])
        # 校验用原始回答（保留 [KB] 引用），落盘前再清掉编号与说明行。
        items = parse_items(result.answer)
        candidate = '\n'.join(items)
        issue = (_legal_source_issue(result.answer, audit)
                 or province_regulation_issue(candidate, province))
        if issue is None and legal_names(candidate):
            text = candidate
            break
        query += '\n【校验退回】' + (issue or '未输出法规条目') + '。只输出条目列表，每行一条。'
    groups = group_items(items) if text else []
    if not text or not groups:
        return None
    data = {
        'version': PROMPT_VERSION,
        'cache_key': cache_key(settings, enterprise_context),
        'task_id': str(task_id),
        'text': text,
        'groups': groups,
        'source': 'legal_basis_build',
        'query': audit.get('query'),
        'legal_query': audit.get('legal_query'),
        'knowledge_base_ids': audit.get('knowledge_base_ids'),
        'hits': [{key: hit.get(key) for key in
                  ('citation_id', 'id', 'chunk_id', 'knowledge_title', 'source_group')}
                 for hit in audit.get('hits', [])],
        'generated_at': datetime.now(timezone.utc).isoformat(),
    }
    atomic_json(_cache_path(settings, task_id), data)
    return data


def build_or_load(settings, task_id, client, *, enterprise_context=None):
    cached = current(settings, task_id, enterprise_context=enterprise_context)
    if cached:
        return cached
    return build(settings, task_id, client, enterprise_context=enterprise_context)


def section_for(document_type: str, number: int) -> str:
    """Return the section number that consumes 编制依据 in this report.

    The mapping lives in ``shared_artifacts`` so adding a report type does not
    add another branch here.
    """
    from .shared_artifacts import legal_basis_policy
    policy = legal_basis_policy(document_type)
    return policy.section if policy is not None and policy.stage == int(number) else ''


def prepare_shared(settings, task_id, client, pack, policy):
    """Resolve the shared 编制依据 text for one document policy.

    The policy — not ``document_type`` — decides where the text goes and who
    produces it. Returns ``(text, context, capture_after_chapter, build_failed)``:
    when ``capture_after_chapter`` is true the caller writes the producing
    chapter first and then calls :func:`capture_from_chapter`.
    """
    if policy is None or task_id is None or pack is None:
        return '', {}, False, False
    context = context_from_pack(pack)
    cached = current(settings, str(task_id), enterprise_context=context)
    if cached is not None and (policy.accept_sources is None
                               or cached.get('source') in policy.accept_sources):
        return section_text(cached, policy.section), context, False, False
    if policy.producer == 'build':
        try:
            basis = build_or_load(settings, str(task_id), client,
                                  enterprise_context=context)
        except Exception as exc:  # noqa: BLE001 - shared artifact must not block the report
            logger.warning('编制依据共用产物不可用：%s', type(exc).__name__)
            basis = None
        return (section_text(basis, policy.section) if basis else ''), context, False, basis is None
    # This report produces the artifact from its own chapter; wait for it.
    return '', context, True, False


def text_for(settings, task_id, document_type, number, pack) -> str:
    """只读缓存：续跑/单章重写时保持与首次生成相同的编制依据。"""
    section = section_for(document_type, number)
    if not section or not task_id:
        return ''
    data = current(settings, task_id, enterprise_context=context_from_pack(pack))
    return section_text(data, section) if data else ''


def catalog_for(settings, task_id, *, enterprise_context=None, require_current=True):
    """返回（编制依据版本目录, 条目列表）。

    ``require_current`` 为真时只接受缓存键与当前配置一致的产物；生成链路使用
    该模式，避免法规库已更新却仍按旧清单约束正文。导出旧运行时允许直接读取
    任务级产物，作为最后的版本兜底。
    """
    if not task_id:
        return None, []
    key = str(task_id)
    try:
        data = (current(settings, key, enterprise_context=enterprise_context)
                if require_current else load(settings, key))
        if not data:
            return None, []
        items = [str(item) for group in groups_of(data)
                 for item in group.get('items') or [] if str(item).strip()]
        if not items:
            return None, []
        catalog = LegalCatalog.from_items(items)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        # 版本目录只是增强约束；产物损坏时不能阻断章节/导出。
        logger.warning('编制依据版本目录不可用：%s', type(exc).__name__)
        return None, []
    if not catalog.entries:
        return None, []
    return catalog, items


def export_catalog_for(settings, task_id):
    """导出路径专用：直接读取任务级编制依据，不要求当前上下文缓存键。"""
    return catalog_for(settings, task_id, require_current=False)


def render_reference(items, max_chars: int = 6000) -> str:
    """把编制依据条目渲染成正文写作的“名称 + 版本”约束块。"""
    header = [
        '【法律法规标准版本约束】',
        '本章正文引用法律、法规、规章、标准时，只能使用下列编制依据清单（来自法规库）'
        '中的名称和版本；名称、编号、年份必须逐字一致：',
    ]
    footer = [
        '不得使用记忆中的旧版本、旧编号。清单外的法律、法规、规章和标准名称不得出现；'
        '确需引用时用“国家有关法律法规”“相关标准”等泛称。',
    ]
    lines = list(header)
    for item in items or []:
        line = f'- {str(item).strip()}'
        if len('\n'.join(lines + [line] + footer)) > max_chars:
            lines.append('- （其余条目见本章编制依据清单）')
            break
        lines.append(line)
    lines.extend(footer)
    return '\n'.join(lines)


def reference_for(settings, task_id, *, enterprise_context=None,
                  max_chars: int = 6000):
    """返回（正文约束文本, 版本目录）；没有可用编制依据时返回空。"""
    catalog, items = catalog_for(settings, task_id,
                                 enterprise_context=enterprise_context)
    if catalog is None:
        return '', None
    return render_reference(items, max_chars=max_chars), catalog


def _compare(number: str, target: tuple[int, ...]) -> bool:
    """标题编号是否严格位于 target 之后（用于找不到 2.2 时定位插入点）。"""
    current = tuple(int(part) for part in number.split('.') if part.isdigit())
    return bool(current) and current > target


def _chapter_number(line: str) -> int | None:
    match = _CHAPTER_HEADING.match(line)
    if not match:
        return None
    value = match.group('number')
    if value.isdigit():
        return int(value)
    if value == '十':
        return 10
    if value.startswith('十'):
        return 10 + _CHINESE_NUMBERS.get(value[1:], 0)
    if value.endswith('十'):
        return _CHINESE_NUMBERS.get(value[0], 0) * 10
    if '十' in value:
        head, _, tail = value.partition('十')
        return _CHINESE_NUMBERS.get(head, 0) * 10 + _CHINESE_NUMBERS.get(tail, 0)
    return _CHINESE_NUMBERS.get(value)


def _merge_basis_body(existing: list[str], replacement: list[str], number: str) -> list[str]:
    """把共用条目并入本节，保留模型自己写的小标题。

    - 模型写了小标题：保留原小标题行，只替换对应分组的条目；多出的共用分组
      追加为新小标题，模型独有的分组原样保留。
    - 模型没写小标题：只替换条目，不凭共用产物强加小标题。
    """
    groups = groups_from_text('\n'.join(replacement))
    if not groups:
        return list(replacement)
    counter = [0]

    def numbered(items):
        result = []
        for item in items:
            counter[0] += 1
            result.append(f'{counter[0]}）{item}')
        return result

    def retained(items):
        """保留模型独有的条目：去掉内部引用标记，并按当前计数器续编，避免重号。"""
        output = []
        for line in items:
            cleaned = _KB_MARKER.sub('', str(line)).rstrip()
            text = _clean_item(cleaned)
            if text and _is_item(text):
                counter[0] += 1
                output.append(f'{counter[0]}）{text}')
            elif cleaned:
                output.append(cleaned)
        return output

    indexes = [(index, title) for index, line in enumerate(existing)
               if (title := _subheading_title(line))]
    if not indexes:
        result = []
        for group in groups:
            counter[0] = 0
            result.extend(numbered(group['items']))
        return result
    preamble = list(existing[:indexes[0][0]])
    blocks = []
    for position, (index, title) in enumerate(indexes):
        block_end = indexes[position + 1][0] if position + 1 < len(indexes) else len(existing)
        blocks.append({'line': existing[index], 'title': title,
                       'items': list(existing[index + 1:block_end])})
    used: set[int] = set()
    result = list(preamble)
    section_count = 0
    for position, block in enumerate(blocks):
        # 每个小节重新从 1）开始编号，避免 1.2.2 接着 1.2.1 的 31）继续。
        counter[0] = 0
        match = next((index for index, group in enumerate(groups)
                      if index not in used
                      and _title_key(group['title']) == _title_key(block['title'])), None)
        kind = _title_kind(block['title'])
        if match is None and kind:
            # 标题被模型改写时先按“标准类/法规类”对应，避免把标准放进法规小节。
            match = next((index for index, group in enumerate(groups)
                          if index not in used and _title_kind(group['title']) == kind), None)
        if match is None and position < len(groups) and position not in used:
            group_kind = _title_kind(groups[position]['title'])
            if not kind or not group_kind or kind == group_kind:
                match = position
        if (match is None and kind
                and any(_title_kind(groups[index]['title']) == kind for index in used)):
            # 同类分组已填入前面的小节，模型多写的重复小节不再保留，
            # 避免编制依据出现两个标准小节或两个法规小节。
            continue
        result.append(block['line'])
        section_count += 1
        if match is None:
            result.extend(retained(block['items']))
            continue
        used.add(match)
        result.extend(numbered(groups[match]['items']))
    for index, group in enumerate(groups):
        if index in used:
            continue
        section_count += 1
        counter[0] = 0
        result.append(f'〔小节标题〕{number}.{section_count} {group["title"]}')
        result.extend(numbered(group['items']))
    return result


def replace_section(markdown: str, number: str, body: str) -> str:
    """用共用条目替换指定小节正文；找不到小节时按编号顺序插入。

    保留原标题行，只替换标题到下一个章/节标题之间的内容；模型写的小标题
    （1.2.1、一、、（一） 等）不会被共用条目的固定分组覆盖。
    """
    text = str(markdown or '')
    replacement = body.strip().splitlines() if body.strip() else []
    if not replacement:
        return text
    lines = text.splitlines()
    start, end = _section_bounds(lines, number)
    if start is None:
        target = tuple(int(part) for part in number.split('.'))
        insert_at = len(lines)
        for index, line in enumerate(lines):
            numbered = _NUMBERED_HEADING.match(line)
            if numbered and _compare(numbered.group('number'), target):
                insert_at = index
                break
            chapter = _chapter_number(line)
            if chapter is not None and chapter > target[0]:
                insert_at = index
                break
        heading = f'〔节标题〕{number} 编制依据'
        return '\n'.join(lines[:insert_at] + [heading] + replacement + lines[insert_at:])
    # 保留模型原标题行和标题层级；只有无标签的裸标题才补上节标题标签，
    # 保证后续校验与 Word 渲染仍能识别本节边界。
    heading = lines[start].rstrip()
    if not _HEADING_TAG.match(heading):
        heading = f'〔节标题〕{number} 编制依据'
    merged = _merge_basis_body(lines[start + 1:end], replacement, number)
    return '\n'.join(lines[:start] + [heading] + merged + lines[end:])


def _section_bounds(lines: list[str], number: str):
    """返回（标题行下标, 正文结束下标）；找不到返回 (None, None)。"""
    start = None
    for index, line in enumerate(lines):
        match = _BASIS_HEADING.match(line)
        if match and match.group('number') == number:
            start = index
            break
    if start is None:
        return None, None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        # 1.2.1、一、、（一） 等都是本节的模型小标题，不是下一节边界。
        if _subheading_title(lines[index]):
            continue
        if not _SECTION_HEADING.match(lines[index]):
            continue
        numbered = _NUMBERED_HEADING.match(lines[index])
        if numbered and numbered.group('number').startswith(number + '.'):
            continue
        end = index
        break
    return start, end


def extract_section(markdown: str, number: str) -> str:
    """取出指定小节正文（不含标题），用于采纳应急预案第一章的 1.2 输出。"""
    lines = str(markdown or '').splitlines()
    start, end = _section_bounds(lines, number)
    if start is None:
        return ''
    return '\n'.join(lines[start + 1:end]).strip()


def store(settings, task_id, text, *, enterprise_context=None):
    """把已校验的章节 1.2 正文清洗后写成任务级共用产物，不再额外调用模型。

    共用产物固定为法规、标准两组：模型多写的小节在合并时会被丢弃或归并，
    不能带进 1.2/2.2 造成重复小节。
    """
    items = list(dict.fromkeys(
        item for group in groups_from_text(text) for item in group['items']))
    groups = group_items(items)
    candidate = '\n'.join(items)
    if not candidate or not legal_names(candidate):
        return None
    province = str((enterprise_context or {}).get('province') or '')
    province_issue = province_regulation_issue(candidate, province)
    if province_issue:
        logger.warning('编制依据未写入共用产物：%s', province_issue)
        return None
    data = {
        'version': PROMPT_VERSION,
        'cache_key': cache_key(settings, enterprise_context),
        'task_id': str(task_id),
        'text': candidate,
        'groups': groups,
        'source': 'emergency_plan_chapter',
        'generated_at': datetime.now(timezone.utc).isoformat(),
    }
    atomic_json(_cache_path(settings, task_id), data)
    return data


def capture_from_chapter(settings, task_id, chapter_text, *, enterprise_context=None,
                         section='1.2'):
    """采纳某章正文里的编制依据小节：存储并返回（产物, 替换后的章节）。

    ``section`` comes from the document's :class:`LegalBasisPolicy`; it defaults
    to the emergency-plan 1.2 for backward compatibility.
    """
    stored = store(settings, task_id, extract_section(chapter_text, section),
                   enterprise_context=enterprise_context)
    if not stored:
        return None, str(chapter_text or '')
    return stored, replace_section(chapter_text, section,
                                   section_text(stored, section))


__all__ = [
    'ARTIFACT', 'PROMPT_VERSION', 'build', 'build_or_load', 'cache_key',
    'capture_from_chapter', 'catalog_for', 'context_from_pack', 'current',
    'export_catalog_for', 'extract_section', 'group_items', 'groups_from_text',
    'groups_of', 'load', 'parse_items', 'prepare_shared', 'reference_for',
    'render_groups', 'render_reference', 'replace_section', 'section_for',
    'section_text', 'store', 'text_for',
]
