"""阶段12方向内容质检：只提示，不改写正文，不阻断生成。"""
from __future__ import annotations

import re

from .direction_profiles import enabled, key_point_groups, max_cjk

_CJK = re.compile(r'[一-鿿]')


def check_direction_content(text: str, direction: str) -> list[dict]:
    """检查专项正文是否覆盖本方向关键内容，并检查篇幅。

    关键点来自 direction_profiles，按“同义组”匹配。缺失和超长只作为警告
    记录，因为企业实际资料可能不支持某个点；是否升级为阻断由人工决定。
    """
    if not enabled() or not direction or not isinstance(text, str):
        return []
    findings = []
    groups = key_point_groups(direction)
    missing = ['/'.join(group) for group in groups
               if not any(term and term in text for term in group)]
    if missing:
        findings.append({
            'code': 'direction_content_missing',
            'severity': 'warning',
            'direction': direction,
            'missing': missing,
            'message': f'{direction}专项未出现本方向关键内容：' + '、'.join(missing),
        })
    limit = max_cjk(direction)
    if limit:
        cjk = len(_CJK.findall(text))
        if cjk > limit:
            findings.append({
                'code': 'direction_too_long',
                'severity': 'warning',
                'direction': direction,
                'cjk_characters': cjk,
                'max_cjk': limit,
                'message': f'{direction}专项正文约{cjk}字，超过建议上限{limit}字，请压缩。',
            })
    return findings
