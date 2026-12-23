"""多阶段生成编排：拼 query、逐阶段调 WeKnora、把返回 Markdown 写进 .md 版本库。

本模块由预案服务与CLI共用，不依赖HTTP路由或命令行。
企业事实以文本或指定任务版本的统一待审核资料包注入；资料包包含从文案事实派生的计算参考。
"""
import logging
import re
import json
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from app.document_types import get_spec
from app.figures.contracts import has_figure_placeholder, normalize_figure_placeholders
from app.generation.contracts import SPECIAL_DIRECTIONS
from app.generation.direction_profiles import retrieval_terms
from app.generation.stages import Stage, load_requirements
from app.generation.telemetry import merge_token_usages
from app.generation.weknora_client import AgentChatResult, WeKnoraClient, WeKnoraError
from app.generation.retrieval import (
    align_legal_versions, resolve_citations, retrieval_prompt, retrieve)
from app.generation.chapter3_contract import chapter_reuse_items
from app.generation.profiles import get_profile
from app.generation.references import limit_forward_references
from app.table_refs import TableReferenceError, correct_table_references
from app.reuse.contracts import (cleanup_reuse_tables, ensure_table_placeholders,
                                 normalize_title, renumber_tables, table_placeholder)

DEFAULT_REPORT_TITLE = "突发环境事件应急预案"
logger = logging.getLogger(__name__)


@dataclass
class GenerationOptions:
    """一次生成所需的运行时配置；facts / prior_context 可由调用方在阶段间回填。"""

    agent_id: str
    knowledge_base_ids: list[str] = field(default_factory=list)
    # 第一章专用法律法规标准库；与 knowledge_base_ids 分开检索、分别标注来源。
    legal_knowledge_base_ids: list[str] = field(default_factory=list)
    report_title: str = DEFAULT_REPORT_TITLE
    company_name: str | None = None  # 目标企业全称，用于阶段 13 场景判定
    facts: str = ""          # 调用方提供的企业编写依据
    prior_context: str = ""  # 前序章节草稿，仍需人工审核
    # 必须逐项承接的前序完整表格（如第五章表5.5-1）；不占 prior_context 预算。
    required_tables: list[dict] = field(default_factory=list)
    calculation_record_ids: tuple[str, ...] = ()
    presence_index: dict | None = None
    fact_view: dict | None = None
    # 编制说明关联的风险评估报告结论（risk_report_link 加载）；非空时作为风险等级唯一来源。
    risk_assessment_conclusion: dict | None = None
    figures_enabled: bool = False
    reuse_items: list[dict] = field(default_factory=list)
    used_reuse_titles: list[str] = field(default_factory=list)  # 前面阶段已经插入过的表/图
    # 本阶段需要保留的需求指定表号：规范化表题 -> 表号。
    reuse_reserved: dict[str, str] = field(default_factory=dict)
    # 全篇复用表位置索引：其他章节引用时只按此表号和主位置叙述。
    reuse_index: list[dict] = field(default_factory=list)
    chapter3_query_char_budget: int = 60000
    # 新风险评估第七章必须使用标准表占位；旧任务/测试默认关闭。
    require_standard_blocks: bool = False
    # 单章重写：用户填写的修改要求，以及本章原文基线。
    # 整篇生成时两者都为空，不影响原有请求。
    revision_instruction: str = ""
    revision_excerpt: str = ""
    # 任务级共用的「编制依据」条目；仅应急预案 1.2 / 风险评估 2.2 注入。
    legal_basis_text: str = ""
    legal_basis_section: str = ""
    # 全篇正文的“名称 + 版本”白名单；由共用编制依据清单生成。
    legal_reference: str = ""
    legal_catalog: object | None = None
    # 企业所在省级行政区简称；用于法规名称的地域一致性校验。
    enterprise_province: str = ""
    # 风险评估第4章：DeepSeek 联网检索的同类企业历史事件（只注入对应章节）。
    historical_cases_text: str = ""
    # 本章检索审计（含 KB 命中片段）；生成时回填，供档案校验识别照抄知识库。
    retrieval_audit: dict | None = None


_CHAPTER_PREFIX = re.compile(r'^第[一二三四五六七八九十百]+章\s*')
_APPENDIX_PREFIX = re.compile(r'^附\s*件\s*(?:[一二三四五六七八九十百\d]+)?\s*[：:、.．\-—\s]*')
_NUMBER_PREFIX = re.compile(
    r'^\s*(?:第[一二三四五六七八九十百]+[章节]|'
    r'(?:\d+(?:\.\d+)*|[一二三四五六七八九十]+))\s*[、.．:：\s]*')
_MARKDOWN_LINE = re.compile(r'^(#{1,6})\s*(.*)$')
_TAG_ANY = re.compile(r'〔[^〕]+〕')
_CHAPTER_LEVEL_TAGS = ('〔章标题〕', '〔板块标题〕', '〔专项标题〕')
# 章末汇总类和系统来源列表只供前端/审核使用，不进入正式文档。
_INTERNAL_SECTION = re.compile(
    r'^(?:本章待核实事项(?:[与及]所缺资料)?(?:汇总)?'
    r'|参考来源(?:（本章实际引用）)?'
    r'|审核说明)$')

# 阶段12固定七个章标题；模型偶发把章标题写成〔节标题〕，这里统一修正。
_DIRECTION_CHAPTERS = (
    '环境风险源与环境风险评价', '应急处置基本原则', '组织机构及职责',
    '预防与预警', '信息报告程序', '应急处置', '应急物资与装备保障',
)
_TAG_LINE = re.compile(r'^〔[^〕]+〕\s*(.*)$')


def _force_direction_chapters(text: str) -> str:
    """把阶段12七个固定章标题统一为〔章标题〕，子目保持不变。"""
    lines = []
    for line in text.splitlines():
        match = _TAG_LINE.match(line.strip())
        if match:
            body = match.group(1).strip()
            title = re.sub(r'^\d+[.、\s]*', '', body).strip()
            if title in _DIRECTION_CHAPTERS:
                line = '〔章标题〕' + body
        lines.append(line.rstrip())
    return '\n'.join(lines)


def _heading_plain(line: str) -> str:
    text = line.strip()
    text = re.sub(r'^#{1,6}\s*', '', text)
    text = _TAG_ANY.sub('', text).strip()
    text = re.sub(r'^\d+(?:\.\d+)*[.、\s]+', '', text).strip()
    return text


