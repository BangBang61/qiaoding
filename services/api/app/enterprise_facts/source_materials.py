"""Lossless source supplements; never approved facts or calculation inputs."""
from __future__ import annotations

import json
import re
from itertools import islice
from typing import Literal

from pydantic import Field

from app.reference_library.schemas import ParsedReport, TableData
from .schemas import DocumentBinding, Evidence, StrictModel, TaskConfig
from .rules import eligible, identity_issues, stable_id
from .tables import evidence

SOURCE_MATERIAL_VERSION = 'enterprise-source-materials-v1'
SOURCE_NOTE = '待结构化来源材料，仅供核查与引用；不等于已确认企业事实，不得直接作为计算参数或现有设施依据。'
TOPIC_PATTERNS = {
    '企业概况': r'企业概况|成立于|注册资本|职工|占地面积|厂址',
    '生产规模与项目': r'生产规模|年产|总投资|建设内容|投产|环评批复',
    '生产工艺与设备': r'生产工艺|工艺流程|生产设备|主要设备|设备名称|所属工序',
    '原辅材料与储运': r'原辅材?料|年用量|最大储存量|储运|储罐',
    '物质理化与危险特性': r'理化性质|危险特性|闪点|沸点|爆炸极限',
    '废气与治理': r'废气|粉尘|排气筒|除尘|脱硝',
    '废水与排水': r'废水|污水|排水|雨污|化粪池|初期雨水',
    '固废与危险废物': r'固体废物|一般固废|危险废物|危废',
    '自然环境': r'气候|气温|降水|风向|风速|地质|地下水|地表水|地震',
    '环境质量与功能区': r'环境质量|功能区|卫生防护距离|达标区',
    '周边环境保护目标': r'环境保护目标|风险受体|敏感目标|受体坐标',
    '风险识别与评价': r'风险等级|风险识别|风险单元|临界量|Q\s*[=＜<]',
    '防控与应急措施': r'事故池|截污|截止阀|围堰|防渗|应急物资|应急指挥|消防废水|'
                      r'应急救援人员|应急人员|应急队伍|通讯录|器材名称|存放地点|责任人|联系电话|联系方式',
    '整改事项': r'整改|存在的差距|存在问题|完成期限',
    '培训演练': r'演练|推演|培训',
    # 编制说明专用的编制过程记录主题；不影响预案/风评按原有主题取材。
    '编制过程': r'编制说明|编制计划|编制小组|编制机构|编制组织|编制过程|编制程序|预案编制|成立编制|经费预算',
    '问卷调查': r'调查问卷|问卷调查|征求意见|意见征求|意见调查|公众参与|调查表|调查记录|问卷|受访|反馈意见|意见建议|采纳情况',
    '内部审核': r'内部审核|内审|内部审查|审核记录|审核发现|审核问题|审核意见|整改汇总|自查记录|编制组自查',
    '评审': r'评审',
}


class SourceMaterial(StrictModel):
    version: str = SOURCE_MATERIAL_VERSION
    material_id: str
    kind: Literal['paragraph', 'table']
    topics: list[str] = Field(min_length=1)
    subject_id: str
    as_of: str | None = None
    text: str = Field(min_length=1)
    section_path: list[str] = Field(default_factory=list)
    table: TableData | None = None
    context: list[Evidence] = Field(default_factory=list)
    evidence: list[Evidence] = Field(min_length=1)
    status: Literal['needs_review'] = 'needs_review'
    issues: list[str] = Field(default_factory=list)
    usage_note: str = SOURCE_NOTE


