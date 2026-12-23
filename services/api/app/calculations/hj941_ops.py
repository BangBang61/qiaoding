"""Explicit HJ 941-2018 operations over Appendix A and tables 1/2/3/6.

These operations add deterministic scope lookup and checklist scoring to the
existing explicit-input engine. They do not discover inventories, infer clause
applicability from prose, or approve a field condition.
"""
from __future__ import annotations

import math

from .assessments import LEVELS, risk_grade
from .hj941 import appendix_a, scoring
from .validation import fields, text


SUBSTANCE_FIELDS = {"name", "cas", "mass_t", "purity", "volatile", "basis"}
AIR_LABEL = "涉气"
WATER_LABEL = "涉水"


def _confirmation(p):
    if not isinstance(p.get("confirmed_complete"), bool):
        raise ValueError("confirmed_complete: expected boolean")
    text(p, "basis")


def _medium(p):
    if p.get("medium") not in ("air", "water"):
        raise ValueError("medium must be air or water")


def _boolean(p, key):
    value = p.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{key}: expected boolean")
    return value


def _number(p, key, *, minimum=None, maximum=None):
    value = p.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{key}: expected a finite JSON number")
    if minimum is not None and value < minimum:
        raise ValueError(f"{key}: must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{key}: must be <= {maximum}")
    return float(value)


def _integer(p, key, *, minimum=0):
    value = _number(p, key, minimum=minimum)
    if value != int(value):
        raise ValueError(f"{key}: expected a whole number")
    return int(value)


def _enum(p, key, choices):
    value = p.get(key)
    if value not in choices:
        raise ValueError(f"{key}: must be one of {', '.join(sorted(choices))}")
    return value


def _label(medium):
    return AIR_LABEL if medium == "air" else WATER_LABEL


def _substance(index, row):
    if not isinstance(row, dict):
        raise ValueError(f"substances[{index}] must be an object")
    unknown = set(row) - SUBSTANCE_FIELDS
    if unknown:
        raise ValueError(f"substances[{index}] unknown fields: {', '.join(sorted(unknown))}")
    name, cas = row.get("name"), row.get("cas")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        raise ValueError(f"substances[{index}].name: expected nonempty text")
    if cas is not None and (not isinstance(cas, str) or not cas.strip()):
        raise ValueError(f"substances[{index}].cas: expected nonempty text")
    if not name and not cas:
        raise ValueError(f"substances[{index}] needs name or cas")
    mass = _number(row, "mass_t", minimum=0)
    purity = row.get("purity")
    defaulted = purity is None
    if defaulted:
        purity = 1.0
    else:
        purity = _number(row, "purity", minimum=0)
        if not 0 < purity <= 1:
            raise ValueError(f"substances[{index}].purity: must be in (0, 1]")
    volatile = row.get("volatile")
    if volatile is not None and not isinstance(volatile, bool):
        raise ValueError(f"substances[{index}].volatile: expected boolean or null")
    basis = row.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError(f"substances[{index}].basis: expected nonempty text")
    return dict(name=name, cas=cas, mass_t=mass, purity=purity,
                purity_defaulted=defaulted, volatile=volatile, basis=basis)


def substance_lookup(p):
    """Look up Appendix A rows by exact name, alias, partial name or CAS."""
    _confirmation(p)
    query = text(p, "query")
    matches = appendix_a.lookup(query)
    if not matches:
        raise ValueError(f"附录A中未找到：{query}")
    return dict(query=query, count=len(matches),
                matches=[appendix_a.row_summary(row) for row in matches]), (
        "HJ 941-2018 附录A；名称/CAS/别名检索"), [
        "部分名称可能命中多个条目；涉气/涉水适用性见 air/water 字段，条件适用项须按物质状态判定。",
        "检索结果不替代清单完整性、最大存在量和临界量适用性的审核。"]


