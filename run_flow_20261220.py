# -*- coding: utf-8 -*-
"""2026-12-20 全流程生成入口（硬编码中文标题，避免命令行 GBK 问题）。

用法：
    python run_flow_20261220.py --doc-type emergency_plan
    python run_flow_20261220.py --doc-type risk_assessment
    python run_flow_20261220.py --doc-type compilation_notes --risk-assessment-run-id <RUN_ID>
    python run_flow_20261220.py --doc-type resource_survey
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from uuid import UUID

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.config import Settings, load_dotenv          # noqa: E402
from app.document_types import get_spec               # noqa: E402
from app.generation.contracts import PlanRequest      # noqa: E402
from app.generation.service import PlanWriter         # noqa: E402

FACTS_TASK_ID = "db5566d9-6072-45ba-9fa0-cedcc2d0ea7f"
COMPANY = "山东省云隧新材料科技有限公司"
TITLES = {
    "emergency_plan": "山东省云隧新材料科技有限公司突发环境事件应急预案",
    "risk_assessment": "山东省云隧新材料科技有限公司突发环境事件风险评估报告",
    "compilation_notes": "山东省云隧新材料科技有限公司突发环境事件应急预案编制说明",
    "resource_survey": "山东省云隧新材料科技有限公司环境应急资源调查报告",
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--doc-type", choices=list(TITLES), required=True)
    parser.add_argument("--facts-task-id", default=FACTS_TASK_ID)
    parser.add_argument("--risk-assessment-run-id", default=None)
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv(BACKEND)
    settings = Settings.from_env()
    spec = get_spec(args.doc_type)
    kwargs = {}
    if args.risk_assessment_run_id:
        kwargs["risk_assessment_run_id"] = UUID(args.risk_assessment_run_id)
    request = PlanRequest(
        title=TITLES[args.doc_type],
        facts_task_id=args.facts_task_id,
        company_name=COMPANY,
        document_type=args.doc_type,
        stages=list(range(1, len(spec.stages) + 1)),
        supplement_facts=True,
        supplement_external_contacts=(args.doc_type == "resource_survey"),
        **kwargs,
    )
    result = PlanWriter(settings).generate(request)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "draft" else 1


if __name__ == "__main__":
    raise SystemExit(main())
