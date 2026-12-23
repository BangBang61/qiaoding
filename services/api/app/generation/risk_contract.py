"""Deterministic presentation contracts for the risk-assessment report.

The frozen calculation ledger is the primary authority for Q/M/E and the
enterprise risk grade. A source-table Q<1 assertion may support the Q0
screening path when the ledger cannot resolve every scope field; the chapter
must still label it as a source-based trial. These checks bound what chapter
prose may claim; they do not approve facts, calculations or the legal
applicability of a method.
"""
import re

from ..calculations.hj941.scoring import missing_m_indicators

_HEADING_TAG = re.compile(r'^[ \t]*〔(?:章标题|节标题|小节标题|板块标题)〕[ \t]*', re.M)
_HEADING_PREFIX = r'^[ \t]*(?:#{1,6}[ \t]*)?'
_SECTION_73 = re.compile(_HEADING_PREFIX + r'7\.3(?:\.1)?(?![\d.])[^\n]*', re.M)
_NEXT_SECTION = re.compile(
    _HEADING_PREFIX + r'(?:7\.(?!3(?!\d))\d+(?![\d.])|8(?!\d)|第[八8]章)', re.M)
_ENTERPRISE_GRADE = re.compile(
    r'(?:企业|综合)[^，,。\n]{0,40}?(?:等级|级别|评级)'
    r'[^，,。\n]{0,20}?(一般|较大|重大)')
_GRADE_VALUE = re.compile(r'(?:为|是|属于?|等级|级别|评级|[：:]|^)\s*(一般|较大|重大)(?!性|情况)')
_POTENTIAL_LEVEL = re.compile(
    r'(?:风险潜势|(?:风险|(?:企业|综合)(?:的|突发环境事件|环境|评价|评估)*'
    r'|^[ \t#*+-]*(?:本次|当前|本次评价|本次评估)?[ \t]*)(?:等级|级别|评级))'
    r'[ \t]*(?:(?:判定|确定|评定|划分)?为|是|[：:])?'
    r'[ \t]*(?:[ⅠⅡⅢⅣⅤ]|[0-9]+|IV|III|II|V|I)[ \t]*级')
_STATEMENT = re.compile(r'[^。！？!?；;\n]+')
_HISTORICAL = re.compile(r'历史|环评|记载|原文|(?:既有|原|旧|上次|此前|来源|根据|据|参照)报告|报告(?:中|显示|指出|称)')
_CONDITIONAL = re.compile(r'若|如果|可能|预计|调整后|整改后')
_NEGATED = re.compile(r'不|非|未')
_SUBSTITUTION = re.compile(r'替代|代替|替换')
_CURRENT = re.compile(r'^(?:但|而|现|本次|此次|现阶段|目前|经本次)')
_MEDIUM_NOTE = re.compile(
    r'单一介质|单介质|仅有[^。\n]{0,12}介质|仅[^。\n]{0,12}介质|现有介质|按现有介质|介质评价')
_PENDING = re.compile(r'待补充|不能确定|无法确定|无法判定|资料不足|不足以|不能形成|无法形成')
_SOURCE_CAVEAT = re.compile(r'按现有资料|现有资料|源表|试算|待核实|需人工核实|人工复核|复核确认|资料调查期|待确认')
_GRADE_NOT_FORMED = re.compile(
    r'尚未形成|未形成|待补充|不能确定|无法确定|无法判定|资料不足|不足以形成|不能形成|无法形成')
_CHAPTER3_GRADE_CLAIM = re.compile(
    r'(?:风险等级|等级|级别|评级|评定|确定|判定)[^。\n]{0,24}?(一般|较大|重大)')
_CHAPTER3_GRADE_WORD = re.compile(r'风险等级|等级|级别|评级')
_CHAPTER3_BASIS = re.compile(r'HJ\s*941|企业突发环境事件风险分级方法')
_GRADE_HEADING = re.compile(
    r'^[ \t]*(?:#{1,6}[ \t]*)?3\.1(?:\.\d+)?(?![\d.])[ \t]*[^\n]*风险等级[^\n]*$', re.M)
_GRADE_SECTION_END = re.compile(
    r'^[ \t]*(?:#{1,6}[ \t]*)?(?:3\.2(?!\d)|3\.1\.\d+(?![\d.])|4(?!\d)|第[四4]章)', re.M)