def _is_internal_section(line: str) -> bool:
    return bool(_INTERNAL_SECTION.fullmatch(_heading_plain(line)))


_TABLE_CAPTION_LINE = re.compile(r"^表\s*\d+(?:\s*[.\-－—]\s*\d+)*")


def _public_stage_lines(lines: list[str]) -> list[str]:
    """截掉章末待核实汇总、参考来源等内部展示段（它们位于章节最后）。

    写作模型偶尔把表格/图件占位写到汇总段之后。那部分正文要丢弃，但占位和
    它自己的表题必须保留，否则整张表在正式文档里会消失。
    """
    for index, line in enumerate(lines):
        if not _is_internal_section(line):
            continue
        kept = lines[:index]
        tail = lines[index:]
        for position, raw in enumerate(tail):
            if "【复用表" not in raw and not has_figure_placeholder(raw):
                continue
            for back in range(position - 1, -1, -1):
                candidate = tail[back].rstrip()
                if not candidate.strip():
                    continue
                if _TABLE_CAPTION_LINE.match(candidate.strip()):
                    kept.append(candidate)
                break
            kept.append(raw.rstrip())
        return kept
    return lines


def normalize_chapter_heading(text: str, stage: Stage,
                              variables: dict[str, str] | None = None) -> str:
    """统一章节标题为「<阿拉伯数字> <标题>」，不依赖模型写法。

    「第一章 总则」「# 1 总则〔章标题〕」等写法都改写为「〔章标题〕1 总则」；
    专项（12）没有章号，固定为「<专项方向>专项应急预案」；现场处置（13）原样保留。
    正文其他位置出现的“第一章”等引用不受影响。
    """
    if stage.number == 12:
        direction = ((variables or {}).get('专项方向') or '').strip()
        if not direction:
            return text
        heading = f'〔章标题〕{direction}专项应急预案'
        lines = []
        replaced = False
        for line in text.splitlines():
            stripped = line.strip()
            if '〔章标题〕' not in stripped:
                lines.append(line.rstrip())
                continue
            if replaced:
                # 七个节的标题与综合预案各章同级，保留为章标题，不降级。
                lines.append(line.rstrip())
                continue
            lines.append(heading)
            replaced = True
        return _force_direction_chapters('\n'.join(lines))
    if getattr(stage, 'unnumbered', False):
        # 前言阶段不设章标题：模型偶发的标题行直接去掉，只保留正文段落。
        lines = []
        for line in text.splitlines():
            stripped = line.strip()
            markdown = _MARKDOWN_LINE.match(stripped)
            body = markdown.group(2).strip() if markdown else stripped
            has_tag = any(tag in body for tag in _CHAPTER_LEVEL_TAGS)
            plain = _TAG_ANY.sub('', body).strip()
            plain = _NUMBER_PREFIX.sub('', plain).strip()
            if (markdown is not None or has_tag) and '。' not in plain and len(plain) <= 60:
                continue
            cleaned = line
            for tag in _CHAPTER_LEVEL_TAGS:
                cleaned = cleaned.replace(tag, '')
            lines.append(cleaned.rstrip())
        return '\n'.join(lines)
    if stage.number > 11:
        return text
    title = _CHAPTER_PREFIX.sub('', stage.name).strip()
    if not title:
        return text
    appendix = bool(getattr(stage, 'appendix', False))
    if appendix:
        title = _APPENDIX_PREFIX.sub('', title).strip()
        title = _NUMBER_PREFIX.sub('', title).strip()
        if not title:
            return text
    title_key = re.sub(r'\s+', '', title)
    display_number = (stage.display_number if getattr(stage, 'display_number', None) is not None
                      else stage.number)
    # 附图按附录呈现，标题只用「附图」，不加章号（与专项应急预案一致）；
    # 附件阶段输出无编号的「附件 <标题>」，仍用章级标题，不加章号。
    if appendix:
        heading = f'〔章标题〕附件 {title}'
    elif stage.number == _FIGURE_STAGE:
        heading = f'〔章标题〕{title}'
    else:
        heading = f'〔章标题〕{display_number} {title}'
    lines = []
    heading_emitted = False
    for line in text.splitlines():
        stripped = line.strip()
        markdown = _MARKDOWN_LINE.match(stripped)
        body = markdown.group(2).strip() if markdown else stripped
        has_any_tag = bool(_TAG_ANY.search(body))
        has_chapter_tag = any(tag in body for tag in _CHAPTER_LEVEL_TAGS)
        has_sub_tag = any(tag in body for tag in ('〔节标题〕', '〔小节标题〕'))
        plain_body = _TAG_ANY.sub('', body).strip()
        if appendix:
            plain_body = _APPENDIX_PREFIX.sub('', plain_body).strip()
        plain_title = _NUMBER_PREFIX.sub('', plain_body).strip(' 、.．:：;；')
        if appendix:
            plain_title = _NUMBER_PREFIX.sub('', plain_title).strip(' 、.．:：;；')
        plain_key = re.sub(r'\s+', '', plain_title)
        # 模型可能把章标题写成「## 标题〔板块标题〕」「# 3、标题」等：
        # 只要纯标题与阶段名一致（或包含阶段名），仍按章标题统一改写；
        # 带〔节标题〕/〔小节标题〕的子标题不参与章标题匹配。
        match_title = bool(title_key) and not has_sub_tag and (
            plain_key == title_key
            or (len(plain_key) >= 4 and (title_key in plain_key or plain_key in title_key)))
        # Only a real heading line is replaced.  A stray tag inside prose must
        # be removed in place; replacing the whole line would turn the
        # paragraph into a second chapter heading.
        is_heading = (
            body.startswith('〔章标题〕')
            or (match_title and (markdown is not None or has_chapter_tag
                                 or bool(_NUMBER_PREFIX.match(body))
                                 or (appendix and plain_key == title_key)))
            or (has_chapter_tag and not has_sub_tag and '。' not in plain_body
                and len(plain_body) <= 60)
        )
        if is_heading:
            # 模型偶发在同一章中间重复输出章标题；只保留第一处。
            if not heading_emitted:
                lines.append(heading)
                heading_emitted = True
        elif has_any_tag:
            cleaned = line
            for tag in _CHAPTER_LEVEL_TAGS:
                cleaned = cleaned.replace(tag, '')
            lines.append(cleaned.rstrip())
        else:
            lines.append(line.rstrip())
    return '\n'.join(lines)


