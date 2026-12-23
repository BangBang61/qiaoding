"""Mandatory scoped retrieval and explicit, locally resolvable chapter citations."""
import hashlib
import json
import re
from dataclasses import dataclass, field
from app.generation.weknora_client import WeKnoraError
from app.generation.legal_regions import province_regulation_issue


# 第一章法律法规标准库的专用检索词。法规库通常是一份法规/标准清单，
# 用这些词句才能把整份清单的主片段检索出来。
LEGAL_QUERY_SUFFIX = '编制依据 法律法规 部门规章 地方性法规 技术标准 标准规范 名录'
# 法规库按“法律/规章/标准”拆成多份后，通用法规检索词会被地方性法规和规范性文件
# 占满，国家标准/行业标准可能进不了前 10 条。这里再做一次标准专用检索并合并。
LEGAL_STANDARDS_QUERY_SUFFIX = '国家标准 行业标准 技术标准 标准规范 标准编号 GB HJ DB 名录'
LEGAL_MATCH_COUNT = 10
# 国家标准按“一个标准一个文件”上传后，用较大的 match_count 把全部标准
# 文件都取回来，避免只看到前几条。
LEGAL_STANDARDS_MATCH_COUNT = 40
MAX_CASE_HITS = 6
# 法规库整份清单会被切成多块，地方性法规通常排在靠后的块里。上限必须与
# 两次法规检索（通用 + 标准）的入选数量对齐，否则标准片段会被静默丢弃。
MAX_LEGAL_HITS = 50
# 案例库片段保持 3500 字，避免提示词被案例正文占满；法规库片段往往是一整份
# 法规/标准清单，3500 字会截掉后半段标准（如 HJ 941），因此单独放宽。
CASE_CONTENT_LIMIT = 3500
LEGAL_CONTENT_LIMIT = 30000
# 案例报告里的固定表号（表7.1-1、表3.2-1）会诱导模型照抄；送模型前统一
# 脱敏为表X-Y占位。只处理案例片段，法规/标准片段里的“表1/表2”不受影响。
_CASE_TABLE_NUMBER = re.compile(r'表\s*\d+(?:\s*[.．]\s*\d+)*\s*[-－—]\s*\d+')

# 第一章正文中法规/标准名称的识别。法规名称通常用《》括起，技术标准也可能
# 只以编号出现；两类都必须能追溯到（法律法规标准库）片段。
_LEGAL_SUFFIXES = ('法典', '法', '条例', '办法', '规定', '细则', '规则', '准则',
                   '标准', '规范', '导则', '指南', '名录', '目录', '方法', '通知',
                   '意见', '决定', '决议')
_STANDARD_CODE_RE = re.compile(
    r'(?:GB|GB/T|GBZ|HJ|HJ/T|AQ|AQ/T|DL|SL|CJJ|CJ/T|JB|YS|TSG)'
    r'\s*\d+(?:\.\d+)?(?:\s*[-—–]\s*\d{4})?')
_LAW_WITHOUT_TITLE_RE = re.compile('中华人民共和国[\\u4e00-\\u9fff]{2,30}法')
_SECTION_RE = re.compile(r'^(?:〔(?:章标题|节标题|小节标题)〕|#{1,6}\s+\S)')
# 应急预案 1.2、风险评估 2.2：正文可能由共用产物逐字注入，溯源校验已在小节构建时完成。
_BASIS_SECTION_RE = re.compile(r'^\d+\.2\s*编制依据')
_BASIS_SUBSECTION_RE = re.compile(r'^\d+\.2\.\d+\s*')


def _norm_for_match(text):
    """法规名称与片段比对前归一化：忽略书名号、空白、全半角括号和破折号差异。"""
    text = str(text or '').replace('\\', '')
    text = (text.replace('（', '(').replace('）', ')')
                .replace('《', '').replace('》', '')
                .replace('—', '-').replace('–', '-').replace('－', '-'))
    return re.sub(r'\s+', '', text)


def _is_legal_name(name):
    base = re.sub(r'[（(][^（()）]*[)）]\s*$', '', name).strip()
    return base.endswith(_LEGAL_SUFFIXES)


