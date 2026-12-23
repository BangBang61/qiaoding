"""Prompt and validation rules for the environmental emergency resource survey report."""
from __future__ import annotations

import difflib
import json
import re
from decimal import Decimal, InvalidOperation

from .base import ReportProfile

CONTACT_TITLE = '当地突发环境事件应急救援力量联系方式一览表'
CONTACT_PLACEHOLDER = f'【复用表：{CONTACT_TITLE}】（占位）'
REFERENCE_CONTACT_TITLE = '应急救援有关单位联系方式一览表'

_MATCH_OPTIONS = ('完全满足', '基本满足', '不能满足', '满足')
_OPTION_PATTERN = '|'.join(_MATCH_OPTIONS)
_CHECK_MARKS = '√☑✓✔■●▣◆'
_MARKED_BEFORE = re.compile(rf'([{_CHECK_MARKS}])\s*({_OPTION_PATTERN})')
_MARKED_AFTER = re.compile(
    rf'({_OPTION_PATTERN})(?:[（(]\s*[{_CHECK_MARKS}]\s*[）)]|([{_CHECK_MARKS}]))')
_BOLD_OPTION = re.compile(rf'(?:\*\*|__)\s*({_OPTION_PATTERN})\s*(?:\*\*|__)')
_CONCLUSION_PHRASE = re.compile(
    r'(?:匹配(?:的)?(?:分析)?(?:结论|情况|结果)|匹配结论|匹配程度)'
    r'[^。\n；;|]{0,24}?(?:为|是|属于|[：:])\s*[“"「\']?'
    rf'({_OPTION_PATTERN})')

_MINING_TERMS = ('井下', '地压', '矿井', '巷道', '采掘', '掘进', '瓦斯',
                 '顶板', '尾矿库', '矿山', '煤矿', '露天矿')
_EMPTY_VALUES = {'', '—', '–', '-', '/', '／', '无', '暂无', '未填写', '未提供'}
_GENERIC_PERSON_WORDS = ('负责人', '联系人', '联系人及电话', '调查人', '审核人', '质量管理人员',
                         '管理人员', '质量管理', '调查负责人', '调查联系人', '责任部门', '公司',
                         '部门', '小组', '小组负责人', '组长', '副组长')
_DATE_RE = re.compile(r'(\d{4})\s*[年./\-－]\s*(\d{1,2})(?:\s*[月./\-－]\s*(\d{1,2}))?')
_NUMBER_RE = re.compile(r'[-+]?\d+(?:\.\d+)?')
_PENDING_RE = re.compile(r'待核实|待补充')

# 正文段落（不含表格/表题/图题/图件占位/标题）汉字数目标与硬上限。
# 参考稿是简洁的填报式报告；这里同时用于写作提示与确定性校验。
# 第4节（公司内部救援资源）不限制正文汉字数，故不列入这两个字典。
PROSE_TARGETS = {1: 350, 2: 350, 3: 260, 5: 400, 6: 300, 7: 450}
PROSE_LIMITS = {1: 500, 2: 500, 3: 400, 5: 600, 6: 450, 7: 650}

_PROSE_SKIP_TAGS = ('〔章标题〕', '〔节标题〕', '〔小节标题〕', '〔图题〕', '〔表题〕', '〔图件〕')
_CAPTION_LINE = re.compile(r'^(?:表|图)\s*\d')
_BLOCK_LABEL_LINE = re.compile(r'^\*\*[^*]+\*\*$')
_STANDARD_CODE = re.compile(
    r'(?:HJ|DB\s*\d+(?:\s*/\s*T)?|GB(?:\s*/\s*T)?)\s*\d[\d./\-—\s]*\d', re.I)
_STANDARD_NAME = re.compile(r'《[^》]{2,40}(?:技术规范|技术指南|技术标准|监测规范)》')

_DRILL_CLAIM = re.compile(
    r'演练(?:内容|情景)?[^。\n]{0,10}涵盖|演练情景|演练结束后|评估总结'
    r'|(?:已|曾)开展[^。\n]{0,12}演练|开展了[^。\n]{0,12}演练'
    r'|定期组织开展[^。\n]{0,12}演练')
_DRILL_SUPPORT = ('已开展', '演练记录', '演练情景', '演练内容', '评估总结', '演练结束', '演练计划', '计划于')
_UNRECORDED_CAMPAIGN_FORMS = ('班前会', '宣传栏', '季度大检查', '桌面推演', '专项演练', '板报')
_UNRECORDED_STRUCTURES = ('现场处置方案', '应急指挥办公室', '应急值班室', '专家组')
_STAGE3_UNSUPPORTED = (
    (re.compile(r'兼职|专业背景'), ('兼职', '专业背景'), '人员兼职或专业背景'),
    (re.compile(r'单项演练|缺少[^。\n]{0,10}协同|协同演练'),
     ('单项演练', '协同演练', '联合演练'), '演练形式与协同演练'),
    (re.compile(r'整改闭环|闭环不够|评估和整改'), ('闭环',), '整改闭环'),
    (re.compile(r'实操训练不足|操作训练不足|实际操作训练不足|操作不够熟练'),
     ('实操', '操作训练', '熟练'), '器材实际操作训练'),
    (re.compile(r'专项资金|单独列支|年度资金计划'),
     ('专项资金', '单独列支', '资金计划', '年度预算'), '专项资金制度'),
    (re.compile(r'预案宣贯为主|知识普及和预案宣贯'), ('宣贯', '知识普及'), '培训内容主次'),
)
_STAGE6_UNSUPPORTED = (
    (re.compile(r'尚未[^。\n]{0,15}(?:签订|形成)|未与[^。\n]{0,15}(?:签订|形成)'),
     ('签订', '互助协议', '协作协议', '支援承诺'), '未签订协议或未形成协作关系的判断'),
    (re.compile(r'各物资均明确责任人及联系电话'),
     ('物资责任人', '责任人及联系电话'), '物资责任人和联系电话的完整性'),
)
# 阶段07 常见通用制度条文：本企业事实/来源资料未记载时不得用作填充。
_STAGE7_GENERIC_CLAUSES = (
    (re.compile(r'使用后[^。\n]{0,12}(?:清点|补充)|恢复(?:至)?(?:规定|原)?储备(?:数量|量)'),
     ('使用后',), '物资使用后清点补充'),
    (re.compile(r'(?:物资)?损坏[、，和或]?失效|超过有效期|过期(?:或失效)?(?:物资)?'
                r'[^。\n]{0,12}(?:更新|报废)|按规定报废'),
     ('损坏', '超过有效期', '过期'), '物资损坏或过期报废'),
    (re.compile(r'建立[^。\n]{0,10}物资台账|物资台账[^。\n]{0,12}动态更新|台账记录'),
     ('物资台账',), '应急物资台账'),
    (re.compile(r'按产品要求[^。\n]{0,10}(?:维护保养|保养)|保持性能有效'),
     ('按产品要求', '保持性能有效'), '按产品要求维护保养'),
)
_KB_CITATION_RE = re.compile(r'\[(?:KB|EF)[^\]\s]*\]')
_MARKUP_RE = re.compile(r'〔[^〕]*〕|[#*`>|\-]')

