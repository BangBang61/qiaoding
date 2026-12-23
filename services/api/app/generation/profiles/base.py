"""Report-specific prompt and validation hooks.

A profile only holds behaviour that belongs to one report type. Stage lists,
requirements, templates, agents and collections stay in ``document_types``.

Every hook is a no-op by default, so a new isomorphic report can use the
default profile until it needs its own writing or validation rules.
"""
from __future__ import annotations


class ReportProfile:
    # ``phase`` is 'before_reuse', 'after_reuse' or 'final'; the hook is called
    # at the same prompt position the inline rules used to occupy.
    def enrich_prompt(self, parts, stage, options, phase):
        return None

    def filter_reuse_items(self, reuse_items, stage, options):
        return reuse_items

    def uses_frozen_basis(self, stage, prepared):
        return False

    def demand_prompt_note(self, stage):
        return ''

    def legal_prompt_lines(self, audit):
        """法规库检索提示中报告特有的法规引用规则；None 沿用共用默认写法。"""
        return None

    def validate_chapter(self, text, stage, options, prepared, checked):
        return None

    def write_sidecars(self, text, stage, options, materials_dir, filename):
        return None