@dataclass
class StageResult:
    stage: Stage
    session_id: str
    text: str
    path: Path
    references: list
    retrieval: dict = field(default_factory=dict)
    onsite_path: Path | None = None
    # 校验失败仍落盘时记录原因，供质量报告展示；正文不做标记。
    saved_with_issues: str | None = None
    # 过程监视与用量统计（阶段耗时、WeKnora 回传 token 用量）。
    usage: dict | None = None
    usage_calls: int = 0
    model_id: str | None = None
    agent_duration_ms: float | None = None
    started_at: float | None = None
    finished_at: float | None = None
    duration_s: float | None = None


def build_query(
    stage: Stage,
    requirements_text: str,
    options: GenerationOptions,
    variables: dict[str, str] | None = None,
) -> str:
    """组成章节请求：阶段要求、企业编写依据和前序草稿。"""
    requirements = requirements_text
    for key, value in (variables or {}).items():
        requirements = requirements.replace("{{" + key + "}}", value)
    if re.search(r"\{\{[^}]+\}\}", requirements):
        raise ValueError("阶段需求存在未填写的变量，请明确专项方向")
    parts = [
        f"请完成《{options.report_title}》第 {stage.number} 阶段「{stage.name}」的撰写。",
        "",
        "【本阶段要求】",
        requirements,
    ]
    if str(getattr(options, 'legal_reference', '') or '').strip():
        parts += ['', str(options.legal_reference).strip()]
    if options.historical_cases_text:
        parts += ['', options.historical_cases_text]
    profile = get_profile(stage.document_type)
    if options.figures_enabled and stage.number != 13:
        parts += ['', '【图件占位约定】仅在本章确实需要图件的位置输出独立两行，例如：',
                  '【图件：应急响应程序图】（占位）〔图件〕',
                  '图6.1-1 突发环境事件应急响应程序图〔图题〕',
                  '图号须对应本章且全篇唯一。只登记图位和图题，不输出模型绘图、图片链接或已制图声明。'
                  '厂区平面图、地图、管网图、疏散路线图等真实底图须由企业提供，保留待提供标记。']
    if options.facts:
        parts += [
            "",
            "【企业事实】（只能依据下列事实撰写，不得编造事实中不存在的内容）",
            options.facts,
            "【统一台账使用规则】原始事实与计算派生结果分别引用。计算需保留来源记录、单位及试算状态；"
            "不得自行心算替换台账结果；needs_review 的事实可直接写入正文，但不写成已核实结论；"
            "缺参、冲突或无效计算不写入正文。",
            "共享事实适用于各章；presence_index表示全任务存在性，未展开不等于未提供。"
            "present_pending（未经审核）的事实可直接写入正文，不写核实状态、来源或审核用语；"
            "present_conflict的事实不写入正文。missing且覆盖可靠时可写未提供，"
            "但不要写核实状态。历史风险结论只作为来源陈述，不冒充本次计算。",
            "fact_digest 是本章相关集合的全量事实摘要（只有值、单位、状态，不含候选和证据）："
            "先查摘要确认企业已有记载，摘要里存在的字段不得写成未提供；候选与细节以 "
            "review_required_facts 为准。",
            "source_material_index 是本章相关原始资料的目录（未核实）；source_materials 是已展开的"
            "原文节选，只能作为来源线索，引用须写明材料名称与章节/位置，不得据此冒充已确认事实。",
            ("内部文本字段保留原位[EF-...]证据引用，公开正文由程序清理。" if stage.number == 13 else
             "企业证据在正文原位引用 [EF-...]（半角方括号）；导出Word时由程序统一清理。"
             "通用依据引用本章检索提供的 [KB...] 编号。不得使用全角〔EF-…〕，"
             "不得引用本章证据列表之外的企业证据编号。"),
            "政府官网公开联络资料只列单位与电话，不写来源网址、查询日期或待核实状态；"
            "办公电话不得写为24小时应急电话。"
            "外部单位公开联系方式不代表已签订协作协议或具备对本企业的支援承诺。",
        ]
    profile.enrich_prompt(parts, stage, options, 'before_reuse')
    if options.revision_instruction.strip():
        parts += [
            "",
            "【本章修改要求】（只重写本章，其他章节保持不变；修改要求未涉及的内容按原文保留）",
            options.revision_instruction.strip(),
        ]
    if options.revision_excerpt.strip():
        parts += [
            "",
            "【本章原文】（修改基线；请直接输出修改后的完整章节正文，不要输出差异说明或修改清单）",
            options.revision_excerpt.strip(),
        ]
    parts += [
        "",
        "【正式文稿用语】正文只写有依据的内容；资料缺失时直接省略，不写“待核实”“待补充”“待补”"
        "“来源资料”“来源记载”“待人工审核”等审核用语，也不要说明资料出处或核实状态。"
        "同源结论必然一致，不写“与第X章一致”“与第三章一致”之类的一致性说明。"
        "未满足事项只记入机器块，不写进正文。不得把来源记载写成已核实。"
        "正文只能引用本章或前面章节已经写出的表/图；不得引用后续章节的表/图，"
        "需要指代后续内容时写“见第X章”。"
        "表格没有任何可用数据时不要只输出表题，直接省略该表。"
        "人员表、联系方式表：姓名、联系电话等关键列没有事实时，整张表连同表题一起省略；"
        "不得只保留职务、组名骨架，也不得把项目联系人当作应急指挥人员。",
    ]
    reuse_items = (chapter_reuse_items(stage.number, options.reuse_items)
                   if get_spec(stage.document_type).reuse_chapter_reuse_items
                   else options.reuse_items)
    if stage.number == 13:
        from app.generation.onsite_content import onsite_reuse_items
        reuse_items = onsite_reuse_items(reuse_items)
    reuse_items = profile.filter_reuse_items(reuse_items, stage, options)
    profile.enrich_prompt(parts, stage, options, 'after_reuse')
    if reuse_items and stage.number != 13:
        used_titles = {normalize_title(title) for title in (options.used_reuse_titles or [])}
        owners = [item for item in reuse_items if item.get("role", "owner") == "owner"]
        references = [item for item in reuse_items if item.get("role") == "reference"]
        fresh = [item for item in owners
                 if normalize_title(str(item.get("title") or "")) not in used_titles]
        earlier = [item for item in owners
                   if normalize_title(str(item.get("title") or "")) in used_titles]
        if fresh:
            parts += [
                "",
                "【可复用件（企业资料中已有，必须原样引用）】",
                "以下内容已在企业资料中存在，不得重写、不得改动数字；只在本章主位置的对应位置输出表题和占位行，"
                "不要输出表格行或图形内容。表号按本章顺序编排；需求指定了表号的必须使用指定表号。"
                "同一表格或图片全篇只在主位置出现一次；其他章节只引用，不重复放置。"
                "正文不得出现“复用表”“占位”“填表”“见复用表”等机制性字眼，"
                "也不要描述表格来源或插入方式；确需指代时只按表号叙述，例如“见表2.4-1”。"
                "标题层级只允许〔板块标题〕〔章标题〕〔专项标题〕〔节标题〕〔小节标题〕，"
                "不得使用〔一级标题〕〔二级标题〕〔三级标题〕等其他写法。",
            ]
            for item in fresh:
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                flag = "本章必用" if item.get("required") else "本章主位置"
                section = str(item.get("primary_section") or "").strip()
                if section:
                    flag += f"（{section}）"
                hint = str(item.get("chapter_hint") or "").strip()
                if hint and not section:
                    flag += f"（建议 {hint}）"
                number = str(item.get("preferred_number") or "").strip()
                if number:
                    flag += f"（表号固定为表{number}）"
                if item.get("item_type") == "table":
                    parts += [
                        f"- 表：{title}；位置：{flag}。写法：",
                        f"  表X-Y {title}〔表题〕",
                        f"  {table_placeholder(title)}",
                    ]
                else:
                    parts += [
                        f"- 图：{title}；位置：{flag}。写法：",
                        f"  【图件：{title}】（占位）〔图件〕",
                        f"  图X-Y {title}〔图题〕",
                    ]
        if references:
            parts += [
                "",
                "【本章只能引用、不得放置的表和图】",
                "下列内容的主位置在其他章节。本章不得输出表题、图题或占位行；"
                "主章节在本章之前时按该表号引用（例如“见表X-Y”），"
                "主章节在本章之后时写“见第N章”。",
            ]
            for item in references:
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                kind = "表" if item.get("item_type") == "table" else "图"
                owner = item.get("primary_stage")
                section = str(item.get("primary_section") or "").strip()
                where = f"第{owner}章" if owner else "其他章节"
                if section:
                    where += f" {section}节"
                number = str(item.get("preferred_number") or "").strip()
                if number and owner and int(owner) <= stage.number:
                    # Forward references must stay a chapter pointer; the number
                    # is only usable once the owning chapter has been written.
                    where += f"（表号 表{number}）"
                parts.append(f"- {kind}：{title}；主位置：{where}。")
        if earlier:
            parts += [
                "",
                "【本预案前面章节已用过的表和图】（不得再次输出占位行，也不得重绘或重列）",
                "这些内容在前面章节已经列出且全篇只出现一次。本章如确需指代，只按前序草稿中的现有表号/图号叙述，"
                "例如“企业基本情况见表2.1-1”；没有必要时不必提及。",
            ]
            for item in earlier:
                title = str(item.get("title") or "").strip()
                if not title:
                    continue
                kind = "表" if item.get("item_type") == "table" else "图"
                parts.append(f"- {kind}：{title}")
    if options.reuse_index and 2 <= stage.number <= 10:
        local_titles = {normalize_title(str(item.get("title") or "")) for item in reuse_items}
        listed = {normalize_title(str(item.get("title") or ""))
                  for item in reuse_items if item.get("role") == "reference"}
        extras = [row for row in options.reuse_index
                  if normalize_title(str(row.get("title") or "")) not in local_titles
                  and normalize_title(str(row.get("title") or "")) not in listed]
        if extras:
            parts += [
                "",
                "【全篇复用表位置索引】（表号和主位置已确定；本章不需要时不必提及，"
                "确需引用时只能按此索引，不得自行编号或引用不存在的表号）",
            ]
            for row in extras:
                owner = row.get("owner")
                section = str(row.get("section") or "").strip()
                where = f"第{owner}章" if owner else "其他章节"
                if section:
                    where += f" {section}节"
                number = str(row.get("number") or "").strip()
                if number and owner and int(owner) <= stage.number:
                    where += f"（表号 表{number}）"
                parts.append(f"- 表：{row.get('title')}；主位置：{where}。")
    if options.required_tables:
        parts += [
            "",
            "【必须逐项承接的前序表格】",
            "下列表格是前面章节已经形成的完整数据。本章必须逐项承接其编号、问题/项目和分期，"
            "不得遗漏、合并、改号或新增；本章实施计划表中的每一行应对应下列表格的一行。",
        ]
        for item in options.required_tables:
            title = str(item.get("title") or item.get("caption") or "前序表格").strip()
            markdown = str(item.get("markdown") or "").strip()
            if not markdown:
                continue
            parts += ["", f"表：{title}", markdown]
            ids = item.get("ids") or []
            if ids:
                parts += [f"必须承接的编号：{'、'.join(str(value) for value in ids)}。"]
    if options.prior_context:
        parts += ["", "【前序章节草稿】（供衔接引用，仍需人工审核）", options.prior_context]
    parts += ["", "【执行边界】固定计算执行记录：" + ("、".join(options.calculation_record_ids) or "无") +
              "。只能引用这些真实记录；无记录时不得声称已调用工具、建立计算任务、执行计算或自动附加计算表，"
              "只能说明参数或核算待补充。来源报告中的计算属于历史来源陈述。"
              "Word附件由外层导出接口在生成完成后创建，本阶段没有执行导出；不得声称已生成或导出Word，不得输出sandbox链接。"
              "历史资料和拟建设施不得直接表述为已确认的当前现状。",
              *([] if stage.number == 13 else [
                  "不设「本章待核实事项」「所缺资料汇总」等章末专节或汇总表：待核实内容在对应正文位置就地说明，"
                  "系统另有缺项报告供前端展示。参考来源清单由系统生成，不在正文输出。",
                  "请直接输出该章节的 Markdown 正文，不要输出任何开场白或说明。"]) ]
    if stage.number == 13:
        from app.generation.onsite_prompt import build_onsite_query
        from app.generation.onsite_contract import OnsiteResponse
        return build_onsite_query("\n".join(parts), OnsiteResponse.model_json_schema())
    profile.enrich_prompt(parts, stage, options, 'final')
    return "\n".join(parts)


