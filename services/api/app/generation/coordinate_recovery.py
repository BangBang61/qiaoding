"""从事实候选和源文件原文恢复厂址坐标/地址，供受体检索和联络表使用。

提取器会把不同报告/不同写法的坐标判成 conflict（value 为空）。当所有可解析候选
落在同一厂址容差内时，坐标仍可用于 5 km 受体检索；候选指向不同位置时返回 None，
不猜。该恢复只影响检索，不改变事实的待核实状态。

超长表格（如「建设内容」合并单元格）不会送进模型，里面的地址和中心坐标只留在
``source_materials`` 原文里。这里的优先级是：结构化事实 → 源文件地址/坐标 →
逆地理编码兜底，避免把网络反查放在源文件明确写出的信息之前。
"""
from __future__ import annotations

import os
import re

from app.company_location import DEFAULT_REPORT_DATUM, to_gcj02
from app.enterprise_facts.quantities import normalize_value

DEFAULT_TOLERANCE_DEG = float(os.getenv('RECEPTOR_COORD_TOLERANCE_DEG', '0.002'))


def _numeric(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def coordinate_value(field, path: str, tolerance: float | None = None):
    """Return (value, meta). Meta records how the value was recovered."""
    limit = DEFAULT_TOLERANCE_DEG if tolerance is None else tolerance
    direct = _numeric(field)
    if direct is not None:
        return direct, {'source': 'value', 'candidates': [direct]}
    if not isinstance(field, dict):
        return None, {'source': 'unavailable', 'candidates': []}
    value = _numeric(field.get('value'))
    if value is not None:
        return value, {'source': 'value', 'candidates': [value]}
    values = []
    for candidate in field.get('candidates') or []:
        candidate_value = _numeric(candidate.get('value'))
        if candidate_value is None:
            raw = candidate.get('raw') or candidate.get('value')
            if isinstance(raw, str) and raw.strip():
                try:
                    candidate_value = _numeric(normalize_value(path, raw).value)
                except Exception:
                    candidate_value = None
        if candidate_value is not None:
            values.append(candidate_value)
    meta = {'source': 'unavailable', 'candidates': values, 'tolerance': limit}
    if not values:
        return None, meta
    if max(values) - min(values) > limit:
        meta['source'] = 'conflict'
        return None, meta
    meta['source'] = 'candidates'
    return round(sum(values) / len(values), 6), meta


def company_fields_from_pack(pack: dict) -> dict:
    """Task packs keep company facts as review_required_facts, not a company dict."""
    fields = {}
    for attribute in pack.get('review_required_facts') or []:
        path = attribute.get('field_path') or ''
        if not path.startswith('company.'):
            continue
        name = path.split('.', 1)[1]
        fields.setdefault(name, attribute.get('field') or {})
    return fields


# 源文件恢复：只处理原文中明确写出的厂址/坐标，逆地理编码永远排在这之后。
_ADDRESS_HINT = re.compile(
    r'(?:建设地点|项目地址|厂址|(?:本项目|项目|公司|厂区)位于)\s*[：:]?\s*'
    r'([^\n。；;，,]{6,120})')
_LABELED_COORDINATE = {
    'longitude': re.compile(r'(?:东经|经度)[ \t]*[：:]?[ \t]*([0-9][0-9°度分′\'\"″’”. \t]{0,40})'),
    'latitude': re.compile(r'(?:北纬|纬度)[ \t]*[：:]?[ \t]*([0-9][0-9°度分′\'\"″’”. \t]{0,40})'),
}
_ASCII_LONLAT = re.compile(
    r'(?<![A-Za-z])([EW])\s*([0-9]{1,3}(?:\.[0-9]+)?)\s*[，,、\s]\s*'
    r'([NS])\s*([0-9]{1,2}(?:\.[0-9]+)?)(?![0-9])')
_ASCII_LATLON = re.compile(
    r'(?<![A-Za-z])([NS])\s*([0-9]{1,2}(?:\.[0-9]+)?)\s*[，,、\s]\s*'
    r'([EW])\s*([0-9]{1,3}(?:\.[0-9]+)?)(?![0-9])')
_PAIR_WINDOW = 160  # 同一句里的经纬度；隔太远的不当成一个点
_COORDINATE_HINTS = ('中心坐标', '建设地点', '厂址', '本项目位于', '项目位于', '地理位置')

_JURISDICTION_CACHE: dict[tuple[float, float], str] = {}


def _source_texts(pack: dict):
    for item in pack.get('source_materials') or []:
        if not isinstance(item, dict):
            continue
        text = item.get('text')
        if isinstance(text, str) and text.strip():
            yield text


def _clean_address(value: str) -> str:
    value = re.split(r'[（(]', value or '', maxsplit=1)[0].strip()
    return value.strip(' \t，,。；;、')


def address_from_sources(pack: dict) -> str | None:
    """从原始材料里取厂址；优先省/市/县完整的写法，同分取更长的。"""
    best, best_score = None, (-1, -1)
    for text in _source_texts(pack):
        for match in _ADDRESS_HINT.finditer(text):
            value = _clean_address(match.group(1))
            if len(value) < 6:
                continue
            score = (sum(token in value for token in ('省', '市', '县', '区')), len(value))
            if score > best_score:
                best, best_score = value, score
    return best


def _signed(raw: str, letter: str) -> float:
    return float(raw) * (1 if letter in {'E', 'N'} else -1)


def _labeled_points(text: str, axis: str):
    points = []
    for match in _LABELED_COORDINATE[axis].finditer(text):
        parsed = normalize_value(f'company.{axis}', match.group(1)).value
        if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
            points.append((match.start(), match.end(), float(parsed)))
    return points


def _hint_distance(text: str, position: int) -> int:
    best = 10 ** 9
    for word in _COORDINATE_HINTS:
        start = text.find(word)
        while start != -1:
            best = min(best, abs(start - position))
            start = text.find(word, start + 1)
    return best


def _coordinate_candidates(text: str):
    """Return (hint_distance, span_distance, lng, lat) for every plausible pair."""
    candidates = []
    latitudes = _labeled_points(text, 'latitude')
    longitudes = _labeled_points(text, 'longitude')
    for lat_start, _lat_end, lat in latitudes:
        for lon_start, _lon_end, lng in longitudes:
            span = abs(lat_start - lon_start)
            if span <= _PAIR_WINDOW:
                position = min(lat_start, lon_start)
                candidates.append((_hint_distance(text, position), span, lng, lat))
    for match in _ASCII_LONLAT.finditer(text):
        ew, lng, ns, lat = match.groups()
        candidates.append((_hint_distance(text, match.start()), 0,
                           _signed(lng, ew), _signed(lat, ns)))
    for match in _ASCII_LATLON.finditer(text):
        ns, lat, ew, lng = match.groups()
        candidates.append((_hint_distance(text, match.start()), 0,
                           _signed(lng, ew), _signed(lat, ns)))
    return candidates


def coordinates_from_sources(pack: dict):
    """从原始材料里恢复厂中心坐标；优先「中心坐标/建设地点」附近的显式经纬度。

    返回 (lng, lat)，找不到返回 (None, None)。不猜：只接受原文里成对出现的经纬度。
    """
    candidates = []
    for index, text in enumerate(_source_texts(pack)):
        for hint, span, lng, lat in _coordinate_candidates(text):
            candidates.append((hint, index, span, lng, lat))
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    for _hint, _index, _span, lng, lat in candidates:
        if -180 <= lng <= 180 and -90 <= lat <= 90:
            return round(lng, 6), round(lat, 6)
    return None, None


def recovered_location(pack: dict) -> dict:
    """源文件里明确写出的地址/坐标；两者都不改事实状态。"""
    lng, lat = coordinates_from_sources(pack)
    address = address_from_sources(pack)
    found = lng is not None or bool(address)
    return {'lng': lng, 'lat': lat, 'address': address,
            'source': 'source_text' if found else 'unavailable'}


def jurisdiction_from_coordinates(lng, lat, datum: str = DEFAULT_REPORT_DATUM) -> str | None:
    """坐标 -> 行政区划；这是最后一档兜底，失败返回 None。

    报告坐标默认按 WGS-84/CGCS2000 处理，送丰图逆地理编码前统一转 GCJ-02。
    """
    try:
        x, y = to_gcj02(float(lng), float(lat), datum)
        cache_key = (round(x, 6), round(y, 6))
    except (TypeError, ValueError):
        return None
    if cache_key in _JURISDICTION_CACHE:
        return _JURISDICTION_CACHE[cache_key]
    try:
        from .fengtu_receptors import FengtuClient, FengtuSettings
        region = FengtuClient(FengtuSettings.from_env()).reverse_geocode(*cache_key)
    except Exception:
        return None
    joined = ''.join(str(region.get(field) or '')
                     for field in ('province', 'city', 'district'))
    if not joined:
        return None
    _JURISDICTION_CACHE[cache_key] = joined
    return joined
