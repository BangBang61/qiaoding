# -*- coding: utf-8 -*-
"""用硬编码参数跑一遍风险评估生成（7 阶段）。

避免命令行传中文 title/企业名的 GBK 风险。用法（在 backend 目录下）：
    ..\\..\\..\\.venv\\Scripts\\python.exe run_risk_gen.py
产物落在 data/plans/<run_id>/，run_id 见末尾 JSON。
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
TITLE = "山东省云隧新材料科技有限公司突发环境事件风险评估报告"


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
        document_type="risk_assessment",
        stages=list(range(1, 8)),
        supplement_facts=True,
    )
    result = PlanWriter(settings).generate(request)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "draft" else 1


if __name__ == "__main__":
    raise SystemExit(main())
