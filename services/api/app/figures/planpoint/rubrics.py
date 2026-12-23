"""图型判定规则（rubric）：给模型“怎么判断”，而不是“标哪些固定对象”。"""

from __future__ import annotations

FIGURE_TYPES: dict[str, dict] = {
    "risk": {
        "title": "风险源分布图",
        "marker": "hazard",
        "max_annotations": 20,
        "roles": (
            "hazardous_storage", "storage", "process",
            "treatment", "spill_control", "other",
        ),
        "rubric": """判断图中哪些位置属于“可能造成突发环境事件的风险源”：
- 危险物质/危险废物的储存、使用、装卸位置；
- 原料、成品、固废的储存区域；
- 投料、混合、分散、灌装、包装等产生污染物或易泄漏的工序；
- 废气、废水治理设施，排气筒，事故废水/初期雨水收集设施。
依据图上的文字标签、房间名、设备名、红色/高亮区域、排气筒编号、管线等可见证据。

粒度要求：
- 按“风险单元/区域”标注，不要逐台设备标注；
- 同一区域的多台同类设备（如 5 台混合机）合并成一个点，名称用“混合机区”这种区域名；
- 优先标 5～10 个最重要的风险单元，不要为了凑数把每台设备都列上；
- 压缩空气机、普通包装机等不产生污染物、不储存危险物质的设备不要标。

排除：图例（重点防渗、废气走向、污水走向等）、图题、道路名、门、比例尺、绿化带；
普通办公区除非明确存放危险物质。""",
    },
    "materials": {
        "title": "应急物资分布图",
        "marker": "material",
        "max_annotations": 30,
        "roles": ("fire", "first_aid", "ppe", "spill", "lighting", "other"),
        "rubric": """判断图中应急物资的存放点，包括灭火器、消火栓、消防锹/镐、急救箱、
防护用品、防尘口罩、沙袋、应急照明、应急车辆等。
依据：图上的物资名称文字；如果没有文字标签，可按标准布置规则给出候选位置，
常见位置是门口、走道、办公室、仓库、车间通道、配电室。

粒度要求：
- 按“存放点”标注，不按物品种类逐一标；
- 同一个存放点存放多种物资时只标一个点，名称写“应急物资点”或具体柜/箱名称；
- 优先标 6～12 个主要存放点，覆盖车间、仓库、办公区、门口。

排除：图例、图题、道路名、设备内部、绿化带；不要把普通生产设备当成物资点。""",
    },
    "drainage": {
        "title": "雨污分流管网图",
        "marker": "drainage",
        "max_annotations": 20,
        "max_lines": 12,
        "roles": ("valve", "outlet", "gutter", "pool", "manhole", "other"),
        "line_roles": ("rain", "sewage", "accident", "other"),
        "rubric": """识别图中与雨污分流相关的管线和附属设施：
- 管线：雨水管道/雨水沟/雨水槽（rain）、污水管道（sewage）、事故废水/消防废水导流管线（accident）；
- 点位：切换阀/切断阀/阀门、雨水排口/污水排口、雨水槽/明沟/导流沟、事故池/集水池/循环水池/初期雨水池/化粪池、检查井。

要求：
- 管线必须沿图上可见的线条、颜色或文字标注描绘，points 按水流方向从起点到去向排列；
- 图上没有画出的管线不要按常识补画；没有标注的阀门、排口不要臆造；
- 图上没有任何雨污管线或设施信息时，sufficient 填 false，在 gaps 写清缺什么；
- 排除：图例、图题、比例尺、道路名、门、绿化带。""",
    },
    "accident_water": {
        "title": "事故废水收集和导流图",
        "marker": "accident_water",
        "max_annotations": 20,
        "max_lines": 12,
        "roles": ("valve", "pool", "berm", "gutter", "outlet", "other"),
        "line_roles": ("accident", "other"),
        "line_role_labels": {
            "accident": "事故废水导流路径",
            "other": "其他管线",
        },
        "role_labels": {
            "valve": "切断阀/阀门",
            "pool": "事故池",
            "berm": "围堰",
            "gutter": "导流沟",
            "outlet": "排口",
            "other": "其他设施",
        },
        "line_labels": {
            "accident": "事故废水导流路径",
            "other": "其他管线",
        },
        "prompt": {
            "route_noun": "导流路径",
            "route_short": "导流路径",
            "direction_phrase": "事故废水流动方向",
            "direction_noun": "导流方向",
            "origin": "起点（事故风险单元/围堰内/危险物质储存或装卸区/泄漏点）",
            "target": "终点（事故池/应急池/收集池/切换阀处）",
            "ocr_examples": "事故池”“导流沟”“围堰”“切断阀",
            "visual_features": "导流沟、围堰、管线、箭头或事故池",
            "rule_basis": "围堰范围、事故风险单元、通道和事故池位置，按“事故废水由泄漏区经围堰/导流沟导入事故池”的原则推断",
            "missing_structures": "无法辨认事故池、围堰、导流沟或阀门等收集导流设施",
            "no_fabricate": "不要凭图外资料臆造图上没有的事故池、围堰或管线走向。",
        },
        "rubric": """识别图中与事故废水收集、导流和截断相关的路径与设施：
- 导流路径（lines）：事故废水/消防废水从事故风险单元（危废间、生产车间、原料仓库、装卸区等）经围堰内、导流沟、导流管或通道流向事故池/应急池/收集池的路径；role 取 accident（事故废水导流路径）或 other；
- 设施（annotations）：事故池/应急池/收集池/初期雨水池（pool）、围堰/围挡/挡水坎（berm）、导流沟/导流槽/明沟（gutter）、切断阀/切换阀/闸阀（valve）、雨水排口/污水排口（outlet）、其他（other）。

方向与依据要求：
- 路径 points 必须按事故废水流动方向从起点（泄漏区/风险单元/围堰内）排列到终点（事故池或阀门/排口），箭头画在终点；不要画反；
- 优先描绘图上已有的导流沟、导流管、事故废水管线、围堰和事故池；
- 底图未画出导流路径但能辨认事故池或风险单元时，可按围堰、通道和池体位置以 evidence_type 填 "rule" 推断，并在 evidence 写明起点、终点和走向依据；
- 围堰标在围堰所在位置（围堰边线或围合区域中心），名称写具体（如“危废间围堰”）；
- 图上没有事故池、围堰、导流沟、阀门等任何收集导流设施信息时 sufficient 填 false，lines 与 annotations 留空，在 gaps 写清缺什么，不要臆造；
- 排除：图例、图题、比例尺、道路名、绿化带、普通生产设备。""",
    },
    "evacuation": {
        "title": "应急疏散路线图",
        "marker": "evacuation",
        "max_annotations": 20,
        "max_lines": 16,
        "roles": ("assembly", "exit", "warning", "windsock", "other"),
        "line_roles": ("main", "alternate", "other"),
        "line_role_labels": {
            "main": "主疏散路线",
            "alternate": "备用疏散路线",
            "other": "其他路线",
        },
        "prompt": {
            "route_noun": "疏散路线",
            "route_short": "疏散线",
            "direction_phrase": "疏散行进方向",
            "direction_noun": "疏散方向",
            "origin": "起点（车间/房间/风险区域）",
            "target": "终点（出口/大门/集合点）",
            "ocr_examples": "安全出口”“集合点",
            "visual_features": "疏散指示线、箭头、标志、门窗或通道",
            "rule_basis": "房间布局、门窗、通道、厂区大门和空地按疏散原则推断",
            "missing_structures": "无法辨认房间、出口或大门等疏散结构",
            "no_fabricate": "不要凭图外资料臆造房间名称。",
        },
        "rubric": """识别图中与应急疏散相关的路线、集合点和警戒范围：
- 疏散路线（lines）：从车间、仓库、危废间、罐区、办公区等人员作业或风险区域出发，沿通道、走廊、楼梯到安全出口、厂区大门或集合点；
- 点位（annotations）：集合点（assembly）、安全出口/大门/楼梯口（exit）、警戒点或警戒范围（warning）、风向标（windsock）、其他（other）。

方向与依据要求：
- 路线 points 必须按疏散行进方向从起点排列到终点，箭头画在终点；不要画反；
- 优先描绘图上已画出的疏散指示线、箭头、绿色疏散标志、安全出口标志和集合点；
- 底图未画疏散路线时，可依据可见的房间/车间名称、门窗、通道、厂区大门和空地，按“就近、向安全出口、上风向、远离危险源”的原则规划路线，evidence_type 填 "rule"，evidence 写明起点、终点和走向依据；路线不得穿过建筑物实体或危险源区域；
- 集合点优先取图上标注的集合点；图上未标注时可选厂区大门外或上风向空地，evidence_type 填 "rule" 并说明依据；
- 识别不到房间、出口或大门等任何可判断疏散的结构时，sufficient 填 false，lines 与 annotations 留空，在 gaps 写清缺什么；
- 排除：图例、图题、比例尺、绿化带、普通生产设备。""",
    },
    "rescue": {
        "title": "应急救援路线图",
        "marker": "rescue",
        "max_annotations": 20,
        "max_lines": 12,
        "roles": ("entry", "guide", "staging", "command", "medical", "warning", "other"),
        "line_roles": ("main", "alternate", "other"),
        "line_role_labels": {
            "main": "进厂救援路线",
            "alternate": "备用进厂路线",
            "other": "其他路线",
        },
        "prompt": {
            "route_noun": "进厂路线",
            "route_short": "进厂路线",
            "direction_phrase": "车辆进厂行驶方向",
            "direction_noun": "进厂方向",
            "origin": "起点（厂外道路接入点/厂区大门/入口）",
            "target": "终点（救援集结点/应急指挥点/事故风险区/厂内空地）",
            "ocr_examples": "大门”“门卫”“入口”“引导点",
            "visual_features": "进厂路线、消防车道、箭头、标志、通道或大门",
            "rule_basis": "图上大门、入口、通道和空地的位置，按“由入口沿主通道进入、不穿过建筑物实体和危险源区域”的原则推断",
            "missing_structures": "无法辨认大门、入口、通道或可通行结构",
            "no_fabricate": "不要凭图外资料臆造厂外道路走向或图外地名，外部来向写在依据或路线名称中即可。",
        },
        "rubric": """识别图中与外部应急救援车辆进厂相关的路线、入口和引导点：
- 进厂路线（lines）：外部救援车辆从厂区大门/入口或图边界道路接入点进入厂区，沿道路、主通道、消防车道行驶到救援集结点、应急指挥点、事故风险区或厂内空地的路线；
- 点位（annotations）：厂区入口/大门/门卫（entry）、引导点/接应点（guide）、救援集结点/待命区/停车区（staging）、应急指挥点（command）、医疗救护点（medical）、警戒点或警戒范围（warning）、其他（other）。

方向与依据要求：
- 路线 points 必须按车辆进厂行驶方向从厂外/入口排列到厂内终点，箭头画在终点；不要画反；
- 优先描绘图上已画出的进厂路线、消防车道、箭头或“救援通道”等标志；
- 底图未画路线时，可依据可见的大门/入口、门卫、通道、厂区空地和房间布局，按“由入口沿主通道进入、不穿过建筑物实体和危险源区域”的原则规划路线，evidence_type 填 "rule"，evidence 写明起点、终点和走向依据；
- 厂外市政道路通常不在底图内：路线起点取图上大门/入口或图边界道路接入点，外部来向（如“由××路进厂”）写在依据或路线名称中；不要臆造厂外道路走向；
- 引导点放在厂区大门/门卫、路线转弯路口和终点停车/集结位置，优先标 1～5 个，不要逐段标注；
- 识别不到大门、入口、通道或任何可通行结构时，sufficient 填 false，lines 与 annotations 留空，在 gaps 写清缺什么；
- 排除：图例、图题、比例尺、绿化带、普通生产设备；道路名本身不是点位。""",
    },
}