def legal_names(text):
    """提取正文中的法律、法规、规章和标准名称（含未加书名号的标准编号）。"""
    names = [match.group(1).strip() for match in re.finditer(r'《([^《》]{1,80})》', text)
             if _is_legal_name(match.group(1).strip())]
    rest = re.sub(r'《[^《》]{1,80}》', '', text)
    names.extend(match.group(0) for match in _STANDARD_CODE_RE.finditer(rest))
    names.extend(match.group(0) for match in _LAW_WITHOUT_TITLE_RE.finditer(rest))
    return list(dict.fromkeys(names))


# ---------------------------------------------------------------------------
# 编制依据版本目录
#
# 编制依据（应急预案 1.2 / 风险评估 2.2）是从法规库生成并校验过的任务级清单。
# 正文其他章节以它为唯一“名称 + 版本”白名单：
# - 清单内名称、标准编号、年份必须逐字一致；
# - 旧版本编号（如 GB 3095-2012）在生成后按清单自动对齐；
# - 清单外名称由校验退回重写。
# ---------------------------------------------------------------------------

_TITLE_RE = re.compile(r'《([^《》]{1,120})》')
_TITLE_VERSION_RE = re.compile(r'[（(]\s*(\d{4})\s*年版\s*[）)]')
# 版本对齐只处理带年份的标准编号，避免把设备型号等普通字母数字误判为标准。
_STANDARD_CODE_VERSION_RE = re.compile(
    r'(?<![A-Za-z0-9])(?:GB|GB/T|GBZ|HJ|HJ/T|AQ|AQ/T|DL|SL|CJJ|CJ/T|JB|YS|TSG'
    r'|DB\d{2}(?:/T)?(?:\s*/\s*)?)\s*\d+(?:\.\d+)*(?:\s*[-—–]\s*\d{4})')
_CODE_YEAR_RE = re.compile(r'-(\d{4})$')


def _norm_code(value):
    text = str(value or '').upper()
    text = text.replace('—', '-').replace('–', '-').replace('－', '-')
    return re.sub(r'\s+', '', text)


def _code_prefix(value):
    return _CODE_YEAR_RE.sub('', _norm_code(value))


def _code_year(value):
    match = _CODE_YEAR_RE.search(_norm_code(value))
    return match.group(1) if match else ''


def _base_title(title):
    """去掉标题里的“（2025年版）”，只保留法规/标准名称本体。"""
    return _TITLE_VERSION_RE.sub('', str(title or '')).strip()


def _title_key(title):
    """标题匹配键：忽略空白、书名号和常见全半角标点差异。"""
    return re.sub(r'[、，,。.：:；;！!？?]', '', _norm_for_match(title))


def _title_year(title):
    match = _TITLE_VERSION_RE.search(str(title or ''))
    return match.group(1) if match else ''


@dataclass(frozen=True)
class LegalCatalogEntry:
    item: str
    title: str
    base_title: str
    title_key: str
    code: str = ''
    code_key: str = ''
    code_prefix: str = ''
    title_year: str = ''

    @property
    def version_year(self):
        return _code_year(self.code) or self.title_year


def _prefer_entry(left, right):
    """同名条目保留年份更新的一条；无年份时优先带标准编号的条目。"""
    if left is None:
        return right
    left_key = (left.version_year or '0000', bool(left.code))
    right_key = (right.version_year or '0000', bool(right.code))
    return right if right_key > left_key else left


