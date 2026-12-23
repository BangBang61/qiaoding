"""Registered fields and exact label aliases; no table-number assumptions."""
import json
from functools import lru_cache
from pathlib import Path
import re
import unicodedata


def clean(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).strip(":：")


# Placeholder/negation wording used in source tables instead of naming a real
# entity (e.g. 保护目标="无", 生态环境="项目不涉及"). Match normalized exact
# text only; never filter names merely containing 无/空 (e.g. 空压机、无锡某公司).
PLACEHOLDER_ENTITY_NAMES = frozenset({
    "无", "空", "暂无", "没有", "不存在", "不涉及", "项目不涉及", "未涉及", "不适用",
    "无保护目标", "无环境保护目标", "无敏感目标", "无环境敏感目标",
    "无受体", "无环境风险受体", "无风险受体",
    "/", "—", "–", "-", "--", "N/A", "NA",
})
_PLACEHOLDER_ENTITY_NAMES = frozenset(clean(name).casefold() for name in PLACEHOLDER_ENTITY_NAMES)


def is_placeholder_entity_name(value: object) -> bool:
    """Whether a cell value is placeholder/negation rather than an entity name."""
    if not isinstance(value, str):
        return False
    normalized = clean(value).strip("。.;；,，、").casefold()
    return normalized in _PLACEHOLDER_ENTITY_NAMES


