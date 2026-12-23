"""把丰图 5km 受体查询结果组装成可直接插入的复用表目录条目。

复用优先：若复用目录已有 verbatim 的受体表（且非本模块自动生成），调用方应跳过本模块。
生成条目带 ``origin='generated'``，避免下一轮被误判为可复用而冻结规模。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

DIR_EN = {'北': 'N', '东北': 'NE', '东': 'E', '东南': 'SE', '南': 'S',
          '西南': 'SW', '西': 'W', '西北': 'NW'}
ATTR = {'村庄': '居民区', '居民区': '居民区', '学校': '学校', '医疗机构': '医院',
        '政府机构': '政府机构', '周边企业': '企业', '水体': '河流', '商业场所': '商业',
        '物流仓储': '物流', '交通设施': '交通', '自然/人文景观': '景观', '其他': '其他'}
# 与参考表 2.2-1 一致：环境空气只列 企业/居民区(含村庄)/学校。
DROP = {'政府机构', '交通设施', '其他', '物流仓储', '商业场所', '医疗机构'}
BANDS = (500, 1000, 5000)
CAPTION = '表2.2-1  企业5km范围内环境风险受体分布情况一览表'
TITLE = '企业5km范围内环境风险受体分布情况一览表'
HEADER_ROW = ['序号', '保护类别', '名称', '相对公司方位', '距离（m）',
              '规模（人数）', '属性', '环境级别']
# 与参考表 2.2-1 一致（cm）
COL_WIDTHS = [0.74, 1.29, 4.49, 1.34, 1.55, 1.38, 1.49, 3.72]
HOUSEHOLD_SIZE = float(os.getenv('RECEPTOR_HOUSEHOLD_SIZE', '3.2'))
# 受体条目生成版本：村庄发现策略变化时递增，旧快照缓存自动失效。
ITEMS_VERSION = 'village-union-v6'


def _val(field):
    return field.get('value') if isinstance(field, dict) else field


def _recover_value(field):
    """字段 value 缺失但 candidates 一致时回退取一致数值。

    受体距离常被提取器保守标成 needs_review/value=None（multiple_scopes +
    model_semantics_review），但 candidates 里各候选数值一致，可安全回退；
    候选冲突时返回 None，不编造。
    """
    value = _val(field)
    if isinstance(value, (int, float)):
        return value
    if isinstance(field, dict):
        candidates = field.get('candidates') or []
        values = [c.get('value') for c in candidates
                  if isinstance(c.get('value'), (int, float))]
        if values and len(set(values)) == 1:
            return values[0]
    return None


def _apply_report_villages(items: list, report_villages: list) -> None:
    """把报告村庄叠加到受体列表：已存在则回填距离/方位，不存在则补齐。

    快照命中时列表里的村庄距离可能是旧版提取的 None，报告已恢复时覆盖。
    """
    index = {_vkey(it.get('name') or ''): it for it in items}
    for vr in report_villages:
        key = _vkey(vr['name'])
        it = index.get(key)
        if it is None:
            it = {'category': '村庄', 'name': vr['name'], 'type_name': '',
                  'uid': None, 'direction': vr['direction'],
                  'distance_m': vr['distance'], 'scale': vr['scale'] or '/'}
            items.append(it)
            index[key] = it
            continue
        # 报告值优先：丰图按村名定位可能落在村委会/其他 POI，距离会偏。
        if vr['distance'] is not None:
            it['distance_m'] = vr['distance']
        if vr['direction']:
            it['direction'] = vr['direction']


def _vkey(name: str) -> str:
    return re.sub(r'(村|庄|社区|新村)$', '', name or '').strip() or (name or '')


def _estate_base(name: str) -> str:
    n = (name or '').strip()
    for sep in ('路', '街', '道', '住宅'):
        if sep in n:
            n = n.split(sep)[-1]
    match = re.search(r'^(.+?(?:小区|花园|嘉园|花苑|新村|公寓|名居|雅苑|苑|湾|府))', n)
    base = match.group(1) if match else re.split(r'\d', n)[0]
    base = re.sub(r'(号楼|号|幢|栋|单元|室|楼|售楼处|售楼中心|营销中心|底商|商铺)$', '', base)
    return base.strip() or n


def _clean_village(name: str) -> str | None:
    n = (name or '').strip()
    if not n:
        return None
    if '委会' in n:
        found = re.findall(r'([一-鿿]{2,5}村)', n)
        if not found:
            return None
        return re.sub(r'村+$', '村', re.sub(r'^委会', '', re.sub(r'^村委会', '', found[-1])))
    lead = re.match(r'^([一-鿿]{2,6}?村)', n)
    if re.search(r'(卫生院|医院|诊所|卫生室|学校|小学|中学|幼儿园|超市|售楼|花苑|中心|公司|工厂)', n):
        return lead.group(1) if lead else None
    return n if n.endswith('村') and len(n) <= 10 else None


def _facts(data_dir: Path, task_id: str) -> dict | None:
    path = data_dir / 'enterprise-facts' / task_id / 'facts.json'
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None


def _receptor_signature(lng, lat, radius_m, town, region) -> str:
    """受体查询结果的快照签名：坐标/半径/镇/区县/关键词版本任一变化都会失效。"""
    from .fengtu_receptors import RECEPTOR_KEYWORDS, PROMPT_VERSION
    kw = [sorted(words) for _, words in RECEPTOR_KEYWORDS]
    payload = [ITEMS_VERSION, PROMPT_VERSION, round(float(lng), 6), round(float(lat), 6),
               int(radius_m), town or '', region or '', kw]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def _snapshot_path(settings, task_id: str, sig: str) -> Path:
    return settings.data_dir / 'fengtu-cache' / f'receptor-{task_id}-{sig}.json'


def _snapshot_load(settings, task_id: str, sig: str):
    try:
        return json.loads(_snapshot_path(settings, task_id, sig).read_text(encoding='utf-8'))
    except Exception:
        return None


def _snapshot_save(settings, task_id: str, sig: str, items: list) -> None:
    try:
        from app.storage import atomic_json
        atomic_json(_snapshot_path(settings, task_id, sig), {'items': items, 'sig': sig})
    except Exception:
        pass


def _dir_en(d: str) -> str:
    """把方位统一成英文缩写；报告里已是 N/NW 的直接通过，中文北/东北转英文。"""
    d = (d or '').strip()
    if not d:
        return ''
    if d in DIR_EN:
        return DIR_EN[d]
    return d if d in DIR_EN.values() else ''


def _report_data(facts: dict | None) -> tuple[dict, dict, dict, dict, list[dict]]:
    """返回 (company, 规模索引, 环境级别, 名称→类别, 报告村庄记录列表)。

    村庄记录: {name, direction, distance, scale}。报告里村庄有方位/规模，距离多数为空。
    """
    company, scale, standards, cats, villages = {}, {}, {}, {}, []
    if not facts:
        return company, scale, standards, cats, villages
    company = facts.get('company') or {}
    mapping = {'环境空气': '环境空气', '大气环境': '环境空气', '地表水': '地表水',
               '地表水环境': '地表水', '地下水': '地下水', '地下水环境': '地下水',
               '土壤': '土壤', '声环境': '声环境'}
    for rec in facts.get('receptors', []):
        fields = rec.get('fields', {})
        name = (_val(fields.get('name')) or '').strip()
        cat = _val(fields.get('category')) or ''
        std = _val(fields.get('standard'))
        sc = _val(fields.get('scale'))
        dist = _recover_value(fields.get('distance'))
        direction = _val(fields.get('direction'))
        key = mapping.get(cat)
        if key and std:
            standards.setdefault(key, std)
        if name:
            cats[name] = key or cat
            if name.endswith('村') and cat in ('环境空气', '大气环境'):
                clean = _clean_village(name)
                if clean:
                    villages.append({
                        'name': clean,
                        'direction': _dir_en(direction),
                        'distance': dist if isinstance(dist, (int, float)) else None,
                        'scale': str(sc).strip() if sc not in (None, '', '/') else '',
                    })
            if sc not in (None, '', '/') and re.fullmatch(r'\d+(\.\d+)?', str(sc).strip()):
                for k in (name, _vkey(name), _estate_base(name)):
                    scale.setdefault(k, str(sc).strip())
    return company, scale, standards, cats, villages


def _groups(row: dict) -> list[dict]:
    span = row.get('name_span', 1)
    seq, cat, name, direction, distance, scale, attr, level = (
        row['seq'], row['category'], row['name'], row['direction'], row['distance'],
        row['scale'], row['attribute'], row['level'])
    if span == 1:
        texts = [seq, cat, name, direction, distance, scale, attr, level]
        return [{'start': i, 'span': 1, 'text': t} for i, t in enumerate(texts)]
    if span == 3:
        return [{'start': 0, 'span': 1, 'text': seq}, {'start': 1, 'span': 1, 'text': cat},
                {'start': 2, 'span': 3, 'text': name}, {'start': 5, 'span': 1, 'text': scale},
                {'start': 6, 'span': 1, 'text': attr}, {'start': 7, 'span': 1, 'text': level}]
    return [{'start': 0, 'span': 1, 'text': seq}, {'start': 1, 'span': 1, 'text': cat},
            {'start': 2, 'span': 5, 'text': name}, {'start': 7, 'span': 1, 'text': level}]


def item_rows(rows: list[dict]) -> dict:
    # 表头作为第 0 行写入 table.rows：复用插入器按第 0 行加粗表头，
    # 解析来源的表格本身也含表头行，保持一致。
    out = [{'cells': [{'text': text, 'grid_column': index, 'colspan': 1}
                      for index, text in enumerate(HEADER_ROW)]}]
    for index, row in enumerate(rows):
        if row.get('note'):
            out.append({'cells': [{'text': row['note'], 'grid_column': 0, 'colspan': 8}]})
            continue
        cells = []
        for g in _groups(row):
            cell = {'text': g['text'], 'grid_column': g['start'], 'colspan': g['span']}
            if g['start'] in (1, 7) and g['span'] == 1:
                col = g['start']
                above = rows[index - 1] if index > 0 and not rows[index - 1].get('note') else None
                below = (rows[index + 1] if index + 1 < len(rows)
                         and not rows[index + 1].get('note') else None)
                field = 'category' if col == 1 else 'level'
                value = row[field]
                if above and above[field] == value:
                    cell['vertical_merge'] = 'continue'
                elif below and below[field] == value:
                    cell['vertical_merge'] = 'restart'
            cells.append(cell)
        out.append({'cells': cells})
    return {'cols': 8, 'rows': out}


def has_reusable_receptor(catalog: dict | None, min_confidence: str = 'medium') -> bool:
    """复用目录存在 verbatim 受体表（且非自动生成）即视为可复用。"""
    if not catalog:
        return False
    order = {'high': 3, 'medium': 2, 'low': 1}
    minimum = order.get(min_confidence, 2)
    for item in catalog.get('items', []):
        text = f"{item.get('title', '')}|{item.get('caption', '')}"
        if ('环境风险受体' in text and item.get('decision') == 'verbatim'
                and item.get('origin') != 'generated'
                and order.get(item.get('confidence'), 0) >= minimum):
            return True
    return False


def _truthy(value: str | None) -> bool:
    return str(value or '').strip().lower() in {'1', 'true', 'yes', 'on'}


_ADMIN_PREFIX_SEG_RE = re.compile(r'[一-鿿]{2,8}?[省市区县镇]')
_ADMIN_SUFFIX_RE = re.compile(
    r'(村委会|委员会|综治中心|退役军人服务站|网格化服务管理中心|卫生室|卫生所|工商所|'
    r'小学|中学|幼儿园|金融服务点|服务点|超市|银行|支行|人民政府|服务站|中心).*$')
_ADMIN_STOP = {'新村', '联村', '社区', '农村', '全村', '本村', '该村', '各村', '村庄', '村'}
_DISCOVERY_TERMS = ('村', '村委会', '自然村', '新村', '社区', '苑', '湾', '住宅', '庄')
# 上游 POI 会把楼栋/单元当独立名称（“1号楼”），或把同一名称拼两遍。
_JUNK_NAME_RE = re.compile(r'^(?:\d+\s*(?:号楼|号|栋|幢|单元|室)|[一二三四五六七八九十百]+区|[A-Za-z]?\d+)$')
# 居民区名称至少要有一个居住类词，否则多为上游碎片（“区巴”“电信公司办公”）。
_RESIDENTIAL_HINT_RE = re.compile(
    r'(小区|花园|花苑|嘉园|苑|湾|公寓|社区|村|庄|宿舍|住宅|家园|名居|府|大厦|公馆|新城|新村)')


def _normalize_poi_name(name: str) -> str:
    n = (name or '').strip()
    half = len(n) // 2
    if half >= 2 and len(n) == half * 2 and n[:half] == n[half:]:
        return n[:half]
    return n


def _clean_poi_name(name: str, town: str, category: str) -> str:
    """学校/医疗 POI 常带村名前缀（X村Y镇Z小学），从镇名起截取。"""
    if category in ('学校', '医疗机构') and town and town in name:
        return name[name.rfind(town):]
    return name


def _admin_candidates(name: str, town: str) -> set[str]:
    """从 POI 名称拆行政村/社区名；村委会、综治中心等 POI 常带村名。"""
    text = _ADMIN_SUFFIX_RE.sub('', name or '')
    if town and text.startswith(town):
        text = text[len(town):]
    # 逐级剥离“省/市/县/区/镇”前缀，不写死具体地名；不跨越村名/社区边界。
    # 不能整段正则一次吃到底：「社区」的“区”会被当成区县后缀，
    # 如“博兴县湖滨镇金桥社区”会剩“滨镇金桥社区”。按段截断，遇村/社区即停。
    offset = 0
    while True:
        segment = _ADMIN_PREFIX_SEG_RE.match(text, offset)
        if not segment or '村' in segment.group(0) or '社区' in segment.group(0):
            break
        offset = segment.end()
    text = text[offset:]
    names: set[str] = set()
    parts = text.split('村')
    for part in parts[:-1]:
        part = part.strip()
        if 2 <= len(part) <= 5 and not any(ch in part for ch in ('镇', '县', '乡')):
            candidate = part + '村'
            if candidate not in _ADMIN_STOP:
                names.add(candidate)
    for match in re.finditer(r'([一-鿿]{2,4})社区', text):
        candidate = match.group(1) + '社区'
        if candidate not in _ADMIN_STOP:
            names.add(candidate)
    return names


def _discover_village_items(client, region: str, town: str,
                            lng: float, lat: float) -> list[dict]:
    """按「镇+村/村委会/新村/社区…」检索，从 POI 名派生村名并保留 5km 内最近位置。"""
    from .fengtu_receptors import bearing_8, haversine_m
    found: dict[str, dict] = {}
    if not town:
        return []
    for suffix in _DISCOVERY_TERMS:
        term = f'{town} {suffix}'
        for page in (1, 2, 3):
            try:
                got = client.search_keyword(term, region, page_num=page)
            except Exception:
                break
            for it in got:
                lng2, lat2 = it.get('lng'), it.get('lat')
                if not isinstance(lng2, (int, float)) or not isinstance(lat2, (int, float)):
                    continue
                distance = haversine_m(lng, lat, lng2, lat2)
                if distance > 5000:
                    continue
                for candidate in _admin_candidates(it.get('name', ''), town):
                    key = _vkey(candidate)
                    current = found.get(key)
                    if current is not None and current['distance_m'] <= distance:
                        continue
                    found[key] = {
                        'category': '居民区' if candidate.endswith('社区') else '村庄',
                        'name': candidate, 'type_name': it.get('type_name', ''),
                        'uid': it.get('uid'),
                        'direction': bearing_8(lng, lat, lng2, lat2),
                        'distance_m': round(distance), 'scale': '/',
                    }
            if len(got) < 50:
                break
    return list(found.values())


def _merge_discovered_villages(items: list[dict], report_villages: list[dict], client,
                               region: str, town: str, lng: float, lat: float) -> int:
    """把丰图派生的村/社区并入受体；报告村庄随后由 _apply_report_villages 覆盖距离。"""
    existing = {_vkey(it['name']) for it in items}
    added = 0
    for found in _discover_village_items(client, region, town, lng, lat):
        key = _vkey(found['name'])
        if key in existing:
            continue
        existing.add(key)
        items.append(found)
        added += 1
    return added


_CROSS_PLACE_HINTS = ('非目标', '其他市', '其他县', '其他区', '无关', '不位于', '不属于本')


def _norm_name(text: str) -> str:
    return re.sub(r'[\s·•.\-—_]', '', text or '')


def _target_specific(reason: str, name: str, county: str, town: str) -> bool:
    target, text = _norm_name(name), _norm_name(reason)
    return bool((target and target in text) or (town and town in reason)
                or (county and county in reason))


def _households(reason: str) -> int | None:
    values = [int(match.group(1)) for match in re.finditer(r'(\d{2,5})\s*户', reason)]
    return max(values) if values else None


def _search_results(service, name: str, kind: str, county: str,
                    query: str | None) -> list[str]:
    """读取受体规模检索的原始结果文本，用于从公开页面提取人口/面积。"""
    if not query:
        return []
    try:
        from receptor_scale.cache import SearchCache
        payload = service.cache.load(SearchCache.key(name, kind, county, query)) or {}
        results = (payload.get('search') or {}).get('results') or []
        return [str(row.get('content') or row.get('snippet') or '')
                for row in results if isinstance(row, dict)]
    except Exception:
        return []


def _village_population(results: list[str], name: str) -> int | None:
    """从结果里提取“村名…人口X人”；拒绝镇级大数，避免 45940 这类误配。"""
    core = _vkey(name)
    for content in results:
        for match in re.finditer(r'([一-鿿]{2,6}村)[^。；]{0,80}?人口\s*(\d{2,5})\s*人',
                                 content):
            if _vkey(match.group(1)) != core and match.group(1) != name:
                continue
            value = int(match.group(2))
            if 20 <= value <= 5000:
                return value
    return None


def _cultivated_area(results: list[str], name: str) -> float | None:
    """从结果里提取该村的耕地/村域面积（亩），拒绝镇级大数。"""
    core = _vkey(name)
    for content in results:
        for match in re.finditer(r'(?:耕地|村域面积|辖区面积)[^。；]{0,30}?'
                                 r'(\d+(?:\.\d+)?)\s*余?\s*亩', content):
            area = float(match.group(1))
            if not 20 <= area <= 1500:
                continue
            window = content[max(0, match.start() - 120):match.start()]
            if (core and core in window) or (name and name in window):
                return area
    return None


def _estimate_residential_from_pois(client, region: str, name: str) -> tuple[int, str] | None:
    """用小区楼栋/单元 POI 数估算户数，再按户均人口折算。仅在无官方/户数依据时兜底。"""
    if client is None or not name:
        return None
    buildings: set[int] = set()
    units: set[int] = set()
    for term in (f'{name} 号楼', f'{name} 楼'):
        for page in (1, 2):
            try:
                got = client.search_keyword(term, region, page_num=page)
            except Exception:
                break
            for item in got:
                poi = item.get('name') or ''
                if name not in poi:
                    continue
                for match in re.finditer(r'(\d{1,3})\s*号楼', poi):
                    buildings.add(int(match.group(1)))
                for match in re.finditer(r'(\d{1,3})\s*单元', poi):
                    units.add(int(match.group(1)))
            if len(got) < 50:
                break
    if len(buildings) < 2:
        return None
    per_unit = int(os.getenv('RECEPTOR_HOUSEHOLDS_PER_UNIT', '12') or 12)
    max_building = max(buildings)
    max_unit = max(units) if units else 1
    households = max_building * max_unit * per_unit
    population = int(round(households * HOUSEHOLD_SIZE))
    return population, f'楼栋{max_building}×单元{max_unit}×{per_unit}户×{HOUSEHOLD_SIZE}'


def _enrich_scales(items: list[dict], county: str, town: str, *,
                   client=None, region: str = '') -> set[str]:
    """报告无规模时用 receptor_scale（DeepSeek）兜底，户数按系数折算。

    返回年报明确「参保 0 人」的受体名单，供调用方按
    RECEPTOR_DROP_ZERO_INSURED 策略剔除。
    """
    from concurrent.futures import ThreadPoolExecutor
    try:
        from receptor_scale import ReceptorQuery, ReceptorScaleService
        service = ReceptorScaleService.from_env()
    except Exception:
        return set()
    kinds = {'村庄': 'village', '居民区': 'residential', '学校': 'school', '周边企业': 'enterprise'}
    targets = [it for it in items if it['category'] in kinds and str(it.get('scale') or '/') == '/']
    limit = int(os.getenv('RECEPTOR_SCALE_LIMIT', '0') or 0)
    if limit > 0:
        targets = targets[:limit]
    zero_insured: set[str] = set()

    def work(it: dict) -> None:
        kind = kinds[it['category']]
        try:
            res = service.resolve(ReceptorQuery(name=it['name'], kind=kind, county=county, town=town or None))
            if res.found and res.value is not None:
                it['scale'] = str(int(res.value)) if float(res.value).is_integer() else str(res.value)
                it['scale_confidence'] = res.confidence
                # 低置信度的公开数据也在表中加 *，提示人工核实。
                if res.confidence == 'low':
                    it['scale_estimated'] = True
                    it['scale_basis'] = '公开资料（低置信度）'
                return
            if getattr(res, 'zero_value', False):
                zero_insured.add(it['name'])
                return
            if kind in {'village', 'residential'}:
                reason = res.reason or ''
                target_ok = _target_specific(reason, it['name'], county, town) or (
                    kind == 'residential' and any(word in reason for word in ('小区', '社区', '户')))
                if target_ok and not any(hint in reason for hint in _CROSS_PLACE_HINTS):
                    # 只接受“户数”兜底；不从拒绝理由里再抓“X人”，避免把镇总人口
                    # （如“某镇户籍人口45940人”）误配给单个村庄。
                    households = _households(reason)
                    if households:
                        it['scale'] = str(int(round(households * HOUSEHOLD_SIZE)))
                        it['scale_estimated'] = True
                        it['scale_basis'] = f'{households}户×{HOUSEHOLD_SIZE}'
                        return
                    if kind == 'village':
                        results = _search_results(service, it['name'], kind, county, res.query)
                        population = _village_population(results, it['name'])
                        if population:
                            it['scale'] = str(population)
                            it['scale_estimated'] = True
                            it['scale_basis'] = '公开资料村人口（低置信度）'
                            return
                        area_mu = _cultivated_area(results, it['name'])
                        if area_mu:
                            factor = float(os.getenv('RECEPTOR_PEOPLE_PER_MU', '0.7') or 0.7)
                            it['scale'] = str(int(round(area_mu * factor)))
                            it['scale_estimated'] = True
                            it['scale_basis'] = f'耕地{area_mu:g}亩×{factor}'
                            return
            if kind == 'residential' and client is not None:
                estimate = _estimate_residential_from_pois(client, region, it['name'])
                if estimate:
                    it['scale'] = str(estimate[0])
                    it['scale_estimated'] = True
                    it['scale_basis'] = estimate[1]
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work, targets))
    return zero_insured


def build_receptor_item(pack: dict, settings, task_id: str, output_dir: Path) -> dict | None:
    """查询并组装复用表条目；失败返回 None（不阻塞生成）。"""
    from .fengtu_receptors import (ARTIFACT, FengtuClient, FengtuSettings, _town_from_text,
                                   query_receptors)

    from app.company_location import (
        artifact_point,
        load_artifact,
        resolve_address,
        resolve_project_point,
        source_from_facts,
        to_gcj02,
    )
    facts = _facts(settings.data_dir, task_id)
    company, report_scale, standards, _cats, report_villages = _report_data(facts)
    client = FengtuClient(FengtuSettings.from_env())
    record = load_artifact(output_dir)
    view = source_from_facts(facts or {})
    point = artifact_point(record)
    if point is None:
        # 坐标冲突/缺失时按统一位置规则兜底地理编码；丰图不可用或无地址才放弃整表。
        point = resolve_project_point(view, allow_network=True, client=client)
    if point is None:
        return None
    address = resolve_address(view)
    lng, lat = to_gcj02(point['lng'], point['lat'], point.get('datum') or 'wgs84')
    # 报告只覆盖部分保护类别时（常见：有大气/地表水，无土壤），
    # 仍需为其余类别补默认标准，不能整组跳过，否则后续取键会 KeyError。
    default_standards = {'环境空气': '《环境空气质量标准》（GB 3095-2012）中二级浓度限值',
                         '地表水': '《地表水环境质量标准》（GB3838-2002）中V类标准',
                         '土壤': '《土壤环境质量 建设用地土壤污染风险管控标准（试行）》中第二类用地筛选值',
                         '地下水': '《地下水质量标准》（GB/T 14848-2017）中Ⅲ类',
                         '声环境': '《声环境质量标准》（GB 3096-2008）中3类标准'}
    for key, value in default_standards.items():
        standards.setdefault(key, value)

    rg = client.reverse_geocode(float(lng), float(lat))
    town = _town_from_text(address) or _town_from_text(rg.get('name', ''))
    county = rg.get('district') or ''
    region = rg.get('regcode') or rg.get('city') or rg.get('adcode')

    # 快照复用：同坐标/半径/关键词版本命中则跳过所有丰图检索
    sig = _receptor_signature(float(lng), float(lat), client.settings.radius_m, town, region)
    snap = _snapshot_load(settings, task_id, sig)
    if snap and isinstance(snap.get('items'), list):
        items = snap['items']
    else:
        result = query_receptors(client, float(lng), float(lat), region=region, town=town or None)
        raw = result.get('rows') or []

        merged: dict[str, dict] = {}
        aliases: dict[str, list[str]] = {}
        for row in raw:
            if row['category'] == '村庄':
                clean = _clean_village(row['name'])
                if not clean:
                    continue
                key = _vkey(clean)
                row = {**row, 'name': clean}
            elif row['category'] == '居民区':
                key = _estate_base(row['name'])
                aliases.setdefault(key, []).append(row['name'])
                row = {**row, 'name': key}
            else:
                key = row['name']
            if key not in merged or row['distance_m'] < merged[key]['distance_m']:
                merged[key] = row
        items = [it for it in merged.values() if it['category'] not in DROP]

        # 村庄专项：默认始终把「报告村名 ∪ 丰图按镇发现」补齐（历史优化版做法）。
        # auto 仅在报告没有村庄表时发现；never 关闭。
        mode = os.getenv('RECEPTOR_DISCOVER_VILLAGES', 'always').strip().lower()
        if mode not in {'never', 'auto', 'always'}:
            mode = 'always'
        if mode == 'always' or (mode == 'auto' and not report_villages):
            _merge_discovered_villages(items, report_villages, client, region, town,
                                       float(lng), float(lat))

    for it in items:
        it['name'] = _normalize_poi_name(
            _clean_poi_name(str(it.get('name') or ''), town, str(it.get('category') or '')))
    items = [it for it in items
             if it['name'] and not _JUNK_NAME_RE.match(it['name'])
             and (it['category'] != '居民区' or _RESIDENTIAL_HINT_RE.search(it['name']))]

    # 报告村庄：始终回填/补齐（快照命中时旧版距离可能为 None，报告恢复后覆盖）。
    _apply_report_villages(items, report_villages)

    items.sort(key=lambda r: r['distance_m'] if r['distance_m'] is not None else 10**9)
    items = [it for it in items if it['distance_m'] is None or it['distance_m'] <= 5000]
    _snapshot_save(settings, task_id, sig, items)

    # 企业只保留紧邻范围内的（默认 500m）；村庄/学校/居民区仍按 5km。
    enterprise_radius = float(os.getenv('RECEPTOR_ENTERPRISE_RADIUS_M', '5000') or 5000)
    if enterprise_radius > 0:
        items = [it for it in items
                 if it.get('category') != '周边企业'
                 or (isinstance(it.get('distance_m'), (int, float))
                     and it['distance_m'] <= enterprise_radius)]

    # 规模：报告优先（其余留 /）
    for it in items:
        it.setdefault('scale', '/')
        if it['category'] in ('商业场所', '医疗机构', '物流仓储', '交通设施', '自然/人文景观', '政府机构'):
            it['scale'] = '/'
            continue
        for cand in (it['name'], _vkey(it['name']), _estate_base(it['name'])):
            if cand in report_scale:
                it['scale'] = report_scale[cand]
                break
    # 报告无规模时 DeepSeek 兜底（缓存命中则很快）
    zero_insured = _enrich_scales(items, county, town, client=client, region=region)
    if _truthy(os.getenv('RECEPTOR_DROP_ZERO_INSURED')) and zero_insured:
        items = [it for it in items
                 if not (it['category'] == '周边企业' and it['name'] in zero_insured)]

    air = [it for it in items if it['category'] != '水体']
    air.sort(key=lambda it: (0 if it['category'] == '周边企业' else 1,
                             it['distance_m'] if it['distance_m'] is not None else 10**9))
    water = [it for it in items if it['category'] == '水体']

    rows: list[dict] = []

    def add(**kw):
        kw.setdefault('name_span', 1)
        rows.append(kw)

    def _dist(v):
        return str(int(v)) if isinstance(v, (int, float)) else ''

    for it in air:
        scale = it.get('scale') or '/'
        add(seq=str(len(rows) + 1), category='环境空气', name=it['name'],
            direction=_dir_en(it.get('direction', '')), distance=_dist(it.get('distance_m')),
            scale=scale, attribute=ATTR.get(it['category'], '其他'),
            level=standards['环境空气'])
    for band in BANDS:
        total = sum(int(it['scale']) for it in air
                    if it.get('distance_m') is not None and it['distance_m'] <= band
                    and re.fullmatch(r'\d+', str(it.get('scale') or '')))
        band_text = f'{band}m' if band < 1000 else f'{band // 1000}km'
        add(seq=str(len(rows) + 1), category='环境空气',
            name=f'厂址周边{band_text}范围内人口数小计', direction='', distance='',
            scale=str(total) if total else '/', attribute='/', level=standards['环境空气'],
            name_span=3)
    for it in water:
        res = '水库' in it['name'] or '水库' in (it.get('type_name') or '')
        add(seq=str(len(rows) + 1), category='地表水', name=it['name'],
            direction=_dir_en(it.get('direction', '')), distance=_dist(it.get('distance_m')),
            scale='/', attribute='水库' if res else '河流', level=standards['地表水'])
    add(seq=str(len(rows) + 1), category='土壤', name='厂区内及周边5km范围内的土壤',
        direction='', distance='', scale='/', attribute='土壤', level=standards['土壤'], name_span=5)
    add(seq=str(len(rows) + 1), category='地下水', name='厂区内及周边2km范围内的浅层地下水',
        direction='', distance='', scale='/', attribute='地下水', level=standards['地下水'], name_span=5)
    add(seq=str(len(rows) + 1), category='声环境', name='厂址周边200m范围内的声环境',
        direction='', distance='', scale='/', attribute='声环境', level=standards['声环境'], name_span=5)

    item = {
        'item_id': 'tbl-generated-receptor',
        'item_type': 'table',
        'title': TITLE,
        'caption': CAPTION,
        'caption_number': '2.2-1',
        'header': list(HEADER_ROW),
        'rows': len(rows) + 1,  # 含表头行，与解析来源的表格计数一致
        'cols': 8,
        'table': item_rows(rows),
        'col_widths_cm': COL_WIDTHS,
        'decision': 'verbatim',
        'confidence': 'medium',
        'review_status': 'pending',
        'origin': 'generated',
        'filename': '丰图开放平台 + 公开资料（自动生成，待核实）',
        'as_of': date.today().isoformat(),
        'primary_stage': 2,
        'primary_section': '2.1',
        'placement_status': 'resolved',
        'candidate_stages': [2, 3],
        'required_in': [],
        'risks': ['自动生成表；规模为公开资料、户数折算或楼栋估算'],
    }
    try:
        from app.storage import atomic_json
        atomic_json(Path(output_dir) / 'receptor-generated-item.json', item)
    except Exception:
        pass
    return item
