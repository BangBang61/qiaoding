"""Hide internal review sections from exported plan text.

The document keeps only plan prose. Internal sections such as 审核说明,
本章待核实事项 and 参考来源 stay in audit artifacts, not in the Word/PDF.
"""
from __future__ import annotations

import re

_TITLE = re.compile(r'^(?:审核说明|本章待核实事项|参考来源)')
_HEADING = re.compile(r'^(?:〔[^〕]+〕|#{1,6}\s|第[一二三四五六七八九十0-9]+章\s)')


def strip_internal_sections(text: str) -> str:
    """Drop a section from its title until the next heading."""
    output: list[str] = []
    skipping = False
    for line in str(text or '').splitlines():
        stripped = line.strip()
        plain = re.sub(r'^〔[^〕]+〕\s*', '', stripped).strip()
        if _TITLE.match(plain):
            skipping = True
            continue
        if skipping and _HEADING.match(stripped):
            skipping = False
        if not skipping:
            output.append(line)
    return '\n'.join(output)
