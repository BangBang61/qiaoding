"""Presentation contract for chapter three; calculation evidence stays archived."""
import re


def chapter_reuse_items(stage_number, items):
    if stage_number != 3:
        return items
    return [item for item in items if not (
        item.get('item_type') == 'table'
        and re.search(r'风险(?:源|单元).*辨识', str(item.get('title', ''))))]


def _section(text, number):
    match = re.search(r'^\s*(?:#{1,6}\s*)?' + re.escape(number)
                      + r'\s+[^\n]*\n(.*?)(?=^\s*(?:#{1,6}\s*)?3\.\d+(?:\.\d+)?\s|\Z)',
                      text, re.M | re.S)
    return match.group(1) if match else None


def chapter3_issue(text, conclusion=None):
    # The writer marks headings with 〔节标题〕/〔小节标题〕 tags; strip them so the
    # plain "3.1.3 ..." section numbering below is still recognized.
    text = re.sub(r'^\s*〔(?:章标题|节标题|小节标题|板块标题)〕\s*', '', text, flags=re.M)
    grade = _section(text, '3.1.3')
    if grade is None:
        return '第三章缺少3.1.3风险等级确定'
    source_grades = [value for value in (conclusion or {}).get('source_grades', []) if value]
    computed = (conclusion or {}).get('computed')
    if computed and not source_grades:
        # No report conclusion: the system's trial grade is the plan's level.
        if computed.get('grade') not in grade:
            return f"3.1.3须写出本次评价的风险等级（{computed.get('grade')}）"
        cites_report = re.search(
            r'(?:详见|参见|见|根据|依据)[^。\n]{0,80}(?:环境风险评估报告|该报告)', grade)
        missing_report = re.search(
            r'(?:未提供|未上传|未记载|缺失|没有|无)[^。\n]{0,24}(?:环境风险评估报告|该报告)'
            r'|(?:环境风险评估报告|该报告)[^。\n]{0,24}(?:未提供|未上传|未记载|缺失|没有)', grade)
        if cites_report and not missing_report:
            return '3.1.3资料未提供报告等级结论，不得引用报告结论；应写本次评价等级'
        if not re.search(r'本次|本任务|本评价|按[^。\n]{0,24}(?:HJ\s*941|企业突发环境事件风险分级方法)', grade):
            return '3.1.3须注明本次评价等级依据（按HJ 941-2018、依据本次资料）'
    else:
        # Any named source report is accepted when its location is named too:
        # 《…环境影响报告书》第6章 / 第52页, 《…环境风险评估报告》第7章,
        # "详见该报告第7章". The project may only hold an EIA report, not a
        # separately titled risk-assessment report.
        cites_report = re.search(
            r'(?:详见|参见|见|根据|依据|据)[^。\n]{0,100}'
            r'(?:《[^》]{2,80}(?:报告|报批稿|环评文件)[^》]*》'
            r'|环境风险评估报告|环境影响报告书|该报告)', grade)
        locates = re.search(
            r'第\s*[0-9一二三四五六七八九十]+\s*(?:章|节|页)'
            r'|相关章节|对应章节|及章节|评估报告', grade)
        if not (cites_report and locates):
            return '3.1.3须注明来源报告名称（如《环境影响报告书》）及对应章节或页码；报告未提供时说明该引用待补'
        if not re.search(r'来源|报告(?:记载|结论)|根据[^\n]*报告|缺失|未提供|待核实|冲突', grade):
            return '3.1.3须区分来源报告结论与本次核定结论'
    # Ban presented calculation detail (tables, equations, ids, Q/M/E bands), not
    # the disclaimer that the details stay in the writing pack.
    if re.search(r'\|[^\n]*\||\b[QME]\s*[=＝]|(?<![A-Za-z0-9_])(?:q_hj941|m_air|m_water|grade_check|substance_lookup|q|m|e_air|e_water|risk_grade|enterprise_risk)-[\w-]+'
                 r'|(?<![A-Za-z0-9_])[QME]\s*[0-9]|[QME]\s*/\s*[QME]|临界量|Σ', grade):
        return '3.1.3仅保留简要结论及报告出处，不展开Q/M/E明细、计算ID或试算表'
    # The identification table may sit in any subsection of 3.1 and may carry
    # any table number; the table number and the section number do not have to
    # correspond. Extract the whole 3.1 region and read the first Markdown
    # table after a caption.
    region = re.search(
        r'^\s*(?:#{1,6}\s*)?3\.1\s+[^\n]*\n(.*?)(?=^\s*(?:#{1,6}\s*)?3\.\d+\s|\Z)',
        text, re.M | re.S)
    identification = region.group(1) if region else ''
    table = re.search(
        r'^[ \t]*(?:〔表题〕[ \t]*)?(?:\*\*)?表[^\n]*\n'
        r'(?:[ \t]*\n)*((?:[ \t]*\|[^\n]*(?:\n|\Z))+)',
        identification, re.M)
    if not table:
        return '3.1须提供环境风险源及风险因素辨识表'
    rows = [line for line in table.group(1).splitlines() if line.strip().startswith('|')]
    cells = [[cell.strip() for cell in row.strip().strip('|').split('|')] for row in rows]
    for category in ('泄漏', '火灾', '爆炸'):
        matching = [row for row in cells if category in row]
        if not matching:
            return '3.1辨识表须按泄漏、火灾、爆炸分别分组，不得合并火灾和爆炸'
    # 爆炸须说明适用条件/依据，允许写在表格单元格或 3.1 正文中，不要求必在表格行内。
    explosion_rows = [row for row in cells if '爆炸' in row]
    explained_in_table = any(re.search(r'依据|来源|条件|待核实|不适用', '|'.join(row)) for row in explosion_rows)
    explained_in_prose = bool(re.search(
        r'爆炸[^。\n]{0,120}(?:依据|来源|条件|待核实|不适用)'
        r'|(?:依据|来源|条件|待核实|不适用)[^。\n]{0,120}爆炸', identification))
    if not (explained_in_table or explained_in_prose):
        return '3.1辨识表爆炸情景须说明适用条件、依据或待核实/不适用状态'
    if not all(any(label in row for row in cells) for label in
               ('风险源', '风险物质', '严重程度', '发生可能性', '影响范围')):
        return '3.1辨识表须包含风险源、风险物质、严重程度、发生可能性和影响范围'
    return None
