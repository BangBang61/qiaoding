"""Normalize only explicit quantities, retaining original units and qualifiers."""
from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from dataclasses import dataclass, field

from .registry import BOOLEAN_FIELDS, DIMENSIONLESS_FIELDS, NUMERIC


@dataclass
class Normalized:
    value: object
    unit: str | None = None
    time_basis: str | None = None
    status: str = "candidate"
    issues: list[str] = field(default_factory=list)
    normalization: dict | None = None


def valid_credit_code(value: str) -> bool:
    alphabet = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    return len(value) == 18 and all(c in alphabet for c in value) and alphabet[(31 - sum(alphabet.index(c) * w for c, w in zip(value[:17], weights)) % 31) % 31] == value[-1]


def _json_number(value: Decimal):
    return int(value) if value == value.to_integral_value() else float(value)


def _num(value: str):
    if re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    number = float(value)
    return int(number) if number.is_integer() else number


_COORD_AXIS_WORDS = {
    'longitude': {'东经': 1, '西经': -1, '经度': 1},
    'latitude': {'北纬': 1, '南纬': -1, '纬度': 1},
}
_COORD_ASCII = {'longitude': 'EW', 'latitude': 'NS'}
_COORD_STOP = '，。；、（）()【】[]{}:：;!?！？'
_COORD_RANGE = re.compile(r'\d\s*[-—–~～至]\s*\d')
_COORD_NUMBER = re.compile(r'\d+(?:\.\d+)?')


def _coordinate_markers(text: str, axis: str):
    """Map every coordinate label to its position; other-axis labels end a segment."""
    marks = []
    for name, sign in _COORD_AXIS_WORDS[axis].items():
        marks.extend((match.start(), match.end(), sign, True) for match in re.finditer(name, text))
    other = 'latitude' if axis == 'longitude' else 'longitude'
    for name in _COORD_AXIS_WORDS[other]:
        marks.extend((match.start(), match.end(), 0, False) for match in re.finditer(name, text))
    return sorted(marks)


def _coordinate_value(text: str, path: str) -> Normalized:
    """Parse DMS/degree coordinates by numeric tokens, not by separator characters.

    Reports write coordinates as `79°12′09.284″`, `79度12分09.284秒`,
    `79°12＇09.284”`, `79 12 06.754` or decimal degrees; OCR may also split a
    decimal (`09.2 84`). Count tokens (1/2/3) after the axis label, then validate
    ranges instead of matching every possible punctuation mark.
    """
    axis = 'latitude' if path.endswith('latitude') else 'longitude'
    bound = 90 if axis == 'latitude' else 180
    marks = _coordinate_markers(text, axis)
    own = [mark for mark in marks if mark[3]]
    if marks and not own:
        return Normalized(text.strip() or None, issues=['coordinate_axis_mismatch'])
    start, sign = (own[0][1], own[0][2]) if own else (0, 1)
    end = len(text)
    for mark in marks:
        if mark[0] >= start:
            end = mark[0]
            break
    raw_segment = text[start:end]
    if _COORD_RANGE.search(raw_segment):
        return Normalized(None, status='needs_review', issues=['coordinate_range_not_point'])
    cut = len(raw_segment)
    for index, char in enumerate(raw_segment):
        if char in _COORD_STOP or ('一' <= char <= '鿿' and char not in '度分秒经纬'):
            cut = index
            break
    segment = raw_segment[:cut].strip()
    if not own:
        letters = _COORD_ASCII[axis]
        other_letters = _COORD_ASCII['latitude' if axis == 'longitude' else 'longitude']
        prefix = re.search(rf'(?<![A-Za-z])([{letters}])\s*(?=\d)', text)
        suffix = re.search(rf'(?<=[\d.°\'"])\s*([{letters}])(?![A-Za-z])', text)
        if not prefix and not suffix and re.search(
                rf'(?<![A-Za-z])([{other_letters}])\s*(?=\d)|(?<=[\d.°\'"])\s*([{other_letters}])(?![A-Za-z])', text):
            return Normalized(text.strip() or None, issues=['coordinate_axis_mismatch'])
        label = (prefix or suffix).group(1) if (prefix or suffix) else None
        if label:
            sign = 1 if label in {'E', 'N'} else -1
    # OCR sometimes splits one decimal number into two: "09.2 84" -> "09.284".
    segment = re.sub(r'(?<=\.\d)\s+(?=\d)', '', segment)
    tokens = _COORD_NUMBER.findall(segment)
    if not tokens:
        return Normalized(text.strip() or None, issues=['invalid_coordinate'])
    if len(tokens) > 3:
        return Normalized(None, status='needs_review', issues=['coordinate_range_not_point'])
    issues = []
    if segment.startswith('-'):
        if sign > 0:
            issues.append('coordinate_sign_conflict')
        sign = -1
    numbers = [float(token) for token in tokens]
    degree, minute, second = numbers[0], 0.0, 0.0
    if len(numbers) > 1:
        minute = numbers[1]
    if len(numbers) > 2:
        second = numbers[2]
    if minute >= 60 or second >= 60:
        return Normalized(None, issues=['invalid_coordinate'])
    value = abs(degree) + minute / 60 + second / 3600
    if abs(value) > bound:
        return Normalized(None, issues=['invalid_coordinate'])
    if sign < 0:
        value = -value
    return Normalized(round(value, 9), unit='degree', issues=issues)


