"""地域一致性：识别企业所在省级行政区，并检查法规名称是否引用外省法规。

法规库/案例库可能混入其他省份企业的预案，模型会照抄其中的地方性法规。
本模块只做确定性判断：从企业事实文本识别省级简称，再检查法规名称（《…》）
中出现的省级地名是否与企业所在地一致；识别不到企业省份时不做判断。
"""
from __future__ import annotations

import re

# （规范全称，简称）。匹配按名称长度倒序，保证“新疆维吾尔自治区”先于“新疆”。
_PROVINCE_NAMES: tuple[tuple[str, str], ...] = (
    ('内蒙古自治区', '内蒙古'),
    ('广西壮族自治区', '广西'),
    ('西藏自治区', '西藏'),
    ('宁夏回族自治区', '宁夏'),
    ('新疆维吾尔自治区', '新疆'),
    ('香港特别行政区', '香港'),
    ('澳门特别行政区', '澳门'),
    ('北京市', '北京'),
    ('天津市', '天津'),
    ('上海市', '上海'),
    ('重庆市', '重庆'),
    ('河北省', '河北'),
    ('山西省', '山西'),
    ('辽宁省', '辽宁'),
    ('吉林省', '吉林'),
    ('黑龙江省', '黑龙江'),
    ('江苏省', '江苏'),
    ('浙江省', '浙江'),
    ('安徽省', '安徽'),
    ('福建省', '福建'),
    ('江西省', '江西'),
    ('山东省', '山东'),
    ('河南省', '河南'),
    ('湖北省', '湖北'),
    ('湖南省', '湖南'),
    ('广东省', '广东'),
    ('海南省', '海南'),
    ('四川省', '四川'),
    ('贵州省', '贵州'),
    ('云南省', '云南'),
    ('陕西省', '陕西'),
    ('甘肃省', '甘肃'),
    ('青海省', '青海'),
    ('台湾省', '台湾'),
)

_ALIASES: dict[str, str] = {}
for _full, _short in _PROVINCE_NAMES:
    _ALIASES[_full] = _short
    _ALIASES[_short] = _short
_ALIAS_ORDER = tuple(sorted(_ALIASES, key=len, reverse=True))

_REGULATION_RE = re.compile(r'《([^》]{2,120})》')


def detect_province(text: str) -> str:
    """从文本中识别省级行政区简称（如“新疆”“山东”）；识别不到返回空串。

    取最早出现的省级地名；同一位置优先更长的规范全称（“新疆维吾尔自治区”
    先于“新疆”），避免企业地址之后顺带提到的其他省份抢先命中。
    """
    value = str(text or '')
    if not value:
        return ''
    best: tuple[tuple[int, int], str] | None = None
    for alias in _ALIAS_ORDER:
        position = value.find(alias)
        if position < 0:
            continue
        key = (position, -len(alias))
        if best is None or key < best[0]:
            best = (key, _ALIASES[alias])
    return best[1] if best else ''


def regulation_provinces(text: str) -> list[tuple[str, str]]:
    """返回（法规全名，省级简称）列表，只取名称中含省级地名的法规。"""
    found: list[tuple[str, str]] = []
    for name in _REGULATION_RE.findall(str(text or '')):
        province = detect_province(name)
        if province:
            found.append((name, province))
    return found


def province_regulation_issue(text: str, province: str) -> str | None:
    """企业所在省份与法规名称中的省级地名不一致时返回问题描述。

    ``province`` 为空表示无法判断企业所在地，此时不拦截。
    """
    province = str(province or '').strip()
    if not province:
        return None
    foreign = [(name, where) for name, where in regulation_provinces(text)
               if where != province]
    if not foreign:
        return None
    names = '、'.join(name for name, _ in foreign[:5])
    more = '等' if len(foreign) > 5 else ''
    return (f'引用了企业所在省份（{province}）以外的省级地方性法规：{names}{more}；'
            f'只保留全国性法律法规和{province}的地方性法规')


__all__ = ['detect_province', 'regulation_provinces', 'province_regulation_issue']
