"""DeepSeek 联网检索同类企业突发环境事件，供风险评估第 4 章 4.1.1 使用。

只把行业、产品/原料类别、风险类型和行政区划发到搜索端，不发送企业名称、
数量、联系人等内部信息。返回的案例必须带本次搜索 citations 中的来源 URL；
没有可靠来源的条目直接丢弃，并标记为待核实资料，不当作已确认事实。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from app.enterprise_facts.web_search import SearchSettings, extract_json, search_deepseek
from app.storage import atomic_json

PROMPT_VERSION = 'historical-cases-v3'
ARTIFACT = 'historical-cases.json'
DEFAULT_MAX_CASES = 2
DEFAULT_YEARS = 10

_FIELD_LIMITS = {
    'date': 30, 'enterprise_type': 60, 'location': 60,
    'incident_type': 100, 'substances': 120, 'consequences': 300,
    'narrative': 500, 'source_title': 100, 'source_url': 600,
}
_FIELDS = tuple(_FIELD_LIMITS)
_PROMPT = """你是突发环境事件案例检索助手。请联网检索与以下企业类型相似的同类企业，近{years}年发生的突发环境事件真实案例，最多{max_cases}条。
检索背景（只使用公开类别，不包含目标企业名称）：
- 地区：{location}
- 行业：{industry}
- 主要产品/原料类别：{products}
- 主要风险类型：{risk_types}

