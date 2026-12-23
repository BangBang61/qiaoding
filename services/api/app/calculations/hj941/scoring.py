"""HJ 941-2018 tables 1, 2, 3 and 6 as explicit score tables."""
from __future__ import annotations

import re


PROCESS_CAP = 30
PROCESS_SCORES = {
    "listed": 10,          # 表1：18类重点监管危险工艺，10分/套
    "high_temp_pressure": 5,  # 表1：其他高温/高压、易燃易爆工艺，5分/套
    "obsolete": 5,         # 表1：国家限期淘汰工艺/设备，5分/套
}

GAS_MONITORING_SCORES = {
    "not_involved": 0,     # 不涉及有毒有害气体
    "has_system": 0,       # 具备厂界泄漏监控预警系统
    "none": 25,            # 不具备
}
GAS_MONITORING_LABELS = {
    "not_involved": "不涉及有毒有害气体",
    "has_system": "具备厂界泄漏监控预警系统",
    "none": "不具备厂界泄漏监控预警系统",
}
AIR_HISTORY_SCORES = {
    "none": 0,
    "general": 10,         # 一般
    "larger": 15,          # 较大
    "major_or_above": 20,  # 特别重大或重大
}
AIR_HISTORY_LABELS = {
    "none": "未发生突发大气环境事件",
    "general": "一般",
    "larger": "较大",
    "major_or_above": "特别重大或重大",
}
AIR_CONTROL_CAP = 70

WATER_CONTROL_SCORES = {
    "interception": 8,
    "accident_water_collection": 8,
    "clean_wastewater": 8,
    "rainwater_system": 8,
    "production_wastewater_treatment": 8,
    "hazardous_waste_management": 10,
}
WATER_DESTINATION_SCORES = {
    "none": 0,                    # 无生产废水产生或外排
    "treated_or_permitted": 6,    # 城镇污水厂、工业废水集中处理厂、其他单位
    "direct_or_unpermitted": 12,  # 直排水环境、下水道入河、未许可进城镇污水厂、污灌农田等
}
WATER_DESTINATION_LABELS = {
    "none": "无生产废水产生或外排",
    "treated_or_permitted": "依法许可进入城镇污水处理厂、工业废水集中处理厂或其他单位",
    "direct_or_unpermitted": "直排水环境、经下水道入河、未依法许可或污灌农田等",
}
WATER_HISTORY_SCORES = {
    "none": 0,
    "general": 4,
    "larger": 6,
    "major_or_above": 8,
}
WATER_HISTORY_LABELS = {
    "none": "未发生突发水环境事件",
    "general": "一般",
    "larger": "较大",
    "major_or_above": "特别重大或重大",
}
WATER_CONTROL_CAP = 70

# HJ 941-2018 表2（大气）/表6（水）的完整评分项。``label`` 用于报告和错误
# 信息，``aliases`` 仅用于兼容来源表/用户表单的常见写法。M 是全部适用项的
# 合计；缺项时不得用残表求和，也不能据此确定介质风险等级。
M_INDICATORS = {
    "air": {
        "gas_monitoring": ("厂界泄漏监控预警系统",
                           ("厂界泄漏监控预警", "有毒有害气体厂界泄漏监控预警")),
        "protection_distance": ("符合环评及批复防护距离", ("防护距离",)),
        "accident_history": ("近三年突发大气环境事件",
                             ("近3年突发大气环境事件",)),
    },
    "water": {
        "interception": ("截流措施", ()),
        "accident_water_collection": ("事故废水收集措施", ("事故废水收集",)),
        "clean_wastewater": ("清净废水系统风险防控措施", ("清净废水系统", "清净废水")),
        "rainwater_system": ("雨水排水系统风险防控措施", ("雨水系统风险防控", "雨水系统")),
        "production_wastewater_treatment": ("生产废水处理系统风险防控措施",
                                            ("生产废水处理系统", "生产废水处理")),
        "wastewater_destination": ("废水排放去向", ("废水去向",)),
        "hazardous_waste_management": ("厂内危险废物环境管理",
                                       ("危险废物环境管理", "危废管理")),
        "accident_history": ("近三年突发水环境事件",
                             ("近3年突发水环境事件",)),
    },
}
_INDICATOR_STRIP = re.compile(r"[\s（）()、，,。；;：:·\-—_/]")


def _normalize_indicator_name(name) -> str:
    text = _INDICATOR_STRIP.sub("", str(name or ""))
    return text.replace("近三年", "近3年")


def missing_m_indicators(medium: str, names) -> list[tuple[str, str]]:
    """返回 ``[(key, label)]``：该介质表2/表6中未被 ``names`` 覆盖的评分项。

    匹配只做“规范名称/别名出现在来源名称中”这一种放宽（如来源写
    “厂界泄漏监控预警系统”而规范别名是“厂界泄漏监控预警”），不做反向
    包含，避免“防控措施”这类泛称把某一具体评分项误判为已覆盖。
    """
    required = M_INDICATORS.get(medium)
    if not required:
        return []
    got = [_normalize_indicator_name(name) for name in names
           if str(name or "").strip()]
    missing = []
    for key, (label, aliases) in required.items():
        candidates = {_normalize_indicator_name(label),
                      *(_normalize_indicator_name(alias) for alias in aliases)}
        if not any(candidate and len(candidate) >= 4
                   and (candidate == value or candidate in value)
                   for value in got for candidate in candidates):
            missing.append((key, label))
    return missing


def process_score(counts):
    """Return (capped score, raw score) for table 1."""
    raw = sum(PROCESS_SCORES[key] * counts[key] for key in PROCESS_SCORES)
    return min(raw, PROCESS_CAP), raw


def m_grade(score):
    if score < 25:
        return "M1"
    if score < 45:
        return "M2"
    if score < 65:
        return "M3"
    return "M4"
