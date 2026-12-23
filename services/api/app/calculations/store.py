"""Source-bound project calculations; no model calls or implicit numeric inputs."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

from .engine import OPERATIONS, calculate
from .hj941 import scoring


PACKAGE = Path(__file__).resolve().parent
UNITS = {
    "medium": None, "process_score": "分", "score": "分", "q": "1", "m_score": "分",
    "mass_t": "t", "threshold_t": "t", "leak_m3": "m³", "fire_flow_l_s": "L/s",
    "fire_duration_h": "h", "rain_mm": "mm", "catchment_m2": "m²", "runoff_coefficient": "1",
    "other_flow_m3_h": "m³/h", "other_duration_h": "h", "transferable_m3": "m³",
    "pool_total_m3": "m³", "pool_occupied_m3": "m³", "pool_reserved_m3": "m³",
    "area_m2": "m²", "height_m": "m", "displacement_warning_m3": "m³", "displacement_control_m3": "m³",
    "rate_kg_s": "kg/s", "duration_s": "s", "available_mass_kg": "kg", "density_kg_m3": "kg/m³",
    "accident_mg_l": "mg/L", "normal_mg_l": "mg/L", "normal_flow_m3_h": "m³/h",
    "max_mixed_mg_l": "mg/L", "hydraulic_spare_m3_h": "m³/h", "spare_load_kg_h": "kg/h",
    "accident_volume_m3": "m³", "distance_m": "m", "velocity_m_s": "m/s",
    "population_500m": "人", "population_5km": "人", "width_m": "m", "depth_m": "m",
    "slope": "1", "manning_n": "s/m^(1/3)", "peak_inflow_m3_h": "m³/h", "diameter_m": "m",
    "fill_ratio": "1", "duty_flow_m3_h": "m³/h", "operating_pumps": "台", "capacity_m3_h": "m³/h",
    "released_m3": "m³", "released_kg": "kg", "required_m3": "m³", "available_m3": "m³",
    "time_seconds": "s", "time_minutes": "min", "time_hours": "h",
    "duration_h": "h", "contribution": "1",
    "purity": "1", "listed_count": "套", "high_temp_pressure_count": "套", "obsolete_count": "套",
    "control_score": "分", "process_score_raw": "分", "effective_mass_t": "t",
    "total_mass_t": "t", "total_effective_mass_t": "t", "seq": "1", "part": "1", "count": "1",
}
# (dimension, multiplier to base SI unit). No conversion of unspecified units.
SCALES = {
    "1": ("ratio", 1), "m/m": ("ratio", 1), "%": ("ratio", .01),
    "m": ("length", 1), "km": ("length", 1000), "cm": ("length", .01), "mm": ("length", .001),
    "m²": ("area", 1), "ha": ("area", 10000), "m³": ("volume", 1), "L": ("volume", .001),
    "s": ("time", 1), "min": ("time", 60), "h": ("time", 3600),
    "kg": ("mass", 1), "t": ("mass", 1000), "kg/s": ("mass_flow", 1), "kg/h": ("mass_flow", 1/3600),
    "L/s": ("flow", .001), "m³/h": ("flow", 1/3600), "m³/s": ("flow", 1),
    "m/s": ("speed", 1), "km/h": ("speed", 1/3.6),
    "kg/m³": ("density", 1), "g/cm³": ("density", 1000),
    "mg/L": ("concentration", 1), "g/L": ("concentration", 1000),
    "分": ("score", 1), "人": ("people", 1), "台": ("count", 1), "套": ("count", 1),
    "s/m^(1/3)": ("manning", 1),
}
LABELS = {"q": "风险物质比值", "m": "工艺与防控评分", "accident_water": "事故水量与事故池容量",
          "bund": "围堰容积", "leak": "泄漏量", "treatment": "废水处理筛算", "travel": "水流平移时间",
          "e_air": "大气环境受体敏感程度", "e_water": "水环境受体敏感程度", "risk_grade": "介质风险等级",
          "enterprise_risk": "企业综合风险等级", "accident_water_scenarios": "多情景事故水量",
          "channel_capacity": "沟渠能力", "pipe_capacity": "管道能力", "pump_capacity": "泵能力",
          "drainage_route": "导排路线瓶颈", "verification": "验证证据检查",
          "substance_lookup": "附录A风险物质查询", "q_hj941": "HJ 941涉气/涉水Q值",
          "m_air": "大气工艺与防控评分", "m_water": "水工艺与防控评分",
          "grade_check": "风险等级复核"}
FIELD_LABELS = {
    "assessment_id": "评价范围编号", "assessment_scope": "评价范围、厂区、时点及来源文档",
    "assessment_record": "唯一介质评价记录", "assessment": "介质风险评价结果",
    "inventory_complete": "风险物质清单完整性", "scoring_complete": "防控评分清单完整性",
    "air": "大气", "water": "水",
    "medium": "环境介质", "name": "名称", "basis": "取值依据", "id": "标识", "parameters": "参数",
    "substances": "风险物质", "contributions": "物质分项", "indicators": "防控指标", "scenarios": "事故情景",
    "assessments": "介质评价", "segments": "导排设施", "checks": "验证项", "media": "介质分项",
    "mass_t": "最大存在量", "threshold_t": "临界量", "q": "风险物质比值Q", "contribution": "物质比值分项",
    "score": "评分合计", "process_score": "工艺评分", "m_score": "工艺与防控评分M",
    "grade": "分级结果", "q_grade": "Q分档", "m_grade": "M分档", "e_grade": "受体敏感程度E",
    "expression": "风险等级表征", "matched_rule": "采用规则", "matched_rules": "采用规则",
    "leak_m3": "泄漏液体体积", "fire_flow_l_s": "消防流量", "fire_duration_h": "消防持续时间",
    "rain_mm": "情景降雨量", "catchment_m2": "汇水面积", "runoff_coefficient": "径流系数",
    "other_flow_m3_h": "其他来水流量", "other_duration_h": "其他来水持续时间", "transferable_m3": "可靠转移量",
    "pool_total_m3": "事故池总容积", "pool_occupied_m3": "已占容积", "pool_reserved_m3": "不可用预留容积",
    "fire_m3": "消防水量", "rain_m3": "雨水量", "other_m3": "其他来水量", "required_m3": "所需收集容积",
    "available_m3": "可用容积", "margin_m3": "容积裕量", "shortfall_m3": "容积缺口", "capacity_sufficient": "本情景容量或能力是否足够",
    "area_m2": "有效内部面积", "height_m": "围堰高度", "displacement_warning_m3": "预警液位排挤体积",
    "displacement_control_m3": "控制液位排挤体积", "warning_height_m": "预警液位", "control_height_m": "控制液位",
    "warning_volume_m3": "预警液位容积", "control_volume_m3": "控制液位容积",
    "rate_kg_s": "泄漏速率", "duration_s": "泄漏持续时间", "available_mass_kg": "可泄漏库存",
    "density_kg_m3": "液体密度", "released_kg": "泄漏质量", "released_m3": "液体等效泄漏体积", "inventory_limited": "是否受库存限制",
    "accident_mg_l": "事故废水浓度", "normal_mg_l": "正常废水浓度", "normal_flow_m3_h": "正常废水流量",
    "max_mixed_mg_l": "混合浓度限值", "hydraulic_spare_m3_h": "剩余水力处理能力", "spare_load_kg_h": "剩余污染负荷",
    "accident_volume_m3": "待处理废水体积", "concentration_limit_flow_m3_h": "浓度约束允许流量",
    "load_limit_flow_m3_h": "负荷约束允许流量", "allowed_flow_m3_h": "允许处理流量", "mixed_mg_l": "混合浓度",
    "duration_h": "所需处理时间", "added_load_kg_h": "新增污染负荷", "distance_m": "水流路径距离",
    "velocity_m_s": "水流平均流速", "time_seconds": "平移时间（秒）", "time_minutes": "平移时间（分钟）", "time_hours": "平移时间（小时）",
    "population_500m": "500米范围人口", "population_5km": "5公里范围人口", "special_area_5km": "5公里特殊区域",
    "drinking_water_10km": "下游10公里饮用水保护区", "international_24h": "24小时流经范围跨国界",
    "sensitive_area_10km": "下游10公里敏感区域", "provincial_10km": "下游10公里跨省界", "vulnerable_location": "规定的脆弱地貌",
    "penalty_last_3y": "近三年适用处罚", "base_grade": "调整前企业等级", "penalty_adjustment_applied": "是否执行处罚调整",
    "collection_system_id": "收集系统", "controlling_scenario_ids": "控制情景", "width_m": "沟渠净宽", "depth_m": "计算水深",
    "slope": "能坡", "manning_n": "SI曼宁系数", "peak_inflow_m3_h": "峰值来水", "diameter_m": "管径", "fill_ratio": "充满度",
    "duty_flow_m3_h": "实际工况单泵流量", "operating_pumps": "运行泵数", "capacity_m3_h": "通水能力",
    "margin_m3_h": "能力裕量", "shortfall_m3_h": "能力缺口", "wetted_perimeter_m": "湿周", "hydraulic_radius_m": "水力半径",
    "bottleneck_ids": "瓶颈设施", "review_required": "是否待审核", "evidence_complete": "验证记录是否完整",
    "failed_checks": "未通过的验证项", "untested_checks": "未测试项", "missing_evidence": "缺少证据项",
    "missing_checks": "未登记项", "code": "验证代码", "applicable": "是否适用", "passed": "是否通过", "evidence": "证据记录",
    "seq": "附录A序号", "part": "附录A部分", "part_title": "附录A部分名称",
    "threshold_mark": "临界量依据标记", "threshold_basis": "临界量依据",
    "purity": "纯度/组分比例", "effective_mass_t": "折算纯物质存在量",
    "total_mass_t": "计入Q的存在量合计", "total_effective_mass_t": "计入Q的折算纯物质合计",
    "query": "查询词", "count": "数量", "excluded_count": "未计入数量",
    "listed_count": "重点监管危险工艺套数", "high_temp_pressure_count": "其他高温高压/易燃易爆工艺套数",
    "obsolete_count": "国家限期淘汰工艺设备套数", "process_score_raw": "工艺评分未封顶值",
    "listed": "重点监管危险工艺套数", "high_temp_pressure": "其他高温高压或易燃易爆工艺套数",
    "obsolete": "国家限期淘汰工艺设备套数",
    "process_score_capped": "工艺评分是否封顶", "control_score": "防控及事件评分合计",
    "process_counts": "工艺单元计数", "gas_monitoring": "有毒气体泄漏监控预警",
    "protection_distance_compliant": "防护距离是否符合", "accident_history": "近3年事件史",
    "interception_compliant": "截流措施是否符合", "accident_water_collection_compliant": "事故废水收集是否符合",
    "clean_wastewater_compliant": "清净废水系统是否符合", "rainwater_system_compliant": "雨水系统是否符合",
    "production_wastewater_treatment_compliant": "生产废水处理系统是否符合",
    "wastewater_destination": "废水排放去向", "hazardous_waste_management_compliant": "危废管理是否符合",
    "excluded": "未计入Q的物质", "reason": "原因", "matches": "匹配条目",
    "declared_grade": "申报等级", "declared_expression": "申报表征",
    "expected_grade": "按表5等级", "expected_expression": "按表5表征",
    "grade_matches": "等级是否一致", "expression_matches": "表征是否一致", "issues": "复核问题",
}
CHOICES = {
    "m_air": {
        "gas_monitoring": tuple(scoring.GAS_MONITORING_SCORES),
        "accident_history": tuple(scoring.AIR_HISTORY_SCORES),
    },
    "m_water": {
        "wastewater_destination": tuple(scoring.WATER_DESTINATION_SCORES),
        "accident_history": tuple(scoring.WATER_HISTORY_SCORES),
    },
}
FORMULAS = {
    "q": "Q=Σ（最大存在量÷临界量）", "m": "M=工艺评分+各防控及事件指标评分合计",
    "leak": "泄漏质量=min（泄漏速率×持续时间，可泄漏库存）；等效液体体积=质量÷密度",
    "accident_water": "消防水=3.6×流量×小时；雨水=雨量×面积×径流系数÷1000；所需容积=泄漏+消防水+雨水+其他来水−可靠转移量；可用容积=总容积−已占−预留",
    "bund": "预警液位=高度÷2，控制液位=高度×2÷3；相应容积=面积×液位−该液位的设施排挤体积",
    "travel": "水流平移时间=沿水流路径距离÷平均水流速度",
    "accident_water_scenarios": "各完整情景分别计算，取所需收集容积最大值，保留并列控制情景",
    "pump_capacity": "通水能力=实际系统工况下单泵流量×运行泵数",
    "drainage_route": "串联路线通水能力=各段能力最小值；与峰值来水比较",
    "substance_lookup": "按名称、别名或CAS检索HJ 941-2018附录A",
    "q_hj941": "Q=Σ（最大存在量×纯度÷附录A临界量）",
    "m_air": "M=min（表1工艺评分,30）+表2大气防控及事件评分",
    "m_water": "M=min（表1工艺评分,30）+表6水防控及事件评分",
    "grade_check": "按Q、M、E查HJ 941-2018表5，并与申报等级及表征比对",
}


def display_path(path):
    parts = path if isinstance(path, list) else re.findall(r"[^.\[\]]+", path)
    return " · ".join(f"第{int(part)+1}项" if isinstance(part, int) or str(part).isdigit()
                      else FIELD_LABELS.get(part, part) for part in parts)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(encoded(value) + "\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def engine_hash():
    return digest({name: hashlib.sha256((PACKAGE / name).read_bytes()).hexdigest()
                   for name in ("__init__.py", "engine.py", "assessments.py", "hj941_ops.py",
                                "validation.py", "provenance.json", "hj941/__init__.py",
                                "hj941/appendix_a.py", "hj941/appendix_a.json",
                                "hj941/scoring.py")}
                  | {"adapter": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()})


def lookup(value, path):
    if not isinstance(path, list) or not path:
        raise ValueError("引用 path 必须是非空字段/数组下标列表")
    for key in path:
        if isinstance(key, bool) or not isinstance(key, (str, int)):
            raise ValueError("path 只允许字段名称及非负整数下标")
        if isinstance(value, list) and type(key) is int and 0 <= key < len(value):
            value = value[key]
        elif isinstance(value, dict) and isinstance(key, str):
            value = value.get(key)
        else:
            return None
    return value


def convert(value, unit, key):
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        raise ValueError("必须逐字段引用台账叶子值，不能引用整个数组或对象")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if unit is not None:
            raise ValueError("布尔/文本引用不使用数值单位")
        return value
    target = unit_for(key)
    normalized = unit.replace("m3", "m³").replace("m2", "m²") if isinstance(unit, str) else unit
    if normalized not in SCALES or target not in SCALES or SCALES[normalized][0] != SCALES[target][0]:
        raise ValueError(f"参数 {key} 的单位须明确且可转换为 {target}：{unit}")
    converted = value * SCALES[normalized][1] / SCALES[target][1]
    if not math.isfinite(converted):
        raise ValueError("非有限数值不能用于计算")
    return converted


def unit_for(key):
    if key in UNITS:
        return UNITS[key]
    for suffix, unit in (("_m3_h", "m³/h"), ("_mg_l", "mg/L"), ("_kg_h", "kg/h"),
                         ("_m_s", "m/s"), ("_m3", "m³"), ("_m2", "m²"), ("_kg", "kg"), ("_m", "m")):
        if isinstance(key, str) and key.endswith(suffix):
            return unit
    return None


def leaves(value, prefix=""):
    if isinstance(value, dict):
        for key, child in value.items():
            yield from leaves(child, f"{prefix}.{key}" if prefix else key)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from leaves(child, f"{prefix}[{index}]")
    else:
        yield prefix, value


class CalculationStore:
    def __init__(self, root, facts):
        self.root, self.facts = Path(root), facts
        self.directory = self.root / "calculations"
        self.index_path = self.directory / "index.json"
        self.index = json.loads(self.index_path.read_text(encoding="utf-8")) if self.index_path.exists() else {}
        if not isinstance(self.index, dict) or any(
            not isinstance(identity, str) or not identity.strip()
            or not isinstance(revision, str) or re.fullmatch(r"[0-9a-f]{64}", revision) is None
            for identity, revision in self.index.items()
        ):
            raise ValueError("计算索引损坏：需要任务ID到64位修订摘要的对象")
        self.engine = engine_hash()

    @staticmethod
    def requirements(kind=None):
        kinds = [kind] if kind else list(OPERATIONS)
        if any(k not in OPERATIONS for k in kinds):
            raise ValueError("未知计算类型")
        nested = {"q": {"substances[]": ["name", "mass_t", "threshold_t", "basis"]},
                  "q_hj941": {"substances[]": ["name", "cas", "mass_t", "purity", "volatile", "basis"]},
                  "m": {"indicators[]": ["name", "score", "basis"]},
                  "enterprise_risk": {"assessments[]": list(OPERATIONS["risk_grade"][1])},
                  "accident_water_scenarios": {"scenarios[]": ["id", "parameters"], "scenarios[].parameters": list(OPERATIONS["accident_water"][1])},
                  "drainage_route": {"segments[]": ["id", "capacity_m3_h", "basis"]},
                  "verification": {"checks[]": ["code", "applicable", "passed", "evidence", "basis"],
                                   "required_codes": ["outlet_isolation", "backup_power", "diversion_test", "pump_test", "available_storage", "wastewater_disposal", "drill"]}}
        return {k: {"title": LABELS[k], "parameters": list(OPERATIONS[k][1]), "units": UNITS,
                    "nested_fields": nested.get(k, {}), "choices": CHOICES.get(k, {}),
                    "allowed_units": SCALES,
                    "note": "数字/调查布尔通过fact引用；计算依赖通过calculation引用；不补零；参数来源及审核声明保留。"}
                for k in kinds}

    def _artifact(self, identity):
        revision = self.index.get(identity)
        if not isinstance(revision, str) or len(revision) != 64 or any(c not in "0123456789abcdef" for c in revision):
            raise ValueError("计算不存在或索引损坏：" + identity)
        path = self.directory / f"{digest(identity)[:16]}-{revision}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        if digest(record) != revision or record["request"]["id"] != identity:
            raise ValueError("计算记录校验失败，请重新计算：" + identity)
        return record

    def _stale(self, identity, visiting=None):
        visiting = set() if visiting is None else visiting
        if identity in visiting:
            return True
        record = self._artifact(identity)
        if record["engine_hash"] != self.engine:
            return True
        if record["context"]["subject"] != self._subject():
            return True
        if any(digest(self.facts.get(k)) != h for k, h in record["fact_hashes"].items()):
            return True
        return any(self.index.get(k) != rev or self._stale(k, visiting | {identity})
                   for k, rev in record["dependencies"].items())

    def _subject(self):
        value = self.facts["enterprise"]["value"]
        return value.get("name") if isinstance(value, dict) else value if isinstance(value, str) else None

    def summary(self):
        return {"calculations": [dict(id=identity, revision=self.index[identity], stale=self._stale(identity),
                                     **self._artifact(identity)) for identity in self.index]}

    def references(self, stage):
        return [{"id": identity, "revision": self.index[identity], "stale": self._stale(identity)}
                for identity in self.index if stage in self._artifact(identity)["request"]["stages"]]

    def _validate_job(self, job):
        if not isinstance(job, dict) or set(job) - {"id", "kind", "stages", "scope", "review", "parameters"}:
            raise ValueError("计算任务字段不合法")
        if not isinstance(job.get("id"), str) or not job["id"].strip() or job.get("kind") not in OPERATIONS:
            raise ValueError("计算任务需要非空id和已支持的kind")
        scope = job.get("scope", {})
        if not isinstance(scope, dict) or set(scope) - {"risk_id", "scenario_id", "facility_id"} or any(not isinstance(v, str) or not v.strip() for v in scope.values()):
            raise ValueError("scope只允许非空risk_id、scenario_id、facility_id")
        stages = job.get("stages")
        if not isinstance(stages, list) or not stages or not all(isinstance(s, str) for s in stages):
            raise ValueError("stages 必须明确列出绑定章节，如06、08、12:水污染")
        for stage in stages:
            number, separator, direction = stage.partition(":")
            if number not in {f"{i:02d}" for i in range(1, 14)} or (separator and (number != "12" or not direction)) or stage == "12":
                raise ValueError("专项绑定必须指定12:方向，其余使用两位章号")
            if separator:
                risks = self.facts["risks"]
                if risks["status"] != "confirmed" or not isinstance(risks["value"], list):
                    raise ValueError("专项方向须来自已确认风险台账")
                scope = job.get("scope", {})
                scenes = [scene for risk in risks["value"]
                          if not scope.get("risk_id") or scope["risk_id"] == risk["id"]
                          for scene in risk["scenarios"]
                          if not scope.get("scenario_id") or scope["scenario_id"] == scene["id"]]
                if not any(direction in scene["directions"] for scene in scenes):
                    raise ValueError("专项方向不在本任务风险场景的台账中")
        if "scenario_id" in scope and "risk_id" not in scope:
            raise ValueError("场景必须同时指定风险源")
        if "risk_id" in scope:
            risks = self.facts["risks"]
            match = [r for r in risks["value"] or [] if isinstance(r, dict) and r.get("id") == scope["risk_id"]] if isinstance(risks["value"], list) else []
            if risks["status"] != "confirmed" or len(match) != 1 or ("scenario_id" in scope and not any(s["id"] == scope["scenario_id"] for s in match[0]["scenarios"])):
                raise ValueError("风险源/事故场景须来自已确认台账")

    def run(self, payload):
        if not isinstance(payload, dict) or set(payload) != {"subject", "site", "as_of", "jobs"}:
            raise ValueError("计算请求需要subject、site、as_of、jobs")
        if not isinstance(payload["subject"], str) or not payload["subject"].strip() or payload["subject"] != self._subject():
            raise ValueError("subject须与enterprise.value.name中的本企业名称一致")
        if not isinstance(payload["site"], str) or not payload["site"].strip():
            raise ValueError("必须明确计算厂区site")
        date.fromisoformat(payload["as_of"])
        jobs = payload["jobs"]
        if not isinstance(jobs, list) or not jobs:
            raise ValueError("jobs必须为非空数组")
        ids = []
        for job in jobs:
            self._validate_job(job)
            if job["id"] in ids:
                raise ValueError("任务id不得重复")
            ids.append(job["id"])
        # Validate the prospective graph before changing any current revision.
        graph = {identity: set(self._artifact(identity)["dependencies"]) for identity in self.index if identity not in ids}
        def dependency_ids(value):
            if isinstance(value, dict):
                if isinstance(value.get("calculation"), str):
                    yield value["calculation"]
                else:
                    for child in value.values():
                        yield from dependency_ids(child)
            elif isinstance(value, list):
                for child in value:
                    yield from dependency_ids(child)
        for job in jobs:
            graph[job["id"]] = set(dependency_ids(job.get("parameters")))
        def check_cycle(identity, visiting, checked):
            if identity in visiting:
                raise ValueError("计算依赖不得形成循环：" + identity)
            if identity not in checked:
                for parent in graph.get(identity, []):
                    check_cycle(parent, visiting | {identity}, checked)
                checked.add(identity)
        checked = set()
        for identity in graph:
            check_cycle(identity, set(), checked)
        context = {key: payload[key] for key in ("subject", "site", "as_of")}
        results = []
        for position, job in enumerate(jobs):
            sources, fact_hashes, dependencies = [], {"enterprise": digest(self.facts["enterprise"])}, {}
            if job.get("scope", {}).get("risk_id") or any(s.startswith("12:") for s in job["stages"]):
                fact_hashes["risks"] = digest(self.facts["risks"])
            review_flags = [self.facts["enterprise"]["status"] == "confirmed"]
            def resolve(value, path):
                key = next((part for part in reversed(path) if isinstance(part, str)), "")
                if isinstance(value, dict) and "fact" in value:
                    if set(value) - {"fact", "path", "unit"} or value["fact"] not in self.facts:
                        raise ValueError("未知资料引用字段/分组")
                    record = self.facts[value["fact"]]
                    original = lookup(record["value"], value.get("path"))
                    fact_hashes[value["fact"]] = digest(record)
                    converted = convert(original, value.get("unit"), key)
                    sources.append({"parameter": path, "fact": value["fact"], "path": value["path"],
                                    "source": record["source"], "status": record["status"], "unit": value.get("unit"),
                                    "canonical_unit": unit_for(key), "original_value": original, "value": converted})
                    review_flags.append(record["status"] == "confirmed" and bool(record["source"].strip()))
                    return converted
                if isinstance(value, dict) and "calculation" in value:
                    if set(value) != {"calculation", "path"}:
                        raise ValueError("计算引用只允许calculation与path")
                    identity = value["calculation"]
                    if not isinstance(identity, str) or identity in ids[position:]:
                        raise ValueError("不能引用自己或本批次尚未执行的任务")
                    parent = self._artifact(identity)
                    dependencies[identity] = self.index[identity]
                    if self._stale(identity) or parent["context"] != context:
                        raise ValueError("前序计算已失效或企业/厂区/时点不一致")
                    for field in ("risk_id", "scenario_id", "facility_id"):
                        a, b = job.get("scope", {}).get(field), parent["request"].get("scope", {}).get(field)
                        if b and a != b:
                            raise ValueError("前序计算风险场景或设施不一致")
                    parent_medium = parent["result"].get("values", {}).get("medium") or parent["result"].get("substituted_parameters", {}).get("medium")
                    if parent["result"]["status"] not in {"computed", "needs_review"}:
                        raise ValueError("前序计算没有可引用结果")
                    refpath = value["path"]
                    if not isinstance(refpath, list) or not refpath or refpath[0] not in {"values", "substituted_parameters"}:
                        raise ValueError("只能引用计算值或实际代入参数")
                    original = lookup(parent["result"], refpath)
                    converted = convert(original, unit_for(refpath[-1]), key)
                    review_flags.append(parent["result"]["status"] == "computed")
                    sources.append({"parameter": path, "calculation": identity, "path": refpath,
                                    "source": f"计算{identity}@{self.index[identity]}", "original_value": original,
                                    "value": converted, "canonical_unit": unit_for(key), "medium": parent_medium})
                    return converted
                if isinstance(value, dict):
                    return {k: resolve(v, path + [k]) for k, v in value.items()}
                if isinstance(value, list):
                    return [resolve(v, path + [i]) for i, v in enumerate(value)]
                if key == "confirmed_complete" and isinstance(value, bool):
                    return value
                if isinstance(value, (int, float, bool)):
                    raise ValueError("数字及调查布尔参数必须引用台账，不能直接填写：" + str(path))
                return value
            try:
                parameters = resolve(job.get("parameters"), [])
                for source in sources:
                    if source.get("medium"):
                        container = lookup(parameters, source["parameter"][:-1]) if len(source["parameter"]) > 1 else parameters
                        expected_medium = container.get("medium") if isinstance(container, dict) else None
                        if expected_medium != source["medium"]:
                            raise ValueError("前序计算环境介质不一致或接收参数未注明介质")
                result = calculate({"id": job["id"], "kind": job["kind"], "parameters": parameters})
                if result["status"] in {"computed", "needs_review"}:
                    result["engine_status"] = result["status"]
                    reviewed = isinstance(job.get("review"), str) and bool(job["review"].strip())
                    if not reviewed or not review_flags or not all(review_flags):
                        result["status"] = "needs_review"
                        result["warnings"].append("待核实：参数来源或本次计算范围尚未全部确认；仅为试算。")
            except (ValueError, TypeError, KeyError, OverflowError, IndexError) as error:
                result = {"id": job["id"], "kind": job["kind"], "status": "invalid", "error": str(error)}
            artifact = {"request": job, "context": context, "engine_hash": self.engine, "fact_hashes": fact_hashes,
                        "dependencies": dependencies, "sources": sources, "result": result}
            revision = digest(artifact)
            atomic_json(self.directory / f"{digest(job['id'])[:16]}-{revision}.json", artifact)
            self.index[job["id"]] = revision
            results.append(result)
        atomic_json(self.index_path, self.index)
        return {"status": "computed" if all(r["status"] == "computed" for r in results) else "incomplete", "results": results}

    def report(self, stage):
        lines, warnings = [], []
        def cell(value):
            if isinstance(value, bool):
                return "是" if value else "否"
            return (encoded(value) if isinstance(value, (dict, list, bool)) or value is None else str(value)).replace("|", "\\|").replace("\n", " ").replace("\r", " ")
        for index, ref in enumerate(self.references(stage), 1):
            if ref["stale"]:
                raise ValueError("计算已失效，请重新计算：" + ref["id"])
            artifact = self._artifact(ref["id"])
            result = artifact["result"]
            lines += [f"计算记录 {cell(ref['id'])}：{LABELS[result['kind']]}〔正文〕",
                      f"企业：{cell(artifact['context']['subject'])}；厂区：{cell(artifact['context']['site'])}；时点：{artifact['context']['as_of']}。〔正文〕",
                      f"记录版本：{ref['revision'][:12]}；状态：{ {'computed': '计算完成', 'needs_review': '试算待核实', 'missing_parameters': '参数待补充', 'invalid': '参数无效'}[result['status']]}；仅用于筛算，仍需人工审定。〔正文〕"]
            if result["status"] in {"invalid", "missing_parameters"}:
                message = "待补充/待核实：" + cell(result.get("error", result.get("missing_parameters")))
                lines.append(message + "〔正文〕")
                warnings.append(f"计算{ref['id']}：{message}")
                continue
            lines += [f"计算式：{cell(FORMULAS.get(result['kind'], result['formula']))}〔正文〕",
                      f"表{stage.split(':')[0]}-计{index} {LABELS[result['kind']]}输入及结果〔表题〕",
                      "| 项目 | 值 | 单位/来源 |", "|---|---|---|"]
            for source in artifact["sources"]:
                source_text = (f"计算记录{source['calculation']}（版本{artifact['dependencies'][source['calculation']][:12]}）"
                               if "calculation" in source else source["source"])
                lines.append(f"| 输入：{cell(display_path(source['parameter']))} | {cell(source['value'])} | {cell(source.get('canonical_unit') or '')}；{cell(source_text)} |")
            for key, value in leaves(result["values"]):
                lines.append(f"| 结果：{cell(display_path(key))} | {cell(value)} | {cell(unit_for(key.rsplit('.', 1)[-1]) or '')} |")
            if result["values"].get("capacity_sufficient") is False:
                lines.append("本情景容量/能力不足，应保留缺口并提出核实或整改事项。〔正文〕")
            for message in result["warnings"]:
                lines.append(cell(message) + "〔正文〕")
            if result["status"] == "needs_review":
                lines.append("待核实：本次结果为试算，不能自动作为已确认风险等级或设施合格结论。〔正文〕")
                warnings.append("计算待核实：" + ref["id"])
        return "\n".join(lines), warnings
