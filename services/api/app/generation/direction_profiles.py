"""阶段12专项方向配置：写作要求叠加、检索词、质检要点和篇幅上限。

这里只放“要求”和“方法词”，不放任何企业事实、参考企业做法、固定阈值或
设施清单。方向差异通过数据表达，避免在 service/orchestrator 里散写分支。

回退开关：设置 DIRECTION_PROFILES_ENABLED=0 后，本模块所有查询返回空，
阶段12恢复为仅使用原需求文档，不检索方向词，也不做方向质检。
"""
from __future__ import annotations

import os

ENV_FLAG = 'DIRECTION_PROFILES_ENABLED'

# max_cjk 是正文汉字数上限（只用作质量警告，不阻断生成）。
# 关键点用“任一词命中即通过”的分组表示，避免同义写法造成误报。
PROFILES: dict[str, dict] = {
    '大气污染': {
        'requirements_overlay': """
## 大气污染方向要求

- 风险源只写本企业实际废气、粉料、可燃物料及治理设施异常；不写水、土壤、危险废物专项内容。
- 应急处置在第6章内用（1）（2）（3）分条按“源头控制—废气收集与处理设施调度—无组织排放控制—警戒防护”顺序写，每项 1-3 句；不逐项设节，第6章子目不超过3个。
- 应急监测写监测对象、点位、因子确定原则和委托安排；因子按事件类型确定，不预设清单。
- 次生污染防范写火灾烟气、消防废水、收集物去向；资料不足不展开。
- 不预设疏散距离、监测因子数值、治理工艺。
""",
        'retrieval_terms': ('大气污染', '废气', '无组织排放', '扩散', '监测', '警戒'),
        'key_points': (
            ('扩散', '扩散途径'),
            ('监测',),
            ('警戒', '疏散', '防护'),
        ),
        'max_cjk': 4800,
    },
    '水、土壤污染': {
        'requirements_overlay': """
## 水、土壤污染方向要求

- 风险源只写本企业实际液态物料、事故废水、消防废水、初期雨水和排水去向；不写大气、危险废物专项内容。
- 应急处置在第6章内用（1）（2）（3）分条按“源头控制—围堵—拦截收集—防渗或防止下渗—收集后去向”顺序写，每项 1-3 句；不逐项设节，第6章子目不超过3个。
- 应急监测写水与土壤监测对象、点位、因子确定原则；不预设排口、事故池或监测因子。
- 次生污染防范写进入排水系统、下渗、厂外流出和场地后续处置；资料不足不展开。
- 不预设事故池、围堰、导流设施、防渗结构。
""",
        'retrieval_terms': ('事故废水', '拦截', '收集', '导流', '防渗', '地下水', '土壤'),
        'key_points': (
            ('收集',),
            ('拦截', '围堵', '截流', '导流'),
            ('防渗', '下渗'),
        ),
        'max_cjk': 4800,
    },
    '危险废物': {
        'requirements_overlay': """
## 危险废物方向要求

- 风险源只写本企业实际危废种类、形态及产生、收集、贮存、转移环节；不默认可燃、可挥发或适合统一处置。
- 应急处置在第6章内用（1）（2）（3）分条按“泄漏或散落控制—应急包装—临时暂存—后续转移或委托处置”顺序写，每项 1-3 句；不逐项设节，第6章子目不超过3个。
- 应急监测写危废相关监测对象和因子确定原则；不预设代码、类别、数量或贮存期限。
- 次生污染防范写进入排水系统或土壤、火灾次生污染、去污废物；资料不足不展开。
- 不虚构危废代码、类别、数量、贮存设施或处置单位。
""",
        'retrieval_terms': ('危险废物', '泄漏', '收集', '应急包装', '暂存', '转移', '委托处置'),
        'key_points': (
            ('包装', '容器'),
            ('暂存', '贮存'),
            ('转移', '处置'),
        ),
        'max_cjk': 4800,
    },
}


def enabled() -> bool:
    """方向配置总开关；默认开启，设为 0/false/off 即回退。"""
    return os.getenv(ENV_FLAG, '1').strip().lower() not in {'0', 'false', 'no', 'off', ''}


def profile(direction: str) -> dict:
    if not enabled():
        return {}
    return PROFILES.get((direction or '').strip(), {})


def overlay(direction: str) -> str:
    """返回阶段12需求文档末尾要追加的方向补充要求。"""
    return str(profile(direction).get('requirements_overlay') or '').strip()


def retrieval_terms(direction: str) -> tuple[str, ...]:
    return tuple(profile(direction).get('retrieval_terms') or ())


def key_point_groups(direction: str) -> tuple[tuple[str, ...], ...]:
    """返回质检关键点分组；每组内任一词出现即视为该点已覆盖。"""
    return tuple(tuple(group) for group in (profile(direction).get('key_points') or ()))


def max_cjk(direction: str) -> int:
    """返回该方向正文汉字数建议上限；0 表示不检查。"""
    value = profile(direction).get('max_cjk')
    return value if isinstance(value, int) and value > 0 else 0