_CODE = r'[QME][0-9]+'
_CODE_CONTEXT = re.compile(
    rf'(?:{_CODE})(?:\s*[-－—–]\s*{_CODE})+'
    rf'|(?:[QME]\s*[=＝]\s*|(?:为|属于?|达到|等级)\s*){_CODE}(?:\s*[-－—–]\s*{_CODE})*'
    rf'|[（(]\s*{_CODE}\s*[）)]')
_STANDARD_RANGE = re.compile(
    r'(?:标准|规范|指南|判定规则|分档规则|按表|表\s*\d+).{0,30}(?:包括|分为|划分|划分为|[<>≥≤]|(?:适用|对应|表示|指))'
    r'|(?:[<>≥≤]|(?:范围|区间|划分为)).{0,24}(?:时|对应|归为)'
    r'|^(?:当|若|如果).{0,40}(?:时|则)')
_TABLE = re.compile(r'(?:^[ \t]*\|[^\n]*(?:\n|\Z))+', re.M)
_M_SECTION_END = re.compile(
    _HEADING_PREFIX + r'(?:7\.[12]\.\d+(?![\d.])|7\.[23](?![\d.])|8(?!\d)|第[八8]章)', re.M)
_M_PENDING = re.compile(
    r'M[^。\n]{0,60}(?:无法|不能|缺少|缺项|待补|未形成|不完整|无法评分|不能评分)')
_M_NUMBER = re.compile(
    r'(?<![A-Za-z0-9_])M[ \t]*(?:(?:值|评分|得分|总分|分值)[ \t]*(?:[=＝：:]|为|是)?'
    r'|(?:[=＝：:]|为|是))[ \t]*'
    r'([+-]?\d+(?:\.\d+)?'
    r'(?:[ \t]*[=＝+\-－—–×*÷/][ \t]*[+-]?\d+(?:\.\d+)?)*)')
# The enterprise M total may be written with the table column label instead of
# the ``M`` symbol.  It is still a current enterprise claim, so export and
# ledger checks must see it.
_M_ENTERPRISE_SCORE = re.compile(
    r'企业[ \t]*(?:总[ \t]*)?得分[ \t]*(?:[=＝：:]|为|是)?[ \t]*'
    r'([+-]?\d+(?:\.\d+)?)')
_M_SCORE_CLAIMS = (_M_NUMBER, _M_ENTERPRISE_SCORE)
_Q_NUMBER = re.compile(
    r'(?<![A-Za-z0-9_])Q[ \t]*(?:值|数值)?[ \t]*(?:[=＝：:]|为|是)[ \t]*'
    r'([+-]?\d+(?:\.\d+)?)')
_PENALTY_DENIAL = re.compile(
    r'(?:未发现|未发生|不存在|无)[^。；\n]{0,30}(?:处罚|行政处罚|违法|调整情形)')


def _m_asserted_number(match):
    """Read an M value from a single number or an arithmetic expression.

    ``M=0+25=25`` states a total of 25.  Using the first term would compare
    the process subtotal ``0`` with the ledger and reject a correct sentence.
    """
    numbers = re.findall(r'[+-]?\d+(?:\.\d+)?', match.group(1))
    return float(numbers[-1]) if numbers else None


_STANDARD_TOKEN = re.compile(r'【标准表(?P<reference>引用)?[：:]\s*(?P<id>B-[A-Z]\d+)\s*】')
_STANDARD_IDS = frozenset({'B-G1', 'B-G2'} | {f'B-T{i}' for i in range(1, 8)})
_HARDCODED_CHAPTER_TABLE = re.compile(
    r'表[ \t]*7(?:[ \t]*[.．][ \t]*\d+)?[ \t]*[-－—][ \t]*\d+')
_REFERENCE_CAPTION = re.compile(
    r'(?m)^[ \t]*(表[^\n]*〔表题〕)[ \t]*\n[ \t]*'
    r'【标准表引用：\s*(B-[A-Z]\d+)\s*】')
_E_CONTEXT = r'敏感程度|敏感受体|环境受体'
_E_EVIDENCE = r'人口|居民|水源|保护区|(?:周边|下游|附近)受体|受体(?:调查|类别|分布|位置|数量)|E[1-3]'
_E_PROCESS = re.compile(rf'(?:{_E_CONTEXT}).*(?:{_E_EVIDENCE})|(?:{_E_EVIDENCE}).*(?:{_E_CONTEXT})', re.S)
_E_PROSE_BREAK = re.compile(r'[。！？!?；;]|\n(?=[ \t]*(?:\n|#|\||\d+\.\d+|第[一二三四五六七八九十\d]+章))')


