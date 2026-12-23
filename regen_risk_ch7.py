# -*- coding: utf-8 -*-
"""单章重写风险评估第七章，去掉跨章一致性说明（硬编码参数避免 GBK）。"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from uuid import UUID

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))
os.environ["FACT_DETAIL_CHAR_BUDGET"] = "50000"

from app.config import load_dotenv, Settings          # noqa: E402
from app.generation.regenerate import regenerate_run_chapter  # noqa: E402

RUN = "12da948e-61a6-4f5c-9d35-6f9c58711b63"
CHAPTER = 7


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(BACKEND)
    settings = Settings.from_env()
    run_id = UUID(RUN)
    root = BACKEND / "data" / "plans" / RUN
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    result = regenerate_run_chapter(
        settings, run_id, CHAPTER,
        "7.3.3 不要写“与第三章风险等级结论一致”之类的跨章一致性说明，直接写等级和表征即可。",
        root=root, manifest=manifest)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