# A field is registered by collection, name, and its source labels.
FIELDS = {
    "company": {
        "name": "单位名称|企业名称|公司名称|建设单位名称",
        "nature": "企业性质|经济性质|公司类型",
        "credit_code": "统一社会信用代码|社会信用代码",
        "organization_code": "组织机构代码|组织机构编码",
        "legal_representative": "法定代表人|法人代表",
        "established_date": "成立日期|成立时间|注册日期",
        "site_address": "厂址|厂区地址|生产地址",
        "address": "单位地址|企业地址|公司地址|地址",
        "registered_address": "注册地址|住所",
        "registered_capital": "注册资本|注册资金",
        "registration_status": "登记状态|经营状态|企业状态",
        "longitude": "中心经度|厂址经度|经度",
        "latitude": "中心纬度|厂址纬度|纬度",
        "industry_name": "所属行业|行业类别|行业名称",
        "industry_code": "行业代码",
        "production_scale_statement": "生产规模|建设规模|设计规模",
        "employee_count": "职工人数|员工人数|从业人数",
        "incident_history": "历史事故|事故历史|突发环境事件历史",
        "emergency_phone": "24小时应急电话|应急值班电话|报警电话",
    },
    "projects": {"name": "项目名称", "owner": "建设单位", "approval_number": "批复文号|环评批复文号", "acceptance": "验收情况|验收文号|验收类型", "construction_status": "建设状态"},
    "products": {"name": "产品名称|名称", "capacity": "生产规模|产能|生产能力|设计产能|实际产能", "capacity_basis": "产能口径", "storage_conditions": "储存条件", "storage_mode": "储存方式", "max_storage": "最大储存量|最大储量", "location": "储存地点|存放地点"},
    "materials": {"group": "分组|类别", "name": "物料名称|原料名称|原辅料名称|名称", "state": "状态|物态", "specification": "规格|浓度|规格/浓度", "annual_usage": "年用量|年消耗量|年消耗量(t/a)|年用量(t)", "storage_conditions": "储存条件", "storage_mode": "储存方式", "max_storage": "最大储存量|最大储量", "location": "储存地点|存放地点", "transport": "运输方式", "usage": "用途"},
    "tanks": {"area": "罐区|罐区名称", "material": "物料名称|储存物料|名称", "tank_number": "罐号|储罐编号", "type": "储罐形式|储罐类型|形式|类型", "count": "储罐数量|数量|个数", "per_tank_volume": "单罐容积|容积|单罐容量", "per_tank_storage": "单罐最大储量|单罐最大储存量", "group_storage": "罐组最大储量|合计最大储量", "bund": "围堰|围堰尺寸|围堰尺寸(m)|围堰标识"},
    "warehouses": {"name": "仓库名称|名称", "area": "面积|占地面积|建筑面积", "description": "建设内容", "materials": "存放物料|储存物料", "max_storage": "最大储量|最大储存量", "location": "位置|地点"},
    "wastes": {"producer": "产生企业|产生单位", "source": "产生环节|来源", "name": "废物名称|固废名称|名称", "category": "类别|一般/危险类别", "hw_category": "HW类别|废物类别", "code": "废物代码|危废代码|代码", "quantity": "产生量|年产生量|产生量(t/a)", "year": "年度|年份", "disposal": "处置方式|处置措施|处理方式", "recipient": "处置单位|接收单位"},
    "receptors": {"category": "环境类别|环境要素|类别|保护类别", "name": "保护目标|环境保护目标|环境风险受体|敏感受体|敏感目标|受体名称|受体|目标名称|名称", "direction": "方位|相对方位|相对厂址方位", "distance": "距厂界距离|距离|距厂距离|相对厂址距离|距厂界最近距离|距厂界最短距离", "distance_basis": "距离基准", "population": "人口|人口规模|人数|规模/人", "scale": "规模|水体规模", "standard": "环境标准|执行标准|环境级别", "scope": "范围"},
    "prevention_measures": {"area": "项目/区域|区域|项目|设施", "description": "已采取的措施|已采取的风险防范措施|风险防范措施|措施", "implementation_status": "实施状态", "parameters": "参数"},
    "emergency_people": {"name": "姓名", "duty": "应急职责|应急职务|应急救援职务|应急救援职责|职责", "position": "职务|岗位", "office_phone": "岗位电话|办公电话|固定电话", "mobile_phone": "移动电话|手机|手机号|联系电话|联系方式|电话", "group": "所属组|组别"},
    "external_contacts": {"category": "分类|类别", "name": "单位名称|名称", "duty": "职责", "person": "联系人", "phone": "联系方式|联系电话|电话"},
    "resources": {"category": "类别|分类", "group": "分组", "name": "名称|物资名称|器材名称", "model": "型号|规格型号|规格", "quantity": "数量|储备数量", "unit": "单位", "location": "存放地点|存放位置|地点", "custodian": "保管人|负责人", "phone": "电话|联系电话"},
    "risk_scenarios": {"unit": "风险单元|风险源", "event": "事件类型|事故类型|突发环境事件类型", "cause": "诱因|风险因素", "worst_case": "最坏情景|最坏情形|事件引发或次生突发环境事件的最坏情景"},
    "risk_pathways": {"event": "事故类型|事件类型", "pathway": "风险途径|传播途径"},
    "response_levels": {"level": "响应级别|响应等级", "condition": "分级条件|启动条件", "content": "响应内容", "scope": "适用范围"},
    "leak_controls": {"position": "部位|泄漏部位", "type": "形式|泄漏形式", "method": "方法|堵漏方法"},
    "monitoring_plans": {"element": "环境要素|监测类别", "factor": "监测因子|监测项目", "point": "监测点位|监测点", "frequency": "监测频次|频次", "duration": "监测时段|监测时间", "organization": "执行单位|监测单位", "trigger": "启动条件"},
    "aftercare": {"object": "处置对象", "measure": "处置措施", "supervision": "监督监管|监管单位"},
    "site_plans": {"area": "区域|地点|发生区域/位置|发生区域", "scenario": "场景|事故类型|突发环境事件类型", "risk_analysis": "事故特征|风险分析|突发环境事件特征", "signs": "突发环境事件征兆", "season": "发生季节", "secondary_events": "可能发生的次生、衍生突发环境事件", "procedure": "应急程序|应急处置程序", "measures": "现场应急处置措施|应急处置措施|处置措施", "precautions": "注意事项|防护要求", "contact": "现场应急联络"},
    "processes": {"name": "工艺名称|工艺", "description": "工艺流程|工艺说明"},
    "environmental_facilities": {"name": "设施名称", "type": "设施类型", "description": "建设内容|设施说明", "capacity": "处理能力|有效容积|总容积|可用容积", "implementation_status": "实施状态"},
    "drainage_connections": {"from": "起点", "to": "去向|终点", "relation": "排水关系|关系类型"},
    "extensions": {"label": "原标签", "value": "原值"},
}

FIELDS['equipment'] = dict(name='设备名称|生产设备名称|主要设备名称|名称', model='设备型号|规格型号|规格及型号|型号|规格', quantity='设备数量|数量|台数', unit='计量单位|单位', process='所属工艺|生产工序|所属工序|工艺|工序', location='安装位置|安装地点|设备位置|所在位置|位置|地点')
FIELDS['rectifications'] = dict(problem='存在问题|存在问题及需要整改的内容|问题描述|问题|隐患问题|隐患内容', measure='整改措施|整改内容|整改要求|改进措施|整改方案', responsible_person='责任人|整改责任人|负责人', deadline='整改期限|整改时间|完成期限|计划完成时间|整改时限', completion_status='完成情况|整改完成情况|整改情况|完成状态|整改状态', facility='涉及设施|相关设施|设施名称|整改设施')
FIELDS['drills'] = dict(name='演练名称|演练项目|名称', date='演练日期|演练时间|日期', problem='存在问题|发现问题|演练问题|演练暴露的问题|暴露的问题|问题描述|问题', measure='改进措施|整改措施|解决措施|改进建议', completion_status='完成情况|整改完成情况|改进情况|完成状态')

