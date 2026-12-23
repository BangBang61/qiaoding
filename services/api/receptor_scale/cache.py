"""Small JSON cache keyed by receptor identity and search settings."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any


class SearchCache:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def key(name: str, kind: str, county: str, query: str) -> str:
        raw = json.dumps([name, kind, county, query], ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def load(self, key: str) -> dict[str, Any] | None:
        path = self.directory / f"{key}.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, key: str, payload: dict[str, Any]) -> None:
        path = self.directory / f"{key}.json"
        fd, temporary = tempfile.mkstemp(dir=self.directory, suffix=".tmp")
        os.close(fd)
        try:
            Path(temporary).write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
