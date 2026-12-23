"""建筑候选提取骨架：掩膜多边形化、坐标反算与 GeoJSON 输出。

不联网、不依赖模型：用桩瓦片 + 矩形提取器验证整条链路。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:  # 提取链路依赖 numpy/OpenCV；缺失时跳过，不影响其他图件测试
    import cv2  # noqa: F401
    import numpy  # noqa: F401
    HAVE_CV = True
except ImportError:  # pragma: no cover - 取决于部署环境
    HAVE_CV = False

from app.figures.mapfig.boundaries import load_boundaries, load_candidates  # noqa: E402
from app.figures.mapfig.extraction import (  # noqa: E402
    OnnxSegmentationProvider,
    RectangleProvider,
    build_provider,
    extract_candidates,
    maybe_extract_boundaries,
    provider_from_env,
    write_candidates,
)
from app.figures.maps import build_map_spec  # noqa: E402

CENTER = (117.633882, 37.576695)


class StubTiles:
    def stitch(self, lng, lat, zoom, width, height, layers=("img", "cia")):
        return Image.new("RGBA", (width, height), (120, 140, 110, 255))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def receptor_payload() -> dict:
    return {"location": {"lng": CENTER[0], "lat": CENTER[1]}, "rows": []}


@unittest.skipUnless(HAVE_CV, "需要 numpy 与 OpenCV")
class ExtractionTest(unittest.TestCase):
    def test_rectangle_mask_becomes_polygon_at_center(self):
        provider = RectangleProvider([(156, 156, 356, 356)])
        result = extract_candidates(
            CENTER, zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=200)

        self.assertEqual(result.provider, "rectangle")
        self.assertEqual(len(result.polygons), 1)
        polygon = result.polygons[0]
        self.assertGreater(polygon.area_m2, 1000)
        self.assertGreaterEqual(len(polygon.coords), 3)
        mean_lng = sum(point[0] for point in polygon.coords) / len(polygon.coords)
        mean_lat = sum(point[1] for point in polygon.coords) / len(polygon.coords)
        # 矩形在画布正中，反算后应落在中心点附近。
        self.assertAlmostEqual(mean_lng, CENTER[0], places=2)
        self.assertAlmostEqual(mean_lat, CENTER[1], places=2)
        self.assertIn("提取候选 1 块", result.note)

    def test_min_area_filters_small_blobs(self):
        provider = RectangleProvider([(250, 250, 260, 260), (300, 300, 340, 340)])
        result = extract_candidates(
            CENTER, zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=500)
        # 10x10 像素约 22 m²、40x40 像素约 350 m²，都达不到 500 m²。
        self.assertEqual(result.polygons, [])

    def test_write_geojson_then_boundaries_loader_reads_it(self):
        provider = RectangleProvider([(156, 156, 356, 356)])
        result = extract_candidates(
            CENTER, zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=200)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site-boundaries.geojson"
            write_candidates(result, out)
            self.assertTrue(out.is_file())
            polygons, note = load_boundaries(tmp, target_datum="wgs84")

        self.assertEqual(len(polygons), 1)
        self.assertIn("site-boundaries.geojson", note)
        self.assertEqual(polygons[0]["coords"][0][0],
                         polygons[0]["coords"][-1][0])

    def test_gcj02_center_is_converted_before_tiling(self):
        from app.figures.mapfig import wgs84_to_gcj02

        center_gcj = wgs84_to_gcj02(*CENTER)
        provider = RectangleProvider([(156, 156, 356, 356)])
        wgs = extract_candidates(
            CENTER, zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=200)
        gcj = extract_candidates(
            center_gcj, datum="gcj02", zoom=18, size=(512, 512),
            provider=provider, tiles=StubTiles(), min_area_m2=200)
        self.assertEqual(len(wgs.polygons), len(gcj.polygons))
        self.assertAlmostEqual(
            wgs.polygons[0].coords[0][0], gcj.polygons[0].coords[0][0], places=5)
        self.assertAlmostEqual(
            wgs.polygons[0].coords[0][1], gcj.polygons[0].coords[0][1], places=5)

    def test_write_geojson_sets_name(self):
        provider = RectangleProvider([(156, 156, 356, 356)])
        result = extract_candidates(
            CENTER, zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=200)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site-boundaries.geojson"
            write_candidates(result, out, name="测试公司")
            polygons, _ = load_boundaries(tmp, target_datum="wgs84")
        self.assertEqual(polygons[0]["name"], "测试公司")

    def test_maybe_extract_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            with patch.dict("os.environ", {
                    "MAP_EXTRACT_ENABLED": "0", "MAP_FIGURE_POLYGONS": ""}):
                note = maybe_extract_boundaries(
                    run, CENTER, "gcj02",
                    provider=RectangleProvider([(156, 156, 356, 356)]),
                    tiles=StubTiles())
            self.assertEqual(note, "")
            self.assertFalse((run / "site-boundaries.geojson").exists())

    def test_maybe_extract_writes_candidates_for_run_center(self):
        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
            "MAP_EXTRACT_ZOOM": "18",
        }
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            with patch.dict("os.environ", env):
                note = maybe_extract_boundaries(
                    run, CENTER, "gcj02",
                    provider=RectangleProvider([(156, 156, 356, 356)]),
                    tiles=StubTiles())
                polygons, _ = load_boundaries(run)

        self.assertIn("自动提取", note)
        self.assertEqual(len(polygons), 1)

    def test_maybe_extract_keeps_only_center_candidate_as_site(self):
        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
            "MAP_EXTRACT_ZOOM": "18",
        }
        provider = RectangleProvider([(0, 0, 80, 80), (156, 156, 356, 356)])
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            with patch.dict("os.environ", env):
                note = maybe_extract_boundaries(
                    run, CENTER, "gcj02", company_name="测试企业",
                    provider=provider, tiles=StubTiles())
                site, _ = load_boundaries(run)
                candidates, _ = load_candidates(run)

        self.assertIn("自动提取", note)
        self.assertEqual(len(site), 1)
        self.assertEqual(site[0].get("name"), "测试企业")
        self.assertEqual(len(candidates), 1)
        self.assertNotEqual(candidates[0].get("name"), "测试企业")
        self.assertEqual(candidates[0].get("width"), 3)

    def test_candidate_names_follow_receptor_poi(self):
        from app.figures.mapfig.map_tiles import wgs84_to_gcj02

        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
            "MAP_EXTRACT_ZOOM": "18",
        }
        provider = RectangleProvider([(0, 0, 80, 80), (156, 156, 356, 356)])
        result = extract_candidates(
            CENTER, datum="gcj02", zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=200)
        corner = min(result.polygons, key=lambda item: item.area_m2)
        lng = sum(point[0] for point in corner.coords) / len(corner.coords)
        lat = sum(point[1] for point in corner.coords) / len(corner.coords)
        poi_lng, poi_lat = wgs84_to_gcj02(lng, lat)

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", {
                "location": {"lng": poi_lng, "lat": poi_lat},
                "rows": [{
                    "category": "周边企业", "name": "邻厂有限公司",
                    "lng": poi_lng, "lat": poi_lat, "distance_m": 10,
                }],
            })
            with patch.dict("os.environ", env):
                maybe_extract_boundaries(
                    run, CENTER, "gcj02", company_name="测试企业",
                    provider=provider, tiles=StubTiles())
                candidates, _ = load_candidates(run)

        names = [item.get("name") for item in candidates]
        self.assertIn("邻厂有限公司", names)

    def test_manual_building_labels_name_candidates(self):
        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
            "MAP_EXTRACT_ZOOM": "18",
        }
        provider = RectangleProvider([(0, 0, 80, 80), (156, 156, 356, 356)])
        result = extract_candidates(
            CENTER, datum="gcj02", zoom=18, size=(512, 512), provider=provider,
            tiles=StubTiles(), min_area_m2=200)
        corner = min(result.polygons, key=lambda item: item.area_m2)
        lng = sum(point[0] for point in corner.coords) / len(corner.coords)
        lat = sum(point[1] for point in corner.coords) / len(corner.coords)

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "building-labels.json", {
                "datum": "wgs84",
                "points": [{"name": "人工补标公司", "lng": lng, "lat": lat}],
            })
            with patch.dict("os.environ", env):
                maybe_extract_boundaries(
                    run, CENTER, "gcj02", company_name="测试企业",
                    provider=provider, tiles=StubTiles())
                candidates, _ = load_candidates(run)

        self.assertIn("人工补标公司", [item.get("name") for item in candidates])

    def test_label_candidates_handles_gcj02_target_datum(self):
        from app.figures.mapfig.extraction import label_candidates
        from app.figures.mapfig.map_tiles import wgs84_to_gcj02

        center = (117.62794, 37.576086)
        ring_wgs = [
            (center[0] - 0.001, center[1] - 0.001),
            (center[0] + 0.001, center[1] - 0.001),
            (center[0] + 0.001, center[1] + 0.001),
            (center[0] - 0.001, center[1] + 0.001),
        ]
        polygon = {"coords": [wgs84_to_gcj02(lng, lat) for lng, lat in ring_wgs]}
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "building-labels.json", {
                "datum": "wgs84",
                "points": [{"name": "补标企业", "lng": center[0], "lat": center[1]}],
            })
            named = label_candidates(run, [polygon], target_datum="gcj02")

        self.assertEqual(named, 1)
        self.assertEqual(polygon["name"], "补标企业")

    def test_location_map_fits_canvas_to_site_boundary(self):
        ring = [
            [CENTER[0] - 0.0003, CENTER[1] - 0.0003],
            [CENTER[0] + 0.0003, CENTER[1] - 0.0003],
            [CENTER[0] + 0.0003, CENTER[1] + 0.0003],
            [CENTER[0] - 0.0003, CENTER[1] + 0.0003],
            [CENTER[0] - 0.0003, CENTER[1] - 0.0003],
        ]
        env = {
            "MAP_EXTRACT_ENABLED": "0",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_FIGURE_SIZE": "2400x1600",
            "MAP_FIGURE_ZOOM": "18",
            "MAP_FIGURE_FIT_SITE": "1",
            "MAP_FIGURE_SITE_MIN_PX": "1000",
            "MAP_FIGURE_SITE_MARGIN": "6",
        }
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "frozen-facts.json", {"base_pack": {"company": {
                "name": "测试企业", "longitude": CENTER[0], "latitude": CENTER[1],
            }}})
            write_json(run / "site-boundaries.geojson", {
                "type": "FeatureCollection", "features": [{
                    "type": "Feature", "properties": {"name": "测试企业"},
                    "geometry": {"type": "Polygon", "coordinates": [ring]},
                }],
            })
            with patch.dict("os.environ", env):
                spec, note = build_map_spec("项目地理位置图", run)

        self.assertEqual(spec["size"], [1000, 667])
        self.assertIn("按中心厂区自适应画布 1000x667", note)

    def test_company_name_from_review_required_facts(self):
        from app.figures.maps import _company_name

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "frozen-facts.json", {"base_pack": {
                "review_required_facts": [{
                    "field_path": "company.name",
                    "field": {"value": "测试企业"},
                }],
            }})
            self.assertEqual(_company_name(run), "测试企业")

    def test_no_center_candidate_does_not_write_site_boundary(self):
        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
            "MAP_EXTRACT_ZOOM": "18",
        }
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            with patch.dict("os.environ", env):
                note = maybe_extract_boundaries(
                    run, CENTER, "gcj02",
                    provider=RectangleProvider([(0, 0, 100, 100)]),
                    tiles=StubTiles())

            self.assertFalse((run / "site-boundaries.geojson").exists())
            candidates, _ = load_candidates(run)
        self.assertIn("没有找到包含中心点", note)
        self.assertEqual(len(candidates), 1)

    def test_maybe_extract_keeps_existing_file(self):
        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
        }
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            existing = run / "site-boundaries.geojson"
            original = '{"type": "FeatureCollection", "features": []}'
            existing.write_text(original, encoding="utf-8")
            with patch.dict("os.environ", env):
                note = maybe_extract_boundaries(
                    run, CENTER, "gcj02",
                    provider=RectangleProvider([(156, 156, 356, 356)]),
                    tiles=StubTiles())
            self.assertIn("跳过", note)
            self.assertEqual(existing.read_text(encoding="utf-8"), original)

    def test_build_map_spec_auto_extracts_from_company_center(self):
        env = {
            "MAP_EXTRACT_ENABLED": "1",
            "MAP_FIGURE_POLYGONS": "",
            "MAP_EXTRACT_SIZE": "512x512",
            "MAP_EXTRACT_ZOOM": "18",
        }
        provider = RectangleProvider([(156, 156, 356, 356)])
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            write_json(run / "receptor-lookup.json", receptor_payload())
            with patch.dict("os.environ", env), \
                    patch("app.figures.mapfig.extraction.provider_from_env",
                          return_value=provider), \
                    patch("app.figures.mapfig.extraction.TiandituTiles", StubTiles):
                spec, note = build_map_spec("周边环境敏感目标分布图", run)

        self.assertEqual(len(spec["polygons"]), 1)
        self.assertIn("自动提取", note)
        self.assertIn("叠加厂界 1 块", note)

    def test_dinov3_preset_parameters(self):
        provider = OnnxSegmentationProvider.dinov3_buildings(
            model_path="unused.onnx")
        self.assertEqual(provider.input_size, (256, 256))
        self.assertEqual(provider.threshold, 0.4371)
        self.assertTrue(provider.sliding_window)
        self.assertEqual(provider.stride, 192)
        self.assertEqual(tuple(provider.mean), (0.485, 0.456, 0.406))
        self.assertEqual(tuple(provider.std), (0.229, 0.224, 0.225))
        self.assertEqual(provider.building_class, 0)

    def test_provider_names(self):
        self.assertTrue(build_provider("dinov3-buildings").sliding_window)
        self.assertTrue(build_provider("dinov3").sliding_window)
        self.assertFalse(build_provider("onnx").sliding_window)
        with self.assertRaises(ValueError):
            build_provider("unknown")
        with patch.dict("os.environ", {"MAP_EXTRACT_PROVIDER": "dinov3-buildings"}):
            self.assertTrue(provider_from_env().sliding_window)

    def test_sliding_window_positions_cover_edges(self):
        self.assertEqual(
            OnnxSegmentationProvider._positions(1024, 256, 192),
            [0, 192, 384, 576, 768])
        self.assertEqual(OnnxSegmentationProvider._positions(200, 256, 192), [0])

    def test_sliding_window_accumulates_probabilities(self):
        import numpy as np

        provider = OnnxSegmentationProvider.dinov3_buildings(model_path="unused.onnx")
        provider._session = object()  # 跳过模型加载，直接验证滑窗拼接
        with patch.object(provider, "_predict",
                          return_value=np.full((256, 256), 0.9, np.float32)):
            mask = provider.infer(Image.new("RGB", (512, 512)))
        self.assertEqual(mask.size, (512, 512))
        self.assertEqual(mask.getpixel((0, 0)), 255)
        self.assertEqual(mask.getpixel((511, 511)), 255)

        with patch.object(provider, "_predict",
                          return_value=np.full((256, 256), 0.4, np.float32)):
            empty = provider.infer(Image.new("RGB", (512, 512)))
        self.assertEqual(empty.getpixel((256, 256)), 0)

    def test_onnx_provider_requires_model(self):
        provider = OnnxSegmentationProvider(model_path="missing.onnx")
        with self.assertRaises(RuntimeError):
            provider.infer(Image.new("RGB", (64, 64)))

    def test_multiclass_softmax_selects_building_class(self):
        import numpy as np

        provider = OnnxSegmentationProvider(model_path="unused.onnx", threshold=0.5)
        logits = np.full((1, 3, 4, 4), -5.0, dtype=np.float32)
        logits[0, 0, 1:3, 1:3] = 5.0
        mask = provider.postprocess(logits, (4, 4))
        self.assertEqual(mask.getpixel((1, 1)), 255)
        self.assertEqual(mask.getpixel((0, 0)), 0)

    def test_building_class_can_be_overridden(self):
        import numpy as np

        provider = OnnxSegmentationProvider(
            model_path="unused.onnx", threshold=0.5, building_class=2)
        logits = np.full((1, 3, 4, 4), -5.0, dtype=np.float32)
        logits[0, 2, 1:3, 1:3] = 5.0
        mask = provider.postprocess(logits, (4, 4))
        self.assertEqual(mask.getpixel((1, 1)), 255)

    def test_postprocess_thresholds_logits(self):
        import numpy as np

        provider = OnnxSegmentationProvider(model_path="unused.onnx")
        logits = np.zeros((1, 1, 8, 8), dtype=np.float32)
        logits[0, 0, 2:6, 2:6] = 10.0
        mask = provider.postprocess(logits, (8, 8))
        self.assertEqual(mask.mode, "L")
        self.assertEqual(mask.getpixel((4, 4)), 255)
        self.assertEqual(mask.getpixel((0, 0)), 0)


class DownloadScriptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util

        script = (Path(__file__).resolve().parents[3]
                  / "scripts" / "download_extract_model.py")
        spec = importlib.util.spec_from_file_location(
            "download_extract_model", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.module = module

    def test_pinned_metadata(self):
        self.assertEqual(self.module.EXPECTED_SIZE, 219_574_600)
        self.assertEqual(len(self.module.EXPECTED_SHA256), 64)

    def test_mirror_url(self):
        self.assertEqual(
            self.module.model_url("https://hf-mirror.com/"),
            "https://hf-mirror.com/geobase/dinov3s-buildings"
            "/resolve/main/onnx/model.onnx")

    def test_verify_rejects_wrong_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.onnx"
            path.write_bytes(b"x")
            self.assertFalse(self.module.verify(path))


if __name__ == "__main__":
    unittest.main()