FIELDS['resources'].update(brand='品牌', function='主要功能|功能', expiry_date='有效期|有效日期|到期日期')
for _notes_collection in ('materials', 'products', 'resources'):
    FIELDS[_notes_collection]['notes'] = '备注|说明备注'
FIELDS['source_assertions'] = dict(kind='陈述类型', statement='来源陈述', substance='物质名称', quantity='陈述存量', quantity_scope='存量范围', q_expression='Q表达式', grade='来源等级', assessment_basis='评估依据')

# Explicit assessment identifiers link survey, inventory and scoring tables.
# Generic storage, historical grades and measure descriptions are not inputs.
_RISK_SCOPE = dict(
    assessment_id='评价范围编号|评价编号|评价对象编号|评估范围编号|评价单元编号',
    medium='评价介质|环境介质|介质类型|环境要素')
FIELDS['risk_substances'] = dict(**_RISK_SCOPE,
    name='风险物质名称|物质名称|危险物质名称|危险物质|危险废物名称|废物名称|危废名称|化学品名称|物料名称|名称',
    mass_t='评价最大存在量|风险物质最大存在量|风险物质最大存在总量|最大存在总量|最大存在量|最大储存总量|最大存储总量|最大储存量|最大存储量|最大贮存量|最大存放量|最大储量|存在量|在线量|存量',
    threshold_t='评价临界量|风险物质临界量|临界量',
    basis='临界量依据|临界量标准|临界量来源|临界量口径|风险物质取值依据|取值依据|依据')
FIELDS['risk_scores'] = dict(**_RISK_SCOPE,
    name='防控评分指标|风险评分指标|风险防控指标|风险控制指标|风险防控措施|防控措施|控制指标|评估指标|评价指标|评分指标|评分项目|防控指标|指标名称|指标|项目',
    score='指标分值|防控指标分值|指标得分|评分|分值|得分',
    basis='指标评分依据|评分依据|指标依据|依据')
FIELDS['risk_assessments'] = dict(**_RISK_SCOPE,
    inventory_complete='风险物质清单完整|风险物质清单是否完整',
    scoring_complete='防控评分清单完整|防控评分清单是否完整', process_score='生产工艺评分|工艺评分',
    population_500m='500米范围人口|500m范围人口', population_5km='5公里范围人口|5km范围人口',
    special_area_5km='5公里特殊区域|5公里是否有特殊区域',
    drinking_water_10km='下游10公里饮用水保护区', international_24h='24小时流经范围跨国界',
    sensitive_area_10km='下游10公里敏感区域', provincial_10km='下游10公里跨省界',
    vulnerable_location='规定的脆弱地貌', penalty_last_3y='近三年适用处罚|近三年是否有适用处罚')
BOOLEAN_FIELDS = {f'risk_assessments.{name}' for name in (
    'inventory_complete', 'scoring_complete', 'special_area_5km', 'drinking_water_10km',
    'international_24h', 'sensitive_area_10km', 'provincial_10km', 'vulnerable_location', 'penalty_last_3y')}

# Writing facts with explicit engineering meanings; these are also calculation
# inputs. Generic storage/capacity fields must never substitute for them.
CALCULATION_FIELDS = {
    "tanks": {
        "rate_kg_s": "泄漏速率", "duration_s": "泄漏持续时间",
        "available_mass_kg": "本情景可泄漏库存", "density_kg_m3": "泄漏液体密度",
    },
    "environmental_facilities": {
        "area_m2": "围堰有效内部面积", "height_m": "围堰高度",
        "displacement_warning_m3": "预警液位排挤体积", "displacement_control_m3": "控制液位排挤体积",
        "leak_m3": "情景泄漏液体体积", "fire_flow_l_s": "消防流量", "fire_duration_h": "消防持续时间",
        "rain_mm": "情景降雨量", "catchment_m2": "汇水面积", "runoff_coefficient": "径流系数",
        "other_flow_m3_h": "其他来水流量", "other_duration_h": "其他来水持续时间",
        "transferable_m3": "可靠转移容积", "pool_total_m3": "事故池总容积",
        "pool_occupied_m3": "事故池已占容积", "pool_reserved_m3": "事故池预留容积",
        "accident_mg_l": "事故废水浓度", "normal_mg_l": "正常废水浓度", "normal_flow_m3_h": "正常废水流量",
        "max_mixed_mg_l": "混合浓度限值", "hydraulic_spare_m3_h": "剩余水力处理能力",
        "spare_load_kg_h": "剩余污染负荷", "accident_volume_m3": "待处理事故废水体积",
        "channel_width_m": "沟渠净宽", "channel_depth_m": "沟渠计算水深", "channel_slope": "沟渠能坡",
        "channel_manning_n": "沟渠曼宁系数", "pipe_diameter_m": "重力管内径", "pipe_fill_ratio": "重力管充满度",
        "pipe_slope": "重力管能坡", "pipe_manning_n": "重力管曼宁系数",
        "duty_flow_m3_h": "实际工况单泵流量", "operating_pumps": "运行泵数", "peak_inflow_m3_h": "峰值来水流量",
    },
    "drainage_connections": {"distance_m": "水流路径距离", "velocity_m_s": "水流平均流速"},
}
for _collection, _fields in CALCULATION_FIELDS.items():
    FIELDS[_collection].update(_fields)

