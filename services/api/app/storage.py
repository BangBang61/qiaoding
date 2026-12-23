"""Atomic JSON writes shared by application workflows."""
import json
import os
import time
from pathlib import Path
import tempfile

_REPLACE_ATTEMPTS = 5


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        # Windows 上目标文件被并发读者或杀毒软件短暂占用时 os.replace 会抛
        # PermissionError；短暂重试，避免把瞬时共享冲突变成 500。
        for attempt in range(_REPLACE_ATTEMPTS):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == _REPLACE_ATTEMPTS - 1:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            Path(temporary).unlink(missing_ok=True)
        except OSError:
            pass