def normalize_value(path: str, raw: str, unit_hint: str | None = None) -> Normalized:
    text = unicodedata.normalize("NFKC", raw.replace("″", '"').replace("′", "'")).strip()
    if path in BOOLEAN_FIELDS:
        if text.lower() in {'是', '有', '完整', 'true'}:
            return Normalized(True)
        if text.lower() in {'否', '无', '不完整', 'false'}:
            return Normalized(False)
        return Normalized(raw.strip(), issues=['boolean_unparsed'])
    if path in {f'{c}.medium' for c in ('risk_assessments', 'risk_substances', 'risk_scores')}:
        medium = {'air': 'air', '大气': 'air', '涉气': 'air', 'water': 'water', '水': 'water', '涉水': 'water'}.get(text)
        return Normalized(medium or raw.strip(), issues=[] if medium else ['medium_unparsed'])
    if text in {"", "/", "—", "--", "-", "待定", "不详"}:
        return Normalized(None, status="missing", issues=["value_unspecified"])
    if text in {"不适用", "无需设置"}:
        return Normalized(text, status="not_applicable")
    if text in {"无", "没有", "不存在"}:
        return Normalized(text, status="explicit_none")
    if path in {"company.credit_code", "company.organization_code"}:
        value = re.sub(r"\s+", "", text).upper()
        issues = ["invalid_credit_code"] if path.endswith("credit_code") and not valid_credit_code(value) else []
        return Normalized(value, issues=issues)
    if path in {"company.longitude", "company.latitude"}:
        return _coordinate_value(text, path)
    if path not in NUMERIC:
        return Normalized(raw.strip())
    # A multi-year quantity has its own basis; it is never divided into annual use.
    years = re.search(r"[（(](\d+)年(?:用量|消耗量)[）)]", text)
    basis = f"{years.group(1)}年" if years else None
    if years:
        text = text[:years.start()] + text[years.end():]
    text = text.replace(",", "")
    number = r"[+-]?\d+(?:\.\d+)?"
    match = re.fullmatch(rf"\s*(约|不少于|不小于|不大于|不超过|≥|≤|>|<)?\s*({number})(?:\s*[-~～至]\s*({number}))?\s*(.*)", text)
    if not match:
        return Normalized(raw.strip(), issues=["quantity_unparsed"])
    qualifier, first, last, suffix = match.groups()
    if len(first) > 100 or (last and len(last) > 100):
        return Normalized(raw.strip(), issues=["invalid_number"])
    # Reject descriptive tails rather than accepting the first number in prose.
    unit_text = re.sub(r"\s+", "", suffix)
    unit_text = re.sub(r"(?i)kg", "kg", unit_text)
    aliases = {"万t/a": "万吨/年", "kg/a": "kg/a", "kg/年": "kg/a", "m3/a": "m³/a", "m³/a": "m³/a", "吨/年": "t/a", "吨/年度": "t/a", "t/年": "t/a", "t/a": "t/a", "万吨/年": "万吨/年", "万吨/a": "万吨/年", "吨": "t", "万吨": "万吨", "t": "t", "kg": "kg", "公斤": "kg", "人": "人", "个": "个", "台": "台", "套": "套", "只": "只", "具": "具", "双": "双", "件": "件", "根": "根", "条": "条", "把": "把", "瓶": "瓶", "袋": "袋", "辆": "辆", "块": "块", "m3": "m³", "m³": "m³", "立方米": "m³", "m3/h": "m³/h", "m³/h": "m³/h", "m2": "m²", "m²": "m²", "平方米": "m²", "m": "m", "米": "m", "km": "km", "千米": "km", "L": "L", "升": "L", "%": "%"}
    aliases.update({"kg/s": "kg/s", "kg/h": "kg/h", "kg/m3": "kg/m³", "g/cm3": "g/cm³",
                    "L/s": "L/s", "m3/s": "m³/s", "m/s": "m/s", "km/h": "km/h",
                    "mg/L": "mg/L", "g/L": "g/L", "s": "s", "秒": "s", "min": "min", "分钟": "min",
                    "h": "h", "小时": "h", "mm": "mm", "毫米": "mm", "cm": "cm",
                    "1": "1", "m/m": "1", "s/m^(1/3)": "s/m^(1/3)"})
    aliases['分'] = '分'
    multiplier = Decimal(1)
    if unit_text.startswith(('万', '千')):
        multiplier = Decimal(10000 if unit_text[0] == '万' else 1000)
        unit_text = unit_text[1:]
    aliases.update({'m/a': 'm/a', '米/年': 'm/a', 'm2/a': 'm²/a', 'm²/a': 'm²/a', '平方米/年': 'm²/a', 'kWh/a': 'kWh/a', 'kWh/年': 'kWh/a'})
    unit = aliases.get(unit_text)
    if unit_text and unit is None:
        return Normalized(raw.strip(), issues=["quantity_unparsed", "unsupported_unit"])
    hint_text = unicodedata.normalize("NFKC", unit_hint or "").replace(" ", "")
    hint = aliases.get(hint_text, hint_text or None)
    issues = []
    if unit and hint and unit != hint:
        issues.append("unit_mismatch")
    unit = unit or hint or ("1" if path in DIMENSIONLESS_FIELDS else None)
    if basis and unit:
        if unit_text and (unit.endswith("/a") or unit.endswith("/年")):
            issues.append("time_basis_mismatch")
        unit = unit.removesuffix("/a").removesuffix("/年")
    if not basis and unit and unit.endswith("/a"):
        basis = "年"
    if unit and unit.endswith("/h"):
        basis = "小时"
    value = _num(first)
    end = _num(last) if last else None
    factor, target = {"万吨/年": (10000, "t/a"), "万吨": (10000, "t"), "kg/a": (0.001, "t/a"), "kg": (0.001, "t"), "km": (1000, "m")}.get(unit, (1, unit))
    if multiplier != 1 and unit in {'万吨', '万吨/年'}:
        if multiplier == 10000:
            factor = 1  # the explicit number already carries the header's scale
        else:
            issues.append('unit_mismatch')
    normalization = None
    if factor != 1 or multiplier != 1:
        normalization = {"raw": raw, "from_unit": unit, "to_unit": target, "factor": _json_number(multiplier * Decimal(str(factor))), "raw_unit": unit_text or unit_hint, "multiplier": int(multiplier), "operation": "multiply"}
        value = _json_number(Decimal(first) * multiplier * Decimal(str(factor)))
        if end is not None:
            end = _json_number(Decimal(last) * multiplier * Decimal(str(factor)))
        unit = target
    if basis is None and unit and unit.endswith("/a"):
        basis = "年"
    if value < 0 or (end is not None and (end < value or end < 0)) or (path == "company.employee_count" and (not isinstance(value, int) or last or qualifier)):
        issues.append("invalid_number")
    if path == "company.employee_count":
        if unit and unit != "人":
            issues.append("unit_mismatch")
        unit = unit or "人"
    if end is not None:
        value = {"min": value, "max": end, "min_inclusive": True, "max_inclusive": True}
    elif qualifier and qualifier != "约":
        lower = qualifier in {"不少于", "不小于", "≥", ">"}
        value = {"min": value if lower else None, "max": None if lower else value,
                 "min_inclusive": qualifier != ">", "max_inclusive": qualifier != "<"}
    elif qualifier == "约":
        value = {"approximate": value}
    if unit is None:
        issues.append("unit_missing")
    allowed = {
        "equipment.quantity": {"个", "台", "套", "只", "具", "双", "件", "根", "条", "把", "瓶", "袋", "辆", "块"},
        "tanks.per_tank_volume": {"m³", "L"}, "tanks.count": {"个", "台", "套"},
        "tanks.per_tank_storage": {"t", "m³", "L"}, "tanks.group_storage": {"t", "m³", "L"},
        "receptors.distance": {"m"}, "receptors.population": {"人"}, "warehouses.area": {"m²"},
        "company.employee_count": {"人"}, "products.capacity": {"t/a", "m³/a", "个", "套", "台"},
        "products.max_storage": {"t", "m³", "L"}, "materials.max_storage": {"t", "m³", "L"},
        "materials.annual_usage": {"m/a", "m²/a", "kWh/a", "t/a", "m³/a", "m³/h", "t", "m³", "L"}, "wastes.quantity": {"t/a", "t"},
    }.get(path)
    if allowed is not None and unit is not None and unit not in allowed:
        issues.append("invalid_dimension")
    if hint and hint not in aliases:
        issues.append("unsupported_unit")
    if path in {"tanks.count", "receptors.population", "equipment.quantity"} and isinstance(value, (int, float)) and value != int(value):
        issues.append("invalid_number")
    return Normalized(value, unit=unit, time_basis=basis, issues=list(dict.fromkeys(issues)), normalization=normalization)
