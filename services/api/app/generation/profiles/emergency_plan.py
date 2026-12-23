"""Prompt, validation and post-processing rules for the emergency plan."""
from __future__ import annotations

import json

from app.calculations.risk_grading import render_risk_summary, risk_conclusion
from app.generation.chapter3_contract import chapter3_issue
from app.reuse.contracts import normalize_title

from .base import ReportProfile


class EmergencyPlanProfile(ReportProfile):
    def enrich_prompt(self, parts, stage, options, phase):
        if phase != 'after_reuse' or stage.number != 3:
            return
        conclusion = None
        if options.fact_view is not None:
            conclusion = risk_conclusion(options.fact_view)
        computed = (conclusion or {}).get('computed')
        source = (conclusion or {}).get('source_grades') or []
        if computed and not source:
            state = (f"本次资料未提取到报告等级结论；系统按HJ 941-2018试算的企业环境风险等级为「{computed['grade']}」。"
                     '3.1.3直接写该等级，注明按《企业突发环境事件风险分级方法》（HJ 941-2018）依据本次资料评价；'
                     '只写等级词，不展开Q/M/E分档、公式、明细表或计算ID。')
        elif source:
            state = (f"资料已有风险等级来源陈述「{'、'.join(source[:3])}」；"
                     '3.1.3只写来源结论与出处：保留原文的“风险潜势/风险等级”表述，'
                     '注明报告名称（如《环境影响报告书》）及对应章节或页码；'
                     '不得照抄来源句中的“Q=…”“E=…”“M=…”数值、分档字母、公式、明细表或计算ID。'
                     '可写为：据《…环境影响报告书》第X章，本项目环境风险潜势为Ⅰ级（极低风险）；'
                     '该结论为来源报告的历史评价结论，本预案不据此反推参数。')
        else:
            state = ('本次资料未提取到报告等级结论，也未形成完整Q/M/E评价；'
                     '3.1.3说明风险等级待补充，不编造等级，不展开Q/M/E明细。')
        parts += ['', '【第三章风险等级】' + state,
                  '【第三章正文展示】表3.1-2按泄漏、火灾、爆炸分别分组，包含风险源、风险物质、严重程度、发生可能性、影响范围；'
                  '爆炸须说明条件和依据，不适用时说明不适用。'
                  '原始辨识表仅作证据，不使用原样复用占位，必须生成上述分组表。']

    def filter_reuse_items(self, reuse_items, stage, options):
        if stage.number != 3 or not options.prior_context:
            return reuse_items
        try:
            prior_tables = json.loads(options.prior_context).get('table_index', [])
        except (ValueError, AttributeError):
            prior_tables = []
        return [item for item in reuse_items if not (
            item.get('item_type') == 'table' and item.get('title')
            and any(str(item['title']) in title for title in prior_tables))]

    def uses_frozen_basis(self, stage, prepared):
        return prepared is not None and stage.number == 3

    def validate_chapter(self, text, stage, options, prepared, checked):
        if stage.number != 3:
            return None
        conclusion = None
        if options.fact_view is not None:
            conclusion = risk_conclusion(options.fact_view)
        return chapter3_issue(text, conclusion)

    def write_sidecars(self, text, stage, options, materials_dir, filename):
        if stage.number != 3 or options.fact_view is None:
            return
        summary = render_risk_summary(options.fact_view)
        if summary:
            (materials_dir / (filename + '.risk-summary.md')).write_text(
                summary + '\n', encoding='utf-8')