ROLE_LABELS = {
    "hazardous_storage": "危险物质储存",
    "storage": "物料储存",
    "process": "产污工序",
    "treatment": "治理设施",
    "spill_control": "事故水控制",
    "fire": "消防器材",
    "first_aid": "急救物资",
    "ppe": "防护用品",
    "spill": "围堵物资",
    "lighting": "应急照明",
    "valve": "阀门",
    "outlet": "排口",
    "gutter": "雨水槽/沟",
    "pool": "池体",
    "berm": "围堰",
    "manhole": "检查井",
    "assembly": "集合点",
    "exit": "出口",
    "entry": "厂区入口",
    "guide": "引导点",
    "staging": "救援集结点",
    "command": "应急指挥点",
    "medical": "医疗救护点",
    "warning": "警戒范围",
    "windsock": "风向标",
    "rain": "雨水",
    "sewage": "污水",
    "accident": "事故废水",
    "other": "其他",
}

# 管线角色标签（雨污分流管网图）
LINE_ROLE_LABELS = {
    "rain": "雨水管线",
    "sewage": "污水管线",
    "accident": "事故废水管线",
    "other": "其他管线",
}


def line_role_label(spec: dict, role: str) -> str:
    """图型专属的线角色标签，缺省回退到雨污管线标签。"""
    custom = spec.get("line_role_labels") or {}
    return str(custom.get(role) or LINE_ROLE_LABELS.get(role, role))


def role_label(spec: dict, role: str) -> str:
    """图型专属的点位角色标签，缺省回退到通用角色标签。"""
    custom = spec.get("role_labels") or {}
    return str(custom.get(role) or ROLE_LABELS.get(role, role))


def figure_type(key: str) -> dict:
    if key not in FIGURE_TYPES:
        raise ValueError(f"不支持的图型：{key}，可选：{', '.join(FIGURE_TYPES)}")
    return FIGURE_TYPES[key]
