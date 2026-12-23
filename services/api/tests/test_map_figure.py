"""地图附图：图题分类、spec 组装、渲染与图件流水线接入。

不联网——渲染用桩瓦片源替代天地图，只验证坐标约定和渲染链路。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.figures.contracts import classify  # noqa: E402
from app.figures.mapfig import build_spec, render_map, wgs84_to_gcj02  # noqa: E402
from app.figures.mapfig.boundaries import load_boundaries  # noqa: E402
from app.figures.maps import build_map_spec  # noqa: E402
from app.figures.planner import plan_figures  # noqa: E402
from app.figures.render import render  # noqa: E402


class StubTiles:
    """返回纯色底图，避免测试依赖天地图配额。"""

    def __init__(self, *args, **kwargs):
        self.calls = 0

    def stitch(self, lng, lat, zoom, width, height, layers=("img", "cia")):
        return Image.new("RGBA", (width, height), (120, 140, 110, 255))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def receptor_payload() -> dict:
    return {
        "location": {"lng": 117.633882, "lat": 37.576695, "source": "facts"},
        "rows": [
            {"name": "远景村", "category": "村庄", "lng": 117.64, "lat": 37.58,
             "distance_m": 1200},
            {"name": "近景村", "category": "村庄", "lng": 117.63, "lat": 37.57,
             "distance_m": 300},
            {"name": "近景村", "category": "学校", "lng": 117.63, "lat": 37.57,
             "distance_m": 300},
            {"name": "杂项", "category": "其他", "lng": 117.64, "lat": 37.59,
             "distance_m": 100},
            {"name": "无坐标点", "category": "学校", "lng": None, "lat": None,
             "distance_m": 200},
        ],
    }


class MapClassifyTest(unittest.TestCase):
    def test_location_titles_are_maps(self):
        self.assertEqual(classify("周边环境敏感目标分布图"), "map")
        self.assertEqual(classify("项目地理位置图"), "map")
        self.assertEqual(classify("周边环境风险受体分布图"), "map")
        self.assertEqual(classify("周边关系图"), "map")

    def test_real_base_maps_stay_real(self):
        self.assertEqual(classify("厂区平面布置图"), "real")
        self.assertEqual(classify("雨水管网图"), "real")
        self.assertEqual(classify("事故废水走向图"), "real")
        # 疏散路线图由平面图落点模块在厂区底图上自动叠加路线和方向箭头。
        self.assertEqual(classify("应急疏散路线图"), "planpoint")
        # 风险源/应急物资分布图由平面图落点模块在底图上叠加生成，不再只登记 real 占位。
        self.assertEqual(classify("环境风险源分布图"), "planpoint")


class MapSpecTest(unittest.TestCase):
    def test_spec_from_receptor_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            # 点位列默认关闭，本用例专门验证受体点位选择逻辑。
            with patch.dict("os.environ", {"MAP_FIGURE_DRAW_POINTS": "1"}):
                spec, note = build_map_spec("周边环境敏感目标分布图", run)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["kind"], "map")
        self.assertEqual(spec["datum"], "gcj02")
        self.assertEqual(spec["center"], {"lng": 117.633882, "lat": 37.576695})
        self.assertEqual(spec["rings_m"], [1000])
        # 1 km 圈层自动提高缩放级别，画布短边不低于 800 px
        self.assertEqual(spec["zoom"], 16)
        self.assertLess(spec["size"][0], 3200)
        self.assertLess(spec["size"][1], 2200)
        self.assertGreaterEqual(min(spec["size"]), 800)
        self.assertAlmostEqual(spec["size"][0] / spec["size"][1], 3200 / 2200, places=2)
        # 最近优先、去重、跳过“其他”和无坐标点；超出 1 km 圈层的点不标注
        self.assertEqual([point["name"] for point in spec["points"]], ["近景村"])
        self.assertIn("1 个点位", note)

    def test_spec_falls_back_to_report_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "frozen-facts.json", {"base_pack": {"review_required_facts": [
                {"field_path": "company.longitude",
                 "field": {"value": 117.627940}},
                {"field_path": "company.latitude",
                 "field": {"value": 37.576086}},
            ]}})
            spec, note = build_map_spec("项目地理位置图", run)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["datum"], "wgs84")
        self.assertEqual(spec["center"], {"lng": 117.62794, "lat": 37.576086})
        self.assertEqual(spec["rings_m"], [])
        self.assertEqual(spec["points"], [])
        self.assertEqual(spec["zoom"], 14)
        self.assertIn("报告厂址坐标", note)

    def test_missing_center_keeps_placeholder(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec, note = build_map_spec("周边环境敏感目标分布图", Path(tmp))
        self.assertIsNone(spec)
        self.assertIn("缺少厂址坐标", note)

    def test_spec_recovers_source_text_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "frozen-facts.json", {"base_pack": {"source_materials": [
                {"text": "建设地点：阳信县河流镇陆港物流园区7号厂房\n"
                         "（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）"}]}})
            spec, note = build_map_spec("项目地理位置图", run)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["datum"], "wgs84")
        self.assertAlmostEqual(spec["center"]["lng"], 117.62794, places=5)
        self.assertAlmostEqual(spec["center"]["lat"], 37.576086, places=5)

    def test_spec_prefers_unified_location_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "company-location.json", {
                "version": "company-location-v1",
                "project": {"point": {"lng": 118.150537, "lat": 36.81386,
                                      "datum": "gcj02", "source": "geocode"}},
            })
            spec, note = build_map_spec("项目地理位置图", run)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["datum"], "gcj02")
        self.assertEqual(spec["center"], {"lng": 118.150537, "lat": 36.81386})

    def test_radius_from_title(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            with patch.dict("os.environ", {"MAP_FIGURE_DRAW_POINTS": "1"}):
                spec, _ = build_map_spec("周边3km环境敏感目标分布图", run)
        self.assertEqual(spec["rings_m"], [3000])
        # 图题圆圈放宽到 3 km 后，1.2 km 外的受体点重新纳入
        self.assertEqual([point["name"] for point in spec["points"]], ["近景村", "远景村"])

    def test_relation_map_is_close_view_without_rings(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            spec, note = build_map_spec("周边关系图", run)
        self.assertIsNotNone(spec)
        self.assertEqual(spec["kind"], "map")
        self.assertEqual(spec["zoom"], 18)
        self.assertEqual(spec["size"], [1100, 1300])
        self.assertEqual(spec["rings_m"], [])
        self.assertEqual(spec["points"], [])
        self.assertEqual(spec["center"], {"lng": 117.633882, "lat": 37.576695})
        self.assertIn("周边关系近景", note)


class BoundaryTest(unittest.TestCase):
    """运行目录厂界文件接入 map spec。"""

    def test_geojson_boundaries_join_receptor_map(self):
        payload = {
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature",
                 "properties": {"name": "甲公司", "width": 4},
                 "geometry": {"type": "Polygon", "coordinates": [[
                     [117.62, 37.57], [117.63, 37.57],
                     [117.63, 37.58], [117.62, 37.58], [117.62, 37.57]]]}},
                {"type": "Feature",
                 "properties": {"企业名称": "乙公司"},
                 "geometry": {"type": "MultiPolygon", "coordinates": [
                     [[[117.64, 37.57], [117.65, 37.57], [117.65, 37.58]]],
                     [[[117.66, 37.57], [117.67, 37.57], [117.67, 37.58]]],
                 ]}},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            write_json(run / "site-boundaries.geojson", payload)
            spec, note = build_map_spec("周边环境敏感目标分布图", run)

        self.assertIsNotNone(spec)
        self.assertEqual(spec["datum"], "gcj02")
        self.assertEqual(len(spec["polygons"]), 3)
        self.assertEqual([poly.get("name") for poly in spec["polygons"]],
                         ["甲公司", "乙公司", None])
        self.assertEqual(spec["polygons"][0]["width"], 4)
        # GeoJSON 默认 WGS-84，spec 是 GCJ-02，坐标必须先转换。
        expected = wgs84_to_gcj02(117.62, 37.57)
        self.assertAlmostEqual(spec["polygons"][0]["coords"][0][0], expected[0], places=6)
        self.assertAlmostEqual(spec["polygons"][0]["coords"][0][1], expected[1], places=6)
        self.assertIn("叠加厂界 3 块", note)

    def test_simple_json_respects_declared_datum(self):
        payload = {
            "datum": "gcj02",
            "polygons": [
                {"name": "丙公司",
                 "coords": [[117.60, 37.50], [117.61, 37.50], [117.61, 37.51]],
                 "color": "#ff0000", "fill": [255, 0, 0, 40]},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            write_json(run / "map-polygons.json", payload)
            spec, _ = build_map_spec("周边环境敏感目标分布图", run)

        polygon = spec["polygons"][0]
        self.assertEqual(polygon["name"], "丙公司")
        self.assertAlmostEqual(polygon["coords"][0][0], 117.60, places=6)
        self.assertAlmostEqual(polygon["coords"][0][1], 37.50, places=6)
        self.assertEqual(tuple(polygon["color"]), (255, 0, 0, 255))
        self.assertEqual(tuple(polygon["fill"]), (255, 0, 0, 40))

    def test_location_map_also_accepts_boundaries(self):
        payload = {"type": "Polygon", "coordinates": [[
            [117.62, 37.57], [117.63, 37.57], [117.63, 37.58]]]}
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "frozen-facts.json", {"base_pack": {"review_required_facts": [
                {"field_path": "company.longitude", "field": {"value": 117.627940}},
                {"field_path": "company.latitude", "field": {"value": 37.576086}},
            ]}})
            write_json(run / "site-boundaries.geojson", payload)
            spec, note = build_map_spec("项目地理位置图", run)

        self.assertEqual(spec["datum"], "wgs84")
        self.assertEqual(len(spec["polygons"]), 1)
        # WGS-84 输入直接留在 spec，由渲染器统一转 GCJ-02。
        self.assertAlmostEqual(spec["polygons"][0]["coords"][0][0], 117.62, places=6)
        self.assertIn("叠加厂界 1 块", note)

    def test_invalid_boundary_file_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            (run / "site-boundaries.geojson").write_text("not json", encoding="utf-8")
            polygons, note = load_boundaries(run, target_datum="gcj02")
            spec, spec_note = build_map_spec("周边环境敏感目标分布图", run)

        self.assertEqual(polygons, [])
        self.assertIn("无法解析", note)
        self.assertEqual(spec["polygons"], [])
        self.assertIn("无法解析", spec_note)

    def test_polygon_limit(self):
        payload = {"polygons": [
            {"name": f"企业{index}", "coords": [
                [117.60 + index / 1000, 37.50], [117.601 + index / 1000, 37.50],
                [117.601 + index / 1000, 37.501]]}
            for index in range(5)
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "map-polygons.json", payload)
            with patch.dict("os.environ", {"MAP_FIGURE_MAX_POLYGONS": "2"}):
                polygons, _ = load_boundaries(run, target_datum="wgs84")

        self.assertEqual(len(polygons), 2)

    def test_env_override_locates_boundary_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            boundary = run / "custom" / "parcels.json"
            write_json(boundary, {"polygons": [{
                "name": "丁公司",
                "coords": [[117.60, 37.50], [117.61, 37.50], [117.61, 37.51]],
            }]})
            with patch.dict("os.environ", {"MAP_FIGURE_POLYGONS": str(boundary)}):
                polygons, note = load_boundaries(run, target_datum="wgs84")
            self.assertEqual(len(polygons), 1)
            self.assertIn("parcels.json", note)

            with patch.dict("os.environ", {"MAP_FIGURE_POLYGONS": "missing.geojson"}):
                polygons, note = load_boundaries(run, target_datum="wgs84")
            self.assertEqual(polygons, [])
            self.assertIn("不存在", note)

    def test_render_accepts_json_roundtrip_colors(self):
        spec = {
            "kind": "map",
            "center": {"lng": 117.62, "lat": 37.57},
            "datum": "gcj02",
            "size": [320, 220],
            "zoom": 13,
            "polygons": [{
                "name": "甲公司",
                "coords": [[117.61, 37.56], [117.62, 37.56], [117.62, 37.57]],
                "color": [214, 32, 28, 255],
                "fill": [214, 32, 28, 40],
                "label_color": [255, 0, 0, 255],
            }],
            "style": {"show_north": False},
        }
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "map.png"
            path = render_map(spec, out, tiles=StubTiles())
            self.assertTrue(path.is_file())


class MapRenderTest(unittest.TestCase):
    def test_render_map_writes_png(self):
        spec = build_spec(117.627940, 37.576086, size=(640, 420), zoom=13)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "map.png"
            path = render_map(spec, out, tiles=StubTiles())
            self.assertTrue(path.is_file())
            with Image.open(path) as image:
                self.assertEqual(image.size, (640, 420))

    def test_village_boxes_detected_from_ocr_and_buildings(self):
        from app.figures.mapfig.extraction import RectangleProvider
        from app.figures.mapfig.village_boxes import detect_village_boxes

        def fake_ocr(_image):
            return [
                {"box": [830, 560, 890, 586], "text": "汪家村", "score": 0.99},
                {"box": [1430, 560, 1490, 586], "text": "远处村", "score": 0.99},
                {"box": [400, 400, 520, 426], "text": "阳信火车站", "score": 0.99},
                {"box": [760, 610, 820, 636], "text": "·测试村村民委员会", "score": 0.95},
            ]

        # RectangleProvider 的掩膜坐标系是 512x512 的 z18 影像，中心对应村名注记
        boxes = detect_village_boxes(
            (117.62794, 37.576086),
            zoom=16, size=(1722, 1184), radius_m=1000,
            tiles=StubTiles(),
            provider=RectangleProvider([(200, 200, 312, 312)]),
            ocr_fn=fake_ocr,
            patch_px=512,
        )
        names = sorted(box["name"] for box in boxes)
        # 远处村在 1 km 圈层外；“车站”不是村名，应忽略；“·测试村村民委员会”去掉后缀后配对
        self.assertEqual(names, ["汪家村", "测试村"])
        for box in boxes:
            self.assertEqual(len(box["coords"]), 4)
            self.assertGreaterEqual(box["buildings"], 1)
            self.assertGreater(box["distance_m"], 0)
            self.assertTrue(box["distance_text"].endswith("米"))
        wang = next(box for box in boxes if box["name"] == "汪家村")
        x0, y0, x1, y1 = wang["bbox_px"]
        # 建筑框围绕村名注记中心（861, 592）附近
        self.assertLess(x0, 861)
        self.assertGreater(x1, 861)
        self.assertLess(y0, 592)
        self.assertGreater(y1, 592)

    def test_render_village_boxes_draws_without_error(self):
        spec = build_spec(117.62794, 37.576086, size=(640, 420), zoom=16,
                          radius_m=1000, style={"village_boxes": True})
        from app.figures.mapfig.village_boxes import VILLAGE_COLOR, VILLAGE_FILL
        box_coords = [(117.628, 37.577), (117.629, 37.577),
                      (117.629, 37.578), (117.628, 37.578)]
        with patch("app.figures.mapfig.village_boxes.detect_village_boxes",
                   return_value=[{"name": "汪家村", "coords": box_coords,
                                  "bbox_px": [300, 150, 340, 190], "buildings": 3,
                                  "distance_m": 585.0, "distance_text": "585米"}]), \
                tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "map.png"
            path = render_map(spec, out, tiles=StubTiles())
            self.assertTrue(path.is_file())
        self.assertEqual(VILLAGE_COLOR, (0, 170, 110, 255))
        self.assertEqual(VILLAGE_FILL, (0, 170, 110, 45))

    def test_figure_render_dispatches_map_spec(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "map.png"
            with patch("app.figures.mapfig.render_map", return_value=out) as renderer:
                result = render({"kind": "map"}, out)
        renderer.assert_called_once()
        self.assertEqual(result, out)


class MapPlanningTest(unittest.TestCase):
    def test_plan_figures_writes_map_record_and_spec(self):
        markdown = "【图件：周边环境敏感目标分布图】（占位）\n图2.2-1 周边环境敏感目标分布图"
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            figures = run / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            records = index["figures"]
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record["kind"], "map")
            self.assertEqual(record["status"], "needs_review")
            spec_path = figures / record["spec_file"]
            self.assertTrue(spec_path.is_file())
            spec = json.loads(spec_path.read_text(encoding="utf-8"))
            self.assertEqual(spec["kind"], "map")
            self.assertTrue((figures / "index.json").is_file())


if __name__ == "__main__":
    unittest.main()
