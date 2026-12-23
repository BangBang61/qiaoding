"""Extract a combined centre-coordinate sentence into longitude/latitude facts.

EIA reports often write the site centre as one sentence inside a merged
"建设内容" cell, for example::

    （中心坐标：北纬37°34′33.909″、东经117°37′40.584″）

The registered company labels are ``中心经度|厂址经度|经度`` and
``中心纬度|厂址纬度|纬度``; ``中心坐标``/``北纬``/``东经`` therefore never become a
key/value row.  This module recognises the combined form and yields both raw
halves, so :func:`app.enterprise_facts.quantities.normalize_value` can parse
them with the DMS support it already has.
"""
from __future__ import annotations

import re

from .quantities import normalize_value

# "中心坐标" is the common form; keep the variants short so a table header
# such as "排气筒底部中心坐标/度" still needs explicit 北纬/东经 labels below.
_CENTRE_HINT = re.compile(r'(?:厂址|场址|项目)?中心(?:地理|点)?坐标|中心经纬度')
_LATITUDE = re.compile(
    r'(?:北纬|南纬|纬度)[ \t]*[:：]?[ \t]*([0-9][0-9°度分′\'\"″’”.．· \t]{0,40})')
_LONGITUDE = re.compile(
    r'(?:东经|西经|经度)[ \t]*[:：]?[ \t]*([0-9][0-9°度分′\'\"″’”.．· \t]{0,40})')
_PAIR_WINDOW = 200      # hint -> labels
_LABEL_WINDOW = 160     # latitude label -> longitude label


def _numeric(result) -> bool:
    value = getattr(result, 'value', None)
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def centre_coordinate_matches(text: str):
    """Yield ``(start, quote, latitude_raw, longitude_raw)`` for centre pairs.

    Only sentences that mention a centre marker and both axis labels qualify.
    A bare "中心坐标/度 117.6 37.5" table header is deliberately ignored.
    """
    text = text or ''
    for hint in _CENTRE_HINT.finditer(text):
        window = text[hint.end():hint.end() + _PAIR_WINDOW]
        latitude = _LATITUDE.search(window)
        longitude = _LONGITUDE.search(window)
        if latitude is None or longitude is None:
            continue
        if abs(latitude.start() - longitude.start()) > _LABEL_WINDOW:
            continue
        latitude_raw = latitude.group(0).strip()
        longitude_raw = longitude.group(0).strip()
        if not latitude_raw or not longitude_raw or latitude_raw == longitude_raw:
            continue
        if not _numeric(normalize_value('company.latitude', latitude_raw)):
            continue
        if not _numeric(normalize_value('company.longitude', longitude_raw)):
            continue
        start = hint.start()
        end = hint.end() + max(latitude.end(), longitude.end())
        quote = text[start:end]
        # A tab means we crossed a table cell boundary: "中心坐标/度 | 纬度 | 经度"
        # headers plus numeric cells can otherwise look like a valid pair.
        if '\t' in quote:
            continue
        yield start, quote, latitude_raw, longitude_raw
