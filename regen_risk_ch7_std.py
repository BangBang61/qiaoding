# -*- coding: utf-8 -*-
"""单章重写风险评估第七章：落标准表主块 + 修正「丙烯酸乳液未计入Q」措辞。"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from uuid import UUID

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.config import load_dotenv, Settings          # noqa: E402
from app.generation.regenerate import regenerate_run_chapter  # noqa: E402

RUN = "6dfa46ed-8d08-4924-8ccb-8772ec71699f"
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
    instruction = (
        "第七章每个适用的标准表都要落主块：B-T1/B-T2/B-T3 主块在 7.1.2、"
        "B-T4 在 7.1.3、B-T5 在 7.1.4、B-T6 在 7.2.2、B-T7 在 7.2.3，"
        "各写「表X-Y 标题〔表题〕」表题且【标准表：ID】（占位）独占一行；"
        "共用块 B-T1/B-T3/B-T5 在 7.2.x 与 7.3 只写【标准表引用】。"
        "Q 表里丙烯酸乳液(300/10=30.00)、水性色浆(5/100=0.05)已计入，"
        "正文不得写它们「未计入Q」或「未解析为单一物质」，直接按已计入说明。"
    )
    result = regenerate_run_chapter(settings, run_id, CHAPTER, instruction,
                                    root=root, manifest=manifest)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
