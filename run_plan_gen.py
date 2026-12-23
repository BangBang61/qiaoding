# -*- coding: utf-8 -*-
"""用硬编码参数跑一遍应急预案生成（13 阶段），复用已提取的 facts_task_id。

图件已接 DeepSeek；地图走天地图（TIANDITU_TK 已配）。写正文仍走 WeKnora。
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.config import load_dotenv, Settings          # noqa: E402
from app.generation.contracts import PlanRequest      # noqa: E402
from app.generation.service import PlanWriter         # noqa: E402

FACTS_TASK_ID = "5e268206-8108-48d0-824e-f38c4d11b0ac"
COMPANY = "山东省云隧新材料科技有限公司"
TITLE = "山东省云隧新材料科技有限公司突发环境事件应急预案"


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(BACKEND)
    settings = Settings.from_env()
    request = PlanRequest(
        title=TITLE,
        facts_task_id=FACTS_TASK_ID,
        company_name=COMPANY,
        document_type="emergency_plan",
        stages=list(range(1, 14)),
        supplement_facts=True,
        # 本次只看生图效果，先关掉 8.1 外部联络联网补查，避免脆弱的政府站检索拖慢/卡住。
        supplement_external_contacts=False,
    )
    result = PlanWriter(settings).generate(request)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "draft" else 1


if __name__ == "__main__":
    raise SystemExit(main())
