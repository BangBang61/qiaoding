"""Document-type registry: everything that makes one report type different.

The generation pipeline reads this registry instead of branching on
``document_type``. Adding a report type that shares the same enterprise facts
means adding one entry here (plus its requirement directory, template and
agent id in ``.env``); the generation code stays unchanged.

Keep this module low-level: it may import policy dataclasses, but nothing from
the generation service, so it can be imported by ``config`` and by ``stages``
without an import cycle.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.generation.shared_artifacts import (
    BasicInfoPolicy, DocumentArtifacts, LegalBasisPolicy)

GENERATION_DIR = Path(__file__).parent / 'generation'
PLAN_REQUIREMENTS_DIR = GENERATION_DIR / 'requirements'
RISK_REQUIREMENTS_DIR = GENERATION_DIR / 'risk_assessment_requirements'
COMPILATION_NOTES_REQUIREMENTS_DIR = GENERATION_DIR / 'compilation_notes_requirements'
RESOURCE_SURVEY_REQUIREMENTS_DIR = GENERATION_DIR / 'resource_survey_requirements'

# 阶段12固定按这三个方向各生成一份专项应急预案，不接受调用方另行指定。
SPECIAL_DIRECTIONS: tuple[str, ...] = ('大气污染', '水、土壤污染', '危险废物')


@dataclass(frozen=True)
class Stage:
    number: int            # 1..N
    name: str              # 阶段/章节名
    file: str              # 需求文档文件名（相对 requirements_dir）
    board: str             # 所属板块：综合 / 专项 / 现场处置 / 风险评估
    variable: str | None = None  # 需求文档里的模板变量（如 {{专项方向}}）
    document_type: str = 'emergency_plan'
    # 正文显示章号（默认用 number）；用于前置阶段插入后保持既有章节编号不变。
    display_number: int | None = None
    # 前置前言阶段：不输出章标题，只输出正文段落。
    unnumbered: bool = False
    # 附件阶段：输出无编号的「附件 <标题>」顶级标题（区别于前言 unnumbered）。
    appendix: bool = False


@dataclass(frozen=True)
class DocumentTypeSpec:
    key: str
    label: str
    stages: tuple[Stage, ...]
    requirements_dir: Path
    catalog_path: Path
    agent_field: str          # Settings attribute holding the WeKnora agent id
    agent_env: str            # environment variable name, for error messages
    template_field: str       # Settings attribute holding the Word template path
    template_env: str
    render_profile: str       # 'v8' / 'v8-risk' / 'v8-compilation-notes'
    artifacts: DocumentArtifacts
    # stage number -> enterprise-fact collections exposed to that chapter
    collections: dict[int, frozenset[str]]
    template_default: str = ''
    # stage number -> source-material topics; missing uses default_source_topics
    source_topics: dict[int, frozenset[str]] = field(default_factory=dict)
    # Topics allowed for stages without an explicit source_topics entry. None
    # accepts every tagged topic; a set limits selection without enabling the
    # per-stage overlap ordering that explicit source_topics entries use.
    default_source_topics: frozenset[str] | None = None
    owner_stages: tuple[int, ...] = ()
    # stage number -> stage whose knowledge-base group this chapter uses
    kb_stage_alias: dict[int, int] = field(default_factory=dict)
    # calculation view: 'filtered' removes unrelated entries per chapter;
    # 'ledger' keeps the complete ledger on ``full_calculation_stages`` and
    # exposes no entries elsewhere.
    calculation_mode: str = 'filtered'
    full_calculation_stages: tuple[int, ...] = ()
    # chapter that reads the frozen enterprise basis file
    frozen_basis_stage: int | None = None
    # retrieval wording for this report type
    retrieval_report_name: str = '突发环境事件应急预案'
    retrieval_method: str = '处置措施'
    # append the frozen-ledger evaluation note to writing prompts
    risk_evaluation_note: bool = False
    # reuse-table behaviour
    reuse_placement: str = 'plan'          # 'plan' | 'risk'
    reuse_import_msds: bool = False
    reuse_image_kind_map: bool = False
    reuse_index_enabled: bool = False
    reuse_chapter_reuse_items: bool = False
    reuse_reserved_specs_empty: bool = False
    # chapters whose tables may be reserved from requirement documents
    requirement_table_stages: tuple[int, ...] = ()
    # table caption numbering at generation time: 'section' rewrites captions
    # as "<section>-<n>" (表2.1-1); 'flat' keeps requirement-fixed flat numbers
    # (表1、表2…) untouched.
    table_numbering: str = 'section'
    # offline external-contact roster for the declared contact-table chapters
    contact_catalog: bool = False
    # chapters that place the shared local emergency-contact table
    contact_roster_stages: tuple[int, ...] = ()
    # chapters that may receive DeepSeek web-searched historical cases
    web_case_stages: tuple[int, ...] = ()
    # preface chapters that may only see the company name
    preface_company_only: bool = False
    # request/validator capabilities
    allow_legacy: bool = True
    require_ordered_stages: bool = False
    allow_directions: bool = True
    allow_external_contacts: bool = True
    allow_external_receptors: bool = True
    direction_stage: int | None = None
    special_directions: tuple[str, ...] = ()
    # export behaviour
    normalize_export_headings: bool = False
    normalize_table_captions: bool = False
    title_without_company: bool = False
    fill_compilation_date: bool = False
    # whether the document has a Word TOC field that must be refreshed
    include_toc: bool = True


_EMERGENCY_STAGES: tuple[Stage, ...] = (
    Stage(1, "第一章 总则", "阶段01_第一章总则_需求文档.md", "综合"),
    Stage(2, "第二章 基本情况", "阶段02_第二章基本情况_需求文档.md", "综合"),
    Stage(3, "第三章 环境风险源与环境风险评价", "阶段03_第三章环境风险源与环境风险评价_需求文档.md", "综合"),
    Stage(4, "第四章 组织指挥体系及职责", "阶段04_第四章组织指挥体系及职责_需求文档.md", "综合"),
    Stage(5, "第五章 预防与预警机制", "阶段05_第五章预防与预警机制_需求文档.md", "综合"),
    Stage(6, "第六章 应急处置", "阶段06_第六章应急处置_需求文档.md", "综合"),
    Stage(7, "第七章 后期处置", "阶段07_第七章后期处置_需求文档.md", "综合"),
    Stage(8, "第八章 应急保障", "阶段08_第八章应急保障_需求文档.md", "综合"),
    Stage(9, "第九章 监督管理", "阶段09_第九章监督管理_需求文档.md", "综合"),
    Stage(10, "第十章 附则", "阶段10_第十章附则_需求文档.md", "综合"),
    Stage(11, "附图", "阶段11_第十一章附图_需求文档.md", "综合"),
    Stage(12, "专项应急预案", "阶段12_专项应急预案_需求文档.md", "专项", "{{专项方向}}"),
    Stage(13, "现场处置方案", "阶段13_现场处置方案_需求文档.md", "现场处置"),
)


def _risk_stages() -> tuple[Stage, ...]:
    names = (
        '第一章 前言', '第二章 总则', '第三章 资料准备与环境风险识别',
        '第四章 突发环境事件及其后果分析', '第五章 现有环境风险防控和应急措施差距分析',
        '第六章 完善环境风险防控和应急措施的实施计划', '第七章 企业突发环境事件风险等级',
    )
    return tuple(
        Stage(i, name, next(RISK_REQUIREMENTS_DIR.glob(f'阶段{i:02d}_*.md')).name,
              '风险评估', document_type='risk_assessment')
        for i, name in enumerate(names, 1))


_EMERGENCY_COLLECTIONS: dict[int, frozenset[str]] = {
    1: frozenset({'projects', 'products', 'reported_totals'}),
    2: frozenset({'projects', 'products', 'processes', 'materials', 'tanks', 'warehouses',
                  'environmental_facilities', 'drainage_connections', 'wastes', 'receptors',
                  'equipment'}),
    3: frozenset({'materials', 'tanks', 'warehouses', 'processes', 'environmental_facilities',
                  'drainage_connections', 'prevention_measures', 'wastes', 'receptors',
                  'risk_scenarios', 'risk_pathways', 'reported_totals',
                  'risk_assessments', 'risk_substances', 'risk_scores',
                  'equipment', 'rectifications'}),
    4: frozenset({'emergency_people', 'external_contacts'}),
    5: frozenset({'prevention_measures', 'environmental_facilities', 'risk_scenarios',
                  'monitoring_plans', 'response_levels', 'rectifications'}),
    6: frozenset({'risk_scenarios', 'risk_pathways', 'response_levels', 'leak_controls',
                  'monitoring_plans', 'drainage_connections', 'prevention_measures',
                  'environmental_facilities', 'tanks', 'materials', 'receptors', 'resources',
                  'emergency_people', 'external_contacts', 'equipment', 'rectifications'}),
    7: frozenset({'aftercare', 'wastes', 'monitoring_plans', 'external_contacts'}),
    8: frozenset({'resources', 'emergency_people', 'external_contacts',
                  'environmental_facilities', 'equipment'}),
    9: frozenset({'emergency_people', 'resources', 'drills', 'rectifications'}),
    10: frozenset({'emergency_people', 'external_contacts'}),
    11: frozenset({'site_plans', 'receptors', 'drainage_connections'}),
}

_RISK_COLLECTIONS: dict[int, frozenset[str]] = {
    1: frozenset({'company', 'projects'}),
    2: frozenset({'company'}),
    3: frozenset({'equipment', 'environmental_facilities', 'tanks', 'receptors', 'resources',
                  'projects', 'materials', 'company', 'prevention_measures', 'processes',
                  'products', 'warehouses', 'wastes', 'emergency_people',
                  'external_contacts', 'drainage_connections', 'risk_substances'}),
    4: frozenset({'environmental_facilities', 'receptors', 'risk_scenarios', 'risk_pathways',
                  'leak_controls', 'drainage_connections', 'resources'}),
    5: frozenset({'rectifications', 'environmental_facilities', 'resources', 'drills',
                  'prevention_measures'}),
    6: frozenset({'rectifications'}),
    7: frozenset({'risk_assessments', 'risk_substances', 'risk_scores'}),
}

# 原有来源资料主题全集。预案/风评中没有显式列出 source_topics 的阶段原先等价于
# “全部主题”；新增编制说明专用主题后，这些阶段通过 default_source_topics
# 限定为本集合，保持取材和原有排序不变。
_LEGACY_SOURCE_TOPICS: frozenset[str] = frozenset({
    '企业概况', '生产规模与项目', '生产工艺与设备', '原辅材料与储运',
    '物质理化与危险特性', '废气与治理', '废水与排水', '固废与危险废物',
    '自然环境', '环境质量与功能区', '周边环境保护目标', '风险识别与评价',
    '防控与应急措施', '整改事项', '培训演练',
})

_EMERGENCY_SOURCE_TOPICS: dict[int, frozenset[str]] = {
    1: frozenset({'企业概况', '生产规模与项目'}),
    2: frozenset({'企业概况', '生产规模与项目', '生产工艺与设备', '原辅材料与储运', '废气与治理',
                  '废水与排水', '固废与危险废物', '自然环境', '环境质量与功能区',
                  '周边环境保护目标'}),
    3: frozenset({'风险识别与评价', '物质理化与危险特性', '防控与应急措施', '整改事项'}),
    4: frozenset({'防控与应急措施'}),
    5: frozenset({'防控与应急措施', '整改事项'}),
    6: frozenset({'防控与应急措施', '物质理化与危险特性', '废水与排水', '整改事项'}),
    7: frozenset({'固废与危险废物', '整改事项'}),
    8: frozenset({'防控与应急措施'}),
    9: frozenset({'培训演练', '整改事项'}),
    10: frozenset(),
    11: frozenset({'周边环境保护目标', '废水与排水'}),
}

# Risk reports see every source excerpt except the preface, which would only
# restate the company profile that belongs to chapter three.
_RISK_SOURCE_TOPICS: dict[int, frozenset[str]] = {1: frozenset()}


# 编制说明阶段 1 为前言「企业基本情况与编制缘由」（不编号、不输出章标题）；
# 其后各节标题按「1 环境应急预案编制过程概述」～「6 环境应急预案评审情况说明」
# 呈现，不使用「第X章」写法（display_number 保持原章节编号不变）。
# 各节显式限定来源主题：过程记录类主题（问卷调查/内部审核/评审）由
# source_materials.TOPIC_PATTERNS 打标后，仅编制说明对应阶段选取。
_COMPILATION_NOTES_STAGES: tuple[Stage, ...] = (
    Stage(1, "企业基本情况与编制缘由", "阶段01_企业基本情况与编制缘由_需求文档.md",
          "编制说明", document_type='compilation_notes', unnumbered=True),
    Stage(2, "环境应急预案编制过程概述", "阶段02_环境应急预案编制过程概述_需求文档.md",
          "编制说明", document_type='compilation_notes', display_number=1),
    Stage(3, "环境应急预案编制重点内容说明", "阶段03_环境应急预案编制重点内容说明_需求文档.md",
          "编制说明", document_type='compilation_notes', display_number=2),
    Stage(4, "征求意见及采纳情况说明", "阶段04_征求意见及采纳情况说明_需求文档.md",
          "编制说明", document_type='compilation_notes', display_number=3),
    Stage(5, "预案内部审核发现的问题及整改", "阶段05_预案内部审核发现的问题及整改_需求文档.md",
          "编制说明", document_type='compilation_notes', display_number=4),
    Stage(6, "演练暴露问题及解决措施", "阶段06_演练暴露问题及解决措施_需求文档.md",
          "编制说明", document_type='compilation_notes', display_number=5),
    Stage(7, "环境应急预案评审情况说明", "阶段07_环境应急预案评审情况说明_需求文档.md",
          "编制说明", document_type='compilation_notes', display_number=6),
)

_COMPILATION_NOTES_COLLECTIONS: dict[int, frozenset[str]] = {
    1: frozenset({'projects', 'products', 'processes', 'materials'}),
    2: frozenset({'projects', 'products', 'processes', 'materials'}),
    # 重点内容表覆盖预案全部组成部分：风险等级、组织、预防预警、处置、监测、
    # 保障、后期处置、监管与现场处置方案。
    3: frozenset({'projects', 'products', 'processes', 'materials', 'tanks', 'warehouses',
                  'environmental_facilities', 'prevention_measures', 'drainage_connections',
                  'wastes', 'receptors', 'equipment', 'resources',
                  'risk_scenarios', 'risk_pathways', 'response_levels', 'monitoring_plans',
                  'aftercare', 'leak_controls', 'site_plans',
                  'risk_assessments', 'risk_substances', 'risk_scores',
                  'emergency_people', 'external_contacts'}),
    4: frozenset(),
    5: frozenset({'rectifications', 'wastes', 'materials', 'tanks', 'risk_substances',
                  'receptors', 'response_levels', 'environmental_facilities',
                  'emergency_people', 'resources'}),
    6: frozenset({'drills', 'rectifications', 'resources', 'materials',
                  'risk_scenarios', 'emergency_people'}),
    7: frozenset({'rectifications', 'risk_assessments', 'risk_substances', 'risk_scores',
                  'environmental_facilities', 'emergency_people'}),
}

_COMPILATION_NOTES_SOURCE_TOPICS: dict[int, frozenset[str]] = {
    1: frozenset({'企业概况', '生产规模与项目', '生产工艺与设备', '原辅材料与储运'}),
    2: frozenset({'编制过程'}),
    3: frozenset({'企业概况', '生产规模与项目', '风险识别与评价', '防控与应急措施',
                  '废水与排水', '固废与危险废物', '周边环境保护目标', '培训演练',
                  '整改事项'}),
    4: frozenset({'问卷调查', '编制过程'}),
    5: frozenset({'内部审核', '整改事项', '防控与应急措施'}),
    6: frozenset({'培训演练', '防控与应急措施', '整改事项'}),
    7: frozenset({'评审', '整改事项', '编制过程'}),
}


# 环境应急资源调查报告：阶段 01–06 的导出标题为「1 环境应急资源调查工作的目的」
# ～「6 应急资源调查结论」（display_number=1..6，不写「第X章」）；阶段 07
# 为无编号附件「附件 应急物资维护更新管理制度」（appendix=True）。
_RESOURCE_SURVEY_STAGES: tuple[Stage, ...] = (
    Stage(1, "环境应急资源调查工作的目的",
          "阶段01_环境应急资源调查工作的目的_需求文档.md",
          "资源调查", document_type='resource_survey', display_number=1),
    Stage(2, "公司环境应急救援工作的开展情况",
          "阶段02_公司环境应急救援工作的开展情况_需求文档.md",
          "资源调查", document_type='resource_survey', display_number=2),
    Stage(3, "存在的问题", "阶段03_存在的问题_需求文档.md",
          "资源调查", document_type='resource_survey', display_number=3),
    Stage(4, "公司内部救援资源", "阶段04_公司内部救援资源_需求文档.md",
          "资源调查", document_type='resource_survey', display_number=4),
    Stage(5, "外部救援资源", "阶段05_外部救援资源_需求文档.md",
          "资源调查", document_type='resource_survey', display_number=5),
    Stage(6, "应急资源调查结论", "阶段06_应急资源调查结论_需求文档.md",
          "资源调查", document_type='resource_survey', display_number=6),
    Stage(7, "应急物资维护更新管理制度",
          "阶段07_应急物资维护更新管理制度_需求文档.md",
          "资源调查", document_type='resource_survey', appendix=True),
)

_RESOURCE_SURVEY_COLLECTIONS: dict[int, frozenset[str]] = {
    1: frozenset({'projects', 'products', 'processes', 'materials', 'company'}),
    2: frozenset({'company', 'drills', 'rectifications', 'resources', 'equipment',
                  'emergency_people', 'environmental_facilities', 'prevention_measures'}),
    3: frozenset({'rectifications', 'drills', 'resources', 'equipment', 'emergency_people',
                  'prevention_measures', 'environmental_facilities'}),
    4: frozenset({'company', 'emergency_people', 'resources', 'equipment',
                  'external_contacts', 'environmental_facilities', 'prevention_measures'}),
    5: frozenset({'external_contacts', 'resources', 'equipment', 'drills'}),
    6: frozenset({'resources', 'equipment', 'emergency_people', 'external_contacts',
                  'drills', 'rectifications', 'prevention_measures'}),
    7: frozenset({'company', 'resources', 'prevention_measures'}),
}

# “资源调查”来源主题为可选扩展（见方案 5.2），首版仅使用既有来源主题。
_RESOURCE_SURVEY_SOURCE_TOPICS: dict[int, frozenset[str]] = {
    1: frozenset({'企业概况', '生产规模与项目', '防控与应急措施', '整改事项'}),
    2: frozenset({'防控与应急措施', '培训演练', '整改事项', '企业概况'}),
    3: frozenset({'整改事项', '培训演练', '防控与应急措施'}),
    4: frozenset({'防控与应急措施', '企业概况'}),
    5: frozenset({'周边环境保护目标', '防控与应急措施'}),
    6: frozenset({'防控与应急措施', '整改事项', '培训演练'}),
    7: frozenset({'防控与应急措施'}),
}


DOCUMENT_TYPES: dict[str, DocumentTypeSpec] = {
    'emergency_plan': DocumentTypeSpec(
        key='emergency_plan',
        label='应急预案',
        stages=_EMERGENCY_STAGES,
        requirements_dir=PLAN_REQUIREMENTS_DIR,
        catalog_path=PLAN_REQUIREMENTS_DIR / 'catalog-v1.json',
        agent_field='weknora_agent_id',
        agent_env='WEKNORA_AGENT_ID',
        template_field='v8_template_docx',
        template_env='V8_TEMPLATE_DOCX',
        render_profile='v8',
        artifacts=DocumentArtifacts(
            legal_basis=LegalBasisPolicy(section='1.2', stage=1, producer='chapter'),
            basic_info=BasicInfoPolicy(
                produce_after_stage=2, primary_stage=2, primary_section='2.1'),
        ),
        collections=_EMERGENCY_COLLECTIONS,
        source_topics=_EMERGENCY_SOURCE_TOPICS,
        default_source_topics=_LEGACY_SOURCE_TOPICS,
        owner_stages=tuple(range(2, 11)),
        frozen_basis_stage=3,
        reuse_placement='plan',
        reuse_import_msds=True,
        reuse_image_kind_map=True,
        reuse_index_enabled=True,
        reuse_chapter_reuse_items=True,
        requirement_table_stages=tuple(range(2, 11)),
        contact_catalog=True,
        contact_roster_stages=(8,),
        allow_legacy=True,
        allow_directions=True,
        allow_external_contacts=True,
        direction_stage=12,
        special_directions=SPECIAL_DIRECTIONS,
    ),
    'risk_assessment': DocumentTypeSpec(
        key='risk_assessment',
        label='风险评估报告',
        stages=_risk_stages(),
        requirements_dir=RISK_REQUIREMENTS_DIR,
        catalog_path=RISK_REQUIREMENTS_DIR / 'catalog-v1.json',
        agent_field='weknora_risk_assessment_agent_id',
        agent_env='WEKNORA_RISK_ASSESSMENT_AGENT_ID',
        template_field='v8_risk_template_docx',
        template_env='V8_RISK_TEMPLATE_DOCX',
        render_profile='v8-risk',
        artifacts=DocumentArtifacts(
            legal_basis=LegalBasisPolicy(section='2.2', stage=2, producer='build'),
            basic_info=BasicInfoPolicy(
                produce_after_stage=3, primary_stage=3, primary_section='3.1'),
        ),
        collections=_RISK_COLLECTIONS,
        template_default='templates/v8-risk-template.docx',
        source_topics=_RISK_SOURCE_TOPICS,
        default_source_topics=_LEGACY_SOURCE_TOPICS,
        owner_stages=(3,),
        kb_stage_alias={2: 1},
        calculation_mode='ledger',
        full_calculation_stages=(3, 4, 5, 7),
        preface_company_only=True,
        retrieval_report_name='突发环境事件风险评估报告',
        retrieval_method='分析方法',
        risk_evaluation_note=True,
        reuse_placement='risk',
        reuse_reserved_specs_empty=True,
        contact_catalog=True,
        contact_roster_stages=(3,),
        web_case_stages=(4,),
        allow_legacy=False,
        require_ordered_stages=True,
        allow_directions=False,
        allow_external_contacts=True,
        normalize_export_headings=True,
        normalize_table_captions=True,
        title_without_company=True,
        fill_compilation_date=True,
    ),
    'compilation_notes': DocumentTypeSpec(
        key='compilation_notes',
        label='编制说明',
        stages=_COMPILATION_NOTES_STAGES,
        requirements_dir=COMPILATION_NOTES_REQUIREMENTS_DIR,
        catalog_path=COMPILATION_NOTES_REQUIREMENTS_DIR / 'catalog-v1.json',
        agent_field='weknora_compilation_notes_agent_id',
        agent_env='WEKNORA_COMPILATION_NOTES_AGENT_ID',
        template_field='v8_compilation_notes_template_docx',
        template_env='V8_COMPILATION_NOTES_TEMPLATE_DOCX',
        template_default='templates/v8-compilation-notes-template.docx',
        render_profile='v8-compilation-notes',
        # 编制说明不生产/不消费预案的共用编制依据与企业基本情况表。
        artifacts=DocumentArtifacts(),
        collections=_COMPILATION_NOTES_COLLECTIONS,
        source_topics=_COMPILATION_NOTES_SOURCE_TOPICS,
        # 编制说明不承载预案的复用表归属。
        owner_stages=(),
        # 仅旧第6节「评审依据」(现阶段7) 引用法律法规，使用与预案第一章相同的知识库组
        # （案例库 + 法律法规标准库）；前言(1)与过程概述(2)不检索法规库。
        kb_stage_alias={1: 0, 7: 1},
        # 编制说明的表号由需求文档固定为表1～表6，生成时不得改写为章-节-序号。
        table_numbering='flat',
        # 阶段03（原阶段02）需要完整风险分级计算台账判定风险等级，不受阶段号过滤。
        calculation_mode='ledger',
        full_calculation_stages=(3,),
        retrieval_report_name='突发环境事件应急预案编制说明',
        retrieval_method='编制方法',
        allow_legacy=False,
        require_ordered_stages=True,
        allow_directions=False,
        allow_external_contacts=False,
        # 章节标题常以「## 1 …」Markdown 形式输出，导出时转成〔章标题〕，
        # 避免被当作正文；表题编号固定，不做重排。
        normalize_export_headings=True,
        title_without_company=True,
        fill_compilation_date=True,
        # 编制说明样稿不含目录域，导出时跳过 Word COM 更新目录。
        include_toc=False,
    ),
    'resource_survey': DocumentTypeSpec(
        key='resource_survey',
        label='环境应急资源调查报告',
        stages=_RESOURCE_SURVEY_STAGES,
        requirements_dir=RESOURCE_SURVEY_REQUIREMENTS_DIR,
        catalog_path=RESOURCE_SURVEY_REQUIREMENTS_DIR / 'catalog-v1.json',
        agent_field='weknora_resource_survey_agent_id',
        agent_env='WEKNORA_RESOURCE_SURVEY_AGENT_ID',
        template_field='v8_resource_survey_template_docx',
        template_env='V8_RESOURCE_SURVEY_TEMPLATE_DOCX',
        template_default='templates/v8-resource-survey-template.docx',
        render_profile='v8-resource-survey',
        # 资源调查报告不生产/不消费预案共用的编制依据与企业基本情况表。
        artifacts=DocumentArtifacts(),
        collections=_RESOURCE_SURVEY_COLLECTIONS,
        source_topics=_RESOURCE_SURVEY_SOURCE_TOPICS,
        default_source_topics=_LEGACY_SOURCE_TOPICS,
        # 仅第5章承载与预案表8.1-2、风险评估联络表同一张生成的复用联络表。
        owner_stages=(5,),
        contact_catalog=True,
        contact_roster_stages=(5,),
        allow_legacy=False,
        require_ordered_stages=True,
        allow_directions=False,
        allow_external_contacts=True,
        # 资源调查报告不含环境风险受体内容，不触发丰图受体查询。
        allow_external_receptors=False,
        normalize_export_headings=True,
        normalize_table_captions=True,
        title_without_company=True,
        fill_compilation_date=True,
        include_toc=True,
    ),
}


def get_spec(document_type: str = 'emergency_plan') -> DocumentTypeSpec:
    """Return the registered spec; an unknown type is a configuration error."""
    key = document_type or 'emergency_plan'
    try:
        return DOCUMENT_TYPES[key]
    except KeyError:
        raise KeyError(
            f"未登记的报告类型：{key}；请在 app/document_types.py 的 "
            "DOCUMENT_TYPES 中登记阶段、需求目录、智能体与模板") from None


def stage_for(document_type: str, number: int) -> Stage:
    spec = get_spec(document_type)
    for stage in spec.stages:
        if stage.number == int(number):
            return stage
    raise KeyError(f"阶段 {number} 不在 1..{len(spec.stages)} 范围内")


def kb_stage_for(document_type: str, number: int) -> int:
    """Return the stage whose knowledge-base group this chapter should use."""
    number = int(number)
    return get_spec(document_type).kb_stage_alias.get(number, number)
