"""Bounded, offline draft checks. A clean report does not establish factual accuracy.

Inputs are already-loaded indexes; this module never opens files or executes code.
Original text is retained and factual findings never trigger replacements.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

_COMPANY = re.compile(r'[\u4e00-\u9fffA-Za-z0-9（）()·]{2,70}?(?:股份有限公司|有限责任公司|有限公司)')
# A utility receiver named in a disposal/drainage sentence is a legitimate
# third party, not evidence that another enterprise's plan was copied.
_UTILITY_THIRD_PARTY = re.compile(
    r'(?:水务|污水处理|供水|供电|燃气|热力|环卫|垃圾处理|危险废物处置|危废处置|医疗|医院)')
_RECIPIENT_VERB = re.compile(
    r'(?:排入|纳入|接入|交由|委托|送至|运至|接收|处理|处置|转移至)')
_CHAPTER = r'[0-9一二三四五六七八九十百零〇两]+'
_HEADING = re.compile(r'^\s*(#{1,6})\s*(.+?)\s*#*\s*$')
_TAG_HEADING = re.compile(r'^(.*?)〔(章|节|章标题|节标题)〕\s*$')
_TAG_HEADING_PREFIX = re.compile(r'^〔(章|节|章标题|节标题)〕\s*(.+?)\s*$')


def _heading(line):
    markdown = _HEADING.match(line)
    body = markdown[2] if markdown else line.strip()
    tagged = _TAG_HEADING.match(body)
    if tagged:
        return (1 if tagged[2] in ('章', '章标题') else 2), tagged[1].strip()
    tagged = _TAG_HEADING_PREFIX.match(body)
    if tagged:
        return (1 if tagged[1] in ('章', '章标题') else 2), tagged[2].strip()
    if markdown:
        return len(markdown[1]), markdown[2]
    if re.match(rf'^第({_CHAPTER})章(?:\s|$)', line.strip()):
        return 1, line.strip()
    return None


def _records(value, *keys):
    if isinstance(value, Mapping):
        for key in keys:
            if key in value:
                return _records(value[key], *keys)
        return []
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, Mapping)]
    return []


def _chapter_id(value):
    if value.isdigit():
        return str(int(value))
    digits = dict(zip('零〇一二三四五六七八九两', [0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2]))
    total, current = 0, 0
    for char in value:
        if char in digits:
            current = digits[char]
        else:
            total += (current or 1) * {'十': 10, '百': 100}[char]
            current = 0
    return str(total + current)


def _executed(record):
    result = record.get('result') or {}
    return (not record.get('historical') and not record.get('blocked_inputs')
            and bool(record.get('task_id') and record.get('engine_hash') and record.get('revision'))
            and isinstance(result, Mapping)
            and (result.get('status') == 'computed' or result.get('engine_status') == 'computed'
                 or (result.get('status') == 'needs_review' and result.get('engine_status') == 'needs_review'
                     and 'values' in result)))


def review_output(text: str, *, company_name=None, figures=None, calculations=None) -> dict:
    """Return JSON-compatible review hints without changing or certifying the draft.

    Company matches are possible contamination, since third-party operators can be
    legitimate. References are excluded only within an explicit reference heading.
    An index demonstrates recorded availability, not actual insertion or accuracy.
    """
    if not isinstance(text, str):
        raise TypeError('text must be a string')
    issues = []
    lines = text.splitlines()
    table_numbers = set(re.findall(r'^\s*表\s*(\d+(?:\.\d+)*[-－]\d+)\s+', text, re.M))
    table_numbers = {number.replace('－', '-') for number in table_numbers}
    for line_number, line in enumerate(lines, 1):
        for match in re.finditer(r'(?:见|参见|详见)\s*表\s*(\d+(?:\.\d+)*[-－]\d+)', line):
            if match[1].replace('－', '-') not in table_numbers:
                issues.append({'code': 'missing_table_reference', 'message': '未发现引用表题，请核实。',
                               'line': line_number, 'evidence': match[0]})
    chapters = set()
    for line in lines:
        heading = _heading(line)
        title = heading[1] if heading else line.strip()
        match = re.match(rf'第({_CHAPTER})章(?:\s|$)', title)
        numeric = re.match(r'(\d+)(?:[、.．]\s*|\s+)\D', title) if heading else None
        if match:
            chapters.add(_chapter_id(match[1]))
        elif numeric:
            chapters.add(_chapter_id(numeric[1]))
    execution_present = any(_executed(row) for row in _records(calculations, 'entries', 'calculations', 'records'))
    figure_rows = _records(figures, 'figures', 'entries')
    reference_level = None

    def add(code, message, number, evidence):
        issues.append({'code': code, 'severity': 'warning', 'message': message, 'line': number, 'evidence': evidence})

    if isinstance(figures, Mapping):
        coverage = figures.get('source_coverage') or {}
        if isinstance(coverage, Mapping):
            for issue in _records(coverage.get('issues')):
                add('source_coverage_issue', '来源图提取覆盖存在缺口，请核实原件及支持格式。', None, dict(issue))
    for record in figure_rows:
        extra = record.get('extra') or {}
        if not isinstance(extra, Mapping):
            continue
        source_match = extra.get('source_match') or {}
        source = extra.get('source')
        state = source_match.get('status') if isinstance(source_match, Mapping) else None
        evidence = {'figure_id': record.get('figure_id'), 'title': record.get('title'), 'source_match': dict(source_match) if isinstance(source_match, Mapping) else {}}
        usable_image = record.get('status') in ('rendered', 'source_ready', 'attached') and bool(record.get('png_file') or record.get('image_file') or record.get('path'))
        if state == 'ambiguous':
            add('source_figure_ambiguous', '来源图匹配存在歧义，未自动选择；请人工核实。', None, evidence)
        elif state == 'missing' and not usable_image:
            add('source_figure_missing', '未匹配到来源图，且未记录可用图像。', None, evidence)
        if isinstance(source, Mapping):
            add('source_figure_review_required', '来源图的历史时效及现状适用性待人工审核。', None,
                {**evidence, 'material_as_of': source.get('material_as_of'), 'review_status': source.get('review_status')})

    for number, line in enumerate(lines, 1):
        heading = _heading(line)
        if heading:
            level = heading[0]
            if reference_level is not None and level <= reference_level:
                reference_level = None
        reference_title = heading[1] if heading else line.strip()
        if re.fullmatch(r'(?:\d+[.、\s]*)?(?:参考资料|参考文献|引用资料|资料来源|参考来源)(?:[（(]本章实际引用[）)])?\s*[:：]?', reference_title):
            reference_level = heading[0] if heading else 1
        if reference_level is not None:
            continue
        if company_name:
            for match in _COMPANY.finditer(line):
                candidate = match[0]
                # A grammatical prefix before the target name is not a new company.
                if company_name not in candidate:
                    if (_UTILITY_THIRD_PARTY.search(candidate)
                            and _RECIPIENT_VERB.search(line)):
                        continue
                    add('possible_company_contamination', '正文出现其他企业名称，请核实其身份及适用范围。', number, candidate)
        for match in re.finditer(rf'(?:见|参见|详见|参照|按照|依据|及|和)\s*(第({_CHAPTER})章)', line):
            if _chapter_id(match[2]) not in chapters:
                add('missing_chapter_reference', '未发现被引用章节的标题，请核实。', number, match[1])
        for match in re.finditer(r'本次(?:已|已经)(?:完成)?(?:计算|核算|测算)', line):
            if not execution_present:
                add('unsupported_current_calculation', '本次计算声明缺少带引擎及任务信息的执行记录；历史结果不能代替本次执行。', number, match[0])
        attachment_matches = list(re.finditer(r'已(?:附|附上|附有|附具)([^。；;\n]{0,50}?图)(?=[。；;，,\s]|$)', line))
        attachment_matches += list(re.finditer(r'([^。；;，,\n]{1,50}?图)已(?:附|附上|附有|附具)', line))
        for match in attachment_matches:
            title = match[1].strip('：:《》 ')
            usable = [r for r in figure_rows if r.get('status') in ('rendered', 'source_ready', 'attached')
                      and (r.get('png_file') or r.get('image_file') or r.get('path'))]
            if not any(title in str(r.get('title') or r.get('caption') or '') for r in usable):
                add('unsupported_figure_attachment', '已附图声明缺少匹配的可用图件索引，请核实实际导出结果。', number, match[0])
    return {
        'schema_version': 1,
        'original_text': text,
        'normalized_text': text,
        'normalizations': [],
        'issues': issues,
        'warnings': ['本报告仅执行有限的确定性文本与索引检查；企业名称可能是合法第三方，计算及图件仍需专业审核。'],
        'semantic_accuracy_verified': False,
        'checks': {'company_name_available': bool(company_name), 'chapter_headings_found': sorted(chapters),
                   'current_calculation_execution_available': execution_present,
                   'figure_index_available': figures is not None},
    }