DIMENSIONLESS_FIELDS = {
    "environmental_facilities.runoff_coefficient", "environmental_facilities.channel_slope",
    "environmental_facilities.pipe_slope", "environmental_facilities.pipe_fill_ratio",
}

RULE_CONFIG_PATH = Path(__file__).with_name("aliases-v0.2.json")
_rule_config = json.loads(RULE_CONFIG_PATH.read_text(encoding="utf-8"))
RULES_VERSION = _rule_config["rules_version"] + "+operational-v1+risk-grading-v1"
for _path, _aliases in _rule_config["aliases"].items():
    _collection, _field = _path.split(".", 1)
    if _collection not in FIELDS or _field not in FIELDS[_collection] or not isinstance(_aliases, list) or any(not isinstance(alias, str) or not alias.strip() for alias in _aliases):
        raise ValueError(f"Invalid enterprise fact alias configuration: {_path}")
    FIELDS[_collection][_field] += "|" + "|".join(_aliases)

for _collection, _fields in FIELDS.items():
    if _collection not in {"company", "extensions"}:
        _fields.setdefault("site", "厂区|厂区名称")
        _fields.setdefault("year", "年度|年份|统计年度")


COLLECTIONS = tuple(k for k in FIELDS if k != "company")
# Field that names each detail entity; a placeholder value there means the
# record is a negation/empty row, not an entity.
ENTITY_NAME_FIELDS = {
    "receptors": "name", "materials": "name", "products": "name",
    "equipment": "name", "warehouses": "name", "wastes": "name",
    "resources": "name", "external_contacts": "name", "emergency_people": "name",
    "risk_substances": "name", "environmental_facilities": "name",
    "processes": "name", "projects": "name", "drills": "name",
    "tanks": "material",
}
OPERATIONAL_COLLECTIONS = {"equipment", "rectifications", "drills"}
STATEMENTS = OPERATIONAL_COLLECTIONS | {"source_assertions", "risk_scenarios", "risk_pathways", "response_levels", "leak_controls", "monitoring_plans", "aftercare", "site_plans"}
NUMERIC = {
    "equipment.quantity", "source_assertions.quantity", "company.employee_count", "company.longitude", "company.latitude", "products.capacity", "products.max_storage",
    "materials.annual_usage", "materials.max_storage", "tanks.count", "tanks.per_tank_volume", "tanks.per_tank_storage", "tanks.group_storage",
    "warehouses.area", "warehouses.max_storage", "wastes.quantity", "receptors.distance", "receptors.population", "resources.quantity", "environmental_facilities.capacity",
}
TEMPORAL_COMPANY = {"nature", "legal_representative", "site_address", "address", "registered_address", "production_scale_statement", "employee_count", "incident_history", "emergency_phone"}
NUMERIC.update(f"{collection}.{name}" for collection, fields in CALCULATION_FIELDS.items() for name in fields)
NUMERIC.update({'risk_substances.mass_t', 'risk_substances.threshold_t', 'risk_scores.score',
                'risk_assessments.process_score', 'risk_assessments.population_500m', 'risk_assessments.population_5km'})


@lru_cache(maxsize=8192)
def _label_key(label: str) -> str:
    normalized = clean(label)
    # SI expressions such as s/m^(1/3) contain nested parentheses.
    while re.search(r"\([^()]*\)", normalized):
        normalized = re.sub(r"\([^()]*\)", "", normalized)
    return normalized


_FIELD_INDEX: dict[str, dict[str, str]] = {}


def _field_index(collection: str) -> dict[str, str]:
    """Normalized label -> field name, built once per collection.

    Building this set inside match_field made every header/cell lookup re-run
    the label normalizer for all registered labels, which dominated extraction
    time on table-heavy documents.
    """
    index = _FIELD_INDEX.get(collection)
    if index is None:
        index = {}
        for name, labels in FIELDS[collection].items():
            for item in labels.split("|"):
                index.setdefault(_label_key(item), name)
        _FIELD_INDEX[collection] = index
    return index


def match_field(collection: str, label: str) -> str | None:
    return _field_index(collection).get(_label_key(label))


def registered(path: str) -> bool:
    parts = path.split(".")
    return len(parts) == 2 and parts[0] in FIELDS and parts[1] in FIELDS[parts[0]]