def _section_73(text):
    heading = _SECTION_73.search(text)
    if heading is None:
        return None
    following = _NEXT_SECTION.search(text, heading.end())
    return text[heading.start():following.start() if following else len(text)]


def _current_claims(text, pattern, standard_context=None):
    for sentence in _STATEMENT.findall(text):
        context = ''
        for clause in re.split(r'[，,]', sentence):
            if _CURRENT.match(clause.strip()):
                context = ''
            for match in pattern.finditer(clause):
                prefix = context + clause[:match.end()]
                if not (_HISTORICAL.search(prefix) or _CONDITIONAL.search(prefix)
                        or _NEGATED.search(clause[:match.end()])
                        or _SUBSTITUTION.search(clause)
                        or (standard_context and standard_context.search(context + clause))):
                    yield match
            if (_HISTORICAL.search(clause) or _CONDITIONAL.search(clause)
                    or (standard_context and standard_context.search(clause))):
                context = clause + '，'


def _asserted_codes(text):
    for match in _current_claims(text, _CODE_CONTEXT, _STANDARD_RANGE):
        yield from re.findall(_CODE, match.group())


def _tables(text):
    return _TABLE.findall(text)


def _has_q_process(text):
    if re.search(r'[Σ∑]|\bQ[ \t]*[=＝][^。\n]*[/÷+＋]|\bQ[ \t]*[=＝][ \t]*\d', text):
        return True
    return any('临界量' in table and ('比值' in table or 'Q' in table or '阈值' in table)
               for table in _tables(text))


def _q_table_claims(section):
    """Yield Q totals written in the 合计 row of an actual Q table.

    Only tables that carry both a 临界量 column and a ratio/Q column qualify;
    score tables and matrix tables are left alone.
    """
    for table in _tables(section):
        rows = [line.strip() for line in table.splitlines() if line.strip().startswith('|')]
        cells = [[cell.strip() for cell in row.strip().strip('|').split('|')]
                 for row in rows]
        if len(cells) < 2:
            continue
        header = cells[0]
        if not any('临界量' in cell for cell in header):
            continue
        if not any('比值' in cell
                   or re.fullmatch(r'[Qq]\d?[ \t]*/[ \t]*[Qq]\d?|[Qq]', cell)
                   for cell in header):
            continue
        data = cells[1:]
        if data and all(re.fullmatch(r':?-{2,}:?', cell) for cell in data[0]):
            data = data[1:]
        for row in data:
            label = re.sub(r'\s', '', row[0]) if row else ''
            if not (label in {'合计', '总计', 'Q', 'Q值', '总计Q'}
                    or label.startswith('Q')):
                continue
            for cell in reversed(row[1:]):
                match = re.fullmatch(r'[+-]?\d+(?:\.\d+)?', cell)
                if match:
                    yield match.group()
                    break


def _q_claims(section):
    claims = [match.group(1) for match in
              _current_claims(section, _Q_NUMBER, _STANDARD_RANGE)]
    claims.extend(_q_table_claims(section))
    return claims


def _q_claim_matches(literal, ledger_values):
    """Match a displayed Q value against the ledger.

    Display rounding is allowed: the literal passes when it equals the ledger
    value rounded to the number of decimals it shows.  Extra precision that
    does not exist in the ledger (for example 30.00016 against Q=30.0) fails.
    """
    try:
        claimed = float(literal)
    except (TypeError, ValueError):
        return True
    lower = literal.lower()
    decimals = (len(literal.split('.')[1]) if '.' in literal and 'e' not in lower
                else None)
    for value in ledger_values:
        if decimals is None:
            if abs(claimed - value) <= 1e-9:
                return True
        elif abs(round(value, decimals) - claimed) <= 1e-9:
            return True
    return False


def _q_value_issue(text, entries):
    """Block a Q total that disagrees with the ledger for that medium."""
    for medium, code in (('air', '7.1.1'), ('water', '7.2.1')):
        ledger_values = []
        for entry in (entries or {}).values():
            if _KIND_ALIASES.get(entry.get('kind'), entry.get('kind')) != 'q':
                continue
            if entry.get('applicability') == 'not_applicable' or _medium(entry) != medium:
                continue
            value = ((entry.get('result') or {}).get('values') or {}).get('q')
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                ledger_values.append(float(value))
        if not ledger_values:
            continue
        section = _medium_text(text, medium)
        if not section:
            continue
        for claim in _q_claims(section):
            if not _q_claim_matches(claim, ledger_values):
                shown = '、'.join(f'{value:g}' for value in sorted(set(ledger_values)))
                return f'{code} Q值与计算台账不一致：台账为{shown}'
    return None