@dataclass
class LegalCatalog:
    """编制依据清单的版本索引，供正文校验与自动对齐使用。"""

    entries: list[LegalCatalogEntry] = field(default_factory=list)
    items: list[str] = field(default_factory=list)
    by_title: dict[str, LegalCatalogEntry] = field(default_factory=dict, init=False)
    by_code: dict[str, LegalCatalogEntry] = field(default_factory=dict, init=False)
    by_prefix: dict[str, LegalCatalogEntry] = field(default_factory=dict, init=False)

    def __post_init__(self):
        for entry in self.entries:
            self.by_title[entry.title_key] = _prefer_entry(
                self.by_title.get(entry.title_key), entry)
            if entry.code_key:
                self.by_code[entry.code_key] = _prefer_entry(
                    self.by_code.get(entry.code_key), entry)
            if entry.code_prefix:
                self.by_prefix[entry.code_prefix] = _prefer_entry(
                    self.by_prefix.get(entry.code_prefix), entry)

    @classmethod
    def from_items(cls, items, *, include_all_titles=False):
        entries = []
        for item in items or []:
            text = str(item or '').strip()
            if not text:
                continue
            match = _TITLE_RE.search(text)
            if not match:
                continue
            title = match.group(1).strip()
            base_title = _base_title(title)
            code_match = _STANDARD_CODE_VERSION_RE.search(text)
            # 标准标题不一定以“标准/规范”结尾（如“职业接触限值 第1部分…”），
            # 有标准编号就纳入目录；没有编号时才按法规名称后缀过滤。
            # 全量法规库目录（include_all_titles）还要保留政府预案等非“法/条例”
            # 结尾的规范性文件，因此跳过该过滤。
            if (not include_all_titles and not _is_legal_name(base_title)
                    and not code_match):
                continue
            code = code_match.group(0).strip() if code_match else ''
            entries.append(LegalCatalogEntry(
                item=text, title=title, base_title=base_title,
                title_key=_title_key(base_title),
                code=code, code_key=_norm_code(code),
                code_prefix=_code_prefix(code), title_year=_title_year(title)))
        return cls(entries=entries, items=[str(item).strip()
                                           for item in (items or []) if str(item).strip()])

    def _tail_segment(self, text, start):
        """取标题后紧跟的括号段（含括号）；没有括号时只看标题后的短片段。"""
        tail = str(text or '')[start:start + 80]
        paren = re.match(r'\s*[（(][^）)]{0,80}[）)]', tail)
        if paren:
            return start + paren.start(), paren.group(0)
        return start, tail[:20]

    def issue(self, text):
        """返回正文与编制依据清单不一致的问题；一致时返回 None。"""
        problems = []
        seen = set()

        def add(message):
            if message not in seen:
                seen.add(message)
                problems.append(message)

        title_spans = []
        claimed_codes = set()
        for match in _TITLE_RE.finditer(text):
            title_spans.append((match.start(), match.end()))
            title = match.group(1).strip()
            base_title = _base_title(title)
            entry = self.by_title.get(_title_key(base_title))
            if entry is None:
                # 企业自己的预案等非法律名称不当作法规引用；政府预案只要在
                # 法规库目录里就会命中 entry，不会被误拦。
                if not _is_legal_name(base_title):
                    continue
                add(f'《{base_title}》不在编制依据清单内')
                continue
            body_year = _title_year(title)
            if body_year and entry.title_year and body_year != entry.title_year:
                add(f'《{base_title}》为 {body_year} 年版，编制依据清单为 '
                    f'{entry.title_year} 年版')
            offset, segment = self._tail_segment(text, match.end())
            code_match = _STANDARD_CODE_VERSION_RE.search(segment)
            if (code_match and entry.code
                    and _code_prefix(code_match.group(0)) == entry.code_prefix):
                claimed_codes.add((offset + code_match.start(), offset + code_match.end()))
                code = code_match.group(0).strip()
                if _norm_code(code) != entry.code_key:
                    add(f'《{base_title}》标准编号 {code} 与编制依据 {entry.code} 不一致')
            tail_year = _TITLE_VERSION_RE.search(segment)
            if tail_year and entry.title_year and tail_year.group(1) != entry.title_year:
                add(f'《{base_title}》标注为 {tail_year.group(1)} 年版，编制依据清单为 '
                    f'{entry.title_year} 年版')

        for match in _STANDARD_CODE_VERSION_RE.finditer(text):
            if any(start <= match.start() < end for start, end in title_spans):
                continue
            if (match.start(), match.end()) in claimed_codes:
                continue
            code = match.group(0).strip()
            entry = self.by_prefix.get(_code_prefix(code))
            if entry is None:
                add(f'标准编号 {code} 不在编制依据清单内')
            elif entry.code and _norm_code(code) != entry.code_key:
                add(f'标准编号 {code} 与编制依据 {entry.code} 不一致')

        if not problems:
            return None
        detail = '；'.join(problems[:8])
        more = '等' if len(problems) > 8 else ''
        return (detail + more + '。正文只能使用编制依据清单中的法律法规和标准名称、编号及年份；'
                '清单外名称请删除，或改为“国家有关法律法规”“相关标准”等泛称')

    def align(self, text):
        """把正文中的旧标准编号/年份替换为编制依据清单中的版本。

        只替换“同一标准编号前缀”下的版本号，以及标题自带的“（YYYY年版）”。
        不认识的标题、编号保持原样，交给 :meth:`issue` 退回重写。
        """
        original = str(text or '')
        replacements = []  # (start, end, new, old, title)
        title_spans = []
        for match in _TITLE_RE.finditer(original):
            title_spans.append((match.start(), match.end()))
            title = match.group(1).strip()
            base_title = _base_title(title)
            entry = self.by_title.get(_title_key(base_title))
            if entry is None:
                continue
            year_match = _TITLE_VERSION_RE.search(title)
            if year_match and entry.title_year and year_match.group(1) != entry.title_year:
                replacements.append((
                    match.start(1) + year_match.start(1),
                    match.start(1) + year_match.end(1),
                    entry.title_year, year_match.group(1), base_title))
            offset, segment = self._tail_segment(original, match.end())
            code_match = _STANDARD_CODE_VERSION_RE.search(segment)
            if (code_match and entry.code
                    and _code_prefix(code_match.group(0)) == entry.code_prefix):
                old = code_match.group(0).strip()
                if _norm_code(old) != entry.code_key:
                    replacements.append((
                        offset + code_match.start(), offset + code_match.end(),
                        entry.code, old, base_title))
            tail_year = _TITLE_VERSION_RE.search(segment)
            if tail_year and entry.title_year and tail_year.group(1) != entry.title_year:
                replacements.append((
                    offset + tail_year.start(1), offset + tail_year.end(1),
                    entry.title_year, tail_year.group(1), base_title))

        for match in _STANDARD_CODE_VERSION_RE.finditer(original):
            if any(start <= match.start() < end for start, end in title_spans):
                continue
            if any(start < match.end() and match.start() < end
                   for start, end, *_ in replacements):
                continue
            code = match.group(0).strip()
            entry = self.by_prefix.get(_code_prefix(code))
            if entry is None or not entry.code:
                continue
            if _norm_code(code) != entry.code_key:
                replacements.append((match.start(), match.end(), entry.code,
                                     code, entry.base_title))

        unique = {}
        for start, end, new, old, title in replacements:
            unique[(start, end)] = (new, old, title)
        if not unique:
            return original, []

        pieces, fixes = [], []
        cursor = 0
        for start, end in sorted(unique, key=lambda span: (span[0], span[1])):
            if start < cursor:
                continue
            new, old, title = unique[(start, end)]
            pieces.append(original[cursor:start])
            pieces.append(new)
            cursor = end
            fixes.append({'title': title, 'old': old, 'new': new})
        pieces.append(original[cursor:])
        return ''.join(pieces), fixes