def _output_issue(text: str, options: GenerationOptions) -> str | None:
    if not re.search(r'[^\W\d_]', text):
        return 'WeKnora 未返回章节正文'
    if re.search(r'sandbox:|已(?:经)?(?:为您)?(?:导出|生成)[^。\n]{0,25}(?:Word|\.docx)|Word[^。\n]{0,15}已(?:导出|生成)', text, re.I):
        return '章节声称生成了不存在的Word附件'
    if options.presence_index is not None:
        from app.generation.presence_checks import check_missing_claims
        contradictions, _ = check_missing_claims(text, options.presence_index)
        if contradictions:
            return '章节缺失声明与来源事实矛盾：' + '；'.join(contradictions)
    if not options.calculation_record_ids:
        for sentence in re.split(r'[。！？\n]', text):
            historical = re.search(r'(?:来源|历史|原(?:有)?)(?:风险评估|环评)?报告', sentence)
            current = re.search(r'本(?:次|轮|章)[^，,；;]{0,20}(?:已|经执行)', sentence)
            if historical and not current:
                continue
            if re.search(
                r'(?:已(?:经)?(?:通过|调用|执行|完成|建立|生成)|经执行)[^。\n]{0,100}(?:固定计算|计算任务|计算工具)'
                r'|(?:计算结果|计算记录表)[^。\n]{0,50}由[^。\n]{0,20}工具(?:生成|自动附加)', sentence):
                return '章节声称执行了没有记录的固定计算'
    return None


