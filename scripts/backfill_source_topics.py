"""回填已有企业事实任务 source_materials 的来源资料主题。

只根据已保存的 parsed-reports.json 重新执行 collect_source_materials，
不重新 OCR、不调用模型、不修改企业事实和计算记录。

用法（在项目根目录执行）：
    python scripts/backfill_source_topics.py                 # 全部任务 dry-run
    python scripts/backfill_source_topics.py --task TASK_ID   # 指定任务 dry-run
    python scripts/backfill_source_topics.py --task TASK_ID --apply  # 确认后写入
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API_DIR = ROOT / "services" / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.config import load_dotenv  # noqa: E402
from app.enterprise_facts.repository import KnowledgeRepository  # noqa: E402
from app.enterprise_facts.schemas import (  # noqa: E402
    DocumentBinding, FactSet, Subject, TaskConfig)
from app.enterprise_facts.source_materials import (  # noqa: E402
    SOURCE_MATERIAL_VERSION, collect_source_materials, merge_source_materials)
from app.enterprise_facts.writing_materials import (  # noqa: E402
    build_writing_materials, render_writing_materials_markdown)
from app.reference_library.schemas import ParsedReport  # noqa: E402


_BINDING_KEYS = ("path", "document_role", "subject_id", "material_as_of", "version", "sha256")


def _task_from_facts(facts: dict) -> TaskConfig:
    bindings = []
    for doc in facts.get("documents", []):
        fields = {key: doc.get(key) for key in _BINDING_KEYS}
        if not fields.get("version"):
            fields["version"] = "user_upload"
        bindings.append(DocumentBinding.model_validate(fields))
    return TaskConfig(
        task_id=facts["task_id"],
        target_subject_id=facts["target_subject_id"],
        report_as_of=facts.get("report_as_of"),
        subjects=[Subject.model_validate(item) for item in facts.get("subjects", [])],
        documents=bindings,
    )


def _bindings_by_document_id(facts: dict) -> dict[str, DocumentBinding]:
    result = {}
    for doc in facts.get("documents", []):
        document_id = doc.get("document_id")
        if not document_id:
            continue
        fields = {key: doc.get(key) for key in _BINDING_KEYS}
        if not fields.get("version"):
            fields["version"] = "user_upload"
        result[document_id] = DocumentBinding.model_validate(fields)
    return result


def _report_document_ids(item: dict) -> set[str]:
    ids = set()
    for evidence in item.get("evidence") or []:
        if isinstance(evidence, dict) and evidence.get("document_id"):
            ids.add(evidence["document_id"])
    return ids


def _recollect(facts: dict, task_dir: Path) -> tuple[list[dict], set[str]]:
    """Return (new source_materials, rebuilt report ids)."""
    parsed_path = task_dir / "parsed-reports.json"
    if not parsed_path.is_file():
        raise FileNotFoundError("parsed-reports.json missing")
    reports = [ParsedReport.model_validate(raw)
               for raw in json.loads(parsed_path.read_text(encoding="utf-8-sig"))]
    task = _task_from_facts(facts)
    bindings = _bindings_by_document_id(facts)
    rebuilt: set[str] = set()
    collected: list[dict] = []
    for report in reports:
        binding = bindings.get(report.document_id)
        if binding is None:
            continue
        rebuilt.add(report.document_id)
        collected.extend(collect_source_materials(report, binding, task))
    old = facts.get("source_materials", [])
    # 非解析报告产生的条目（如 regional-* 联网补充）保持原样。
    preserved = [item for item in old if not (_report_document_ids(item) & rebuilt)]
    return merge_source_materials([*collected, *preserved]), rebuilt


def _topic_counts(items: list[dict]) -> Counter:
    return Counter(topic for item in items for topic in item.get("topics") or [])


def _write_text_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _apply_task(task_id: str, data_dir: Path, new_facts: dict, new_materials: dict) -> None:
    task_dir = data_dir / "enterprise-facts" / task_id
    if task_dir.is_dir():
        facts_path = task_dir / "facts.json"
        materials_path = task_dir / "writing-materials.json"
        if facts_path.is_file():
            _write_text_atomic(facts_path, json.dumps(new_facts, ensure_ascii=False, indent=2) + "\n")
        if materials_path.is_file():
            _write_text_atomic(materials_path, json.dumps(new_materials, ensure_ascii=False, indent=2) + "\n")
            md = render_writing_materials_markdown(new_materials)
            if new_materials.get("regional_profile"):
                from app.enterprise_facts.regional_profile import render_markdown as render_regional
                md += "\n\n" + render_regional(new_materials["regional_profile"])
            if new_materials.get("company_profile"):
                from app.enterprise_facts.company_profile import render_markdown as render_company
                md += "\n\n" + render_company(new_materials["company_profile"])
            md_path = task_dir / "writing-materials.md"
            if md_path.is_file():
                _write_text_atomic(md_path, md)

    db_path = data_dir / "enterprise-facts" / "knowledge.sqlite3"
    conn = sqlite3.connect(db_path, timeout=30)
    try:
        with conn:
            conn.execute(
                "UPDATE extraction_runs SET facts_json=?, materials_json=? WHERE task_id=?",
                (json.dumps(new_facts, ensure_ascii=False, separators=(",", ":")),
                 json.dumps(new_materials, ensure_ascii=False, separators=(",", ":")),
                 task_id))
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="回填已有任务 source_materials 的来源资料主题")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="数据目录（默认 DATA_DIR 或项目根目录/data）")
    parser.add_argument("--task", action="append", default=None,
                        help="只处理指定 task_id，可重复指定")
    parser.add_argument("--apply", action="store_true",
                        help="写入数据库和任务文件；默认仅 dry-run 输出统计")
    args = parser.parse_args()

    load_dotenv(ROOT)
    data_dir = args.data_dir or Path(os.getenv("DATA_DIR", "data"))
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    db_path = data_dir / "enterprise-facts" / "knowledge.sqlite3"
    if not db_path.is_file():
        print(f"[错误] 未找到 {db_path}", file=sys.stderr)
        return 2

    repo = KnowledgeRepository(data_dir)
    with repo.connection() as db:
        rows = db.execute(
            "SELECT task_id, facts_json, materials_json FROM extraction_runs ORDER BY created_at, task_id"
        ).fetchall()
    if args.task:
        wanted = set(args.task)
        rows = [row for row in rows if row["task_id"] in wanted]
        missing = wanted - {row["task_id"] for row in rows}
        if missing:
            print(f"[错误] 未找到任务：{', '.join(sorted(missing))}", file=sys.stderr)
            return 2
    if not rows:
        print("没有可处理的任务")
        return 0

    for row in rows:
        task_id = row["task_id"]
        facts = json.loads(row["facts_json"])
        old_materials = json.loads(row["materials_json"])
        task_dir = data_dir / "enterprise-facts" / task_id
        try:
            merged, rebuilt = _recollect(facts, task_dir)
        except FileNotFoundError:
            print(f"[跳过] {task_id}: 缺少 parsed-reports.json，无法重建来源资料")
            continue
        except Exception as exc:  # noqa: BLE001 - 单个任务失败不阻断其他任务
            print(f"[跳过] {task_id}: {type(exc).__name__}: {exc}")
            continue
        if not rebuilt:
            print(f"[跳过] {task_id}: 无可重建的解析报告")
            continue
        old_items = facts.get("source_materials", [])
        old_counts, new_counts = _topic_counts(old_items), _topic_counts(merged)
        added_topics = {topic: new_counts[topic] - old_counts[topic]
                        for topic in sorted(set(new_counts) | set(old_counts))
                        if new_counts[topic] != old_counts[topic]}
        print(f"任务 {task_id}: source_materials {len(old_items)} -> {len(merged)}；"
              f"报告 {len(rebuilt)} 份；主题变化 {json.dumps(added_topics, ensure_ascii=False)}")
        if not args.apply:
            continue
        new_facts = json.loads(row["facts_json"])
        new_facts["source_materials"] = merged
        run = dict(new_facts.get("run") or {})
        run["source_material_version"] = SOURCE_MATERIAL_VERSION
        run["source_material_count"] = len(merged)
        new_facts["run"] = run
        rebuilt_materials = build_writing_materials(FactSet.model_validate(new_facts))
        for extra in ("regional_profile", "company_profile"):
            if extra in old_materials:
                rebuilt_materials[extra] = old_materials[extra]
        _apply_task(task_id, data_dir, new_facts, rebuilt_materials)
        print(f"  已写入 {task_id}")
    if not args.apply:
        print("dry-run 完成；确认无误后加 --apply 写入。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