def align_legal_versions(text, catalog):
    """无目录时原样返回，便于调用方统一处理。"""
    if catalog is None:
        return text, []
    return catalog.align(text)


def _sections(text):
    """按章/节/小节标题切段，返回（标题, 段落正文）；无标题时整章作为一段。

    标题下没有正文也要保留（例如 1.2 编制依据 后直接跟 1.2.1 小节标题），
    否则“共用编制依据”的整节豁免会被误判成两个独立的、缺少引用的普通小节。
    """
    sections, heading, lines = [], '第一章', []
    seen_heading = False
    for line in text.splitlines():
        if _SECTION_RE.match(line.strip()):
            if seen_heading or lines:
                sections.append((heading, '\n'.join(lines)))
            heading = re.sub(r'〔[^〕]*〕', '', line).strip('# \t') or line.strip()
            lines = []
            seen_heading = True
        else:
            lines.append(line)
    if seen_heading or lines:
        sections.append((heading, '\n'.join(lines)))
    return sections


def _legal_scope_label(audit):
    """法规校验提示的章节称谓：应急预案保持原有“第一章”表述，其他报告用“本章”。"""
    document_type = audit.get('document_type') or 'emergency_plan'
    return '第一章' if document_type == 'emergency_plan' else '本章'


def _legal_source_issue(body, audit):
    """配置了法规库的章节：凡出现法规/标准名称，必须取自并原位标注法规库片段。

    只检查显式配置了法规库的检索（应急预案第1章、风险评估第2章、编制说明第1/6节）。
    名称必须出现在该小节已引用的法规库片段正文中；案例库编号不能充作法规依据，
    未标注编号的法规名称同样视为编造。
    """
    if not audit.get('legal_knowledge_base_ids'):
        return None
    scope = _legal_scope_label(audit)
    province_issue = province_regulation_issue(body, audit.get('enterprise_province', ''))
    if province_issue:
        return province_issue
    hits = {hit.get('citation_id'): hit for hit in audit.get('hits') or []}
    legal = {cid: hit for cid, hit in hits.items()
             if hit.get('source_group') == 'legal'}
    sections = _sections(body)
    canonical = bool(audit.get('canonical_legal_basis'))
    all_names = legal_names(body)
    if canonical:
        excluded = set()
        for heading, section in sections:
            if _BASIS_SECTION_RE.match(heading) or _BASIS_SUBSECTION_RE.match(heading):
                excluded.update(legal_names(section))
        all_names = [name for name in all_names if name not in excluded]
    if not legal:
        if all_names:
            return (scope + '出现法规/标准名称（' + '、'.join(all_names[:5])
                    + ('等' if len(all_names) > 5 else '')
                    + '），但本次法律法规标准库无可用片段；不得编造名称、文号或日期，只能省略')
        return None
    problems = []
    in_basis = False
    for heading, section in sections:
        if canonical and _BASIS_SECTION_RE.match(heading):
            # 共用产物已在生成时逐条校验；注入后不重复要求本章检索编号。
            in_basis = True
            continue
        if in_basis:
            if _BASIS_SUBSECTION_RE.match(heading):
                continue
            in_basis = False
        names = legal_names(section)
        if not names:
            continue
        cited = list(dict.fromkeys(re.findall(r'\[(KB[^\]\s]+)\]', section)))
        cited_legal = [(cid, _norm_for_match(legal[cid].get('content')))
                       for cid in cited if cid in legal]
        label = f'「{heading}」' if heading else '本章'
        if not cited_legal:
            problems.append(label + '出现法规/标准名称（' + '、'.join(names[:3])
                            + ('等' if len(names) > 3 else '')
                            + '）但未在正文原位标注（法律法规标准库）的[KB编号]')
            continue
        missing = [name for name in names
                   if not any(_norm_for_match(name) in content for _, content in cited_legal)]
        if missing:
            problems.append(label + '的法规/标准名称未见于本章所引（法律法规标准库）片段：'
                            + '、'.join(missing[:5]) + ('等' if len(missing) > 5 else ''))
    if problems:
        return ('；'.join(problems)
                + '。法规/标准名称必须逐条取自（法律法规标准库）片段，并在正文原位标注该片段[KB编号]')
    return None