def q_hj941(p):
    """Compute a medium-specific Q from Appendix A thresholds."""
    _medium(p)
    _confirmation(p)
    medium = p["medium"]
    rows = p["substances"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("substances 须为非空数组；空清单不等同于Q0")
    contributions, excluded = [], []
    warnings = [
        "最大存在量须为厂界内年度最大存在量；混合物/稀释物按组分比例折算纯物质。",
        "临界量取自HJ 941-2018附录A；适用条款、物质状态和清单完整性仍须人工核定。",
    ]
    for index, row in enumerate(rows):
        item = _substance(index, row)
        candidates = appendix_a.resolve(name=item["name"], cas=item["cas"])
        if not candidates:
            raise ValueError(
                f"substances[{index}] 未在附录A中找到：{item['name'] or item['cas']}；"
                "可先用 substance_lookup 核对名称或CAS")
        conditional = [r for r in candidates
                       if appendix_a.applicability(r, medium) == "conditional"]
        if item["volatile"] is not None and not conditional:
            raise ValueError(f"substances[{index}].volatile 仅用于第八部分气态/可挥发判定")
        if conditional and item["volatile"] is None:
            seqs = "、".join(str(r["seq"]) for r in conditional)
            raise ValueError(
                f"substances[{index}] 第八部分物质须明确 volatile（序号{seqs}）")
        applicable, rejected = [], []
        for candidate in candidates:
            status = appendix_a.applicability(candidate, medium)
            if status == "yes" or (status == "conditional" and item["volatile"]):
                applicable.append(candidate)
            else:
                rejected.append(candidate)
        if not applicable:
            for candidate in rejected:
                status = appendix_a.applicability(candidate, medium)
                reason = ("第八部分物质按非气态/不可挥发处理"
                          if status == "conditional" else f"不属于{_label(medium)}范围")
                excluded.append(dict(
                    seq=candidate["seq"], name=candidate["name"], cas=candidate["cas"],
                    part=candidate["part"], reason=reason,
                    basis=appendix_a.applicability_basis(candidate, medium)))
            warnings.append(
                f"substances[{index}] {item['name'] or item['cas']} 不属于{_label(medium)}范围，未计入Q。")
            continue
        thresholds = sorted({candidate["threshold_t"] for candidate in applicable})
        if len(thresholds) > 1:
            detail = "；".join(
                f"序号{candidate['seq']} {candidate['name']} {candidate['threshold_t']}t"
                for candidate in applicable)
            raise ValueError(
                f"substances[{index}] 匹配多个不同临界量条目，须以CAS或完整名称明确：{detail}")
        chosen = min(applicable, key=lambda candidate: candidate["seq"])
        if len(applicable) > 1:
            warnings.append(
                f"substances[{index}] 同CAS多条目同临界量，按序号{chosen['seq']}计，须人工核定。")
        if item["purity_defaulted"]:
            warnings.append(
                f"substances[{index}] 未提供纯度/组分比例，按纯物质计，须人工核定。")
        effective = item["mass_t"] * item["purity"]
        contributions.append(dict(
            seq=chosen["seq"], name=chosen["name"], cas=chosen["cas"],
            part=chosen["part"], part_title=chosen["part_title"],
            threshold_t=chosen["threshold_t"], threshold_mark=chosen.get("threshold_mark", ""),
            threshold_basis=chosen["threshold_basis"],
            mass_t=item["mass_t"], purity=item["purity"], effective_mass_t=effective,
            contribution=effective / chosen["threshold_t"],
            basis=f"HJ 941-2018 附录A 序号{chosen['seq']}；{item['basis']}"))
    q = math.fsum(row["contribution"] for row in contributions)
    grade = "Q0" if q < 1 else "Q1" if q < 10 else "Q2" if q < 100 else "Q3"
    if not contributions:
        warnings.append("没有物质计入Q；Q=0不能替代清单完整性和介质范围审核。")
    return dict(q=q, grade=grade, medium=medium, contributions=contributions,
                excluded=excluded,
                total_mass_t=math.fsum(row["mass_t"] for row in contributions),
                total_effective_mass_t=math.fsum(row["effective_mass_t"] for row in contributions)), (
        "Q=Σ(最大存在量×纯度÷附录A临界量)"), warnings


def _process(p):
    counts = {
        "listed": _integer(p, "listed_count"),
        "high_temp_pressure": _integer(p, "high_temp_pressure_count"),
        "obsolete": _integer(p, "obsolete_count"),
    }
    score, raw = scoring.process_score(counts)
    return score, raw, counts


def m_air(p):
    """Score tables 1 and 2 for the air medium."""
    _confirmation(p)
    process, raw, counts = _process(p)
    gas = _enum(p, "gas_monitoring", scoring.GAS_MONITORING_SCORES)
    distance = _boolean(p, "protection_distance_compliant")
    history = _enum(p, "accident_history", scoring.AIR_HISTORY_SCORES)
    indicators = [
        dict(name="有毒有害气体厂界泄漏监控预警", score=scoring.GAS_MONITORING_SCORES[gas],
             basis=scoring.GAS_MONITORING_LABELS[gas]),
        dict(name="符合环评及批复防护距离", score=0 if distance else 25,
             basis="符合" if distance else "不符合"),
        dict(name="近3年突发大气环境事件", score=scoring.AIR_HISTORY_SCORES[history],
             basis=scoring.AIR_HISTORY_LABELS[history]),
    ]
    control = math.fsum(row["score"] for row in indicators)
    score = process + control
    if control > scoring.AIR_CONTROL_CAP:
        raise ValueError("control scores exceed 70")
    return dict(medium="air", score=score, grade=scoring.m_grade(score),
                process_score=process, process_score_raw=raw,
                process_score_capped=raw > process, control_score=control,
                process_counts=counts, indicators=indicators), (
        "M=min(10×重点工艺套数+5×其他高温高压/易燃易爆套数+5×淘汰工艺设备套数,30)+表2各项"), [
        "工艺评分按单元逐套求和后封顶30分；任一风险单元不符合某项防控要求时，该项按不符合计。",
        "有毒气体监控、防护距离和事件史均须人工核实；本操作不判定条款适用性或现场状态。"]


def m_water(p):
    """Score tables 1 and 6 for the water medium."""
    _confirmation(p)
    process, raw, counts = _process(p)
    checks = {
        "interception": _boolean(p, "interception_compliant"),
        "accident_water_collection": _boolean(p, "accident_water_collection_compliant"),
        "clean_wastewater": _boolean(p, "clean_wastewater_compliant"),
        "rainwater_system": _boolean(p, "rainwater_system_compliant"),
        "production_wastewater_treatment": _boolean(p, "production_wastewater_treatment_compliant"),
    }
    destination = _enum(p, "wastewater_destination", scoring.WATER_DESTINATION_SCORES)
    hazardous = _boolean(p, "hazardous_waste_management_compliant")
    history = _enum(p, "accident_history", scoring.WATER_HISTORY_SCORES)
    names = {
        "interception": "截流措施",
        "accident_water_collection": "事故废水收集措施",
        "clean_wastewater": "清净废水系统风险防控措施",
        "rainwater_system": "雨水排水系统风险防控措施",
        "production_wastewater_treatment": "生产废水处理系统风险防控措施",
    }
    indicators = [
        dict(name=names[key], score=0 if ok else scoring.WATER_CONTROL_SCORES[key],
             basis="符合" if ok else "不符合")
        for key, ok in checks.items()
    ]
    indicators += [
        dict(name="废水排放去向", score=scoring.WATER_DESTINATION_SCORES[destination],
             basis=scoring.WATER_DESTINATION_LABELS[destination]),
        dict(name="厂内危险废物环境管理", score=0 if hazardous else 10,
             basis="符合" if hazardous else "不符合"),
        dict(name="近3年突发水环境事件", score=scoring.WATER_HISTORY_SCORES[history],
             basis=scoring.WATER_HISTORY_LABELS[history]),
    ]
    control = math.fsum(row["score"] for row in indicators)
    if control > scoring.WATER_CONTROL_CAP:
        raise ValueError("control scores exceed 70")
    score = process + control
    return dict(medium="water", score=score, grade=scoring.m_grade(score),
                process_score=process, process_score_raw=raw,
                process_score_capped=raw > process, control_score=control,
                process_counts=counts, indicators=indicators), (
        "M=min(表1工艺评分,30)+表6各项"), [
        "工艺评分按单元逐套求和后封顶30分；任一风险单元不符合某项防控要求时，该项按不符合计。",
        "截流、收集、清净废水、雨水、生产废水、排放去向和危废管理均须人工核实；本操作不判定条款适用性或现场状态。"]


def grade_check(p):
    """Recompute the table 5 result and compare it with the declared output."""
    _medium(p)
    _confirmation(p)
    q = _number(p, "q", minimum=0)
    declared_grade = text(p, "declared_grade")
    if declared_grade not in LEVELS:
        raise ValueError("declared_grade must be 一般, 较大 or 重大")
    declared_expression = text(p, "declared_expression")
    parameters = dict(medium=p["medium"], q=q, confirmed_complete=True, basis=p["basis"])
    if q < 1:
        if p.get("m_score") is not None:
            _number(p, "m_score", maximum=100)
        if p.get("e_grade") is not None and p["e_grade"] not in ("E1", "E2", "E3"):
            raise ValueError("e_grade must be E1, E2 or E3")
        parameters["m_score"] = p.get("m_score")
        parameters["e_grade"] = p.get("e_grade")
    else:
        parameters["m_score"] = _number(p, "m_score", maximum=100)
        e_grade = p.get("e_grade")
        if e_grade not in ("E1", "E2", "E3"):
            raise ValueError("e_grade must be E1, E2 or E3")
        parameters["e_grade"] = e_grade
    expected = risk_grade(parameters)[0]
    issues = []
    if declared_grade != expected["grade"]:
        issues.append(f"等级不一致：申报{declared_grade}，按表5为{expected['grade']}")
    if declared_expression != expected["expression"]:
        issues.append(f"表征不一致：申报{declared_expression}，应为{expected['expression']}")
    return dict(expected_grade=expected["grade"], expected_expression=expected["expression"],
                declared_grade=declared_grade, declared_expression=declared_expression,
                grade_matches=declared_grade == expected["grade"],
                expression_matches=declared_expression == expected["expression"],
                issues=issues, review_required=bool(issues)), (
        "Q/M阈值 + HJ 941-2018 表5 + 6.5/7.5/8.3 表征"), [
        "仅复核申报等级与Q/M/E查表结果的一致性，不验证参数来源、适用条款或现场状态。"]


OPERATIONS = {
    "substance_lookup": (substance_lookup, ("query", "confirmed_complete", "basis")),
    "q_hj941": (q_hj941, ("medium", "substances", "confirmed_complete", "basis")),
    "m_air": (m_air, ("listed_count", "high_temp_pressure_count", "obsolete_count",
                      "gas_monitoring", "protection_distance_compliant", "accident_history",
                      "confirmed_complete", "basis")),
    "m_water": (m_water, ("listed_count", "high_temp_pressure_count", "obsolete_count",
                          "interception_compliant", "accident_water_collection_compliant",
                          "clean_wastewater_compliant", "rainwater_system_compliant",
                          "production_wastewater_treatment_compliant", "wastewater_destination",
                          "hazardous_waste_management_compliant", "accident_history",
                          "confirmed_complete", "basis")),
    "grade_check": (grade_check, ("medium", "q", "m_score", "e_grade", "declared_grade",
                                  "declared_expression", "confirmed_complete", "basis")),
}


def required_fields(kind, p):
    """Validate unknown fields; Q0 exempts Q/M inputs only in grade_check."""
    missing = fields(p, OPERATIONS[kind][1])
    if kind == "grade_check":
        q = p.get("q")
        if isinstance(q, (int, float)) and not isinstance(q, bool) and 0 <= q < 1:
            missing = [key for key in missing if key not in ("m_score", "e_grade")]
    return missing
