# -*- coding: utf-8 -*-
"""把已生成的应急预案 plan.md 渲染成 docx（复用 CLI render，硬编码参数避免 GBK）。"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))

from app.generation.cli import main  # noqa: E402

RUN = "3aa5d37d-5a8c-4d2e-bf02-2ca58a72c065"
MD = str(BACKEND / "data" / "plans" / RUN / "plan.md")
OUT = str(BACKEND / "data" / "plans" / RUN / "emergency-plan-full.docx")

sys.exit(main([
    "render", MD,
    "--document-type", "emergency_plan",
    "--title", "山东省云隧新材料科技有限公司突发环境事件应急预案",
    "--company-name", "山东省云隧新材料科技有限公司",
    "--out", OUT,
]))
