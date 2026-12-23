"""Prompt and validation rules for the compilation notes (编制说明)."""
from __future__ import annotations

import re

from app.calculations.risk_grading import risk_conclusion

from .base import ReportProfile


# 表2序号2「环境风险评估」的备注里，企业风险等级只能取自冻结台账或来源报告结论。
_RISK_GRADE_CLAIM = re.compile(
    r'(?:企业(?:突发环境事件)?)?(?:环境)?风险(?:等级|级别)'
    r'[^。\n|]{0,30}?(一般|较大|重大)(?!性|情况|变更)'
    r'|(?:等级|级别|评级)[^。\n|]{0,12}?(?:为|是|属于|[：:])\s*(一般|较大|重大)(?!性|情况|变更)'
)
_GRADE_PENDING = re.compile(
    r'风险等级[^。\n|]{0,12}(?:待补充|待确定|不能确定|无法确定|无法判定|未形成|尚未形成)')
_CALC_DETAIL = re.compile(r'(?<![A-Za-z0-9_])[QME]\s*[=＝]\s*\d|Σ')
_GRADE_CODE = re.compile(r'(?<![A-Za-z0-9_])[QME]\s*\d+')
_SOURCE_GRADE_TOKEN = re.compile(
    r'(?:[ⅠⅡⅢⅣⅤ]|[IV]+|\d+)\s*级'
    r'|一般|较大|重大|极低风险|低风险|中等风险|较高风险|高风险')
_REPORT_NAME = re.compile(r'《[^》]{2,80}》|(?:环境影响|环境风险)[^，。\n|]{0,12}报告|来源报告')
_MEDIA = re.compile(r'大气|水环境|水污染|废水|水风险')
_PLAN_TABLE_HINTS = ('职务', '姓名', '任务', '进度计划', '经费预算')
_PLAN_TABLE_KEY_HINTS = ('姓名', '任务', '进度计划', '经费预算')
_PLAN_EMPTY_VALUES = {'', '—', '–', '-', '/', '／', '无', '暂无', 'n/a', 'N/A'}
_STAFFING_SOURCE = re.compile(
    r'编制小组|编制组|编制人员|编制计划|经费预算|进度计划|成立.{0,6}编制')


def _has_staffing_source(options) -> bool:
    """Whether this task's own source materials mention staffing/plan details."""
    view = getattr(options, 'fact_view', None)
    if not isinstance(view, dict):
        return False
    sources = view.get('source_materials') or []
    text = ' '.join(str(item) for item in sources)
    return bool(_STAFFING_SOURCE.search(text))


def _plan_table_skeleton_issue(text: str) -> str | None:
    """Reject a 表1 whose rows only carry 职务 skeleton (姓名/任务/进度/经费全空)."""
    lines = str(text or '').splitlines()
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith('|'):
            index += 1
            continue
        rows: list[list[str]] = []
        while index < len(lines) and lines[index].strip().startswith('|'):
            raw = lines[index].strip()
            cells = [re.sub(r'[*_`]', '', cell).strip()
                     for cell in raw.strip('|').split('|')]
            if not (re.fullmatch(r'[\s|:\-]+', raw) and '-' in raw):
                rows.append(cells)
            index += 1
        if len(rows) < 2:
            continue
        header, data_rows = rows[0], rows[1:]
        header_text = ''.join(header)
        if not any(hint in header_text for hint in _PLAN_TABLE_HINTS):
            continue

        def substantive(value: str) -> bool:
            value = value.strip()
            return value not in _PLAN_EMPTY_VALUES and bool(value.strip('—-–/、，,。'))

        counts = [sum(1 for cell in row if substantive(cell)) for row in data_rows]
        key_indexes = [position for position, title in enumerate(header)
                       if any(hint in title for hint in _PLAN_TABLE_KEY_HINTS)]
        key_values = [row[position] for row in data_rows
                      for position in key_indexes
                      if position < len(row) and substantive(row[position])]
        if not any(counts) or (len(header) >= 2 and all(count <= 1 for count in counts)) \
                or (key_indexes and not key_values):
            return ('表1编制计划表关键列为空：没有人员姓名、任务分工、进度计划或经费预算资料时，'
                    '不得生成该表；请删除整张表、表题和正文中的“见表1”引用。')
    # 没有表体、只剩“表1 …〔表题〕”的孤立表题也要删除。
    for position, line in enumerate(lines):
        if '〔表题〕' not in line or not re.search(r'表\s*1\b', line):
            continue
        probe = position + 1
        while probe < len(lines) and not lines[probe].strip():
            probe += 1
        following = lines[probe].strip() if probe < len(lines) else ''
        if not (following.startswith('|')
                or re.match(r'^【(?:固定表|复用表|标准表)', following)):
            return ('表1缺少表体：没有人员姓名、任务分工、进度计划或经费预算资料时，'
                    '请同时删除表1表题和正文中的“见表1”引用。')
    return None


def _linked_conclusion(options):
    """Return the linked risk-assessment conclusion when one was requested."""
    linked = getattr(options, 'risk_assessment_conclusion', None)
    if isinstance(linked, dict) and ('computed' in linked or 'run_id' in linked):
        return linked
    return None


