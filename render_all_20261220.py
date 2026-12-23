# -*- coding: utf-8 -*-
"""渲染 2026-12-20 全流程三份报告的 docx（硬编码中文标题，避免 GBK 问题）。"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.generation.cli import main  # noqa: E402

COMPANY = "山东省云隧新材料科技有限公司"
JOBS = [
    ("75b8e24c-ff15-4ab5-9dbb-492a6147d087", "emergency_plan",
     "山东省云隧新材料科技有限公司突发环境事件应急预案", "emergency-plan-full.docx"),
    ("7abd1694-259e-4f36-9b06-92960438f3fe", "risk_assessment",
     "山东省云隧新材料科技有限公司突发环境事件风险评估报告", "risk-assessment-full.docx"),
    ("e65d844a-9b1b-4571-a515-c42aa1d6d203", "compilation_notes",
     "山东省云隧新材料科技有限公司突发环境事件应急预案编制说明", "compilation-notes-full.docx"),
]


def run_job(run_id: str, document_type: str, title: str, out_name: str) -> int:
    root = BACKEND / "data" / "plans" / run_id
    print(f"=== 渲染 {document_type}：{run_id}")
    return main([
        "render", str(root / "plan.md"),
        "--document-type", document_type,
        "--title", title,
        "--company-name", COMPANY,
        "--out", str(root / out_name),
    ])


def main_entry() -> int:
    for job in JOBS:
        code = run_job(*job)
        print(f"--- {job[1]} exit={code}")
        if code != 0:
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main_entry())