def _context_terms(enterprise_context):
    """Only task-relevant non-personal context is eligible for remote search."""
    context = enterprise_context or {}
    result = []
    for key in ('industry', 'materials', 'risk_types'):
        values = context.get(key, [])
        for value in values if isinstance(values, list) else [values]:
            term = value.get('name') if isinstance(value, dict) else value
            if isinstance(term, str) and term.strip():
                result.append(term.strip()[:100])
    return list(dict.fromkeys(result))


def _append_terms(query, extra_terms, context_terms):
    if extra_terms:
        query += ' ' + ' '.join(dict.fromkeys(extra_terms))
    if context_terms:
        query += ' ' + ' '.join(context_terms)[:800]
    return query


_DEPRECATED_LEGAL_TITLE = re.compile(r'已废止|禁止引用|不要上传')


def _legal_hit_allowed(hit):
    """过滤误上传的“已废止、禁止引用”文档，避免旧标准再次进入提示词。"""
    title = str(hit.get('knowledge_title') or hit.get('title') or '')
    if _DEPRECATED_LEGAL_TITLE.search(title):
        return False
    content = str(hit.get('content') or '')[:200]
    return '已废止、禁止引用清单' not in content


def _merge_legal_hits(*groups):
    merged, seen = [], set()
    for hits in groups:
        for hit in hits or []:
            if not _legal_hit_allowed(hit):
                continue
            fragment_id = hit.get('id', hit.get('chunk_id'))
            if fragment_id and fragment_id in seen:
                continue
            if fragment_id:
                seen.add(fragment_id)
            merged.append(hit)
    return merged