def _has_m_process(text):
    if _M_NUMBER.search(text) or re.search(r'(?:评分|得分|分值)[^。\n]*\d+\s*分', text):
        return True
    return any('评分' in table and ('分值' in table or '合计' in table)
               for table in _tables(text))


def _m_subsection(text, code):
    heading = re.search(_HEADING_PREFIX + re.escape(code) + r'(?![\d.])[^\n]*', text, re.M)
    if heading is None:
        return None
    following = _M_SECTION_END.search(text, heading.end())
    return text[heading.end():following.start() if following else len(text)]


def _medium(entry):
    return entry.get('medium') or {
        'm_air': 'air', 'm_water': 'water', 'e_air': 'air', 'e_water': 'water'
    }.get(entry.get('kind'))


def _medium_text(text, medium):
    prefix = '7.1' if medium == 'air' else '7.2'
    heading = re.search(_HEADING_PREFIX + re.escape(prefix) + r'(?!\d)[^\n]*', text, re.M)
    if heading is None:
        return ''
    following = re.search(
        _HEADING_PREFIX + r'(?:7\.(?!' + prefix[-1] + r'(?:\.|\D|$))\d+(?!\d)|8(?!\d)|第[八8]章)',
        text[heading.end():], re.M)
    end = heading.end() + following.start() if following else len(text)
    return text[heading.start():end]


def _q0_media(entries):
    """Only unblocked, medium-scoped ledger Q results permit the Q0 branch.

    Callers normally supply usable_calculations; explicit unusable statuses and
    contradictory results must still never provide a shortcut here.
    """
    q_results = {}
    for entry in (entries or {}).values():
        if _KIND_ALIASES.get(entry.get('kind'), entry.get('kind')) != 'q':
            continue
        medium = _medium(entry)
        if medium not in {'air', 'water'}:
            continue
        result = entry.get('result') or {}
        if (entry.get('applicability') == 'not_applicable' or entry.get('blocked_inputs')
                or result.get('status') not in {None, 'computed', 'needs_review'}):
            continue
        values = result.get('values') or {}
        grade = values.get('grade') or values.get('q_grade')
        number = values.get('q')
        numeric = isinstance(number, (int, float)) and not isinstance(number, bool)
        is_q0 = (grade == 'Q0' or (grade is None and numeric and 0 <= number < 1))
        if numeric and not 0 <= number < 1:
            is_q0 = False
        q_results.setdefault(medium, []).append(is_q0)
    return {medium for medium, results in q_results.items() if results and all(results)}


def _display_numbering_issue(text):
    """Reject chapter-local fixed table numbers and captions on references.

    The export stage numbers tables by section and resolves reference tokens.
    A handwritten ``表7.2-3`` drifts as soon as another table is inserted, and
    a caption above a reference asks for a second table where only a pointer
    is allowed.
    """
    numbers = []
    for match in _HARDCODED_CHAPTER_TABLE.finditer(text):
        value = re.sub(r'[ \t]', '', match.group(0))
        if value not in numbers:
            numbers.append(value)
    issues = []
    if numbers:
        issues.append('第七章不得手写固定表号（' + '、'.join(numbers)
                      + '）；表题用表X-Y占位，行内引用用【标准表引用：ID】，'
                        '主块仍用【标准表：ID】（占位）')
    for match in _REFERENCE_CAPTION.finditer(text):
        issues.append('标准表引用' + match.group(2) + '不得另写表题：'
                      + match.group(1).strip())
    return '；'.join(issues) or None


def _q_primary_hint(code, missing):
    """Explain that Q blocks need a primary token, not only a reference."""
    labels = '、'.join(sorted(missing))
    primaries = '、'.join(f'【标准表：{block}】（占位）' for block in sorted(missing))
    references = '、'.join(f'【标准表引用：{block}】' for block in sorted(missing))
    return (f'{code} 缺少标准表主块：{labels}。应在{code}写{primaries}，'
            f'其他小节写{references}，不得用【标准表引用】代替主块')


