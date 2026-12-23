"""应急疏散路线图：分类、发现清洗、路线/符号校验、方向箭头渲染与流水线。不联网。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.figures.contracts import classify, planpoint_kind  # noqa: E402
from app.figures.planpoint import discover as discover_module  # noqa: E402
from app.figures.planpoint import integration  # noqa: E402
from app.figures.planpoint import verify as verify_module  # noqa: E402
from app.figures.planpoint.ocr import OcrLine  # noqa: E402
from app.figures.planner import plan_figures  # noqa: E402
from app.figures.render import render  # noqa: E402
from app.figures.service import render_index  # noqa: E402


def make_line(index: int, text: str, x0: float, y0: float, x1: float, y1: float) -> OcrLine:
    return OcrLine(index=index, text=text, score=0.99, box=[],
                   cx=(x0 + x1) / 2, cy=(y0 + y1) / 2,
                   x0=x0, y0=y0, x1=x1, y1=y1)


def make_base(path: Path, size=(400, 300)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, "white").save(path)
    return path


def fake_discover(kind, lines, image_path, *, pass_index=0, model=None,
                  max_edge=1600, timeout=180):
    return {
        "sufficient": True,
        "reason": "",
        "lines": [
            {"id": "l1", "role": "main", "name": "车间疏散路线",
             "points": [[0.10, 0.50], [0.50, 0.50], [0.85, 0.50]],
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "从车间沿通道向厂区大门疏散", "confidence": 0.9},
            {"id": "l2", "role": "alternate", "name": "仓库备用疏散路线",
             "points": [[0.20, 0.80], [0.80, 0.80]],
             "evidence_type": "rule", "evidence_ocr": None,
             "evidence": "仓库次出口向北侧空地疏散", "confidence": 0.75},
        ],
        "annotations": [
            {"id": "a1", "role": "assembly", "name": "集合点", "x": 0.85, "y": 0.30,
             "evidence_type": "ocr", "evidence_ocr": "集合点",
             "evidence": "图上标注集合点", "confidence": 0.92},
            {"id": "a2", "role": "exit", "name": "厂区大门", "x": 0.85, "y": 0.50,
             "evidence_type": "ocr", "evidence_ocr": "大门",
             "evidence": "图上标注大门", "confidence": 0.88},
            {"id": "a3", "role": "warning", "name": "警戒范围", "x": 0.50, "y": 0.20,
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "事故池周边设警戒", "confidence": 0.7},
        ],
        "excluded": [],
        "gaps": [],
    }


class EvacuationClassifyTest(unittest.TestCase):
    def test_evacuation_titles_are_planpoint(self):
        for title in ("应急疏散路线图", "厂区疏散路线图", "紧急逃生路线图", "人员疏散图"):
            self.assertEqual(classify(title), "planpoint", title)
            self.assertEqual(planpoint_kind(title), "evacuation", title)

    def test_other_base_maps_stay_real(self):
        for title in ("厂区平面布置图", "雨水管网图", "事故废水走向图"):
            self.assertEqual(classify(title), "real", title)


class EvacuationDiscoveryTest(unittest.TestCase):
    def test_prompt_mentions_direction_lines_and_symbols(self):
        prompt = discover_module.build_prompt("evacuation", [])
        self.assertIn('"lines"', prompt)
        self.assertIn("疏散方向", prompt)
        self.assertIn("集合点", prompt)
        self.assertIn("警戒", prompt)
        self.assertIn("安全出口", prompt)

    def test_clean_keeps_routes_and_symbols(self):
        cleaned = discover_module._clean({
            "sufficient": True,
            "reason": "",
            "lines": [
                {"id": "l1", "role": "main", "name": "车间疏散路线",
                 "points": [[0.1, 0.5], [0.9, 0.5]], "evidence_type": "visual",
                 "evidence": "通道", "confidence": 0.9},
                {"id": "l2", "role": "weird", "name": "",
                 "points": [[0.1, 0.1], [0.1, 0.1], [0.4, 0.4]],
                 "evidence_type": "rule", "evidence": "推断", "confidence": 0.7},
                {"id": "l3", "role": "main", "name": "点太少",
                 "points": [[0.1, 0.2]], "evidence_type": "visual"},
            ],
            "annotations": [
                {"id": "a1", "role": "assembly", "name": "集合点", "x": 0.8, "y": 0.3,
                 "evidence_type": "ocr", "evidence_ocr": "集合点", "evidence": "标注",
                 "confidence": 0.9},
                {"id": "a2", "role": "exit", "name": "大门", "x": 0.9, "y": 0.5,
                 "evidence_type": "ocr", "evidence_ocr": "大门", "evidence": "标注",
                 "confidence": 0.8},
                {"id": "a3", "role": "warning", "name": "越界", "x": 1.5, "y": 0.5,
                 "evidence_type": "visual"},
            ],
            "excluded": [],
            "gaps": [],
        }, "evacuation")
        self.assertTrue(cleaned["sufficient"])
        self.assertEqual(len(cleaned["lines"]), 2)
        self.assertEqual(cleaned["lines"][1]["role"], "other")
        self.assertEqual(cleaned["lines"][1]["name"], "其他路线")
        self.assertEqual(cleaned["lines"][1]["points"], [[0.1, 0.1], [0.4, 0.4]])
        self.assertEqual([a["name"] for a in cleaned["annotations"]], ["集合点", "大门"])

    def test_clean_without_objects_is_insufficient(self):
        cleaned = discover_module._clean(
            {"sufficient": True, "lines": [], "annotations": [], "gaps": ["底图无房间和出口"]},
            "evacuation")
        self.assertFalse(cleaned["sufficient"])
        self.assertEqual(cleaned["lines"], [])
        self.assertEqual(cleaned["gaps"], ["底图无房间和出口"])


class EvacuationVerifyTest(unittest.TestCase):
    def test_exit_and_gate_names_are_allowed(self):
        lines = [make_line(0, "大门", 0.80, 0.48, 0.86, 0.52),
                 make_line(1, "图例", 0.80, 0.80, 0.86, 0.84)]
        annotations = [
            {"id": "a1", "role": "exit", "name": "厂区大门", "x": 0.83, "y": 0.50,
             "evidence_type": "ocr", "evidence_ocr": "大门", "evidence": "标注",
             "confidence": 0.9},
            {"id": "a2", "role": "other", "name": "图例", "x": 0.82, "y": 0.82,
             "evidence_type": "visual", "evidence": "图例说明", "confidence": 0.6},
        ]
        kept, dropped = verify_module.validate_pass("evacuation", annotations, lines, 400)
        self.assertEqual([item["name"] for item in kept], ["厂区大门"])
        self.assertIn("图例", " ".join(item["drop_reason"] for item in dropped))

    def test_rule_route_is_kept_and_flagged_for_review(self):
        ocr_lines = [make_line(0, "生产车间", 0.10, 0.45, 0.25, 0.55)]
        raw = [{"id": "l1", "role": "main", "name": "车间疏散路线",
                "points": [[0.2, 0.5], [0.9, 0.5]], "evidence_type": "rule",
                "evidence": "从生产车间沿主通道向东侧大门疏散", "confidence": 0.75}]
        kept, dropped = verify_module.validate_lines("evacuation", raw, ocr_lines, 400, 300)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["review"], "review")
        self.assertIn("标准布置规律", kept[0]["note"])

    def test_opposite_direction_between_passes_is_flagged(self):
        a = [{"id": "l1", "role": "main", "name": "车间疏散路线",
              "points": [[0.1, 0.5], [0.9, 0.5]], "evidence_type": "visual",
              "evidence": "向东", "confidence": 0.9, "review": "review"}]
        b = [{"id": "l1", "role": "main", "name": "车间疏散路线",
              "points": [[0.9, 0.5], [0.1, 0.5]], "evidence_type": "visual",
              "evidence": "向西", "confidence": 0.8, "review": "review"}]
        merged = verify_module.merge_lines(a, b, "evacuation")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["review"], "review")
        self.assertIn("方向不一致", merged[0]["note"])

    def test_verify_combines_routes_and_symbols(self):
        ocr_lines = [make_line(0, "集合点", 0.78, 0.28, 0.86, 0.32)]
        pass_a = {
            "sufficient": True, "reason": "",
            "lines": [{"id": "l1", "role": "main", "name": "车间疏散路线",
                       "points": [[0.1, 0.5], [0.85, 0.5]], "evidence_type": "visual",
                       "evidence": "沿通道向东", "confidence": 0.9}],
            "annotations": [{"id": "a1", "role": "assembly", "name": "集合点",
                             "x": 0.8, "y": 0.3, "evidence_type": "ocr",
                             "evidence_ocr": "集合点", "evidence": "标注",
                             "confidence": 0.9}],
            "gaps": [],
        }
        verdict = verify_module.verify("evacuation", pass_a, pass_a, ocr_lines, (400, 300))
        self.assertTrue(verdict["sufficient"])
        self.assertEqual(len(verdict["lines"]), 1)
        self.assertEqual(len(verdict["annotations"]), 1)
        self.assertEqual(verdict["annotations"][0]["review"], "ok")

        empty = {"sufficient": False, "reason": "", "lines": [], "annotations": [],
                 "gaps": ["底图无法辨认出口"]}
        verdict = verify_module.verify("evacuation", empty, empty, ocr_lines, (400, 300))
        self.assertFalse(verdict["sufficient"])
        self.assertEqual(verdict["lines"], [])


class EvacuationRenderTest(unittest.TestCase):
    def test_render_draws_routes_arrows_symbols_and_legend(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            make_base(run / "plan-base.png", (800, 600))
            spec = {
                "kind": "planpoint",
                "figure_type": "evacuation",
                "title": "应急疏散路线图",
                "marker": "evacuation",
                "base": "planpoint/base.png",
                "base_sha256": "",
                "image_size": [800, 600],
                "sufficient": True,
                "lines": [
                    {"id": "l1", "role": "main", "name": "车间疏散路线",
                     "points": [[0.10, 0.40], [0.90, 0.40]], "review": "review"},
                    {"id": "l2", "role": "alternate", "name": "备用疏散路线",
                     "points": [[0.10, 0.70], [0.90, 0.70]], "review": "review"},
                ],
                "annotations": [
                    {"id": "a1", "role": "assembly", "name": "集合点",
                     "x": 0.90, "y": 0.20, "review": "ok"},
                    {"id": "a2", "role": "exit", "name": "厂区大门",
                     "x": 0.90, "y": 0.40, "review": "review"},
                    {"id": "a3", "role": "warning", "name": "警戒范围",
                     "x": 0.30, "y": 0.20, "review": "review"},
                    {"id": "a4", "role": "windsock", "name": "风向标",
                     "x": 0.15, "y": 0.15, "review": "ok"},
                ],
                "stats": {"annotations": 6, "auto_ok": 2, "review": 4},
            }
            figures = run / "figures"
            base_dir = figures / "planpoint"
            base_dir.mkdir(parents=True)
            (base_dir / "base.png").write_bytes((run / "plan-base.png").read_bytes())
            out = figures / "png" / "fig-evacuation.png"
            render(spec, out)
            self.assertTrue(out.is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (800, 600))
                # 主疏散路线位于 y=0.40 -> 240px，颜色偏绿。
                main_pixel = image.getpixel((240, 240))
                self.assertGreater(main_pixel[1], main_pixel[0] + 20)
                # 终点附近应有方向箭头（比线更宽，覆盖线上下方的绿色像素）。
                arrow_pixel = image.getpixel((712, 238))
                self.assertGreater(arrow_pixel[1], arrow_pixel[0] + 20)
                # 右下角应绘制图例面板。
                region = image.crop((600, 420, 800, 600)).convert("RGB")
                diff = ImageChops.difference(
                    region, Image.new("RGB", region.size, "white")).getbbox()
                self.assertIsNotNone(diff)


class EvacuationPipelineTest(unittest.TestCase):
    def _lines_patch(self):
        lines = [make_line(0, "生产车间", 0.08, 0.45, 0.25, 0.55),
                 make_line(1, "安全出口", 0.80, 0.45, 0.90, 0.55),
                 make_line(2, "集合点", 0.78, 0.25, 0.88, 0.31)]
        return patch.object(integration, "run_ocr", return_value=((400, 300), lines))

    def test_plan_and_render_evacuation_through_pipeline(self):
        markdown = "【图件：应急疏散路线图】（占位）\n图11.1-2 应急疏散路线图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": "", "PLANPOINT_ENABLED": "1"},
                           clear=False):
            run = Path(tmp)
            make_base(run / "plan-base.png")
            figures = run / "figures"
            with self._lines_patch(), patch.object(integration, "discover", fake_discover):
                index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "needs_review")
            self.assertEqual(record["extra"]["planpoint"]["figure_type"], "evacuation")
            self.assertEqual(record["extra"]["planpoint"]["lines"], 2)
            self.assertEqual(record["extra"]["planpoint"]["symbols"], 3)
            spec = json.loads((figures / record["spec_file"]).read_text(encoding="utf-8"))
            self.assertEqual(spec["figure_type"], "evacuation")
            self.assertEqual(len(spec["lines"]), 2)
            self.assertEqual(spec["stats"]["lines"], 2)
            self.assertEqual(spec["stats"]["symbols"], 3)

            rendered = render_index(index, figures)
            record = rendered["figures"][0]
            self.assertEqual(record["status"], "rendered")
            png = figures / record["png_file"]
            self.assertTrue(png.is_file())
            with Image.open(png) as image:
                self.assertEqual(image.size, (400, 300))

    def test_missing_base_keeps_placeholder(self):
        markdown = "【图件：应急疏散路线图】（占位）\n图11.1-2 应急疏散路线图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": "", "PLANPOINT_ENABLED": "1"},
                           clear=False), \
                patch.object(integration, "discover",
                             side_effect=AssertionError("should not call model")):
            figures = Path(tmp) / "run" / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["status"], "placeholder")
            self.assertEqual(record["error"], "planpoint_base_missing")

    def test_disabled_flag_keeps_real_placeholder(self):
        markdown = "【图件：应急疏散路线图】（占位）\n图11.1-2 应急疏散路线图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_ENABLED": "0"}, clear=False):
            figures = Path(tmp) / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "real")


if __name__ == "__main__":
    unittest.main()
