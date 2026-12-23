"""为山东省云隧新材料科技有限公司生成“周边关系图”。

按图件流水线执行：自动提取厂界/建筑候选（DINOv3 分割模型）
-> plan_figures（map 分支，图题命中“周边关系”）-> build_map_spec（z18、
1800x1300 近景、不画圈层）-> render_index -> PNG。

依赖：.env 中配置好 TIANDITU_TK、MAP_EXTRACT_PROVIDER、MAP_EXTRACT_MODEL；
运行目录已有 receptor-lookup.json、frozen-facts.json、building-labels.json
（需要先跑 scripts/render_yunsui_sensitive_map.py 生成受体数据）。

运行（项目根目录）：
    set PYTHONPATH=services/api
    python scripts/render_yunsui_relation_map.py
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
os.chdir(PROJECT)

for line in (PROJECT / ".env").read_text(encoding="utf-8").splitlines():
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        continue
    key, value = line.split("=", 1)
    os.environ.setdefault(key.strip(), value.strip())

# 周边关系图需要先自动提取厂界/建筑候选，并覆盖整张近景画布
os.environ["MAP_EXTRACT_ENABLED"] = "1"
os.environ["MAP_EXTRACT_SIZE"] = "1800x1300"

from app.figures.planner import plan_figures
from app.figures.service import render_index

run_dir = PROJECT / "data" / "plans" / "yunsui-relation-20261215"
run_dir.mkdir(parents=True, exist_ok=True)
figures_dir = run_dir / "figures"

# 受体数据从敏感目标分布图运行目录复用
source_receptor = PROJECT / "data" / "plans" / "yunsui-20261215" / "receptor-lookup.json"
target_receptor = run_dir / "receptor-lookup.json"
if not target_receptor.is_file() and source_receptor.is_file():
    shutil.copyfile(source_receptor, target_receptor)
if not target_receptor.is_file():
    raise SystemExit("缺少 receptor-lookup.json，请先运行 render_yunsui_sensitive_map.py")

markdown = (
    "【图件：周边关系图】（占位）\n"
    "图11.1-2 周边关系图\n"
)
index = plan_figures(markdown, out_dir=figures_dir, model=None)
record = index["figures"][0]
print("planned:", record.get("status"), record.get("kind"), record.get("spec_file"))
print("note:", record.get("note"))

index = render_index(index, figures_dir)
record = index["figures"][0]
print("rendered:", record.get("status"), record.get("png_file"), record.get("error"))
if record.get("png_file"):
    src = figures_dir / record["png_file"]
    shutil.copyfile(src, run_dir / "云隧周边关系图.png")
