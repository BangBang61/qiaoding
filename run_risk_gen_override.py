# -*- coding: utf-8 -*-
"""带「风险物质补齐 override」跑一遍风险评估生成（7 阶段）。

与 run_risk_gen.py 相同，唯一差异：本进程临时把 FACT_DETAIL_CHAR_BUDGET 提到
50000。原因：补上最大存在量后 Q 计算台账多出约 1.3K 字符（contributions/等级
结果），第三章事实视图正好压在上下文预算边界（约 112K / 上限 112459），动态需求
稍有波动即触发 context_budget 超限。临时提升仅对本进程生效，不改 .env。
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))
os.environ["FACT_DETAIL_CHAR_BUDGET"] = "50000"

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