def stage_filename(stage: Stage, version: int, label: str = "") -> str:
    if re.search(r'[\\/:*?"<>|\x00-\x1f]', label) or label in {".", ".."}:
        raise ValueError("阶段标签包含非法文件名字符")
    base = f"阶段{stage.number:02d}_{stage.name}"
    if label:
        base += f"_{label}"
    return f"{base}_v{version}.md"


def _stage_label(stage: Stage, variables: dict[str, str] | None) -> str:
    """阶段带模板变量时，把变量取值作为文件名标签（如阶段 12 的专项方向）。"""
    if not stage.variable:
        return ""
    key = stage.variable.strip("{}").strip()
    return (variables or {}).get(key, "")


_TRANSIENT_MARKERS = (
    "无法连接", "响应流读取失败", "响应中断", "SSRF", "DNS resolution",
    "timed out", "timeout", "超时", "Temporary failure", "Connection reset",
    "连接被重置", "unexpected EOF", "unexpected end of stream",
)


def _is_transient_weknora(exc: Exception) -> bool:
    message = str(exc)
    return any(marker in message for marker in _TRANSIENT_MARKERS)


def _agent_chat_retry(client, session_id, query, agent_id, knowledge_base_ids,
                      attempts: int = 3, base_delay: float = 2.0):
    """agent_chat 瞬态失败重试：连接/SSRF/DNS/超时/流中断，指数退避。

    永久性错误（如知识库不存在、响应结构不合法）不重试，直接抛出。
    """
    import time
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return client.agent_chat(session_id, query, agent_id, knowledge_base_ids)
        except WeKnoraError as exc:
            last = exc
            if not _is_transient_weknora(exc) or attempt == attempts - 1:
                raise
            time.sleep(base_delay * (attempt + 1))
    raise last  # pragma: no cover


def _attempt_score(checked) -> int:
    """Prefer an attempt that uses more requirements and raises fewer errors.

    Salvage used to keep the last draft even when it was more conservative and
    less grounded than the first. This score is only a tie-breaker for salvage;
    it never replaces a successful validation.
    """
    if not checked:
        return -1
    used = sum(1 for row in checked.get('requirement_results') or []
               if row.get('disposition') == 'used')
    return used - 3 * len(checked.get('errors') or [])


def renumber_stage_tables(text: str, stage: Stage, reuse_items, options) -> str:
    """Renumber table captions according to the document type's numbering mode.

    ``table_numbering='section'`` (emergency plan / risk assessment) rewrites
    captions and references to ``<section>-<n>``. ``'flat'`` (compilation notes)
    keeps the requirement-fixed flat numbers (表1、表2…) untouched.
    """
    doc_spec = get_spec(stage.document_type)
    if doc_spec.table_numbering == 'flat':
        return text
    reserved: dict[str, str] = dict(options.reuse_reserved or {})
    for item in reuse_items:
        if item.get("item_type") == "table" and item.get("role", "owner") == "owner":
            number = str(item.get("preferred_number") or "").strip()
            title = str(item.get("title") or "").strip()
            if number and title:
                reserved.setdefault(normalize_title(title), number)
    if stage.number in doc_spec.requirement_table_stages:
        from app.reuse.placement import requirement_table_specs
        adjusted = {str(item.get("adjusted_from_number") or "").strip()
                    for item in reuse_items if item.get("requirement_adjustment")}
        for spec in requirement_table_specs():
            if int(spec.get("stage") or 0) != stage.number or spec["number"] in adjusted:
                continue
            for label in spec.get("labels") or []:
                key = normalize_title(label)
                if key:
                    reserved.setdefault(key, spec["number"])
    return renumber_tables(text, reserved=reserved or None)


