"""Extraction-time background build of the 5 km receptor table.

After ``/enterprise-facts/extract`` finishes, build the 丰图 + DeepSeek scale
receptor table once in the task directory. The risk supplement form can then
read the 500m/5km population subtotals while the user is reviewing, and the
generation pipeline reuses the prebuilt item instead of querying again.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import threading

from app.storage import atomic_json

logger = logging.getLogger(__name__)

PREBUILD_FILENAME = "receptor-prebuild.json"
ITEM_FILENAME = "receptor-generated-item.json"

_GUARD = threading.Lock()
_PREBUILD_EVENTS: dict[str, threading.Event] = {}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def task_dir_for(settings, task_id: str) -> Path:
    return Path(settings.data_dir) / "enterprise-facts" / str(task_id)


def prebuild_path(task_dir) -> Path:
    return Path(task_dir) / PREBUILD_FILENAME


def item_path(task_dir) -> Path:
    return Path(task_dir) / ITEM_FILENAME


def load_prebuild_status(task_dir) -> dict:
    try:
        data = json.loads(prebuild_path(task_dir).read_text(encoding="utf-8"))
    except Exception:
        return {"status": "missing"}
    return data if isinstance(data, dict) else {"status": "missing"}


def load_prebuilt_item(task_dir) -> dict | None:
    try:
        data = json.loads(item_path(task_dir).read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(data, dict) and data.get("item_id") == "tbl-generated-receptor":
        return data
    return None


def _run_prebuild(settings, task_id: str) -> None:
    task_dir = task_dir_for(settings, task_id)
    status: dict = {"status": "running", "started_at": _now()}
    try:
        atomic_json(prebuild_path(task_dir), status)
        from app.company_location import ensure_artifact
        from app.generation.receptor_table import _facts, build_receptor_item

        facts = _facts(Path(settings.data_dir), task_id) or {}
        pack = {
            "task_id": str(task_id),
            "enterprise_id": facts.get("enterprise_id") or facts.get("target_subject_id"),
            "company": facts.get("company") or {},
            "source_materials": facts.get("source_materials") or [],
        }
        try:
            ensure_artifact(pack, task_dir)
        except Exception:  # noqa: BLE001 - location artifact is optional
            pass
        item = build_receptor_item(pack, settings, task_id, task_dir)
        if not item:
            status.update(status="skipped", finished_at=_now())
        else:
            status.update(status="done", finished_at=_now(), rows=item.get("rows"),
                          generated_at=item.get("as_of"))
    except Exception as exc:  # noqa: BLE001 - never break extraction
        status.update(status="failed", finished_at=_now(), error_type=type(exc).__name__)
        logger.warning("receptor prebuild failed for %s (%s)", task_id, type(exc).__name__)
    try:
        atomic_json(prebuild_path(task_dir), status)
    except Exception:
        pass


def start_prebuild(settings, task_id: str) -> None:
    """Start a daemon thread once per task; failures are recorded in status file."""
    if not task_id:
        return
    key = str(task_id)
    with _GUARD:
        if key in _PREBUILD_EVENTS:
            return
        event = threading.Event()
        _PREBUILD_EVENTS[key] = event

    def runner():
        try:
            _run_prebuild(settings, key)
        finally:
            event.set()

    threading.Thread(target=runner, daemon=True,
                     name=f"receptor-prebuild-{key[:8]}").start()


def wait_for_prebuild(task_id: str, timeout: float = 180.0) -> bool:
    """Wait for a running prebuild; return immediately when none was started."""
    with _GUARD:
        event = _PREBUILD_EVENTS.get(str(task_id))
    if event is None:
        return False
    return event.wait(timeout)
