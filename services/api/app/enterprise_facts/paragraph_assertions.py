"""Conservative source statements, kept separate from engineering calculation inputs."""
import re
from .tables import evidence


def _risk_subject(sentence, names):
    """A risk conclusion may name the project/works instead of the enterprise."""
    if any(name in sentence for name in [*names, '本企业', '本公司', '该企业', '全厂', '厂区内', '企业', '本项目']):
        return True
    # 项目/工程 alone is too generic for inventory statements; accept it only
    # when the same sentence carries an explicit risk-grade term.
    return bool(re.search(r'风险(?:潜势|等级|级别)', sentence)
                and re.search(r'项目|工程', sentence))


def assertion_values(text, names):
    for match in re.finditer(r'[^。；\n]+[。；]?', text):
        sentence = match.group().strip()
        if not sentence or re.search(r'若|如果|当.*(?:则|时|情况下)|例如|示例|分级方法|目录', sentence):
            continue
        if not _risk_subject(sentence, names):
            continue
        issues = ['source_statement_applicability_unverified']
        if re.search(r'不属于|不是|未达到|拟建|计划|建议', sentence):
            issues.append('statement_scope_uncertain')
        values, assertions = {}, []
        inventory = re.search(r'([\u4e00-\u9fffA-Za-z]+?)(管线内存量|管道内存量|最大存在量|最大储存量|库存量|存储量|存量|储量)\s*(?:为|:|：)?\s*((?:约|不少于|不小于|不大于|不超过|≥|≤|>|<)?\s*\d+(?:\.\d+)?\s*(?:kg|公斤|吨|t))', sentence, re.I)
        if inventory and re.match(r'\s*(?:[/／]|[A-Za-z\d]|至|到|[-~～]|以上|以下|左右)', sentence[inventory.end():]):
            inventory = None  # never turn a rate/range or unsupported suffix into exact stock
        if inventory:
            substance = re.sub(r'^(?:本企业|本公司|该企业|全厂)', '', inventory[1])
            scope = inventory[2]
            if re.search(r'管线|管道', substance):
                substance = re.split(r'管线(?:中|内)|管道(?:中|内)', substance)[-1]
                scope = '管线内存量'
            values.update(kind='inventory_statement', substance=substance, quantity=inventory[3], quantity_scope=scope)
            assertions.append(values)
        if q := re.search(r'Q\s*[=＝]\s*([^。；，,、]+)', sentence, re.I):
            assertions.append(dict(kind='q_statement', q_expression=q[1].strip()))
        # A report may state "风险潜势为Ⅰ级" (HJ 169-2018) rather than a
        # HJ 941-2018 grade; keep the source wording as a source assertion.
        if grade := re.search(
                r'(?:环境风险潜势|风险潜势|环境风险等级|环境风险级别|风险等级|风险级别)'
                r'\s*(?:表征为|表示为|确定为|评定为|判定为|为|是|:|：)\s*'
                r'((?:[ⅠⅡⅢⅣⅤIViv1-4一二三四五]+\s*级)|一般|较大|重大)', sentence):
            kind = 'combined_risk_grade' if ('大气' in sentence and re.search(r'水环境|一般-水|和水', sentence)) else 'air_risk_grade' if '大气' in sentence else 'water_risk_grade' if re.search(r'水环境|水环境事件|一般-水', sentence) else 'combined_risk_grade'
            assertions.append(dict(kind=kind, grade=grade[1].strip()))
        for values in assertions:
            if basis := re.search(r'根据\s*(《[^》]+》)', sentence):
                values['assessment_basis'] = basis[1]
            values['statement'] = sentence
            yield match.start() + match.group().find(sentence), sentence, values, issues


def extract_assertions(report, block, binding, task, make_fact, stable_id, issues):
    output = []
    if str(block.position.get('style', '')).upper().startswith('TOC'):
        return output
    for start, sentence, values, warnings in assertion_values(block.text, [task.target.name, *task.target.aliases]):
        if any(name in sentence for subject in task.subjects if subject.subject_id != task.target_subject_id for name in [subject.name, *subject.aliases]):
            warnings.append('ambiguous_entity')
        record = stable_id(report.document_id, block.block_id, start, values['kind'], values.get('substance'))
        ev = evidence(report, block, sentence, start=start)
        for field, raw in values.items():
            output.append(make_fact(report, block, binding, task, f'source_assertions.{field}', raw, [ev],
                record_id=record, scope=values.get('quantity_scope'), issues=[*issues, *warnings]))
    return output