def generate_stage(
    client: WeKnoraClient,
    stage: Stage,
    options: GenerationOptions,
    *,
    output_dir: str | Path = "output/current/stages",
    version: int | None = None,
    variables: dict[str, str] | None = None,
    prepared: dict | None = None,
) -> StageResult:
    """生成单个阶段：建会话 → agent-chat → 写 .md，返回结果。

    修改轮复用同一 session 的逻辑（开工文档 5.1）不在此实现；这里每次
    生成开新会话，后续可把 session_id 外提由调用方复用。
    """
    stage_started = time.time()
    usage_records: list[dict] = []
    model_ids: list[str] = []
    agent_durations: list[float] = []
    usage_calls = 0
    requirements = load_requirements(stage, (variables or {}).get('专项方向', ''))
    profile = get_profile(stage.document_type)
    onsite_scenario_plan = None
    if stage.number == 13 and options.fact_view is not None:
        from app.generation.onsite_scenarios import (
            judge_onsite_scenarios, onsite_judge_model, onsite_scenario_prompt)
        onsite_scenario_plan = judge_onsite_scenarios(
            options.fact_view, options.company_name, model=onsite_judge_model())
        requirements = requirements + onsite_scenario_prompt(onsite_scenario_plan)
    chapter3_prepared = profile.uses_frozen_basis(stage, prepared)
    if chapter3_prepared and prepared.get('frozen_basis') is not None:
        from app.generation.chapter3_prompt import chapter3_preparation_with_basis
        prepared = chapter3_preparation_with_basis(prepared, prepared['frozen_basis'])
        full_view = json.loads(prepared['fact_view']['text'])
        options = replace(options, fact_view=full_view,
                          facts='\n【冻结企业事实】\n' + prepared['fact_view']['text'])
    if options.fact_view is not None:
        from app.calculations.risk_grading import usable_calculations
        options = replace(options, calculation_record_ids=tuple(usable_calculations(options.fact_view)))
    query = build_query(stage, requirements, options, variables)
    if prepared is not None:
        if prepared['readiness'] == 'blocked':
            raise ValueError('demand_preparation_blocked')
        from app.generation.demand_checks import demand_prompt
        if not chapter3_prepared:
            query += demand_prompt(prepared, output_format='onsite-json' if stage.number == 13 else 'markdown')
            note = profile.demand_prompt_note(stage)
            if note:
                query += '\n' + note
    label = _stage_label(stage, variables)
    output = Path(output_dir)
    filename = stage_filename(stage, version or 1, label)
    if version is None:
        stem = filename.rsplit("_v", 1)[0]
        revisions = [int(match.group(1)) for path in output.glob("*.md")
                     if (match := re.fullmatch(re.escape(stem) + r"_v(\d+)\.md", path.name))]
        version = max(revisions, default=0) + 1
        filename = stage_filename(stage, version, label)
    elif version < 1:
        raise ValueError("章节版本必须为正整数")
    retrieval_dir = output / 'retrieval'
    retrieval_dir.mkdir(parents=True, exist_ok=True)
    retrieval_path = retrieval_dir / (filename + '.json')
    from app.storage import atomic_json
    import hashlib
    materials_dir = output.parent / 'materials'
    view = options.fact_view or {'presence_index': None, 'mode': 'plain_text',
                                'coverage_summary': {'available': False}}
    content = json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    atomic_json(materials_dir / (filename + '.json'), {'task_id': view.get('task_id'),
        'schema_version': view.get('schema_version'), 'rules_version': view.get('rules_version'),
        'content_sha256': hashlib.sha256(content.encode()).hexdigest(), 'view': view,
        'facts_sha256': hashlib.sha256(options.facts.encode()).hexdigest(),
        'fact_view_characters': len(content),
        'facts_characters': len(options.facts),
        'query_characters': len(query),
        'prior_context_characters': len(options.prior_context)})
    try:
        audit = (json.loads(json.dumps(prepared['retrieval']['response'])) if prepared is not None
                 else retrieve(client, stage, label,
                               [kb for kb in options.knowledge_base_ids
                                if kb not in options.legal_knowledge_base_ids],
                               terms=retrieval_terms(label),
                               legal_kb_ids=options.legal_knowledge_base_ids,
                               province=options.enterprise_province))
    except (WeKnoraError, OSError, ValueError) as exc:
        retrieval_path.write_text(json.dumps({'status': 'failed', 'error': str(exc),
            'knowledge_base_ids': options.knowledge_base_ids}, ensure_ascii=False), encoding='utf-8')
        raise
    audit['enterprise_province'] = options.enterprise_province
    retrieval_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')
    if options.legal_basis_text and options.legal_basis_section and not chapter3_prepared:
        # 正文注入共用产物后，法规名称的溯源在产物生成时已校验，这里放行本节。
        audit['canonical_legal_basis'] = True
        retrieval_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')
    if not chapter3_prepared:
        query += retrieval_prompt(audit)
        if stage.number == 13:
            query += '\n【阶段13引用输出适配】上述引用规则应用于JSON文本字段；未采用说明只填顶层kb_unused_reason，禁止输出独立未采用标记行或JSON外内容。'
    logger.info("阶段 %02d query 字符数 %s（含检索片段）", stage.number, len(query))
    feedback = ''
    salvage_issue = None
    best_candidate = None
    best_issue = None
    best_score = -10**9
    for attempt in range(2):
        citation_audit = audit
        if chapter3_prepared:
            from app.generation.chapter3_prompt import (
                build_chapter3_request, chapter3_visibility_issue, Chapter3PromptBudgetError, Chapter3PromptContextError)
            try:
                request = build_chapter3_request(stage, requirements, options, prepared,
                    variables=variables, max_chars=options.chapter3_query_char_budget, feedback=feedback)
            except (Chapter3PromptBudgetError, Chapter3PromptContextError) as exc:
                atomic_json(output / 'prompt-audit' / (filename + f'.attempt-{attempt + 1}.json'),
                            {'error': str(exc), **exc.diagnostics})
                raise
            query = request['query']
            citation_audit = request['retrieval']
            atomic_json(output / 'prompt-audit' / (filename + f'.attempt-{attempt + 1}.json'), request['audit'])
            materials_path = materials_dir / (filename + '.json')
            materials_audit = json.loads(materials_path.read_text(encoding='utf-8'))
            materials_audit['actual_query_characters'] = len(query)
            materials_audit['actual_query_sha256'] = request['audit']['query_sha256']
            atomic_json(materials_path, materials_audit)
        session_id = client.create_session(title=f"阶段{stage.number:02d} {stage.name}")
        # 后端已用短 query 调 /knowledge-search 并把命中片段注入 query；
        # agent-chat 不再传知识库 ID，避免 WeKnora 对整篇长提示词再做一次
        # embedding/rerank 检索（超长 query 会 400 并降级为慢速 BM25）。
        result: AgentChatResult = _agent_chat_retry(
            client, session_id, query, options.agent_id, []
        )
        usage_calls += 1
        if isinstance(result.usage, dict):
            usage_records.append(result.usage)
        if result.model_id and result.model_id not in model_ids:
            model_ids.append(result.model_id)
        if isinstance(result.duration_ms, (int, float)) and not isinstance(result.duration_ms, bool):
            agent_durations.append(float(result.duration_ms))
        issue = chapter3_visibility_issue(result.answer, request['audit']) if chapter3_prepared else None
        candidate_text = result.answer
        if options.legal_basis_text and options.legal_basis_section and not chapter3_prepared:
            from app.generation.legal_basis import replace_section
            candidate_text = replace_section(candidate_text, options.legal_basis_section,
                                             options.legal_basis_text)
        if options.legal_catalog is not None:
            candidate_text, legal_fixes = align_legal_versions(
                candidate_text, options.legal_catalog)
            if legal_fixes:
                audit.setdefault('legal_version_fixes', []).extend(legal_fixes)
        onsite_response = None
        if stage.number == 13:
            if attempt == 0 and onsite_scenario_plan is not None:
                atomic_json(output / 'onsite-audit' / (filename + '.scenario-plan.json'),
                            onsite_scenario_plan)
            atomic_json(output / 'onsite-audit' / (filename + f'.attempt-{attempt + 1}.response.json'),
                        {'raw_answer': result.answer})
            from app.generation.onsite_contract import parse_onsite_response
            from app.generation.onsite_content import normalize_onsite_response, to_validation_markdown, check_onsite_coverage, to_public_markdown, backfill_onsite_fact_ids
            try:
                onsite_response = normalize_onsite_response(parse_onsite_response(result.answer), prepared)
                onsite_response, backfilled_facts = backfill_onsite_fact_ids(
                    onsite_response, onsite_scenario_plan, prepared)
                coverage = check_onsite_coverage(onsite_response, prepared)
                if backfilled_facts:
                    coverage['backfilled_fact_ids'] = backfilled_facts
                atomic_json(output / 'onsite-audit' / (filename + f'.attempt-{attempt + 1}.json'), coverage)
                issue = '；'.join(coverage['errors']) or None
                # 校验投影与正式文档一致：审核说明不进正式稿，也不参与正文事实/数量校验。
                candidate_text = to_validation_markdown(onsite_response, include_review_notes=False)
            except ValueError as exc:
                issue = str(exc) if str(exc).startswith('onsite_') else 'onsite_invalid_response'
        if issue is None:
            issue = _output_issue(candidate_text, options)
        checked = None
        if issue is None and prepared is not None:
            from app.generation.demand_checks import check_demand_usage
            checked = check_demand_usage(candidate_text, prepared)
            atomic_json(output / 'demand-usage' / (filename + f'.attempt-{attempt + 1}.json'), checked)
            issue = '；'.join(checked['errors']) or None
            if stage.number == 13 and checked['text'] != candidate_text.split('\n\n```demand-usage')[0]:
                issue = 'onsite_validation_projection_changed'
            candidate_text = checked['text']
        if issue is None:
            # 本章检索命中随校验选项传入，供档案识别照抄知识库片段的表述。
            options.retrieval_audit = citation_audit
            issue = profile.validate_chapter(
                candidate_text, stage, options, prepared, checked)
        if issue is None:
            try:
                text, references = resolve_citations(
                    candidate_text, citation_audit, options.legal_catalog)
                if stage.number == 13:
                    # The first resolution validates every internal field. Public
                    # projection resolves the same KB references once for display.
                    text, references = resolve_citations(
                        to_public_markdown(onsite_response), citation_audit,
                        options.legal_catalog)
                audit['unused_reason'] = citation_audit.get('unused_reason', '')
                if chapter3_prepared:
                    audit['selected_kb_ids'] = request['audit']['selected_kb_ids']
                    audit['omitted_kb_ids'] = request['audit']['omitted_kb_ids']
            except WeKnoraError as exc:
                issue = str(exc)
        if issue is None:
            break
        diagnostics = output / 'diagnostics'
        diagnostics.mkdir(parents=True, exist_ok=True)
        (diagnostics / f'{filename}.attempt-{attempt + 1}.txt').write_text(result.answer, encoding='utf-8')
        if attempt == 0:
            best_candidate, best_issue = candidate_text, issue
            best_score = _attempt_score(checked)
        if attempt == 1:
            if best_candidate is not None and best_score > _attempt_score(checked):
                candidate_text, issue = best_candidate, best_issue
            # 方案B：校验失败仍保留章节草稿，避免整章丢失。草稿只剥掉机器块，
            # 不在正文标记问题；问题由调用方写入质量报告。现场处置方案(13)是
            # 专用 JSON 管线：原始回答不能安全落盘，改为保存公开投影（与正式
            # 文档同源、不含审核说明与机器块），问题照常写入质量报告。
            if stage.number == 13:
                if onsite_response is None:
                    raise WeKnoraError(issue + '，章节未保存')
                candidate_text = to_public_markdown(onsite_response)
                try:
                    text, references = resolve_citations(
                        candidate_text, citation_audit, options.legal_catalog)
                except (WeKnoraError, KeyError, ValueError):
                    # 引用解析失败不阻断降级保存；草稿保留引用标记，问题进质量报告。
                    text, references = candidate_text, []
                salvage_issue = issue
                audit['unused_reason'] = ''
                break
            from app.generation.demand_checks import _usage_block
            _, text = _usage_block(candidate_text)
            text = text.strip()
            references = []
            salvage_issue = issue
            audit['unused_reason'] = ''
            break
        if chapter3_prepared:
            feedback = issue
        elif stage.number == 13:
            query += ('\n【校验退回】' + issue + '。重新输出完整JSON对象，JSON外不要说明或文件链接。'
                      'source_fact_ids/used_fact_ids使用可见事实条目的id，不得填写entity_id；'
                      '不要调用沙箱或保存、导出工具。')
        else:
            query += '\n【校验退回】' + issue + '。请遵守执行边界重新输出完整正文，不得声称执行未发生的操作。'
    reuse_items = (chapter_reuse_items(stage.number, options.reuse_items)
                   if get_spec(stage.document_type).reuse_chapter_reuse_items
                   else options.reuse_items)
    if stage.number == 13:
        from app.generation.onsite_content import onsite_reuse_items
        retained = onsite_reuse_items(reuse_items)
        skipped = [i.get('title', '') for i in reuse_items if i not in retained]
        atomic_json(output / 'onsite-audit' / (filename + '.reuse.json'),
                    {'reason': 'generated_onsite_cards_use_dedicated_export', 'skipped_tables': skipped})
        reuse_items = retained
    text, _appended_tables = ensure_table_placeholders(text, reuse_items)
    text = cleanup_reuse_tables(text)
    if stage.document_type == 'risk_assessment':
        # Fix references to numbers that no caption ever had before the
        # caption renumbering can mask them or turn them into wrong pointers.
        text, ref_corrections, ref_unresolved = correct_table_references(
            text, chapter=stage.number)
        if ref_unresolved:
            detail = '；'.join(
                f"{item['reference']}（{item['sentence'][:30]}）"
                for item in ref_unresolved[:3])
            raise TableReferenceError('表号引用无法自动修正：' + detail)
        if ref_corrections:
            atomic_json(output / (filename + '.table-refs.json'),
                        {'corrections': ref_corrections})
    text = renumber_stage_tables(text, stage, reuse_items, options)
    text = normalize_chapter_heading(text, stage, variables)
    if stage.number <= 10:
        text = limit_forward_references(text, stage.number)
    elif stage.number == 12:
        text = limit_forward_references(text)
    if options.legal_catalog is not None:
        text, final_legal_fixes = align_legal_versions(text, options.legal_catalog)
        if final_legal_fixes:
            audit.setdefault('legal_version_fixes', []).extend(final_legal_fixes)
    profile.write_sidecars(text, stage, options, materials_dir, filename)
    output.mkdir(parents=True, exist_ok=True)
    path = output / filename
    audit['agent_references'] = result.references
    retrieval_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding='utf-8')
    onsite_path = None
    if stage.number == 13:
        from app.generation.onsite_artifacts import write_onsite_artifact
        onsite_path = output / 'onsite' / (filename + '.json')
        write_onsite_artifact(onsite_path, onsite_response, text + '\n', stage_file=filename,
                              frozen_version=prepared.get('frozen_version') if prepared else None)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(text + "\n")
    except OSError:
        if onsite_path: onsite_path.unlink(missing_ok=True)
        raise
    stage_finished = time.time()
    return StageResult(
        stage=stage,
        session_id=session_id,
        text=text,
        path=path,
        references=references,
        onsite_path=onsite_path,
        saved_with_issues=salvage_issue,
        retrieval={key: audit.get(key) for key in ('status', 'query', 'knowledge_base_ids', 'unused_reason')} |
                  {'hit_count': len(audit.get('hits', [])),
                   'legal_version_fixes': audit.get('legal_version_fixes', []),
                   'file': 'stages/retrieval/' + retrieval_path.name},
        usage=merge_token_usages(usage_records),
        usage_calls=usage_calls,
        model_id='、'.join(model_ids) if model_ids else None,
        agent_duration_ms=round(sum(agent_durations), 1) if agent_durations else None,
        started_at=stage_started,
        finished_at=stage_finished,
        duration_s=round(stage_finished - stage_started, 3),
    )