def _standard_contract_issue(text, entries, q0_media, q_blocked=False):
    """Validate display criteria without treating their tokens as company facts."""
    tokens = list(_STANDARD_TOKEN.finditer(text))
    if not tokens:
        return None
    for medium in ('air', 'water'):
        body = _medium_text(text, medium)
        ids = {token['id'] for token in _STANDARD_TOKEN.finditer(body)}
        if medium in q0_media and any(block.startswith('B-T') for block in ids):
            return f'{medium} Q0路径不得出现M/E/矩阵标准表'
        forbidden = {'B-T6', 'B-T7'} if medium == 'air' else {'B-T2', 'B-T4'}
        if ids & forbidden:
            return f'{medium} 标准表跨介质引用：' + '、'.join(sorted(ids & forbidden))
    primary = {token['id'] for token in tokens if not token['reference']}
    dangling_reference = None
    for token in tokens:
        if token['id'] not in _STANDARD_IDS:
            return f'未知标准表：{token["id"]}'
        if (token['reference'] and token['id'] not in primary
                and dangling_reference is None):
            dangling_reference = token['id']
    q_primary = set()
    q_code = None
    for medium, prefix in (('air', '7.1'), ('water', '7.2')):
        body = _medium_text(text, medium)
        active_entries = any(_medium(entry) == medium
                             and entry.get('applicability') != 'not_applicable'
                             for entry in (entries or {}).values())
        if not body and not active_entries:
            continue
        label = '大气' if medium == 'air' else '水'
        # An entire medium may be omitted explicitly; a substance criterion or
        # a statement contradicted by its ledger must never exempt that medium.
        if (not active_entries and not _STANDARD_TOKEN.search(body)
                and re.fullmatch(r'\s*(?:本次)?不涉及(?:' + label + r'环境风险)?[。.]?\s*',
                                 body.partition('\n')[2])):
            continue
        required = {prefix + '.1': ('B-G1', 'B-G2')}
        if medium not in q0_media and not q_blocked:
            required.update({
                prefix + '.2': ('B-T1', 'B-T2' if medium == 'air' else 'B-T6', 'B-T3'),
                prefix + '.3': ('B-T4' if medium == 'air' else 'B-T7',),
                prefix + '.4': ('B-T5',),
            })
        for code, blocks in required.items():
            is_q_section = code.endswith('.1')
            if is_q_section and q_code is None:
                q_code = code
            section = _m_subsection(text, code) or ''
            section_tokens = list(_STANDARD_TOKEN.finditer(section))
            present = {token['id'] for token in section_tokens}
            if is_q_section:
                q_primary |= {token['id'] for token in section_tokens if not token['reference']}
            missing = set(blocks) - present
            if missing:
                if is_q_section and missing & {'B-G1', 'B-G2'} and code == q_code:
                    return _q_primary_hint(code, missing)
                return f'{code} 缺少适用标准表：' + '、'.join(sorted(missing))
    if q_code is not None:
        missing_primary = {'B-G1', 'B-G2'} - q_primary
        if missing_primary:
            return _q_primary_hint(q_code, missing_primary)
    if dangling_reference is not None:
        return f'标准表引用{dangling_reference}缺少主表'
    return None


def _m_table_names(section):
    """Return the 评分项 column of the M table in one subsection."""
    for table in _tables(section):
        rows = [line.strip() for line in table.splitlines() if '|' in line]
        cells = [[cell.strip() for cell in row.strip().strip('|').split('|')]
                 for row in rows]
        if not cells:
            continue
        index = next((i for i, cell in enumerate(cells[0])
                      if '评分' in cell and any(key in cell for key in ('项', '指标', '项目'))), None)
        if index is None:
            continue
        data = cells[1:]
        if data and all(re.fullmatch(r':?-{2,}:?', cell) for cell in data[0]):
            data = data[1:]
        names = [row[index] for row in data
                 if len(row) > index and row[index] and row[index] not in {'—', '-', '合计'}]
        if names:
            return names
    return []


