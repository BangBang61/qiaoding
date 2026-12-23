"""图件占位、规划记录与索引的轻量数据契约。

规划结果全部是普通 dict，便于直接写入 run 目录的 JSON；这里的 dataclass
只负责在进程内传递和序列化，不引入第二套校验框架。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import re
from typing import Any

# 图件状态
RENDERED = "rendered"           # 已生成 PNG
PLACEHOLDER = "placeholder"     # 结构图规划/校验失败，保留占位
REAL = "real"                   # 真实底图类，只能由企业提供
UNSUPPORTED = "unsupported"     # 当前版本还没有对应渲染器
NEEDS_REVIEW = "needs_review"   # 使用模板默认文案生成，等待人工确认

# 写作模型偶尔把占位写成〔图件：…〕（占位）；两种括号都必须识别，否则
# 该图不会进入索引，导出时也无法插图。
PLACEHOLDER_RE = re.compile(
    r"[【〔]图件[：:]\s*(?P<title>[^】〕]+?)\s*[】〕]"
    r"\s*[（(]\s*占位\s*[)）]"
)
# 来源资料常把附图写成「附图4：厂区平面布置图」。图号既可能是「图2.1-1」，
# 也可能带「附」前缀和冒号；两种都要算图题，否则来源图无图题、按图题匹配失败。
CAPTION_RE = re.compile(
    r"^(?P<number>(?:附\s*)?图\s*\d+(?:\s*[.\-－—]\s*\d+)*)\s*[:：]?\s*"
    r"(?P<label>.*?)\s*(?:〔图题〕)?\s*$"
)
_TAG_RE = re.compile(r"〔[^〕]+〕")

# 真实底图类关键词：命中后一律只登记占位，禁止模型代画地图/平面图。
REAL_KEYWORDS = (
    "地理位置", "区位图", "周边环境风险受体", "周边受体", "平面布置", "总平面",
    "雨水管网", "污水管网", "管网图", "应急物资分布", "疏散路线", "风险源分布",
    "风险源图", "事故废水走向", "卫星图", "影像图", "地图",
)

# 可在企业厂区平面底图上自动叠加点位/管线/路线的图件；对应
# app.figures.planpoint（风险源爆炸标 / 应急物资五角星 / 雨污管线与符号 /
# 疏散路线箭头与集合点等）。必须先于 REAL_KEYWORDS 判断：这些标题多数同时
# 命中 REAL 关键词，但有底图时可由落点模块自动生成叠加层，没有底图或模型
# 不可用时仍退回占位。
PLANPOINT_KEYWORDS = {
    "risk": ("风险源分布", "风险源图", "风险源分布图"),
    "materials": ("应急物资分布", "应急物资图", "应急物资分布图"),
    "drainage": ("雨污分流", "雨污管网", "雨污路线", "雨污管线"),
    "accident_water": ("事故废水收集", "事故废水导流", "事故水收集", "事故水导流",
                       "收集和导流", "收集与导流"),
    "evacuation": ("应急疏散", "疏散路线", "疏散图", "逃生路线", "避险路线"),
    "rescue": ("应急救援路线", "救援路线", "救援通道", "进厂路线", "应急车辆路线", "消防车通道"),
}

# 可直接用天地图影像自动渲染的位置类图件。必须先于 REAL_KEYWORDS 判断：
# “周边环境敏感目标分布图”“周边环境风险受体分布图”同时命中 REAL 关键词，
# 但它们是可用厂址坐标和丰图受体数据出图的位置图，不是必须企业提供的底图。
# “周边关系图”走同一地图渲染器，但取近景画布、不画圈层，用于标注
# 厂区四邻（相邻企业/闲置厂房等）。
# 平面布置、管网、疏散路线等仍归为 REAL，不由系统代画。
MAP_KEYWORDS = ("地理位置", "区位图", "敏感目标", "风险受体", "周边受体", "周边关系")

# Phase 1 只接入了应急响应程序图的固定骨架。
FLOW_KEYWORDS = ("应急响应程序", "响应程序图", "运行程序", "发布程序")
ORG_KEYWORDS = ("组织机构", "组织架构", "应急组织", "组织体系", "指挥体系", "指挥机构")
TREE_KEYWORDS = ("预案体系", "体系构成", "衔接关系")
GRAPH_KEYWORDS = ("报告流程", "信息报告", "内部报告", "报告程序")


@dataclass
class Placeholder:
    """正文里的一处图件占位。"""

    line_index: int
    title: str
    placeholder: str
    figure_id: str
    caption: str = ""
    caption_number: str = ""
    context: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FigureRecord:
    """一张图的规划与生成状态。"""

    figure_id: str
    title: str
    kind: str
    status: str
    placeholder: str
    caption: str = ""
    caption_number: str = ""
    spec_file: str | None = None
    png_file: str | None = None
    note: str = ""
    error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    review_status: str = "pending"
    frozen_version: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _slug(title: str) -> str:
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]
    return f"fig-{digest}"


def _normalise_number(number: str) -> str:
    return re.sub(r"[^0-9.\-]", "", number).replace("－", "-").replace("—", "-").strip(".-")


def _clean(text: str) -> str:
    return _TAG_RE.sub("", text).strip()


def has_figure_placeholder(text: str) -> bool:
    """正文是否含图件占位；兼容 ``【】`` 与 ``〔〕`` 两种写法。"""
    return bool(text and PLACEHOLDER_RE.search(text))


def normalize_figure_placeholders(markdown: str) -> str:
    """把 ``〔图件：…〕（占位）`` 统一成 ``【图件：…】（占位）``。

    解析层两种括号都认；规范化只用于最终成稿，避免同一篇正文出现两种
    占位写法，也保证后续按 ``【…】`` 处理的导出、清理逻辑不掉图。
    """
    return PLACEHOLDER_RE.sub(
        lambda match: f"【图件：{match.group('title')}】（占位）", markdown)


def find_placeholders(markdown: str, context_lines: int = 12) -> list[Placeholder]:
    """按文档顺序找出所有 ``【图件：标题】（占位）`` / ``〔图件：标题〕（占位）``。

    图题优先取占位后 1~3 行内第一条 ``图X-Y 标题``；找不到则用标题生成
    稳定 id。重复标题会得到不同 id 后缀，插图时按占位文本顺序匹配。
    """
    lines = markdown.splitlines()
    found: list[Placeholder] = []
    seen: dict[str, int] = {}
    for index, line in enumerate(lines):
        match = PLACEHOLDER_RE.search(line)
        if not match:
            continue
        title = _clean(match.group("title"))
        if not title:
            continue

        caption = ""
        caption_number = ""
        for offset in range(1, 4):
            if index + offset >= len(lines):
                break
            candidate = lines[index + offset].strip()
            if not candidate:
                continue
            cap = CAPTION_RE.match(_clean(candidate))
            if cap:
                caption = _clean(candidate)
                caption_number = _normalise_number(cap.group("number"))
                break
            break

        figure_id = f"fig-{caption_number}" if caption_number else _slug(title)
        if figure_id in seen:
            seen[figure_id] += 1
            figure_id = f"{figure_id}-{seen[figure_id]}"
        else:
            seen[figure_id] = 1

        start = max(0, index - context_lines)
        end = min(len(lines), index + 5)
        found.append(Placeholder(
            line_index=index,
            title=title,
            # 不能用 _clean：〔图件：…〕 会被当成语义标签整段删掉，
            # 导致索引里的占位文本为空、插图时永远匹配不上。
            placeholder=match.group(0).strip(),
            figure_id=figure_id,
            caption=caption,
            caption_number=caption_number,
            context="\n".join(lines[start:end]),
        ))
    return found


def planpoint_kind(title: str) -> str | None:
    """图题对应的平面图落点图型（risk / materials / drainage / accident_water / evacuation / rescue）；不匹配返回 None。"""
    text = title or ""
    for kind, keywords in PLANPOINT_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            return kind
    return None


def classify(title: str) -> str:
    """根据图题判断图型；位置类地图优先，其次平面图落点，再其次真实底图。"""
    if any(keyword in title for keyword in MAP_KEYWORDS):
        return "map"
    if planpoint_kind(title):
        return "planpoint"
    if any(keyword in title for keyword in REAL_KEYWORDS):
        return "real"
    if any(keyword in title for keyword in FLOW_KEYWORDS):
        return "flow"
    if any(keyword in title for keyword in ORG_KEYWORDS):
        return "org"
    if any(keyword in title for keyword in TREE_KEYWORDS):
        return "tree"
    if any(keyword in title for keyword in GRAPH_KEYWORDS):
        return "graph"
    return "unsupported"


def index_payload(records: list[FigureRecord], **extra: Any) -> dict[str, Any]:
    payload = {"version": 1, "figures": [record.to_dict() for record in records]}
    payload.update(extra)
    return payload


_STRING_FIELDS = (
    "figure_id", "title", "status", "placeholder", "caption", "caption_number",
    "png_file", "spec_file", "frozen_version", "note", "error",
)


def validate_index(index: Any) -> dict[str, Any]:
    """Reject a malformed figure index before any entry point touches it.

    ``index.json`` is written by this module, but a corrupted or hand-edited
    run directory must fail as ``ValueError`` at load/render/insert boundaries
    instead of leaking ``AttributeError``/``TypeError`` from nested lookups.
    """
    if not isinstance(index, dict):
        raise ValueError("图件索引必须是 JSON 对象")
    figures = index.get("figures", [])
    if not isinstance(figures, list):
        raise ValueError("图件索引 figures 必须是数组")
    for record in figures:
        if not isinstance(record, dict):
            raise ValueError("图件记录必须是 JSON 对象")
        for field in _STRING_FIELDS:
            value = record.get(field)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"图件字段 {field} 必须是字符串或 null")
    return index