def retrieve(client, stage, label, kb_ids, *, enterprise_context=None, terms=(),
             legal_kb_ids=(), province=''):
    """检索本章资料；第一章把案例库和法律法规标准库分开检索后合并。

    ``kb_ids`` 为案例库（原文档写法来源），``legal_kb_ids`` 为第一章专用的
    法律法规标准库。两组各取自己的结果，避免案例库的 6 条命中把法规片段挤掉。
    法规检索词显式带上企业所在省份，否则省级地方性法规所在片段排序靠后，
    容易被后面的入选上限截掉。
    """
    extra_terms = [str(term).strip()[:40] for term in terms if str(term).strip()]
    context_terms = _context_terms(enterprise_context)
    province = str(province or (enterprise_context or {}).get('province') or '').strip()[:40]
    from app.document_types import get_spec
    spec = get_spec(stage.document_type)
    report_name, method = spec.retrieval_report_name, spec.retrieval_method
    query = _append_terms(f'{report_name} {stage.name} {label} 编制要求 {method} 依据',
                          extra_terms, context_terms)
    case_ids = list(dict.fromkeys(kb_ids))
    legal_ids = [kb for kb in dict.fromkeys(legal_kb_ids) if kb not in case_ids]
    legal_query = None
    legal_standards_query = None
    if legal_ids:
        province_term = f'{province} ' if province else ''
        legal_query = _append_terms(
            f'{report_name} {stage.name} {province_term}{LEGAL_QUERY_SUFFIX}',
            extra_terms, context_terms)
        # 标准专用检索：不再拼接企业物料长词，避免国家标准/行业标准被挤到后段。
        legal_standards_query = _append_terms(
            f'{report_name} {stage.name} {province_term}{LEGAL_STANDARDS_QUERY_SUFFIX}',
            extra_terms, [])
    audit = {'query': query, 'legal_query': legal_query,
             'legal_standards_query': legal_standards_query,
             'document_type': stage.document_type,
             'stage_number': stage.number, 'stage_name': stage.name,
             'knowledge_base_ids': list(dict.fromkeys((*case_ids, *legal_ids))),
             'case_knowledge_base_ids': case_ids,
             'legal_knowledge_base_ids': legal_ids,
             'status': 'not_configured', 'hits': []}
    audit['selected_fragment_ids'] = []
    def freeze():
        audit['snapshot_version'] = hashlib.sha256(json.dumps(audit, ensure_ascii=False, sort_keys=True,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        return audit
    if not case_ids and not legal_ids:
        return freeze()
    audit['status'] = 'failed'
    case_hits = client.search_knowledge(query, case_ids) if case_ids else []
    legal_general_hits = (
        client.search_knowledge(legal_query, legal_ids, match_count=LEGAL_MATCH_COUNT)
        if legal_ids else [])
    legal_standards_hits = (
        client.search_knowledge(legal_standards_query, legal_ids,
                                match_count=LEGAL_STANDARDS_MATCH_COUNT)
        if legal_ids else [])
    legal_hits = _merge_legal_hits(legal_general_hits, legal_standards_hits)
    audit['raw_results'] = case_hits
    audit['legal_raw_results'] = legal_hits
    audit['legal_standards_raw_results'] = legal_standards_hits
    audit['has_legal_sources'] = bool(legal_hits)
    if legal_ids:
        audit['legal_status'] = 'matched' if legal_hits else 'no_results'
    suffix = '-' + hashlib.sha256(label.encode()).hexdigest()[:8] if label else ''
    seen, combined = set(), []
    for group, hits, limit in (('case', case_hits, MAX_CASE_HITS),
                               ('legal', legal_hits, MAX_LEGAL_HITS)):
        for hit in hits[:limit]:
            fragment_id = hit.get('id', hit.get('chunk_id'))
            if fragment_id and fragment_id in seen:
                continue
            seen.add(fragment_id)
            combined.append((group, hit))
    for index, (group, hit) in enumerate(combined, 1):
        # Keep the complete remote result in the audit; bound only prompt content.
        fragment_id = hit.get('id', hit.get('chunk_id'))
        audit['hits'].append({**hit, 'citation_id': f'KB{stage.number:02d}{suffix}-{index:02d}',
                              'source_group': group,
                              'content_sha256': hashlib.sha256(str(hit.get('content', '')).encode()).hexdigest()})
        audit['selected_fragment_ids'].append(fragment_id)
    audit['status'] = 'matched' if audit['hits'] else 'no_results'
    return freeze()


def retrieval_prompt(audit):
    parts = ['\n【本章外部知识库检索】状态：' + audit['status'],
             '下列资料仅供通用要求和方法参考，其他企业名称、人员、物料、设施及数值不得作为本企业事实。',
             '采用的内容必须在对应正文处标注所给的[KB编号]；不得编造编号或沿用前章编号。',
             '来源列表由系统生成，不要自行输出参考文献或参考来源列表；仅列在来源列表不算正文引用。',
             '如所有命中均不适用，请在末尾单独一行写“〔参考资料未采用〕具体原因”，不要勉强引用。']
    parts.append('采用通用方法和表述也属于采用，必须原位标注编号；未采用说明不得声称已经采用或已经标注来源。')
    if audit.get('document_type') == 'resource_survey' and audit.get('stage_number') == 7:
        parts.append('第7节附件须将需求文档「制度条文（必须纳入）」所列制度条文逐条写入，按原文表述，不遗漏、不改写；'
                     '知识库片段仅作写作结构、方法和通用要求的参考，不得照抄或近似改写其中其他企业的制度条款、'
                     '职责分工、检查频次、机构名称或数量，不得把其他企业的制度条款改头换面写入本章；'
                     '不得从知识库片段（含其他企业调查报告附件）摘抄、拼接或改写制度条文；'
                     '上述必须纳入条文之外的内容，只依据本章提供的企业事实和来源资料归纳，资料未记载的职责与管理条款整项省略。')
    has_legal = bool(audit.get('legal_knowledge_base_ids'))
    risk_report = audit.get('document_type') == 'risk_assessment'
    if has_legal:
        parts.append('标记为（法律法规标准库）的片段专用于法律、法规、规章和标准的引用；'
                     '案例库片段只用于本章其他内容的表述参考，不得作为法规依据。')
        from app.generation.profiles import get_profile
        profile_lines = get_profile(audit.get('document_type') or 'emergency_plan'
                                    ).legal_prompt_lines(audit)
        if profile_lines is not None:
            parts.extend(profile_lines)
        else:
            parts.append('第一章所有小节（含 1.1「编制目的」）凡出现法律、法规、规章和标准名称，'
                         '均须逐条取自（法律法规标准库）片段，并在名称所在正文处标注该片段的[KB编号]；'
                         '名称不得改写或缩写，不得用案例库编号充当法规依据，也不得只写名称不标编号。')
            if audit.get('has_legal_sources'):
                parts.append('第一章 1.2「编制依据」必须逐条取自（法律法规标准库）片段，按'
                             '“序号）《名称》（通过或公布日期及机关等信息，施行日期）；”格式输出；'
                             '不得从案例库片段、前序章节或示例中抄录或改写法规名称、文号、日期。')
            else:
                parts.append('法律法规标准库本次无命中：第一章所有小节（含 1.1）不得出现任何'
                             '法规、规章或标准名称，不得编造法规名称、文号或施行日期，只能省略。')
    if risk_report:
        # Put the convention before the snippets: examples below stay available
        # for wording, but their own table numbers must not be copied.
        parts.append('案例库片段中的表号只是其原报告示例；本章表题一律改写为'
                     '“表X-Y 标题〔表题〕”，不得照抄具体表号，行内引用只用'
                     '【标准表引用：ID】。')
    for hit in audit['hits']:
        title = hit.get('knowledge_title') or hit.get('title') or hit.get('knowledge_id') or '未命名来源'
        label = ''
        if has_legal:
            label = '（法律法规标准库）' if hit.get('source_group') == 'legal' else '（案例库）'
        limit = (LEGAL_CONTENT_LIMIT if hit.get('source_group') == 'legal'
                 else CASE_CONTENT_LIMIT)
        content = str(hit.get('content', ''))[:limit]
        if risk_report and hit.get('source_group') != 'legal':
            content = _CASE_TABLE_NUMBER.sub('表X-Y', content)
        parts.append(f"[{hit['citation_id']}]{label} 来源：{title}\n{content}")
    prompt = '\n'.join(parts)
    if risk_report:
        prompt = (prompt.replace('第一章所有小节（含 1.1「编制目的」）', '本章所有小节')
                  .replace('第一章所有小节（含 1.1）', '本章所有小节')
                  .replace('第一章 1.2「编制依据」', '本章编制依据'))
    return prompt


def resolve_citations(text, audit, legal_catalog=None):
    # WeKnora sometimes follows the document's Chinese style markers for KB
    # references too. Normalize only citations, preserving heading markers.
    text = re.sub(r'〔(KB[^〕\s]+)〕', r'[\1]', text)
    declined = re.findall(r'^〔参考资料未采用〕(.+)$', text, re.M)
    body = re.sub(r'^〔参考资料未采用〕.*(?:\n|$)', '', text, flags=re.M).rstrip()
    all_ids = set(re.findall(r'\[(KB[^\]\s]+)\]', body))
    # Only inline body citations count. A model-produced bibliography is not
    # evidence of using a source; the canonical bibliography is appended below.
    prose_lines = []
    for line in body.splitlines():
        plain = re.sub(r'[*_`#]', '', line).strip()
        if re.match(r'^(?:〔[^〕]+〕\s*)?(?:\d+[.、)]\s*)?(?:参考文献|参考来源|引用来源|参考资料)(?:[（(：:\s〔]|$)', plain):
            break
        if re.match(r'^\s*(?:(?:[-+*]|\d+[.)、])\s*)?\[KB', plain):
            continue
        prose_lines.append(line)
    prose = '\n'.join(prose_lines)
    used = set(re.findall(r'\[(KB[^\]\s]+)\]', prose))
    available = {h['citation_id']: h for h in audit['hits']}
    if all_ids - available.keys():
        raise WeKnoraError('正文存在无法对应本章检索结果的KB引用编号')
    legal_issue = _legal_source_issue(prose, audit)
    if legal_issue:
        raise WeKnoraError(legal_issue)
    if legal_catalog is not None:
        catalog_issue = legal_catalog.issue(prose)
        if catalog_issue:
            raise WeKnoraError(catalog_issue)
    if available and not used and not any(reason.strip() for reason in declined) \
            and not audit.get('canonical_legal_basis'):
        # The model omitted both citations and the explicit non-use line.
        # Record a deterministic decline instead of blocking an otherwise
        # complete draft; the audit keeps the auto-decision visible.
        declined = ['本章未采用知识库内容']
        body = body.rstrip() + '\n〔参考资料未采用〕本章未采用知识库内容'
        audit['auto_declined_no_citation'] = True
    if not used and any(re.search(r'采用了|引用了|已标注|已引用|已采用', reason) for reason in declined):
        raise WeKnoraError('未采用说明与已采用声明矛盾：采用通用表述也必须在正文原位标注KB编号')
    audit['unused_reason'] = '；'.join(declined) if not used else ''
    refs = [h for key, h in available.items() if key in used]
    if refs:
        body += '\n\n参考来源（本章实际引用）〔节标题〕\n'
        for ref in refs:
            title = ref.get('knowledge_title') or ref.get('title') or ref.get('knowledge_id') or '未命名来源'
            body += f"\n[{ref['citation_id']}] {title}；文档：{ref.get('knowledge_id', '未提供')}；片段：{ref.get('id', ref.get('chunk_id', '未提供'))}\n"
    return body, refs