def discover_stage_files(output_dir: Path) -> list[Path]:
    """按阶段号升序列出目录下的阶段 .md 文件（阶段 12 多方向按文件名稳定排序）。"""

    def key(path: Path):
        m = re.match(r"阶段(\d+)", path.name)
        return (int(m.group(1)) if m else 999, path.name)

    latest = {}
    for path in output_dir.glob("阶段*.md"):
        match = re.fullmatch(r"(.+)_v(\d+)\.md", path.name)
        stem, revision = (match.group(1), int(match.group(2))) if match else (path.stem, 0)
        if stem not in latest or revision > latest[stem][0]:
            latest[stem] = (revision, path)
    return sorted((item[1] for item in latest.values()), key=key)


_FIGURE_STAGE = 11
_FIGURE_TAGS = ('〔章标题〕', '〔图件〕', '〔图题〕')


def _stage_number(path: Path) -> int:
    match = re.match(r'阶段0*(\d+)', path.name)
    return int(match.group(1)) if match else 999


def _special_direction_rank(path: Path) -> int:
    """阶段12按固定方向顺序排列（大气污染、水、土壤污染、危险废物）。"""
    for index, direction in enumerate(SPECIAL_DIRECTIONS):
        if direction in path.name:
            return index
    return len(SPECIAL_DIRECTIONS)