# 阶段07附件必须纳入的本企业制度条文（与阶段07需求文档「制度条文（必须纳入）」一致）。
STAGE7_REQUIRED_CLAUSES = (
    '为保障应急物资处于良好状态，为发生突发环境事件救援时提供物质保障，特制定本制度。',
    '应急救援物资包括消防器材和设施、标识或图标，个人防护用品等。',
    '安环管理人员负责应急物资的日常管理。',
    '非火灾或事故下，任何部门和个人不准使用应急物资。特殊情况（非事故）确需使用时，'
    '须经车间主任许可。应急物资定期检查，并定期更换过期物资。',
    '严禁占用消防通道，堵塞安全出口；严禁堵塞消防器材和消防设施，保证通道顺畅，'
    '消防器材处于随时可用状态。',
    '严禁擅自挪用、拆除、停用消防设施和器材，对破坏的行为进行严肃处理。',
    '按照有关规范配备应急物资装备。',
    '由安环管理人员对应急物资的使用情况进行定期巡检，按照消防器材和设施的性能要求，'
    '每月或每年进行一次检查，对达不到标准的应急物资及时更换或维修。',
    '设备或设施、防护器材的每日检查由所在岗位人员执行，车间主任为主要负责人。'
    '检查器材或设备特别是灭火器的功能是否正常。如发现异常，应在每日登记表中记录并及时处理。',
    '安环管理人员每周要对消防通信设备进行检查，应核实应急人员联系方式的可用性。',
    '安环管理人员每周要检查备品备件、专用工具等是否齐备，是否处于安全无损和适当保护状态。',
)


def _text(value) -> str:
    return str(value or '').strip()


def _cell(cells, index):
    if index is None or index < 0 or index >= len(cells):
        return ''
    return cells[index]


def _substantive(value: str) -> bool:
    value = _text(value)
    return value not in _EMPTY_VALUES and bool(value.strip('—-–/、，,。.'))


def _name_key(value) -> str:
    text = re.sub(r'\s+', '', _text(value))
    return text.replace('（', '(').replace('）', ')').replace('【', '(').replace('】', ')')


def _clean_cell(value) -> str:
    text = _text(value).replace('**', '').replace('__', '').replace('`', '')
    text = re.sub(r'〔[^〕]*〕', '', text)
    return text.strip()


def _digits(value) -> str:
    return re.sub(r'\D', '', _text(value))


def _phone_digits(value) -> list[str]:
    """Extract phone-number digit strings (5+ digits) from a cell or fact value."""
    text = _text(value)
    found = [re.sub(r'\D', '', match)
             for match in re.findall(r'\d[\d\-－—]{3,}\d', text)]
    if not found:
        digits = _digits(text)
        if len(digits) >= 5:
            found.append(digits)
    return [digits for digits in found if digits]


def _decimal(value):
    text = _text(value).replace(',', '').replace('，', '')
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    try:
        return Decimal(match.group(0))
    except InvalidOperation:
        return None


def _fact_rows(view):
    if not isinstance(view, dict):
        return []
    rows = []
    for key in ('review_required_facts', 'shared_facts', 'overlay_facts'):
        for row in view.get(key) or []:
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _row_values(row) -> list[str]:
    values = []
    if row.get('value') not in (None, ''):
        values.append(str(row.get('value')).strip())
    for candidate in row.get('candidates') or []:
        if isinstance(candidate, dict) and candidate.get('value') not in (None, ''):
            values.append(str(candidate.get('value')).strip())
    return values


def _digest_rows(view) -> list[dict]:
    """Normalize the flat fact_digest rows ([path, value, unit, status]).

    Demand-driven views trim review_required_facts, while fact_digest keeps
    the stage's full value summary; validation must consult both.
    """
    if not isinstance(view, dict):
        return []
    rows = []
    for item in view.get('fact_digest') or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            if item[1] not in (None, ''):
                rows.append({'path': item[0], 'value': item[1]})
        elif isinstance(item, dict):
            path = item.get('path') or item.get('field_path')
            if path and item.get('value') not in (None, ''):
                rows.append({'path': path, 'value': item.get('value')})
    return rows


def _prose_text(text) -> str:
    """Body prose only: drop tables, captions, headings and figure placeholders."""
    lines = []
    for line in str(text or '').splitlines():
        raw = line.strip()
        if not raw or raw.startswith('|') or raw.startswith('#'):
            continue
        if any(tag in raw for tag in _PROSE_SKIP_TAGS):
            continue
        if raw.startswith('【图件') or raw.startswith('【复用表'):
            continue
        if _CAPTION_LINE.match(raw) or _BLOCK_LABEL_LINE.match(raw):
            continue
        lines.append(raw)
    return '\n'.join(lines)


def _prose_cjk_count(text) -> int:
    return len(re.findall(r'[\u4e00-\u9fff]', _prose_text(text)))


def _contains(corpus: str, term: str) -> bool:
    return term in corpus or term in re.sub(r'\s+', '', corpus)


def _has_collection(view, collection: str) -> bool:
    if _records(view, collection):
        return True
    prefix = collection + '.'
    return any(_text(row.get('path')).startswith(prefix) for row in _digest_rows(view))


def _unsupported_claim_issue(body, corpus, rules, stage_label):
    for pattern, support_terms, label in rules:
        if not pattern.search(body):
            continue
        if any(_contains(corpus, term) for term in support_terms):
            continue
        return (f'{stage_label}出现资料未记载的表述（{label}）；'
                '请删除，或只写资料明确记载的内容')
    return None


def _plain_compact(text) -> str:
    """Plain prose for overlap checks: drop citations, tags, markup and punctuation."""
    text = _KB_CITATION_RE.sub('', str(text or ''))
    text = _MARKUP_RE.sub('', text)
    return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]', '', text)


def _char_ngrams(text: str, size: int = 4) -> set[str]:
    return {text[index:index + size] for index in range(len(text) - size + 1)}


def _is_stage7_prescribed(plain: str) -> bool:
    """需求文档要求纳入的本企业制度条文允许与知识库同文，不作照抄拦截。"""
    if not plain:
        return False
    prescribed = _plain_compact('\n'.join(STAGE7_REQUIRED_CLAUSES))
    if plain in prescribed:
        return True
    grams = _char_ngrams(plain)
    if not grams:
        return False
    return len(grams & _char_ngrams(prescribed)) / len(grams) >= 0.85