def _m_completeness_issue(text, conclusion, entries, q0_media=()):
    """Reject incomplete M tables and scores presented while M is blocked."""
    blocked = (conclusion or {}).get('m_blocked') or {}
    computed = {_medium(entry) for entry in (entries or {}).values()
                if _KIND_ALIASES.get(entry.get('kind'), entry.get('kind')) == 'm'
                and entry.get('applicability') != 'not_applicable'
                and _medium(entry) in {'air', 'water'}}
    for medium, code in (('air', '7.1.2'), ('water', '7.2.2')):
        if medium in q0_media:
            continue
        if medium not in computed and medium not in blocked:
            continue
        section = _m_subsection(text, code)
        if section is None:
            return f'第七章缺少{code} M评分小节'
        if medium in blocked:
            evidence = _medium_text(text, medium) or section
            if any(pattern.search(evidence) for pattern in _M_SCORE_CLAIMS):
                return f'{code} M评分不完整，不得给出M分值'
            if not _M_PENDING.search(section):
                return f'{code} M评分不完整，须说明无法评分或待补充'
            continue
        for entry in (entries or {}).values():
            if (_medium(entry) != medium
                    or entry.get('applicability') == 'not_applicable'
                    or _KIND_ALIASES.get(entry.get('kind'), entry.get('kind')) != 'm'):
                continue
            score = ((entry.get('result') or {}).get('values') or {}).get('score')
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                evidence = _medium_text(text, medium) or section
                for pattern in _M_SCORE_CLAIMS:
                    for claim in _current_claims(evidence, pattern, _STANDARD_RANGE):
                        claimed = _m_asserted_number(claim)
                        if claimed is not None and claimed != score:
                            return f'{code} M分值与计算台账不一致：台账为{score:g}'
        if _STANDARD_TOKEN.search(text):
            # Required block presence and resolved references were checked above.
            continue
        names = _m_table_names(section)
        if not names:
            return f'{code} M评分表缺少评分项列'
        missing = missing_m_indicators(medium, names)
        if missing:
            return (f'{code} M评分表缺少HJ 941-2018评分项：'
                    + '、'.join(label for _, label in missing))
    return None


def _has_e_process(text):
    if any(_E_PROCESS.search(block) for block in _E_PROSE_BREAK.split(text)):
        return True
    for table in _TABLE.finditer(text):
        previous_line = text[:table.start()].rstrip().rpartition('\n')[2]
        if _E_PROCESS.search(previous_line + '\n' + table.group()):
            return True
    return False


def _ledger_codes(entries):
    codes = set()
    for entry in (entries or {}).values():
        if entry.get('applicability') == 'not_applicable':
            continue
        values = (entry.get('result') or {}).get('values') or {}
        for key in ('grade', 'q_grade', 'm_grade', 'e_grade'):
            value = values.get(key)
            if isinstance(value, str) and re.fullmatch(_CODE, value):
                codes.add(value)
    return codes


_KIND_ALIASES = {'q_hj941': 'q', 'm_air': 'm', 'm_water': 'm'}


def _kinds(entries):
    return {_KIND_ALIASES.get(entry.get('kind'), entry.get('kind'))
            for entry in (entries or {}).values()
            if entry.get('applicability') != 'not_applicable'}


def _penalty_claim_issue(text, conclusion):
    """Reject an enterprise-specific 'no penalty' claim when the ledger has none.

    The ledger flags an undeclared penalty survey and substitutes False for a
    trial.  That is not evidence of no penalty, so 7.3.2 may say it applies no
    adjustment but may not say none was found.  The generic rule sentence
    ("无适用处罚的不调整") stays allowed because it is not company-specific.
    """
    if not (conclusion or {}).get('penalty_undeclared'):
        return None
    section = _section_73(text) or ''
    for sentence in _STATEMENT.findall(section):
        if not re.search(r'本次|本报告|经调查|经核实', sentence):
            continue
        if _PENALTY_DENIAL.search(sentence):
            return ('7.3.2 台账未提供近三年处罚事实，只能写本次按不调整处理，'
                    '不得写未发现、无处罚或不存在调整情形')
    return None