def _figure_appendix_lines(lines: list[str]) -> list[str]:
    """附图章只保留章标题、图位和图题，去掉说明文字与图件清单。"""
    return [line for line in lines
            if any(tag in line for tag in _FIGURE_TAGS) or has_figure_placeholder(line)]


def _strip_machine_usage(lines: list[str]) -> list[str]:
    """移除模型输出的 ```demand-usage 机器块（含截断未闭合的情况）。"""
    output: list[str] = []
    in_block = False
    for line in lines:
        stripped = line.strip()
        if not in_block and re.match(r'^```\s*demand-usage\b', stripped, re.I):
            in_block = True
            # 单行闭合的极端情况
            if stripped.count('```') >= 2:
                in_block = False
            continue
        if in_block:
            if stripped.startswith('```'):
                in_block = False
            continue
        output.append(line)
    return output


def assemble_stages(md_files: list[Path]) -> str:
    """把多个阶段 .md 拼成一份整篇内容。

    阶段 01..11 同属综合板块、阶段 12 各方向同属专项板块，各自都会输出
    相同〔板块标题〕；这里按首次出现保留，其余去重，避免板块标题重复。
    附图（阶段 11）按附录处理，排在最后一章之后；其正文只保留图位和图题。
    """
    ordered = sorted(md_files, key=lambda path: (
        _stage_number(path) == _FIGURE_STAGE, _stage_number(path),
        _special_direction_rank(path) if _stage_number(path) == 12 else 0, path.name))
    lines_out: list[str] = []
    seen_boards: set[str] = set()
    for file in ordered:
        lines = _public_stage_lines(_strip_machine_usage(
            file.read_text(encoding="utf-8").splitlines()))
        if _stage_number(file) == _FIGURE_STAGE:
            lines = _figure_appendix_lines(lines)
        for raw in lines:
            line = raw.rstrip()
            m = re.search(r"〔板块标题〕\s*$", line)
            prefix = re.match(r"^〔板块标题〕\s*(.*)$", line)
            if m or prefix:
                title = prefix.group(1).strip() if prefix else line[: m.start()].strip()
                if title in seen_boards:
                    continue
                seen_boards.add(title)
            lines_out.append(line)
    # 模型有时把占位写成〔图件：…〕（占位）；成稿统一为【…】，
    # 后续按【】处理的清理、导出与插图逻辑才一致。
    return normalize_figure_placeholders("\n".join(lines_out)) + "\n"