def _stage7_required_clause_issue(body):
    plain_body = _plain_compact(body)
    for clause in STAGE7_REQUIRED_CLAUSES:
        if _plain_compact(clause) not in plain_body:
            snippet = clause if len(clause) <= 24 else clause[:24] + '…'
            return ('第7节附件须按需求文档「制度条文（必须纳入）」逐条写入本企业制度条文，'
                    f'当前缺少：{snippet}；请按原文补齐，不得遗漏或改写')
    return None


def _kb_copy_issue(body, view, options):
    """Reject stage 07 wording copied or lightly reworded from knowledge-base hits."""
    audit = getattr(options, 'retrieval_audit', None)
    if not isinstance(audit, dict):
        return None
    sources = []
    for hit in audit.get('hits') or []:
        if not isinstance(hit, dict):
            continue
        text = _plain_compact(hit.get('content'))
        if len(text) >= 12:
            sources.append((text, str(hit.get('citation_id') or '知识库片段')))
    if not sources:
        return None
    corpus = _plain_compact(_corpus(view))
    corpus_grams = _char_ngrams(corpus)
    for sentence in re.split(r'[。；;！？!?\n]+', _prose_text(body)):
        plain = _plain_compact(sentence)
        if len(plain) < 12 or plain in corpus or _is_stage7_prescribed(plain):
            continue
        grams = _char_ngrams(plain)
        if grams and corpus_grams:
            coverage = len(grams & corpus_grams) / len(grams)
            if coverage >= 0.85:
                continue
        for source, citation_id in sources:
            if plain in source:
                return ('第7节不得照抄知识库片段中的制度表述；请只依据本企业事实和来源资料'
                        '重新归纳，资料未记载的条款直接省略')
            containment = (len(grams & _char_ngrams(source)) / len(grams)
                           if grams else 0.0)
            if containment < 0.3:
                continue
            match = difflib.SequenceMatcher(None, plain, source).find_longest_match(
                0, len(plain), 0, len(source))
            if match.size >= 14 or (containment >= 0.55 and match.size >= 8):
                return (f'第7节不得照抄或改写知识库片段（{citation_id}）中的制度表述；'
                        '请只依据本企业事实和来源资料重新归纳，资料未记载的条款直接省略')
    return None


def _stage7_generic_issue(body, view):
    corpus = _corpus(view)
    checked = '\n'.join(
        line for line in _prose_text(body).splitlines()
        if not _is_stage7_prescribed(_plain_compact(line)))
    for pattern, support_terms, label in _STAGE7_GENERIC_CLAUSES:
        if not pattern.search(checked):
            continue
        if any(_contains(corpus, term) for term in support_terms):
            continue
        return (f'第7节不得用资料未记载的通用制度条文填充（{label}）；'
                '请只写本企业事实或来源资料明确记载的要求，未记载的整项省略')
    return None


def _standard_citation_issue(body, corpus):
    tokens = [match.group(0) for match in _STANDARD_CODE.finditer(body)]
    tokens += [match.group(0) for match in _STANDARD_NAME.finditer(body)]
    for token in tokens:
        if _contains(corpus, token):
            continue
        return ('第5节不得引用资料未记载的具体标准名称或标准号；'
                '资料未记载时只作原则性说明')
    return None


def _records(view, collection: str) -> list[dict]:
    """Group a collection's fact rows into one dict per entity/record."""
    grouped: dict[str, dict[str, str]] = {}
    for row in _fact_rows(view):
        path = str(row.get('path') or row.get('field_path') or '').strip()
        head, _, field = path.partition('.')
        if head != collection:
            continue
        if not field:
            field = str(row.get('property_key') or '').strip()
        if not field:
            continue
        entity = (row.get('entity_id') or row.get('object_key')
                  or row.get('record_id') or row.get('fact_id'))
        if entity in (None, ''):
            continue
        record = grouped.setdefault(str(entity), {})
        for value in _row_values(row):
            record.setdefault(field, value)
    return [record for record in grouped.values() if record]


def _company_values(view) -> dict[str, str]:
    merged: dict[str, str] = {}
    for record in _records(view, 'company'):
        for field, value in record.items():
            merged.setdefault(field, value)
    return merged


def _corpus(view) -> str:
    if not isinstance(view, dict):
        return ''
    parts = []
    for row in _fact_rows(view) + _digest_rows(view):
        parts.extend(_row_values(row))
    for item in view.get('source_materials') or []:
        if isinstance(item, dict):
            parts.append(str(item.get('text') or ''))
        elif isinstance(item, str):
            parts.append(item)
    for entity in view.get('entities') or []:
        if isinstance(entity, dict) and entity.get('name'):
            parts.append(str(entity['name']))
    for unit in view.get('external_contact_roster') or []:
        if isinstance(unit, dict):
            parts.extend(str(unit.get(key) or '') for key in ('name', 'phone'))
    return '\n'.join(part for part in parts if part)


def _source_has_name_phone(view, name: str, phones: list[str]) -> bool:
    """True when a source-material line ties this person's name to a phone."""
    compact_name = re.sub(r'\s+', '', name or '')
    if not compact_name:
        return False
    for item in (view or {}).get('source_materials') or []:
        text = item.get('text') if isinstance(item, dict) else item
        if not isinstance(text, str) or not text:
            continue
        for raw_line in re.split(r'[\r\n]+', text):
            line = re.sub(r'\s+', '', raw_line)
            if compact_name not in line:
                continue
            digits = re.sub(r'\D', '', raw_line)
            if any(phone and phone in digits for phone in phones):
                return True
    return False


def _is_separator_row(raw: str) -> bool:
    return bool(re.fullmatch(r'[\s|:\-－—]+', raw) and any(ch in raw for ch in '-－—'))


def _markdown_tables(text) -> list[dict]:
    lines = str(text or '').splitlines()
    tables = []
    index = 0
    while index < len(lines):
        if not lines[index].lstrip().startswith('|'):
            index += 1
            continue
        start = index
        block = []
        while index < len(lines) and lines[index].lstrip().startswith('|'):
            block.append(lines[index].strip())
            index += 1
        caption = ''
        for back in range(start - 1, max(-1, start - 10), -1):
            line = lines[back].strip()
            if not line:
                continue
            if re.match(r'^表\s*[0-9XxAaBb.\-－—]+', line) or '〔表题〕' in line:
                caption = line
                break
            if line.startswith('|'):
                break
        # 相邻表格之间常常没有空行；分隔行前的最后一行是新表的表头。
        segments = []
        header, rows = None, []
        pending, started = None, False
        for raw in block:
            if _is_separator_row(raw):
                if pending is not None:
                    if started:
                        segments.append({'caption': caption, 'header': header, 'rows': rows})
                    header, rows, started = pending, [], True
                    pending = None
                continue
            cells = [_clean_cell(cell) for cell in raw.strip('|').split('|')]
            if pending is not None:
                if not started:
                    header, rows, started = pending, [], True
                else:
                    rows.append(pending)
            pending = cells
        if pending is not None:
            if not started:
                header, rows, started = pending, [], True
            else:
                rows.append(pending)
        if started and header is not None:
            segments.append({'caption': caption, 'header': header, 'rows': rows})
        tables.extend(segments)
    return tables