def chapter7_issue(text, conclusion=None, entries=None, *, require_standard=False):
    """Return a blocking issue when chapter 7 contradicts the calculation ledger.

    ``require_standard`` is enabled for newly generated risk reports.  Export
    of old saved chapters still accepts the legacy Markdown score-table path,
    but a new chapter must use the explicit standard-block tokens.
    """
    text = _HEADING_TAG.sub('', str(text or ''))
    section = _section_73(text)
    if section is None:
        return '第七章缺少7.3企业突发环境事件风险等级确定与调整'
    if require_standard and not _STANDARD_TOKEN.search(text):
        return '第七章缺少标准表占位：B-G1/B-G2 及适用评分、受体、矩阵块'
    computed = (conclusion or {}).get('computed')
    source_q = (conclusion or {}).get('source_q') or {}
    source_q_lt1 = source_q.get('value') is not None and source_q['value'] < 1
    kinds = _kinds(entries)
    q_blocked = bool((conclusion or {}).get('q_blocked'))
    q0_media = _q0_media(entries)
    standard_issue = _standard_contract_issue(text, entries, q0_media, q_blocked)
    numbering_issue = _display_numbering_issue(text) if require_standard else None
    if standard_issue or numbering_issue:
        return '；'.join(issue for issue in (standard_issue, numbering_issue) if issue)
    grades = {match.group(1) for match in _current_claims(section, _ENTERPRISE_GRADE)}
    if q_blocked:
        # Q 台账因已识别风险物质缺最大存在量/临界量无法形成：直接要求待补充，
        # 不再要求 M/E 过程（Q 未形成时 M/E 本就无意义）。
        if not _PENDING.search(section):
            return '7.3 Q无法形成，须说明风险等级待补充或无法确定'
        if grades:
            return '7.3 Q无法形成，不得给出确定的企业风险等级'
        return None
    m_issue = _m_completeness_issue(text, conclusion, entries, q0_media)
    if m_issue:
        return m_issue
    q_issue = _q_value_issue(text, entries)
    if q_issue:
        return q_issue
    penalty_issue = _penalty_claim_issue(text, conclusion)
    if penalty_issue:
        return penalty_issue
    has_formula = any(token['id'] == 'B-G1' for token in _STANDARD_TOKEN.finditer(text))
    if 'q' in kinds and not (_has_q_process(text) or has_formula):
        return '第七章缺少Q计算过程（公式、临界量或比值表）'
    for entry in (entries or {}).values():
        if entry.get('applicability') == 'not_applicable':
            continue
        medium = _medium(entry)
        if medium in q0_media:
            continue
        kind = _KIND_ALIASES.get(entry.get('kind'), entry.get('kind'))
        evidence = _medium_text(text, medium) if medium in {'air', 'water'} else text
        if not evidence and not _STANDARD_TOKEN.search(text):
            evidence = text  # Old chapters may present a shared process in 7.3.
        evidence = re.sub(r'^[ \t]*' + _STANDARD_TOKEN.pattern + r'[ \t]*(?:\n|$)',
                          '', evidence, flags=re.M)
        evidence = _STANDARD_TOKEN.sub('', evidence)
        if kind == 'm' and medium not in ((conclusion or {}).get('m_blocked') or {}):
            if not _has_m_process(evidence):
                return '第七章缺少M评分过程'
        if kind in {'e_air', 'e_water'} and not _has_e_process(evidence):
            return '第七章缺少E受体敏感程度过程'
    if entries is not None:
        allowed_codes = _ledger_codes(entries)
        if source_q_lt1:
            allowed_codes.add('Q0')
        unknown = sorted(set(_asserted_codes(text)) - allowed_codes)
        if unknown:
            return '第七章引用了台账中没有的分档代码：' + '、'.join(unknown)
    if next(_current_claims(section, _POTENTIAL_LEVEL), None):
        return '7.3不得将风险潜势或来源等级作为企业风险等级'
    if computed:
        grade = computed.get('grade')
        if grades - {grade}:
            return f'7.3企业等级与计算台账不一致：台账为{grade}'
        stated_grades = {match.group(1) for match in _current_claims(section, _GRADE_VALUE)}
        if grade not in grades | stated_grades:
            return f'7.3须写出本次评价的风险等级（{grade}）'
        if computed.get('scope') == 'medium' and not _MEDIUM_NOTE.search(section):
            return '仅单介质评价时，7.3须说明按现有介质评价'
        return None
    if source_q_lt1:
        # A source Q table is enough for the Q<1/Q0 screening path. The chapter
        # still has to present the grade and say it is a source-based trial.
        if not (_has_q_process(text) or has_formula):
            return '7.3源表Q<1，须保留Q计算过程（公式、临界量或比值表）'
        if grades - {'一般'}:
            return '7.3企业等级与源表Q<1不一致'
        stated_grades = {match.group(1) for match in _current_claims(section, _GRADE_VALUE)}
        if '一般' not in grades | stated_grades:
            return '7.3源表Q<1，须写出本次评价的一般（Q0）等级'
        if not _SOURCE_CAVEAT.search(section):
            return '7.3源表Q<1结论须注明按现有资料试算/待核实'
        return None
    if not _PENDING.search(section):
        return '7.3未说明风险等级无法确定或待补充'
    if grades:
        return '7.3不得在缺少完整评价时给出确定的企业风险等级'
    return None


