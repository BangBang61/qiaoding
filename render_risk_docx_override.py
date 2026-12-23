# -*- coding: utf-8 -*-
"""把补齐风险物质后生成的风险评估 plan.md 渲染成 docx（硬编码参数避免 GBK）。"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.generation.cli import main  # noqa: E402

RUN = "6dfa46ed-8d08-4924-8ccb-8772ec71699f"
MD = str(BACKEND / "data" / "plans" / RUN / "plan.md")
OUT = str(BACKEND / "data" / "plans" / RUN / "risk-assessment-full.docx")

sys.exit(main([
    "render", MD,
    "--document-type", "risk_assessment",
    "--title", "山东省云隧新材料科技有限公司突发环境事件风险评估报告",
    "--company-name", "山东省云隧新材料科技有限公司",
    "--out", OUT,
]))