def _has_markdown_table(text) -> bool:
    for table in _markdown_tables(text):
        if table['rows']:
            return True
    return False


def _column(header, *keywords, exclude=()):
    for index, cell in enumerate(header):
        if any(keyword in cell for keyword in keywords) and not any(
                word in cell for word in exclude):
            return index
    return None


def _is_resource_table(header) -> bool:
    joined = '|'.join(header)
    return ('名称' in joined and '单位名称' not in joined
            and ('储备量' in joined or '数量' in joined)
            and any(key in joined for key in ('品牌', '型号', '功能', '报废', '有效期')))


def _is_support_table(header) -> bool:
    joined = '|'.join(header)
    return ('单位名称' in joined and any(key in joined for key in ('主要能力', '能力'))
            and '储备量' not in joined)


def _is_people_table(header) -> bool:
    joined = '|'.join(header)
    return ('姓名' in joined and ('电话' in joined or '联系方式' in joined)
            and any(key in joined for key in ('部门', '职务', '组别', '岗位')))


def _is_neighbor_equipment_table(header) -> bool:
    joined = '|'.join(header)
    return (('器材名称' in joined or '名称' in joined)
            and any(key in joined for key in ('设备位置', '存放地点', '存放位置', '责任人'))
            and '储备量' not in joined)


def _is_contact_table(header) -> bool:
    joined = '|'.join(header)
    return ('单位名称' in joined and ('联系方式' in joined or '电话' in joined)
            and '主要能力' not in joined)


def _looks_like_survey_report_table(table) -> bool:
    joined = '|'.join(table['header'])
    if '项目' in joined and '内容' in joined:
        return True
    text = '\n'.join('|'.join(row) for row in [table['header'], *table['rows']])
    return ('调查概述' in text or '调查结果' in text
            or '匹配的分析结论' in text or ('品种数' in text and '满足' in text))


def _survey_report_pairs(tables) -> list[tuple[str, str]]:
    pairs = []
    for table in tables:
        if not _looks_like_survey_report_table(table):
            continue
        for cells in [table['header'], *table['rows']]:
            if not cells:
                continue
            label = cells[0].strip()
            if label in ('项目', '序号', '调查项目', '调查内容'):
                continue
            value = ' '.join(cell for cell in cells[1:] if cell).strip()
            pairs.append((label, value))
    return pairs


def _marked_options(text) -> list[str]:
    text = str(text or '')
    found = []
    for match in _MARKED_BEFORE.finditer(text):
        # 「满足☑ 基本满足」里的☑属于前一个选项，不能当成后一个选项的前缀标记。
        previous = text[match.start() - 1] if match.start() > 0 else ''
        if previous and re.match(r'[\u4e00-\u9fffA-Za-z0-9]', previous):
            continue
        found.append(match.group(2))
    for match in _MARKED_AFTER.finditer(text):
        found.append(match.group(1))
    for match in _BOLD_OPTION.finditer(text):
        found.append(match.group(1))
    return found


def _selected_options(text, *, allow_phrase: bool = True) -> list[str]:
    found = _marked_options(text)
    if allow_phrase:
        for match in _CONCLUSION_PHRASE.finditer(str(text or '')):
            found.append(match.group(1))
    return list(dict.fromkeys(found))


def _normalize_option_token(value: str) -> str | None:
    cleaned = re.sub(r'[\s（）()。.．、,，]', '', _text(value))
    if cleaned in _MATCH_OPTIONS:
        return cleaned
    return None


def _dates(text) -> list[tuple[int, int, int | None]]:
    dates = []
    for match in _DATE_RE.finditer(str(text or '')):
        year, month = int(match.group(1)), int(match.group(2))
        day = int(match.group(3)) if match.group(3) else None
        dates.append((year, month, day))
    return dates


def _date_supported(value: str, corpus: str, corpus_dates) -> bool:
    dates = _dates(value)
    if not dates:
        compact_value = re.sub(r'\s+', '', value)
        compact_corpus = re.sub(r'\s+', '', corpus)
        return bool(compact_value) and compact_value in compact_corpus
    single = len(dates) == 1
    for year, month, day in dates:
        if not any(cy == year and cm == month
                   and (not single or day is None or cd is None or cd == day)
                   for cy, cm, cd in corpus_dates):
            return False
    return True


def _date_supported_any(value: str, corpus: str) -> bool:
    return _date_supported(value, corpus, _dates(corpus))


def _prior_text(options) -> str:
    prior = getattr(options, 'prior_context', '') or ''
    if not prior:
        return ''
    try:
        parsed = json.loads(prior)
    except (TypeError, ValueError):
        return str(prior)
    if isinstance(parsed, dict):
        parts = []
        for key in ('excerpt', 'coordination'):
            value = parsed.get(key)
            if isinstance(value, list):
                parts.extend(str(item) for item in value)
            elif isinstance(value, str):
                parts.append(value)
        for value in parsed.get('table_index') or []:
            parts.append(str(value))
        return '\n'.join(parts)
    return str(prior)


