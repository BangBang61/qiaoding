"""Reusable tables and images: classify once, freeze, insert after rendering."""

from .contracts import (
    CATALOG_VERSION,
    CLASSIFIER_PROMPT_VERSION,
    TABLE_PLACEHOLDER_RE,
    cleanup_reuse_tables,
    find_table_placeholders,
    normalize_title,
    table_placeholder,
)
from .service import (
    catalog_path,
    insert_tables,
    load_run_catalog,
    load_task_catalog,
    save_run_catalog,
    select_for_stage,
    validate_placeholders,
)
from .placement import (
    OWNER_STAGES,
    PLACEMENT_PROMPT_VERSION,
    build_toc,
    check_placement_consistency,
    ensure_placements,
    placement_index,
    requirement_table_specs,
    reserved_numbers,
    resolve_table_placements,
    strip_non_owner_placeholders,
)

__all__ = [
    "CATALOG_VERSION",
    "CLASSIFIER_PROMPT_VERSION",
    "PLACEMENT_PROMPT_VERSION",
    "OWNER_STAGES",
    "TABLE_PLACEHOLDER_RE",
    "build_toc",
    "check_placement_consistency",
    "cleanup_reuse_tables",
    "ensure_placements",
    "find_table_placeholders",
    "normalize_title",
    "placement_index",
    "requirement_table_specs",
    "reserved_numbers",
    "resolve_table_placements",
    "strip_non_owner_placeholders",
    "table_placeholder",
    "catalog_path",
    "insert_tables",
    "load_run_catalog",
    "load_task_catalog",
    "save_run_catalog",
    "select_for_stage",
    "validate_placeholders",
]