要求：
1. 只选与上述行业、工艺、物料或事故类型相似的企业的真实案例，不要选目标企业本身。
2. 每条案例在 narrative 字段写一段约350-400字的中文描述，控制在320-450字，包含：发生时间、企业或设施类型、地点、事故经过与诱因、涉及物质、污染迁移途径、环境后果、应急处置及控制效果。不要写具体伤亡或处罚数字，不确定的留空。
3. 另给出结构化字段：发生时间（年月，无法确定则空）、企业类型（可匿名）、地点（省/市/县）、事故类型或诱因、涉及物质、后果或环境影响、来源标题或发布机构、来源URL。
4. 来源优先政府通报、生态环境/应急管理部门、法院裁判或权威新闻；无法核实的不要输出。
5. 不确定的字段留空，不要编造日期、企业名称、伤亡、处罚或调查结论。
6. 只输出JSON：{{"cases":[{{"narrative":"","date":"","enterprise_type":"","location":"","incident_type":"","substances":"","consequences":"","source_title":"","source_url":""}}]}}，不要代码块或解释。"""


def _clean(value, limit: int) -> str:
    text = re.sub(r'<[^>]+>', '', str(value or ''))
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:limit]


def _url_key(url: str) -> str:
    try:
        parsed = urlparse(str(url or '').strip())
    except ValueError:
        return ''
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname:
        return ''
    path = parsed.path.rstrip('/')
    return f'{parsed.scheme}://{parsed.netloc.lower()}{path}'


def _domain(url: str) -> str:
    try:
        return (urlparse(url).hostname or '').removeprefix('www.')
    except ValueError:
        return ''


def _context(pack: dict, context: dict | None = None) -> dict | None:
    from .external_contacts import _location

    context = context or {}
    location = str(context.get('location') or '').strip() or (_location(pack) or '')
    industry = str(context.get('industry') or pack.get('industry') or '').strip()
    risk_types = context.get('risk_types') or pack.get('risk_types') or []
    if isinstance(risk_types, str):
        risk_types = [risk_types]
    entities = context.get('entities') or pack.get('entities') or []
    products = []
    for entity in entities:
        if not isinstance(entity, dict) or entity.get('entity_type') not in {'products', 'materials'}:
            continue
        name = str(entity.get('name') or '').strip()
        if name and name not in products:
            products.append(name[:40])
    if not industry and not products:
        return None
    return {
        'task_id': str(pack.get('task_id') or ''),
        'location': location or '全国',
        'industry': industry[:80],
        'products': products[:8],
        'risk_types': [str(value)[:40] for value in risk_types[:8] if str(value).strip()],
    }


def _signature(context: dict, max_cases: int, years: int) -> str:
    payload = json.dumps({'version': PROMPT_VERSION, 'context': context,
                          'max_cases': max_cases, 'years': years},
                         ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:16]


def _cache_path(cache_dir: Path, signature: str) -> Path:
    return cache_dir / f'historical-cases-{signature}.json'


def _load_cache(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _valid_cases(payload: dict, citations: list[str], max_cases: int) -> tuple[list[dict], int]:
    allowed = {key for key in (_url_key(url) for url in citations) if key}
    cases, seen, rejected = [], set(), 0
    for raw in (payload.get('cases') if isinstance(payload, dict) else None) or []:
        if not isinstance(raw, dict):
            rejected += 1
            continue
        source_url = _clean(raw.get('source_url'), _FIELD_LIMITS['source_url'])
        if not source_url or _url_key(source_url) not in allowed:
            rejected += 1
            continue
        values = {key: _clean(raw.get(key), _FIELD_LIMITS[key]) for key in _FIELDS}
        values['source_url'] = source_url
        if not (values['narrative'] or values['date']
                or values['incident_type'] or values['consequences']):
            rejected += 1
            continue
        marker = (_url_key(source_url), values['date'], values['enterprise_type'], values['location'])
        if marker in seen:
            rejected += 1
            continue
        seen.add(marker)
        values['source_domain'] = _domain(source_url)
        cases.append(values)
        if len(cases) >= max_cases:
            break
    return cases, rejected


def search_historical_cases(pack: dict, settings: SearchSettings | None = None, *,
                            cache_dir: str | Path | None = None,
                            context: dict | None = None,
                            max_cases: int | None = None,
                            years: int | None = None) -> dict:
    """One cached DeepSeek search. Failure returns an empty result, never raises."""
    try:
        max_cases = max(1, min(10, int(max_cases or os.getenv(
            'HISTORICAL_CASES_MAX', str(DEFAULT_MAX_CASES)))))
    except (TypeError, ValueError):
        max_cases = DEFAULT_MAX_CASES
    try:
        years = max(1, min(30, int(years or os.getenv(
            'HISTORICAL_CASES_YEARS', str(DEFAULT_YEARS)))))
    except (TypeError, ValueError):
        years = DEFAULT_YEARS
    ctx = _context(pack, context)
    if ctx is None:
        return {'version': PROMPT_VERSION, 'status': 'context_missing', 'cases': [],
                'citations': [], 'rejected': 0, 'context': None}
    signature = _signature(ctx, max_cases, years)
    cache_path = _cache_path(Path(cache_dir), signature) if cache_dir else None
    if cache_path is not None:
        cached = _load_cache(cache_path)
        if cached and cached.get('signature') == signature and cached.get('status') in {
                'ok', 'empty', 'no_citations'}:
            cached['cached'] = True
            return cached
    prompt = _PROMPT.format(
        years=years, max_cases=max_cases, location=ctx['location'],
        industry=ctx['industry'] or '未提供',
        products='、'.join(ctx['products']) or '未提供',
        risk_types='、'.join(ctx['risk_types']) or '未提供')
    try:
        search_settings = settings or SearchSettings.from_env()
        response = search_deepseek(prompt, search_settings)
        citations = list(response.citations)
        payload = extract_json(response.content)
        cases, rejected = _valid_cases(payload, citations, max_cases)
        status = 'ok' if cases else ('no_citations' if not citations else 'empty')
        result = {
            'version': PROMPT_VERSION, 'status': status, 'cases': cases,
            'citations': citations, 'rejected': rejected, 'context': ctx,
            'signature': signature, 'cached': False,
            'usage': response.usage or {},
        }
    except Exception as exc:  # noqa: BLE001 - optional enrichment
        result = {
            'version': PROMPT_VERSION, 'status': 'unavailable', 'cases': [],
            'citations': [], 'rejected': 0, 'context': ctx, 'signature': signature,
            'cached': False, 'error_type': type(exc).__name__,
        }
    if cache_path is not None and result['status'] in {'ok', 'empty', 'no_citations'}:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(cache_path, result)
        except OSError:
            pass
    return result


def render_prompt_block(result: dict | None) -> str:
    """Only render when there are accepted cases; empty must not invite a gap note."""
    cases = (result or {}).get('cases') or []
    if not cases:
        return ''
    lines = ['【同类企业历史事件检索结果】（DeepSeek 联网检索，待核实；只作为案例线索，'
             '不得补充未提供的细节）']
    for index, case in enumerate(cases, 1):
        lines.append(f'案例{index}：')
        labels = (('date', '时间'), ('enterprise_type', '企业类型'),
                  ('location', '地点'))
        for key, label in labels:
            if case.get(key):
                lines.append(f'- {label}：{case[key]}')
        if case.get('narrative'):
            lines.append(f'- 案例描述：{case["narrative"]}')
        else:
            for key, label in (('incident_type', '事故类型或诱因'),
                               ('substances', '涉及物质'),
                               ('consequences', '后果或环境影响')):
                if case.get(key):
                    lines.append(f'- {label}：{case[key]}')
        source = case.get('source_title') or case.get('source_domain') or '公开网页'
        lines.append(f'- 来源：{source}')
    lines.append('引用时只写来源名称或发布机构；正文不输出网址、检索过程、'
                 '“待核实”或其他审核用语。')
    return '\n'.join(lines)


def load_artifact(root: str | Path) -> dict | None:
    try:
        value = json.loads((Path(root) / ARTIFACT).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None