def _linked_report_ref(conclusion) -> str:
    title = str((conclusion or {}).get('report_title') or '').strip()
    return f'《{title}》' if title else '（未命名）'


def _claimed_grades(text: str) -> set[str]:
    grades = set()
    for match in _RISK_GRADE_CLAIM.finditer(text or ''):
        value = match.group(1) or match.group(2)
        if value:
            grades.add(value)
    return grades


def _grade_statement(conclusion) -> str | None:
    computed = (conclusion or {}).get('computed') or {}
    grade = computed.get('grade')
    if not grade:
        return None
    text = f'企业突发环境事件风险等级为「{grade}」'
    expression = computed.get('expression')
    if expression:
        text += f'，表征为「{expression}」'
    if computed.get('scope') == 'medium':
        text += '（本次仅有介质等级，按现有介质评价）'
    return text


def _source_tokens(source_grades) -> list[str]:
    tokens = []
    for value in source_grades:
        text = str(value or '')
        tokens.extend(_SOURCE_GRADE_TOKEN.findall(text) or ([text] if text else []))
    return list(dict.fromkeys(tokens))


class CompilationNotesProfile(ReportProfile):
    def legal_prompt_lines(self, audit):
        """编制说明第6节「评审依据」（阶段7）的法规引用规则。

        第6节要求评审依据的名称、文号和条款与法规库片段一致；过程概述
        （阶段2）不引用具体法律法规，不套用本规则。
        """
        try:
            stage = int(audit.get('stage_number'))
        except (TypeError, ValueError):
            stage = None
        if audit.get('has_legal_sources'):
            common = ('本章所有小节凡出现法律、法规、规章和标准名称，'
                      '均须逐条取自（法律法规标准库）片段，并在名称所在正文处标注该片段的[KB编号]；'
                      '名称不得改写或缩写，不得用案例库编号充当法规依据，也不得只写名称不标编号。')
            if stage == 7:
                specific = ('本节「评审依据」涉及的法律法规名称、文号和条款须取自（法律法规标准库）片段，'
                            '按片段载明的名称、文号表述，并在名称处标注该片段的[KB编号]；'
                            '不得编造文号或条款内容，也不得从案例库片段、前序章节或示例中抄录或改写。')
            else:
                specific = ('本节引用的法律法规、规章和标准名称须逐条取自（法律法规标准库）片段，'
                            '不得从案例库片段、前序章节或示例中抄录或改写法规名称、文号、日期。')
            return [common, specific]
        if stage == 7:
            fallback = '确需表述评审依据时使用“国家有关法律法规及预案管理规定”等泛称，不写具体名称或文号。'
        else:
            fallback = '确需提及依据时使用“国家有关法律法规及标准规范”等泛称，不写具体名称或文号。'
        return ['法律法规标准库本次无命中：本章不得出现任何具体法规、规章或标准名称，'
                '不得编造法规名称、文号或施行日期；' + fallback]

    def enrich_prompt(self, parts, stage, options, phase):
        if phase != 'after_reuse' or stage.number != 3:
            return
        linked = _linked_conclusion(options)
        if linked is not None:
            computed = linked.get('computed') or {}
            report_ref = _linked_report_ref(linked)
            if computed.get('grade'):
                statement = _grade_statement(linked)
                parts += [
                    '',
                    f'【阶段03风险等级】关联的风险评估报告{report_ref}最终结论：{statement}。',
                    '表2序号2「环境风险评估」的“备注”先说明是否同时涉及突发大气环境和水环境事件风险，'
                    f'再直接写该风险等级及表征，注明依据{report_ref}及《企业突发环境事件风险分级方法》（HJ 941-2018）；'
                    '只写等级词与表征代码，不展开Q/M/E分档、公式、明细表、计算ID或试算过程。'
                    '该报告结论是本次唯一可用来源，不得改写等级或表征，不得写风险等级待补充或无法确定。',
                ]
            else:
                parts += [
                    '',
                    f'【阶段03风险等级】关联的风险评估报告{report_ref}未形成企业风险等级结论。',
                    '表2序号2「环境风险评估」的“备注”只说明是否涉及突发大气环境和水环境事件风险；'
                    '不写风险等级，不写风险等级待补充或无法确定，不编造Q/M/E数值或分档代码。',
                ]
            return
        conclusion = None
        if options.fact_view is not None:
            conclusion = risk_conclusion(options.fact_view)
        computed = (conclusion or {}).get('computed') or {}
        source = [value for value in (conclusion or {}).get('source_grades') or [] if value]
        if computed.get('grade'):
            statement = _grade_statement(conclusion)
            parts += [
                '',
                '【阶段03风险等级】本次冻结计算台账已形成：' + str(statement) + '。',
                '表2序号2「环境风险评估」的“备注”先说明是否同时涉及突发大气环境和水环境事件风险，'
                '再直接写该风险等级及表征，注明依据《企业突发环境事件风险分级方法》（HJ 941-2018）按本次资料评价；'
                '只写等级词与表征代码，不展开Q/M/E分档、公式、明细表、计算ID或试算过程。'
                '不得写与冻结台账不一致的等级，不得写风险等级待补充或无法确定。',
            ]
        elif source:
            parts += [
                '',
                f'【阶段03风险等级】资料已记载风险等级来源结论「{"、".join(source[:3])}」。',
                '表2序号2「环境风险评估」的“备注”先说明是否同时涉及突发大气环境和水环境事件风险，'
                '再写该来源结论与出处：保留原文的“风险潜势/风险等级”表述，写明来源报告名称'
                '（如《环境影响报告书》，有对应章节或页码一并写明）；'
                '不得照抄来源句中的“Q=…”“E=…”“M=…”数值、分档字母、公式或明细表，也不得据此反推参数。'
                '该结论属于来源报告的历史评价结论，不写成本次冻结台账结论。',
            ]
        else:
            parts += [
                '',
                '【阶段03风险等级】本次资料未形成冻结台账等级结论，也未提取到来源报告等级结论。',
                '表2序号2「环境风险评估」的“备注”只说明是否涉及突发大气环境和水环境事件风险；'
                '不写风险等级，不编造Q/M/E数值或分档代码。',
            ]

    def validate_chapter(self, text, stage, options, prepared, checked):
        if stage.number == 2:
            body = str(text or '')
            issue = _plan_table_skeleton_issue(body)
            if issue:
                return issue
            if (options.fact_view is not None and re.search(r'表\s*1\b', body)
                    and not _has_staffing_source(options)):
                return ('本次企业资料未提供预案编制小组、人员分工、进度计划或经费预算信息：'
                        '不得生成表1，请删除表1表题、表体和正文中的“见表1”引用，'
                        '不得引用知识库中其他企业的编制说明。')
            return None
        if stage.number == 4:
            body = str(text or '')
            for number, token in ((3, '【固定表：编制说明表3】'),
                                  (4, '【固定表：编制说明表4】')):
                if token not in body:
                    return (f'表{number}须使用固定表占位：在表{number}表题下方单独一行输出'
                            f'{token}，不得省略表{number}')
                if re.search(r'表\s*%d[^\n]*\n\s*\|' % number, body):
                    return f'表{number}已改为固定表占位，不要另写表{number}的 Markdown 表格'
            return None
        if stage.number != 3:
            return None
        linked = _linked_conclusion(options)
        if linked is not None:
            conclusion = linked
        else:
            conclusion = (risk_conclusion(options.fact_view)
                          if options.fact_view is not None else {})
        computed = (conclusion or {}).get('computed') or {}
        grade = computed.get('grade')
        source = [value for value in (conclusion or {}).get('source_grades') or [] if value]
        body = str(text or '')
        claimed = _claimed_grades(body)
        if linked is not None:
            report_ref = _linked_report_ref(linked)
            if grade:
                if claimed - {grade}:
                    return (f'表2环境风险评估备注的企业风险等级与关联风险评估报告{report_ref}'
                            f'结论不一致：报告为{grade}')
                if grade not in claimed:
                    return f'表2环境风险评估备注须写出关联风险评估报告{report_ref}的风险等级（{grade}）'
                if _GRADE_PENDING.search(body):
                    return '关联风险评估报告已形成风险等级，表2备注不得写风险等级待补充或无法确定'
                if _CALC_DETAIL.search(body):
                    return '表2环境风险评估备注只写等级及表征，不展开Q/M/E计算过程或计算明细'
                return None
            if claimed:
                return f'关联风险评估报告{report_ref}未形成风险等级结论，表2环境风险评估备注不得写风险等级'
            if _GRADE_CODE.search(body) or _CALC_DETAIL.search(body):
                return '表2环境风险评估备注不得写Q/M/E数值或分档代码'
            if not _MEDIA.search(body):
                return '表2环境风险评估备注须说明涉及的风险介质'
            return None
        if grade:
            if claimed - {grade}:
                return f'表2环境风险评估备注的企业风险等级与冻结计算台账不一致：台账为{grade}'
            if grade not in claimed:
                return f'表2环境风险评估备注须写出本次冻结台账的风险等级（{grade}）'
            if _GRADE_PENDING.search(body):
                return '冻结台账已形成风险等级，表2备注不得写风险等级待补充或无法确定'
            if _CALC_DETAIL.search(body):
                return '表2环境风险评估备注只写等级及表征，不展开Q/M/E计算过程或计算明细'
            return None
        if source:
            if not any(token in body for token in _source_tokens(source)):
                return '表2环境风险评估备注须写出资料来源记载的风险等级或风险潜势结论'
            if not _REPORT_NAME.search(body):
                return '表2环境风险评估备注引用来源等级结论时须写明来源报告名称'
            return None
        if claimed:
            return '本次未形成风险等级结论，表2环境风险评估备注不得写风险等级'
        if _GRADE_CODE.search(body) or _CALC_DETAIL.search(body):
            return '本次未形成风险等级结论，表2环境风险评估备注不得写Q/M/E数值或分档代码'
        if not _MEDIA.search(body):
            return '表2环境风险评估备注须说明涉及的风险介质'
        return None
