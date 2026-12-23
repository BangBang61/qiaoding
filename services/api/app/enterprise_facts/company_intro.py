"""从中文叙述句提取企业简介类事实（成立日期、法人、注册地址、厂址）。

很多资料的“企业基本情况”不是键值表，而是一段话：

    山东省某某有限公司成立于2021年06月07日，法定代表人为张雷。
    ……在某某县某某镇某某园区7号厂房……

表格键值规则看不到这种句子；模型抽取又可能因为超大单元格或证据不匹配失败。
本模块用确定性句式补这一层，并且只在句子能归属到目标企业时落事实。
"""
from __future__ import annotations

import hashlib
import re

from app.reference_library.schemas import Block, ParsedReport

from .quantities import normalize_value
from .registry import clean
from .schemas import DocumentBinding, Fact, TaskConfig
from .tables import evidence

_DATE = (
    r"(?:19|20)\d{2}\s*"
    r"(?:年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|[-/.]\s*\d{1,2}\s*[-/.]\s*\d{1,2})"
)
_ESTABLISHED = re.compile(rf"(?:成立于|成立日期为|成立时间为|注册于)\s*(?P<value>{_DATE})")
_LEGAL = re.compile(r"法定代表人(?:为|是|：|:)\s*(?P<value>[一-龥·]{2,12})")
_REGISTERED = re.compile(r"(?:注册地址|住所)(?:为|是|：|:)\s*(?P<value>[^。；;，,\n]{4,80})")
_SITE_LABEL = re.compile(r"(?:厂址|生产地址|厂区地址)(?:为|是|在|：|:)?\s*(?P<value>[^。；;，,\n]{4,80})")
_SITE_NARRATIVE = re.compile(
    r"(?:^|[，。；;、\s]|公司|本企业|本项目)(?:位于|坐落于|厂址位于|在)\s*"
    r"(?P<value>[^。；;，,\n]{4,80})"
)
_SENTENCE = re.compile(r"[^。；;！？\n]+[。；;！？]?")
_COMPANY_NAME = re.compile(
    r"[一-龥A-Za-z0-9（）()·]{2,40}(?:有限责任公司|股份有限公司|有限公司|集团|厂|研究院|中心)"
)
_ADDRESS_SUFFIX = re.compile(r"(?:厂房|厂区|园区|车间|号|路|街道|镇|村)")
_TITLE_SUFFIX = re.compile(r"(?:先生|女士|同志|经理|董事|监事|总经理)$")
_LEADING_PLACE = re.compile(r"^(?:位于|在)\s*")

_PATTERNS = (
    (_ESTABLISHED, "company.established_date"),
    (_LEGAL, "company.legal_representative"),
    (_REGISTERED, "company.registered_address"),
    (_SITE_LABEL, "company.site_address"),
    (_SITE_NARRATIVE, "company.site_address"),
)


def _stable_id(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:32]


def _target_names(task: TaskConfig) -> set[str]:
    names = {clean(task.target.name)}
    names.update(clean(alias) for alias in (task.target.aliases or []))
    return {name for name in names if name}


def _sentences(text: str):
    for match in _SENTENCE.finditer(text):
        sentence = match.group(0)
        if sentence.strip():
            yield match.start(), sentence


def _contains_target(text: str, names: set[str]) -> bool:
    cleaned = clean(text)
    return any(name in cleaned for name in names)


def _target_before(sentence: str, names: set[str], position: int) -> bool:
    return _contains_target(sentence[:position], names)


def _has_other_company(sentence: str, names: set[str]) -> bool:
    found = {clean(match.group(0)) for match in _COMPANY_NAME.finditer(sentence)}
    return bool(found - names)


def _nearest_company(sentence: str, position: int) -> str | None:
    """The last full company name before the field, if any."""
    matches = [(match.start(), clean(match.group(0)))
               for match in _COMPANY_NAME.finditer(sentence[:position])]
    return matches[-1][1] if matches else None


def _clean_value(path: str, value: str) -> str:
    value = value.strip(" \t，,。；;：:、")
    value = _LEADING_PLACE.sub("", value)
    if path == "company.legal_representative":
        value = _TITLE_SUFFIX.sub("", value)
    return value.strip()


def _company_intro_fact(report: ParsedReport, block: Block, binding: DocumentBinding,
                        task: TaskConfig, path: str, raw: str, quote: str,
                        start: int, block_issues: list[str]) -> Fact | None:
    normalized = normalize_value(path, raw)
    if normalized.value is None:
        return None
    try:
        ev = evidence(report, block, quote, start=start)
    except ValueError:
        return None
    return Fact(
        fact_id=_stable_id(report.document_id, path, raw, quote),
        field_path=path, value=normalized.value, raw=raw, unit=normalized.unit,
        time_basis=normalized.time_basis, subject_id=binding.subject_id,
        as_of=str(binding.material_as_of) if binding.material_as_of else None,
        status=normalized.status, method="rule", implementation_status="unknown",
        normalization=normalized.normalization, evidence=[ev],
        issues=[*block_issues, "company_intro_rule", *normalized.issues],
    )


def extract_company_intro(report: ParsedReport, block: Block, binding: DocumentBinding,
                          task: TaskConfig, block_issues: list[str]) -> list[Fact]:
    """Extract identity fields from explicit company-intro sentences."""
    text = block.text or ""
    if not text.strip() or str(block.position.get("style", "")).upper().startswith("TOC"):
        return []
    names = _target_names(task)
    if not names:
        return []
    sentences = list(_sentences(text))
    block_has_target = any(_contains_target(sentence, names) for _, sentence in sentences)
    facts, seen = [], set()
    for start, sentence in sentences:
        has_target = _contains_target(sentence, names)
        other_company = _has_other_company(sentence, names)
        if other_company and not has_target:
            continue
        if not has_target and not block_has_target:
            continue
        for pattern, path in _PATTERNS:
            for match in pattern.finditer(sentence):
                value = _clean_value(path, match.group("value"))
                if not value:
                    continue
                # 法人/成立日期优先要求目标企业名在同一句且位于字段之前；
                # 没有全称时，只接受“公司/本企业”作为主语的句子。
                if path in {"company.established_date", "company.legal_representative"}:
                    nearest = _nearest_company(sentence, match.start())
                    if nearest is not None and nearest not in names:
                        continue
                    target_before = _target_before(sentence, names, match.start())
                    company_subject = bool(
                        re.match(r"\s*(?:本公司|公司|企业|单位)", sentence)
                        or re.search(r"(?:^|[，。；;])\s*(?:本公司|公司|企业|单位)\s*$",
                                     sentence[:match.start()]))
                    if not target_before and not (company_subject and not other_company):
                        continue
                if path == "company.site_address" and not _ADDRESS_SUFFIX.search(value):
                    continue
                if other_company and not has_target:
                    continue
                key = (path, value)
                if key in seen:
                    continue
                fact = _company_intro_fact(report, block, binding, task, path, value,
                                           sentence, start, block_issues)
                if fact is not None:
                    facts.append(fact)
                    seen.add(key)
    return facts


__all__ = ["extract_company_intro"]
