"""为山东省云隧新材料科技有限公司生成“周边环境敏感目标分布图”。

按图件流水线执行：丰图周边受体 -> receptor-lookup.json -> plan_figures（map 分支）
-> build_map_spec（默认 1 km 圈层，按半径自动选缩放级别）-> render_index -> PNG。

运行（项目根目录）：
    set PYTHONPATH=services/api
    python scripts/render_yunsui_sensitive_map.py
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

from app.figures.mapfig.map_tiles import wgs84_to_gcj02
from app.generation.fengtu_receptors import (
    FengtuClient, FengtuSettings, _town_from_text, query_receptors,
)
from app.figures.planner import plan_figures
from app.figures.service import render_index
from app.storage import atomic_json

# 企业报告中心坐标（WGS-84）与厂址
REPORT_LNG, REPORT_LAT = 117.62794, 37.576085833
ADDRESS = "阳信县河流镇陆港物流园区7号厂房"

run_dir = PROJECT / "data" / "plans" / "yunsui-20261215"
run_dir.mkdir(parents=True, exist_ok=True)
figures_dir = run_dir / "figures"

# 1) 丰图周边受体（GCJ-02，与报告坐标换算后的中心一致）
center_lng, center_lat = wgs84_to_gcj02(REPORT_LNG, REPORT_LAT)
client = FengtuClient(FengtuSettings.from_env())
rg = client.reverse_geocode(center_lng, center_lat)
region = rg.get("regcode") or rg.get("city") or rg.get("adcode") or ""
town = _town_from_text(ADDRESS) or _town_from_text(rg.get("name") or "")
response = query_receptors(client, center_lng, center_lat, region=region, town=town or None)
rows = response["rows"]
atomic_json(run_dir / "receptor-lookup.json", {
    "rows": rows,
    "audit": response["audit"],
    "status": "searched" if rows else "empty",
    "location": {
        "lng": center_lng,
        "lat": center_lat,
        "source": "report_coordinates_wgs84_to_gcj02",
        "district": "阳信县",
        "town": town,
        "standardization": rg.get("name") or "",
    },
    "region": region,
    "coordinate_note": f"报告厂址坐标 WGS-84 ({REPORT_LNG}, {REPORT_LAT}) 转换至 GCJ-02",
})
print("receptor rows:", len(rows))

# 2) 规划（图题含“敏感目标”，走 map 确定性分支，不调用模型）
markdown = (
    "【图件：周边环境敏感目标分布图】（占位）\n"
    "图11.1-1 周边环境敏感目标分布图\n"
)
index = plan_figures(markdown, out_dir=figures_dir, model=None)
record = index["figures"][0]
print("planned:", record.get("status"), record.get("kind"), record.get("spec_file"))

# 3) 渲染：天地图影像 + 1 km 圈层
index = render_index(index, figures_dir)
record = index["figures"][0]
print("rendered:", record.get("status"), record.get("png_file"), record.get("error"))
if record.get("png_file"):
    src = figures_dir / record["png_file"]
    shutil.copyfile(src, run_dir / "云隧敏感目标分布图.png")
