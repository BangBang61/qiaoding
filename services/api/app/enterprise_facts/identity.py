"""Conservative source identity detection for file-only uploads; no model calls."""
from __future__ import annotations

import re

from app.reference_library.schemas import ParsedReport

from .registry import clean, match_field
from .tables import logical_rows


_NAME = r"[\u3400-\u9fffA-Za-z0-9()·&.\-]{2,}(?:有限公司|有限责任公司|股份公司|分公司|公司|分厂|工厂|厂)"
_COVER = re.compile(
    rf"(?P<name>{_NAME})(?:突发环境事件应急预案|突发环境事件综合应急预案|"
    r"生产安全事故应急预案|综合应急预案|应急预案|企业概况|基本情况|应急物资清单)?"
)
_PLACEHOLDERS = {"无", "未知", "不详", "待填写", "待补充", "未填写", "企业名称", "单位名称", "公司名称"}
_IDENTITY_FIELDS = {"credit_code", "organization_code", "nature", "legal_representative",
                    "site_address", "address", "registered_address", "industry_name", "industry_code"}


class CompanyIdentificationError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _valid_name(value: str) -> str | None:
    name = clean(value)
    if (not 2 <= len(name) <= 200 or name in _PLACEHOLDERS
            or not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9()·&.\-]+", name)):
        return None
    return name


def declared_company_name(value: str) -> str:
    """Validate a caller-declared target subject; never guess or normalize it."""
    name = _valid_name(value)
    if name is None:
        raise CompanyIdentificationError("invalid_company_name")
    return name


def identify_company(report: ParsedReport) -> str:
    """Require one name from a company form or early cover, never the filename."""
    names = set()
    for block in report.blocks:
        if not block.table:
            continue
        rows = logical_rows(block)
        fields = {match_field("company", view.text) for row in rows for view in row}
        for row in rows:
            for index, label in enumerate(row[:-1]):
                if label.invalid_merge or match_field("company", label.text) != "name":
                    continue
                # "单位名称" also appears in external contact lists. Require a
                # company attribute elsewhere in that table for this broad label.
                if clean(label.text) == "单位名称" and not fields.intersection(_IDENTITY_FIELDS):
                    continue
                value = row[index + 1]
                if value.invalid_merge or match_field("company", value.text) is not None:
                    continue
                name = _valid_name(value.text)
                if name:
                    names.add(name)

    # Covers may put the company name and document title in separate paragraphs.
    # Do not scan prose or arbitrary company mentions further into the report.
    paragraphs = [block for block in report.blocks if block.kind == "paragraph" and block.text.strip()]
    for block in paragraphs[:30]:
        text = clean(block.text)
        # A PDF EIA cover explicitly attributes the source to its construction
        # owner. This identifies the document's subject, not current operation.
        # Ignore only leading OCR underline artifacts; preserve the source block.
        if block.position.get('page') == 1:
            owner = re.fullmatch(rf'建设单位(?:[（(〈]盖章[）)〉]?)?[:：]?[_＿—\-]*({_NAME})', text)
            if owner and (name := _valid_name(owner.group(1))):
                names.add(name)
        if (text == "目录" or str(block.position.get("style", "")).upper().startswith("TOC")
                or re.match(r"^(?:第[一二三四五六七八九十0-9]+[章节]|[0-9]+[.、]?[^0-9])", text)):
            break
        match = _COVER.fullmatch(text)
        if match and (name := _valid_name(match.group("name"))):
            names.add(name)
    if not names:
        raise CompanyIdentificationError("company_not_found")
    if len(names) > 1:
        raise CompanyIdentificationError("ambiguous_company")
    return next(iter(names))