def collect_source_materials(report: ParsedReport, binding: DocumentBinding, task: TaskConfig) -> list[dict]:
    if not eligible(binding, task):
        return []
    output = []
    identity = identity_issues(report, task)
    for index, block in enumerate(report.blocks):
        if not block.text.strip():
            continue
        style = str(block.position.get('style', '')).upper()
        if style.startswith(('TOC', 'HEADING')):
            continue
        context = []
        if block.table:
            # Adjacent captions/unit declarations and following notes stay source-bound.
            before = []
            for prior in reversed(report.blocks[max(0, index - 2):index]):
                if prior.kind != 'paragraph':
                    break
                if prior.text.strip():
                    before.append(prior)
            after = []
            for following in islice(report.blocks, index + 1, None):
                if following.kind != 'paragraph' or str(following.position.get('style', '')).upper().startswith(('HEADING', 'TOC')):
                    break
                note = re.match(r'\s*(?:注\d*|备注|说明|单位)[:：]', following.text)
                continuation = after and re.match(r'\s*(?:其中|上述|该表|本表|续|企业确认|未经|不得|不应|且|并)', following.text)
                if not note and not continuation:
                    break
                after.append(following)
            context = [evidence(report, b, b.text, start=0) for b in [*reversed(before), *after]]
            search_text = '\n'.join([*block.section_path, block.text,
                *(c.quote for c in context if len(c.quote) <= 120)])
        else:
            # Captions, contents lines and legal lists are not narrative evidence.
            if len(block.text.strip()) < 8:
                continue
            if not re.search(r'[。；;！？]', block.text) and re.fullmatch(
                    r'[^\n]{1,100}(?:清单|一览表|汇总表|记录表|情况表|坐标表|调查表|流程图|示意图)[:：]?\s*', block.text):
                continue
            if re.search(r'[.…·]{2,}\s*\d+\s*$', block.text) or block.text.count('《') >= 3:
                continue
            search_text = '\n'.join([*block.section_path, block.text])
        topics = [label for label, pattern in TOPIC_PATTERNS.items() if re.search(pattern, search_text)]
        if not topics:
            continue
        issues = [*identity, 'source_material_unstructured']
        if block.position.get('ocr_image'):
            issues.append('ocr_text_unverified')
        if any(i.affects_completeness and block.block_id in i.block_ids for i in report.issues):
            issues.append('source_structure_uncertain')
        if any(name in block.text for subject in task.subjects if subject.subject_id != task.target_subject_id
               for name in [subject.name, *subject.aliases]):
            issues.append('ambiguous_entity')
        output.append(SourceMaterial(material_id=stable_id(SOURCE_MATERIAL_VERSION, report.document_id, block.block_id),
            kind=block.kind, topics=topics, subject_id=task.target_subject_id,
            as_of=str(binding.material_as_of) if binding.material_as_of else None,
            text=block.text, section_path=block.section_path, table=block.table,
            context=context, evidence=[evidence(report, block, block.text, start=0)],
            issues=list(dict.fromkeys(issues))).model_dump(mode='json'))
    return output


def merge_source_materials(items: list[dict]) -> list[dict]:
    """Merge exact display duplicates only, keeping every source and context."""
    merged = {}
    for raw in items:
        item = SourceMaterial.model_validate(raw).model_dump(mode='json')
        # IDs and physical cell anchors differ between duplicate reports. Require
        # exact text and structural equivalence; never strip digits or qualifiers.
        table = item['table']
        structure = [dict(grid_before=row['grid_before'], grid_after=row['grid_after'],
            cells=[{k: cell[k] for k in ('text', 'grid_column', 'colspan', 'vertical_merge')}
                   for cell in row['cells']]) for row in table['rows']] if table else None
        key = json.dumps([item['kind'], item['subject_id'], item['as_of'], item['section_path'],
                          item['topics'], item['text'], structure, [c['quote'] for c in item['context']],
                          sorted(item['issues'])], ensure_ascii=False, sort_keys=True)
        if key not in merged:
            merged[key] = item
            continue
        target = merged[key]
        for name in ('evidence', 'context'):
            for ev in item[name]:
                if ev not in target[name]:
                    target[name].append(ev)
    return list(merged.values())
