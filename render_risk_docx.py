# -*- coding: utf-8 -*-
"""把已生成的风险评估 plan.md 渲染成 docx（复用 CLI render 流程，硬编码参数避免 GBK）。"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.generation.cli import main  # noqa: E402

RUN = "eae152a9-1636-4e78-a2f8-ce5efbea82b2"
MD = str(BACKEND / "data" / "plans" / RUN / "plan.md")
OUT = str(BACKEND / "data" / "plans" / RUN / "risk-assessment-full.docx")

sys.exit(main([
    "render", MD,
    "--document-type", "risk_assessment",
    "--title", "山东省云隧新材料科技有限公司突发环境事件风险评估报告",
    "--company-name", "山东省云隧新材料科技有限公司",
    "--out", OUT,
]))