class ResourceSurveyProfile(ReportProfile):
    def enrich_prompt(self, parts, stage, options, phase):
        if phase != 'before_reuse':
            return
        if stage.number not in range(1, 8):
            return
        target = PROSE_TARGETS.get(stage.number)
        lines = [
            '',
            '【简要写作要求】本报告按简洁的填报式报告撰写，只写结论性短句，'
            '不写背景铺陈、意义论证、过渡句和重复小结。',
            (f'正文段落（不含表格、表题、图题、图件占位和标题）汉字总数控制在 {target} 字以内；'
             '能一句写清的不写成一段。') if target is not None else
            '正文段落（不含表格、表题、图题、图件占位和标题）不限制汉字总数；'
            '能一句写清的不写成一段。',
            '资料未记载的事实性内容（人员、电话、数量、日期、名称等）整项省略；正文不得用'
            '“定期开展”“按需组织”“纳入年度预算”“持续提升”等原则性、通用性表述填充，'
            '也不得写“本次调查中无相关记录”等说明。',
            '同一事实只写一次，不重复前文；第6节只写结论与建议，不复述前文细节。',
            '不得写资料未记载的组织机构、职责条文、演练情景、培训宣传形式、检查频次或专项资金制度；'
            '职责和制度只引用资料原文要点。',
            '没有具体时间、数量、名称或依据的泛化问题与建议不写。',
        ]
        stage_notes = {
            1: '本阶段只写调查目的、依据和范围；调查方式资料未记载时省略。',
            2: '2.1～2.4 每小节 1～2 句；资料未记载演练记录时，只可写一句“按预案要求定期组织演练”，'
               '不得写演练情景和评估总结；资料未记载宣传形式时不得列举具体形式。',
            3: '问题只写有依据的，一般不超过 3 条，每条 1～2 句；没有依据的方面整项省略。',
            4: '4.1 只写一句；4.2、4.3 只写资料明确记载的机构构成和职责要点，'
               '资料未记载的应急指挥办公室、应急值班室、专家组、现场处置方案等不得用通用职责填充；'
               '每张表前的引出句各一句。'
               '表4.4-1 主要功能可依据物资名称填写简要通用功能（如灭火、个体防护、医疗救护、'
               '照明、堵漏、破拆等），品牌、报废日期等资料未记载的列留空，不编造具体参数。'
               '表4.4-2 调查概述可依据现有应急资源事实概括填写（调查负责人、联系人取自应急人员事实，'
               '调查过程写清点核对物资、登记名称规格数量及保管人）；调查时间等资料未记载的项留空或省略，'
               '不得保留“调查开始时间：；”这类空标签；调查信息审核、调查信息档案、调查更新机制等'
               '质量控制项按本次调查实际开展情况填写“是”或“否”；'
               '匹配结论须按本次调查发现（表4.4-1物资配备情况与本报告第3节指出的不足）'
               '在四项中勾选一项，存在已发现的物资缺口或能力不足时不得勾选“完全满足”或“满足”。',
            5: '5.1 各类外部救援 1～2 句，不引用资料未记载的标准名称或标准号；5.3 请求程序 1～2 句。',
            6: '三方面各 1～2 句，另用一句写明与表4.4-2一致的匹配结论；'
               '只写结论与建议，不重复前文物资、人员、职责或联系方式清单。',
            7: '本阶段须将需求文档「制度条文（必须纳入）」所列制度条文逐条写入，'
               '按「1、目的」「2、范围」「3、职责」「（1）检查与维护管理：」「（2）维护管理：」'
               '组织正文，条文按原文表述，不遗漏、不改写责任岗位、检查频次或处置要求。'
               '需求文档所列条文为本企业必须纳入的制度条文；除此之外不得照抄、拼接或改写'
               '其他企业的制度原文、条款表述或通用制度模板，不得写“为规范公司应急物资储备管理”'
               '等模板化套话替换上述条文；资料未记载的职责与管理条款整项省略，'
               '不得用“使用后及时补充”“损坏或过期报废”“建立台账”等通用条文补充。',
        }
        if stage.number in stage_notes:
            lines.append(stage_notes[stage.number])
        parts.extend(lines)

    def legal_prompt_lines(self, audit):
        """阶段01「调查依据」的法规引用规则（其他阶段不使用法规库）。"""
        try:
            stage = int(audit.get('stage_number'))
        except (TypeError, ValueError):
            stage = None
        if stage not in (None, 1):
            return None
        if audit.get('has_legal_sources'):
            return [
                '本章所有小节凡出现法律、法规、规章和标准名称，'
                '均须逐条取自（法律法规标准库）片段，并在名称所在正文处标注该片段的[KB编号]；'
                '名称不得改写或缩写，不得用案例库编号充当法规依据，也不得只写名称不标编号。',
                '「调查依据」涉及的法律、法规、规章和标准名称须逐条取自（法律法规标准库）片段，'
                '按片段载明的名称原文表述，并在名称处标注该片段的[KB编号]；'
                '不得从案例库片段、前序章节或示例中抄录或改写法规名称、文号、日期，'
                '不预置固定的法规清单。',
            ]
        return [
            '法律法规标准库本次无命中：本章不得出现任何具体法规、规章或标准名称，'
            '不得编造法规名称、文号或施行日期；「调查依据」改用'
            '“国家有关法律法规及预案管理规定”等泛称。',
        ]

    def validate_chapter(self, text, stage, options, prepared, checked):
        body = str(text or '')
        if _PENDING_RE.search(body):
            return ('正文不得写“待核实”“待补充”等审核用语：资料未提供的直接留空、'
                    '省略整行或整表，不得以审核用语占位')
        if stage.number in (1, 2, 3, 6, 7) and _has_markdown_table(body):
            return f'第{stage.number}节不设表格，请删除 Markdown 表格及表题，改用正文表述'
        limit = PROSE_LIMITS.get(stage.number)
        if limit is not None:
            count = _prose_cjk_count(body)
            if count > limit:
                return (f'第{stage.number}节正文过于冗长（当前约{count}字，上限{limit}字）：'
                        '请只保留有事实或来源依据的结论性短句，删除通用职责、原则性套话、'
                        '重复表述和过渡铺陈')
        view = getattr(options, 'fact_view', None)
        view = view if isinstance(view, dict) else {}
        tables = _markdown_tables(body)
        if stage.number == 1:
            return self._validate_stage1(body, view)
        if stage.number == 2:
            return self._validate_stage2(body, view)
        if stage.number == 3:
            return self._validate_stage3(body, view)
        if stage.number == 4:
            return self._validate_stage4(body, tables, view)
        if stage.number == 5:
            return self._validate_stage5(body, tables, view, options)
        if stage.number == 6:
            return self._validate_stage6(body, options)
        if stage.number == 7:
            return self._validate_stage7(body, view, options)
        return None

    # ---- stage-specific validators -------------------------------------

    @staticmethod
    def _validate_stage1(body, view):
        corpus = _corpus(view)
        for term in ('现场核查', '人员访谈'):
            if term in body and not _contains(corpus, term):
                return ('第1节不得写资料未记载的调查方式（如现场核查、人员访谈）；'
                        '资料未记载时省略调查方式表述')
        return None

    @staticmethod
    def _validate_stage2(body, view):
        corpus = _corpus(view)
        issue = _unsupported_claim_issue(
            body, corpus,
            ((_DRILL_CLAIM, _DRILL_SUPPORT, '已开展演练的情景或评估总结'),), '第2节')
        if issue:
            return issue
        if not _has_collection(view, 'drills'):
            for form in _UNRECORDED_CAMPAIGN_FORMS:
                if form in body and not _contains(corpus, form):
                    return (f'第2节不得写资料未记载的宣传或演练具体形式（如“{form}”）；'
                            '资料未记载时只用一句原则性表述或省略')
        for term in _UNRECORDED_STRUCTURES:
            if term in body and not _contains(corpus, term):
                return (f'第2节出现资料未记载的「{term}」；'
                        '资料未记载该预案组成时不得展开，直接省略')
        return None

    def _validate_stage3(self, body, view):
        for term in _MINING_TERMS:
            if term in body:
                return (f'第3节不得套用参考稿或采矿等其他行业表述（如“{term}”），'
                        '请按本企业行业和工艺特点改写')
        resources = _records(view, 'resources')
        for record in resources:
            name = _text(record.get('name'))
            if not name:
                continue
            quantity = _decimal(record.get('quantity'))
            if quantity is not None and quantity <= 0:
                continue
            pattern = (r'(?:未配备|未配置|未设置|没有配备|未采购|缺乏|缺少)'
                       r'[^，。；;\n]{0,16}' + re.escape(name))
            if re.search(pattern, body):
                return (f'第3节所述问题与事实矛盾：资料记载已配备「{name}」，'
                        '不得写成未配备或缺少')
        if _has_collection(view, 'drills') and re.search(
                r'(?:尚未|未|没有)(?:开展|组织|进行)[^。；;\n]{0,10}(?:应急)?演练', body):
            return '第3节所述问题与事实矛盾：资料记载已开展应急演练，不得写成未开展演练'
        return _unsupported_claim_issue(
            body, _corpus(view), _STAGE3_UNSUPPORTED, '第3节')

    def _validate_stage4(self, body, tables, view):
        issue = self._leader_wording_issue(body)
        if issue:
            return issue
        corpus = _corpus(view)
        for term in _UNRECORDED_STRUCTURES:
            if term in body and not _contains(corpus, term):
                return (f'第4节出现资料未记载的「{term}」；资料未记载该机构或方案时省略，'
                        '不得用通用职责填充')
        resource_rows, issue = self._resource_table_issue(tables, view)
        if issue:
            return issue
        support_units, issue = self._support_unit_issue(tables, view)
        if issue:
            return issue
        pairs = _survey_report_pairs(tables)
        if pairs:
            selected = []
            related = []
            for label, value in pairs:
                joined = f'{label}：{value}'
                if re.search(r'匹配|满足', joined) and re.search(
                        r'结论|匹配|满足|分析', joined):
                    related.append(joined)
            if related:
                combined = '\n'.join(related)
                selected = _selected_options(combined)
                if not selected:
                    for label, value in pairs:
                        token = _normalize_option_token(value)
                        if token:
                            selected.append(token)
                    selected = list(dict.fromkeys(selected))
                if len(selected) > 1:
                    return ('表4.4-2 资源储备与应急需求匹配的分析结论只能勾选一项，'
                            f'当前出现：{"、".join(selected)}')
                if not selected:
                    return ('表4.4-2 资源储备与应急需求匹配的分析结论须在'
                            '“完全满足／满足／基本满足／不能满足”四项中勾选一项')
            issue = self._variety_count_issue(pairs, resource_rows)
            if issue:
                return issue
            issue = self._support_count_issue(pairs, support_units)
            if issue:
                return issue
            issue = self._survey_record_issue(pairs, view)
            if issue:
                return issue
        issue = self._people_table_issue(tables, view)
        if issue:
            return issue
        return None

    def _validate_stage5(self, body, tables, view, options):
        standard_issue = _standard_citation_issue(body, _corpus(view))
        if standard_issue:
            return standard_issue
        if REFERENCE_CONTACT_TITLE in body:
            return ('表5.2-1 表题须沿用预案原表题“当地突发环境事件应急救援力量联系方式一览表”，'
                    '不得写成参考稿的“应急救援有关单位联系方式一览表”')
        reuse_titles = []
        for item in getattr(options, 'reuse_items', None) or []:
            if not isinstance(item, dict) or item.get('item_type') != 'table':
                continue
            if item.get('role', 'owner') == 'reference':
                continue
            title = _text(item.get('title'))
            if title:
                reuse_titles.append(title)
        reuse_contact = []
        for title in reuse_titles:
            if (CONTACT_TITLE in re.sub(r'\s+', '', title)
                    or '应急救援力量' in title or '外部单位联系方式' in title or '应急联络' in title):
                reuse_contact.append(title)
        expected_title = next(
            (title for title in reuse_contact if CONTACT_TITLE in re.sub(r'\s+', '', title)),
            reuse_contact[0] if reuse_contact else CONTACT_TITLE)
        expected_placeholder = f'【复用表：{expected_title}】（占位）'
        compact_body = re.sub(r'\s+', '', body)
        placeholder_present = (expected_placeholder in body or re.sub(
            r'\s+', '', expected_placeholder) in compact_body)
        compact_title = re.sub(r'\s+', '', expected_title)
        caption_present = any(
            compact_title in re.sub(r'\s+', '', line) and '【复用表' not in line
            for line in body.splitlines())
        if reuse_contact:
            if not placeholder_present or not caption_present:
                return ('表5.2-1 须使用复用表占位：先写表题“表5.2-1 '
                        '当地突发环境事件应急救援力量联系方式一览表〔表题〕”，'
                        f'并在下一行独占输出“{expected_placeholder}”，不得手写表体')
            if self._table_after_contact_caption(body, expected_title):
                return ('表5.2-1 已使用复用表占位，不得另写 Markdown 表体；'
                        '请删除占位后的表格行，只保留表题和复用表占位')
        else:
            roster = view.get('external_contact_roster') or []
            if placeholder_present or '【复用表' in body:
                return ('本次资料未冻结联络表复用表，不得输出复用表占位；'
                        '资料包给出联络清单时按清单原样列出表5.2-1，否则省略该表')
            if roster:
                issue = self._contact_roster_table_issue(tables, roster)
                if issue:
                    return issue
        return self._neighbor_equipment_issue(body, tables, view)

    def _validate_stage6(self, body, options):
        view = getattr(options, 'fact_view', None)
        view = view if isinstance(view, dict) else {}
        unsupported = _unsupported_claim_issue(
            body, _corpus(view), _STAGE6_UNSUPPORTED, '第6节')
        if unsupported:
            return unsupported
        selected = _selected_options(body)
        if len(selected) > 1:
            return ('第6节资源储备与应急需求匹配结论前后矛盾（出现：'
                    f'{"、".join(selected)}），须与表4.4-2勾选的结论一致')
        prior = _prior_text(options)
        if prior:
            prior_selected = _selected_options(prior)
            if len(prior_selected) == 1:
                if not selected:
                    return ('第6节须写明与表4.4-2一致的资源储备与应急需求匹配结论'
                            f'（{prior_selected[0]}）')
                if prior_selected[0] not in selected:
                    return ('第6节资源储备与应急需求匹配结论'
                            f'（{selected[0]}）须与表4.4-2勾选的结论'
                            f'（{prior_selected[0]}）一致')
        return None

    def _validate_stage7(self, body, view=None, options=None):
        copy_issue = _kb_copy_issue(body, view, options)
        if copy_issue:
            return copy_issue
        generic_issue = _stage7_generic_issue(body, view)
        if generic_issue:
            return generic_issue
        required_issue = _stage7_required_clause_issue(body)
        if required_issue:
            return required_issue
        for line in body.splitlines():
            raw = line.strip()
            if not raw:
                continue
            if '〔节标题〕' in raw or '〔小节标题〕' in raw:
                return None
            tagged = bool(re.match(r'^#{1,6}\s', raw)) or '〔章标题〕' in raw
            plain = re.sub(r'^#{1,6}\s*', '', raw)
            plain = re.sub(r'〔[^〕]*〕', '', plain).strip()
            if (re.match(r'^第[一二三四五六七八九十\d]+章', plain)
                    or (tagged and re.match(r'^\d+[\s、.．]', plain))):
                return ('附件标题固定为“附件 应急物资维护更新管理制度”，不写“第X章”或章号；'
                        '请改写标题为无编号的附件标题')
            return None
        return None

    # ---- helpers --------------------------------------------------------

    @staticmethod
    def _leader_wording_issue(body):
        patterns = (
            r'(?:应急)?(?:领导小组|指挥部|指挥中心|领导机构|应急指挥)\s*(?:总|副)?组长',
            r'(?:^|[|｜\s：:，。；;])(?:总?组长|副组长)(?=[|｜\s：:，。；;]|由|担|任|$)',
        )
        for pattern in patterns:
            if re.search(pattern, body, re.M):
                return ('第4节指挥机构称谓须统一为“总指挥/副总指挥”，'
                        '不得残留“组长/副组长”等模板措辞')
        return None

    @staticmethod
    def _resource_table_issue(tables, view):
        resources = _records(view, 'resources')
        names = {}
        quantities: dict[str, set[str]] = {}
        for record in resources:
            name = _text(record.get('name'))
            key = _name_key(name)
            if not key:
                continue
            names[key] = name
            quantity = _text(record.get('quantity'))
            if quantity:
                quantities.setdefault(key, set()).add(quantity)
        digest_quantities: set[Decimal] = set()
        for row in _digest_rows(view):
            path = _text(row.get('path'))
            value = _text(row.get('value'))
            if path == 'resources.name':
                key = _name_key(value)
                if key and key not in names:
                    names[key] = value
            elif path == 'resources.quantity':
                number = _decimal(value)
                if number is not None:
                    digest_quantities.add(number)
        row_count = 0
        for table in tables:
            if not _is_resource_table(table['header']):
                continue
            name_idx = _column(table['header'], '名称', exclude=('单位', '品牌', '型号', '功能'))
            if name_idx is None:
                name_idx = _column(table['header'], '物资名称', '器材名称')
            qty_idx = _column(table['header'], '储备量', '数量')
            for cells in table['rows']:
                name = _cell(cells, name_idx)
                if not _substantive(name):
                    continue
                row_count += 1
                key = _name_key(name)
                if key not in names:
                    return row_count, (
                        f'表4.4-1 环境应急资源信息中的物资「{name}」未见于当前任务应急资源事实，'
                        '不得编造物资；请只保留事实中存在的物资行')
                if qty_idx is not None:
                    qty = _cell(cells, qty_idx)
                    if _substantive(qty):
                        expected = quantities.get(key) or set()
                        expected_values = {_decimal(item) for item in expected
                                           if _decimal(item) is not None}
                        shown = '、'.join(sorted(expected))
                        if not expected_values and digest_quantities:
                            expected_values = set(digest_quantities)
                            shown = '、'.join(sorted(str(item) for item in digest_quantities))
                        actual = _decimal(qty)
                        if expected_values and (actual is None or actual not in expected_values):
                            return row_count, (
                                f'表4.4-1 物资「{name}」的储备量「{qty}」与当前任务应急资源事实'
                                f'不一致（事实为{shown}），不得改动数量')
        return row_count, None

    @staticmethod
    def _support_unit_issue(tables, view):
        allowed = {_name_key(record.get('name'))
                   for record in _records(view, 'external_contacts')
                   if _text(record.get('name'))}
        for unit in view.get('external_contact_roster') or []:
            if isinstance(unit, dict) and _text(unit.get('name')):
                allowed.add(_name_key(unit.get('name')))
        corpus = _corpus(view)
        count = 0
        for table in tables:
            if not _is_support_table(table['header']):
                continue
            name_idx = _column(table['header'], '单位名称')
            for cells in table['rows']:
                name = _cell(cells, name_idx)
                if not _substantive(name):
                    continue
                count += 1
                key = _name_key(name)
                if key not in allowed and name not in corpus:
                    return count, (
                        f'表4.4-1 环境应急支持单位「{name}」未见于当前任务外部单位事实或来源资料，'
                        '不得编造支持单位')
        return count, None

    @staticmethod
    def _variety_count_issue(pairs, resource_rows):
        for label, value in pairs:
            if '品种数' in label or '品种数量' in label or (
                    '资源品种' in label and '数' in label):
                match = re.search(r'\d+', value)
                if not match:
                    continue
                actual = int(match.group(0))
                if actual != resource_rows:
                    return ('表4.4-2 资源品种数（%d）须等于表4.4-1“环境应急资源信息”的物资行数（%d）'
                            % (actual, resource_rows))
        return None

    @staticmethod
    def _support_count_issue(pairs, support_units):
        for label, value in pairs:
            if '支持单位' not in label:
                continue
            if not any(key in label for key in ('家数', '数量', '及家数')):
                continue
            match = re.search(r'\d+', value)
            if match:
                actual = int(match.group(0))
            elif re.search(r'无|没有|不存在', value):
                actual = 0
            else:
                continue
            if actual != support_units:
                return ('表4.4-2 外部环境应急支持单位家数（%d）须与表4.4-1'
                        '“环境应急支持单位信息”的单位数（%d）一致'
                        % (actual, support_units))
        return None

    @staticmethod
    def _survey_record_issue(pairs, view):
        corpus = _corpus(view)
        corpus_digits = _digits(corpus)
        for label, value in pairs:
            value = _text(value)
            if not _substantive(value):
                continue
            subitems = [part.strip() for part in re.split(r'[；;]', value) if part.strip()]
            for part in subitems:
                match = re.match(r'^([^：:]{2,24})[：:]\s*(.*)$', part)
                if match and not match.group(2).strip('—-–/／ '):
                    return (f'表4.4-2“{label}”存在空标签“{match.group(1)}：”；'
                            '资料未记载的子项直接省略，不得保留空标签')
            if (any(key in label for key in ('调查开始时间', '调查结束时间', '调查时间', '调查日期'))
                    or ('调查概述' in label and _dates(value))):
                if not _date_supported_any(value, corpus):
                    return (f'表4.4-2“{label}”所填时间“{value}”未见于当前任务事实或来源资料；'
                            '资料未提供时应留空或省略该行')
                if any(key in label for key in ('调查开始时间', '调查结束时间', '调查时间', '调查日期')):
                    continue
            if any(key in label for key in ('负责人', '联系人', '审核人', '管理人')):
                for digits in _phone_digits(value):
                    if digits and digits not in corpus_digits:
                        return (f'表4.4-2“{label}”联系电话“{value}”未见于当前任务事实或'
                                '来源资料；资料未提供时应留空或省略该行')
                name_part = re.sub(r'\d[\d\-－—\s]{3,}\d', '', value)
                for token in re.findall(r'[\u4e00-\u9fff·]{2,}', name_part):
                    if token in _GENERIC_PERSON_WORDS:
                        continue
                    if any(word in token for word in ('部', '组', '科', '室', '公司', '中心',
                                                      '负责', '联系', '管理', '审核', '质量',
                                                      '调查', '应急', '安全', '环保', '人员')):
                        continue
                    if token not in corpus:
                        return (f'表4.4-2“{label}”所填“{token}”未见于当前任务事实或来源资料；'
                                '资料未提供时应留空或省略该行')
            for named in re.findall(
                    r'(?:调查负责人|调查联系人|质量管理人员|质量负责人|审核人|联系人)'
                    r'\s*[：:为是]\s*([\u4e00-\u9fff·]{2,6})', value):
                if named in _GENERIC_PERSON_WORDS:
                    continue
                if any(word in named for word in ('部', '组', '科', '室', '公司', '中心',
                                                  '负责', '联系', '管理', '审核', '质量',
                                                  '调查', '应急', '安全', '环保', '人员')):
                    continue
                if named not in corpus:
                    return (f'表4.4-2“{label}”所填“{named}”未见于当前任务事实或来源资料；'
                            '资料未提供时应留空或省略该行')
        return None

    @staticmethod
    def _people_table_issue(tables, view):
        people = _records(view, 'emergency_people')
        names = {_name_key(record.get('name')) for record in people if _text(record.get('name'))}
        for entity in view.get('entities') or []:
            if (isinstance(entity, dict) and entity.get('entity_type') == 'emergency_people'
                    and _text(entity.get('name'))):
                names.add(_name_key(entity.get('name')))
        allowed_phones = set()
        for record in people:
            for key in ('mobile_phone', 'office_phone', 'phone'):
                allowed_phones.update(_phone_digits(record.get(key)))
        allowed_phones.update(_phone_digits(_company_values(view).get('emergency_phone')))
        for table in tables:
            header = table['header']
            if not _is_people_table(header):
                continue
            name_idx = _column(header, '姓名')
            phone_idx = _column(header, '电话', '联系方式')
            for cells in table['rows']:
                name = _cell(cells, name_idx)
                phone = _cell(cells, phone_idx)
                has_name, has_phone = _substantive(name), _substantive(phone)
                if not has_name and not has_phone:
                    return ('表4.3-1 企业指挥部成员一览表不得只保留职务、组别骨架：'
                            '姓名、电话未记录的行应省略；没有任何人员事实时整表连同表题省略')
                if not has_name:
                    return ('表4.3-1 企业指挥部成员一览表存在缺少姓名的行；'
                            '姓名、电话未记录的行应省略')
                if _name_key(name) not in names:
                    return (f'表4.3-1 成员「{name}」未见于当前任务应急人员事实，'
                            '不得把项目联系人或其他人员写入指挥部成员表')
                if not has_phone:
                    return (f'表4.3-1 成员「{name}」缺少联系电话；'
                            '姓名、电话未记录的行应省略')
                parts = _phone_digits(phone)
                if (not allowed_phones or not any(part in allowed_phones for part in parts)):
                    if not _source_has_name_phone(view, name, parts):
                        return (f'表4.3-1 成员「{name}」的电话「{phone}」未见于当前任务'
                                '应急人员事实或来源资料，不得编造联系方式')
        return None

    @staticmethod
    def _table_after_contact_caption(body, title=CONTACT_TITLE) -> bool:
        lines = body.splitlines()
        compact_title = re.sub(r'\s+', '', title)
        for index, line in enumerate(lines):
            if compact_title not in re.sub(r'\s+', '', line) or line.lstrip().startswith('|'):
                continue
            for probe in range(index + 1, min(len(lines), index + 7)):
                stripped = lines[probe].strip()
                if not stripped:
                    continue
                if stripped.startswith('|'):
                    return True
                if '【复用表' in stripped:
                    continue
                break
        return False

    @staticmethod
    def _contact_roster_table_issue(tables, roster):
        units = {}
        for unit in roster:
            if not isinstance(unit, dict) or not _text(unit.get('name')):
                continue
            units[_name_key(unit.get('name'))] = unit
        universal_names = {'公安报警', '消防救援', '医疗急救'}
        universal_phones = {'110', '119', '120'}
        found = False
        for table in tables:
            if not _is_contact_table(table['header']):
                continue
            found = True
            name_idx = _column(table['header'], '单位名称')
            phone_idx = _column(table['header'], '联系方式', '电话')
            for cells in table['rows']:
                name = _cell(cells, name_idx)
                if not _substantive(name):
                    continue
                key = _name_key(name)
                phone = _cell(cells, phone_idx)
                if key in universal_names or _digits(phone) in universal_phones:
                    continue
                if key not in units:
                    return (f'表5.2-1 单位「{name}」不在资料包联络清单中，不得编造或补造清单外单位；'
                            '请按清单原样列出单位名称和联系方式')
                expected = _phone_digits(units[key].get('phone'))
                actual = _phone_digits(phone)
                if expected and not set(expected) & set(actual):
                    return (f'表5.2-1 单位「{name}」的联系方式「{phone}」与联络清单不一致；'
                            '名称和电话不得改写、合并、拆分或补造')
        if not found:
            return ('第5节应按资料包联络清单输出表5.2-1（序号｜单位名称｜联系方式），'
                    '表题为“当地突发环境事件应急救援力量联系方式一览表”，不得省略或手写清单外内容')
        return None

    @staticmethod
    def _neighbor_equipment_issue(body, tables, view):
        corpus = _corpus(view)
        found = False
        for table in tables:
            if not _is_neighbor_equipment_table(table['header']):
                continue
            found = True
            name_idx = _column(table['header'], '器材名称')
            if name_idx is None:
                name_idx = _column(table['header'], '名称', exclude=('序号',))
            data_rows = [cells for cells in table['rows']
                         if _substantive(_cell(cells, name_idx))]
            if not data_rows:
                return ('表5.1-1 邻厂应急救援器材一览表没有器材行时应整表连同表题和正文引用一并省略')
            for cells in data_rows:
                name = _cell(cells, name_idx)
                if name not in corpus:
                    return (f'表5.1-1 邻厂应急救援器材「{name}」未见于当前任务资料，不得编造；'
                            '资料没有邻厂器材记录时整表连同表题和正文引用一并省略')
        if not found and ('邻厂应急救援器材一览表' in body or '表5.1-1' in body):
            return ('表5.1-1 邻厂应急救援器材一览表缺少器材行或资料依据时应整表连同表题'
                    '和正文引用一并省略，不得只写表题或引用')
        return None