def chapter3_risk_issue(text, conclusion=None):
    """Block chapter three when its risk-level section contradicts the shared ledger.

    Chapter three is generated before chapter seven; both must read the same
    frozen calculation conclusion.  The section is located by its title, not by
    a fixed 3.1.3 number, because the survey may number it 3.1.4 after folding
    environment-quality content into an earlier subsection.
    """
    text = re.sub(r'^\s*〔(?:章标题|节标题|小节标题|板块标题)〕\s*', '', str(text or ''), flags=re.M)
    heading = _GRADE_HEADING.search(text)
    if heading is None:
        return '第三章缺少风险等级小节'
    following = _GRADE_SECTION_END.search(text, heading.end())
    section = text[heading.end(): following.start() if following else len(text)]
    computed = (conclusion or {}).get('computed') or {}
    grade = computed.get('grade')
    source_grades = [value for value in (conclusion or {}).get('source_grades', []) if value]
    if grade:
        claimed = {match.group(1) for match in _current_claims(section, _CHAPTER3_GRADE_CLAIM)}
        if grade not in claimed:
            return f'风险等级小节须写出本次评价等级（{grade}）'
        for sentence in _STATEMENT.findall(section):
            if (_GRADE_NOT_FORMED.search(sentence)
                    and _CHAPTER3_GRADE_WORD.search(sentence)):
                return '风险等级小节已形成等级，不得写尚未形成/待补充，应与第七章台账一致'
        if not _CHAPTER3_BASIS.search(section):
            return '风险等级小节须注明按HJ 941-2018依据本次资料评价'
        if computed.get('scope') == 'medium' and not _MEDIUM_NOTE.search(section):
            return '仅单介质评价时，风险等级小节须说明按现有介质评价'
        return None
    if source_grades:
        if not any(str(value) in section for value in source_grades):
            return '风险等级小节须保留来源报告的风险等级或风险潜势结论'
        return None
    for sentence in _STATEMENT.findall(section):
        if (_GRADE_NOT_FORMED.search(sentence)
                and _CHAPTER3_GRADE_WORD.search(sentence)):
            return None
    return '本次资料未形成等级时，风险等级小节须说明待补充或无法判定'


_DERIVED_LABELS = {
    'capacity_sufficient': '事故废水收集能力',
    'required_m3': '事故废水收集容积',
    'released_m3': '泄漏源强',
}


def required_derived_usage_issue(stage_number, requirement_results, prepared):
    """Block a chapter that ignores a usable calculation it declared as a demand."""
    if not prepared:
        return None
    rows = {row.get('requirement_id'): row for row in (requirement_results or [])
            if isinstance(row, dict)}
    matches = {match.get('requirement_id'): match
               for match in prepared.get('matches', []) if isinstance(match, dict)}
    prefix = f'{stage_number:02d}'
    for requirement in prepared.get('requirements', []):
        if requirement.get('kind') != 'derived_value':
            continue
        if not any(str(key).startswith(prefix)
                   for key in requirement.get('stage_keys', [])):
            continue
        match = matches.get(requirement['id']) or {}
        if (not match.get('fact_ids')
                or match.get('status') in {'unresolved', 'not_found'}):
            continue
        row = rows.get(requirement['id']) or {}
        if (row.get('disposition') == 'used'
                and set(match['fact_ids']).intersection(row.get('used_fact_ids') or [])):
            continue
        label = _DERIVED_LABELS.get(
            requirement.get('property_key'),
            requirement.get('property_key') or '本章')
        ids = '、'.join(str(item) for item in match['fact_ids'][:3])
        return f'第{stage_number}章须引用本次{label}计算台账（计算ID {ids}）'
    return None


def chapter4_issue(text, *, require_standard=False):
    """Require the fixed accident-water formula block in a new chapter four.

    The formula is a display standard, not a calculation result: it stays in
    the chapter even when the frozen ledger has no accident-water parameters.
    Legacy saved chapters without the token still export unchanged.
    """
    if not require_standard:
        return None
    from app.standard_blocks.parser import find_standard_placeholders
    tokens = [token for token in find_standard_placeholders(text)
              if token.block_id == 'B-G3']
    primary = [token for token in tokens if not token.reference]
    if not primary:
        return '第四章事故废水源强缺少标准块【标准表：B-G3】'
    if len(primary) > 1:
        return '第四章事故水公式标准块B-G3只能插入一次'
    if primary[0].section != '4.2.3':
        return ('B-G3须放在4.2.3事故废水源强小节，当前为'
                + (primary[0].section or '未注明小节'))
    lines = str(text or '').splitlines()
    if lines[primary[0].line_index].strip() != primary[0].placeholder:
        return 'B-G3标准块须独占一行'
    if re.search(r'V\s*总\s*[=＝]', str(text or '')):
        return '事故水公式由B-G3标准块展开，正文不得重复手写V总公式'
    return None
