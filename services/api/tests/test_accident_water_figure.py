"""事故废水收集和导流图：分类、发现清洗、路径/设施校验、导流方向渲染与流水线。不联网。"""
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
            {"id": "l1", "role": "accident", "name": "危废间至事故池导流路径",
             "points": [[0.15, 0.35], [0.50, 0.35], [0.50, 0.65]],
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "由危废间围堰内经导流沟接入事故池", "confidence": 0.9},
            {"id": "l2", "role": "other", "name": "",
             "points": [[0.20, 0.80], [0.80, 0.80]],
             "evidence_type": "rule", "evidence_ocr": None,
             "evidence": "车间地面经围堰导流至事故池", "confidence": 0.72},
        ],
        "annotations": [
            {"id": "a1", "role": "pool", "name": "事故池", "x": 0.55, "y": 0.68,
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "厂区东侧矩形池体标注为事故池", "confidence": 0.9},
            {"id": "a2", "role": "berm", "name": "危废间围堰", "x": 0.20, "y": 0.30,
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "危废间四周设围堰", "confidence": 0.85},
            {"id": "a3", "role": "gutter", "name": "导流沟", "x": 0.40, "y": 0.42,
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "车间通道旁明沟", "confidence": 0.8},
            {"id": "a4", "role": "valve", "name": "切断阀", "x": 0.75, "y": 0.57,
             "evidence_type": "ocr", "evidence_ocr": "切断阀",
             "evidence": "图上标注切断阀", "confidence": 0.88},
        ],
        "excluded": [],
        "gaps": [],
    }


class AccidentWaterClassifyTest(unittest.TestCase):
    def test_accident_water_titles_are_planpoint(self):
        for title in ("事故废水收集和导流图", "事故废水导流图", "事故废水收集与导流图",
                      "事故水收集和导流图"):
            self.assertEqual(classify(title), "planpoint", title)
            self.assertEqual(planpoint_kind(title), "accident_water", title)

    def test_other_titles_keep_their_kind(self):
        self.assertEqual(planpoint_kind("雨污分流管网图"), "drainage")
        for title in ("事故废水走向图", "厂区平面布置图", "雨水管网图"):
            self.assertEqual(classify(title), "real", title)


class AccidentWaterDiscoveryTest(unittest.TestCase):
    def test_prompt_mentions_paths_and_facilities(self):
        prompt = discover_module.build_prompt("accident_water", [])
        self.assertIn('"lines"', prompt)
        self.assertIn("导流方向", prompt)
        self.assertIn("事故池", prompt)
        self.assertIn("围堰", prompt)
        self.assertIn("导流沟", prompt)
        self.assertIn("切断阀", prompt)

    def test_clean_keeps_paths_and_symbols_with_kind_labels(self):
        cleaned = discover_module._clean({
            "sufficient": True,
            "reason": "",
            "lines": [
                {"id": "l1", "role": "accident", "name": "事故废水导流路径",
                 "points": [[0.1, 0.3], [0.5, 0.3], [0.5, 0.7]], "evidence_type": "visual",
                 "evidence": "导流沟", "confidence": 0.9},
                {"id": "l2", "role": "weird", "name": "",
                 "points": [[0.1, 0.1], [0.1, 0.1], [0.4, 0.4]],
                 "evidence_type": "rule", "evidence": "推断", "confidence": 0.7},
                {"id": "l3", "role": "accident", "name": "点太少",
                 "points": [[0.1, 0.2]], "evidence_type": "visual"},
            ],
            "annotations": [
                {"id": "a1", "role": "berm", "name": "", "x": 0.2, "y": 0.3,
                 "evidence_type": "visual", "evidence": "围堰", "confidence": 0.9},
                {"id": "a2", "role": "pool", "name": "", "x": 0.55, "y": 0.7,
                 "evidence_type": "ocr", "evidence_ocr": "事故池", "evidence": "标注",
                 "confidence": 0.85},
                {"id": "a3", "role": "gutter", "name": "", "x": 0.4, "y": 0.45,
                 "evidence_type": "visual", "evidence": "明沟", "confidence": 0.8},
                {"id": "a4", "role": "valve", "name": "", "x": 0.75, "y": 0.6,
                 "evidence_type": "visual", "evidence": "阀门", "confidence": 0.8},
            ],
            "excluded": [],
            "gaps": [],
        }, "accident_water")
        self.assertTrue(cleaned["sufficient"])
        self.assertEqual(len(cleaned["lines"]), 2)
        self.assertEqual(cleaned["lines"][1]["role"], "other")
        self.assertEqual(cleaned["lines"][1]["name"], "其他管线")
        names = {a["role"]: a["name"] for a in cleaned["annotations"]}
        self.assertEqual(names["berm"], "围堰")
        self.assertEqual(names["pool"], "事故池")
        self.assertEqual(names["gutter"], "导流沟")
        self.assertEqual(names["valve"], "切断阀/阀门")

    def test_clean_without_objects_is_insufficient(self):
        cleaned = discover_module._clean(
            {"sufficient": True, "lines": [], "annotations": [],
             "gaps": ["底图未标事故池和围堰"]},
            "accident_water")
        self.assertFalse(cleaned["sufficient"])
        self.assertEqual(cleaned["lines"], [])
        self.assertEqual(cleaned["gaps"], ["底图未标事故池和围堰"])


class AccidentWaterVerifyTest(unittest.TestCase):
    def test_facility_names_allowed_and_legend_dropped(self):
        lines = [make_line(0, "事故池", 0.55, 0.66, 0.65, 0.72),
                 make_line(1, "图例", 0.80, 0.80, 0.86, 0.84)]
        annotations = [
            {"id": "a1", "role": "pool", "name": "事故池", "x": 0.58, "y": 0.68,
             "evidence_type": "ocr", "evidence_ocr": "事故池", "evidence": "标注",
             "confidence": 0.9},
            {"id": "a2", "role": "berm", "name": "危废间围堰", "x": 0.20, "y": 0.30,
             "evidence_type": "visual", "evidence": "围堰", "confidence": 0.8},
            {"id": "a3", "role": "other", "name": "图例", "x": 0.82, "y": 0.82,
             "evidence_type": "visual", "evidence": "图例说明", "confidence": 0.6},
        ]
        kept, dropped = verify_module.validate_pass("accident_water", annotations, lines, 400)
        self.assertEqual([item["name"] for item in kept], ["事故池", "危废间围堰"])
        self.assertIn("图例", " ".join(item["drop_reason"] for item in dropped))

    def test_rule_path_is_kept_and_flagged_for_review(self):
        ocr_lines = [make_line(0, "事故池", 0.55, 0.66, 0.65, 0.72)]
        raw = [{"id": "l1", "role": "accident", "name": "事故废水导流路径",
                "points": [[0.2, 0.3], [0.5, 0.3], [0.5, 0.65]], "evidence_type": "rule",
                "evidence": "由危废间围堰内经导流沟流入事故池", "confidence": 0.75}]
        kept, dropped = verify_module.validate_lines("accident_water", raw, ocr_lines, 400, 300)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["review"], "review")
        self.assertIn("标准布置规律", kept[0]["note"])

    def test_opposite_direction_between_passes_is_flagged(self):
        a = [{"id": "l1", "role": "accident", "name": "事故废水导流路径",
              "points": [[0.2, 0.3], [0.5, 0.3], [0.5, 0.65]], "evidence_type": "visual",
              "evidence": "由危废间流向事故池", "confidence": 0.9, "review": "review"}]
        b = [{"id": "l1", "role": "accident", "name": "事故废水导流路径",
              "points": [[0.5, 0.65], [0.5, 0.3], [0.2, 0.3]], "evidence_type": "visual",
              "evidence": "由事故池流向危废间", "confidence": 0.8, "review": "review"}]
        merged = verify_module.merge_lines(a, b, "accident_water")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["review"], "review")
        self.assertIn("导流方向不一致", merged[0]["note"])

    def test_verify_combines_paths_and_symbols(self):
        ocr_lines = [make_line(0, "事故池", 0.55, 0.66, 0.65, 0.72)]
        pass_a = {
            "sufficient": True, "reason": "",
            "lines": [{"id": "l1", "role": "accident", "name": "事故废水导流路径",
                       "points": [[0.2, 0.3], [0.5, 0.3], [0.5, 0.65]],
                       "evidence_type": "visual", "evidence": "导流沟流向事故池",
                       "confidence": 0.9}],
            "annotations": [{"id": "a1", "role": "pool", "name": "事故池",
                             "x": 0.58, "y": 0.69, "evidence_type": "ocr",
                             "evidence_ocr": "事故池", "evidence": "标注",
                             "confidence": 0.9}],
            "gaps": [],
        }
        verdict = verify_module.verify("accident_water", pass_a, pass_a, ocr_lines, (400, 300))
        self.assertTrue(verdict["sufficient"])
        self.assertEqual(len(verdict["lines"]), 1)
        self.assertEqual(len(verdict["annotations"]), 1)
        self.assertEqual(verdict["annotations"][0]["review"], "ok")

        empty = {"sufficient": False, "reason": "", "lines": [], "annotations": [],
                 "gaps": ["底图未标事故池"]}
        verdict = verify_module.verify("accident_water", empty, empty, ocr_lines, (400, 300))
        self.assertFalse(verdict["sufficient"])
        self.assertEqual(verdict["lines"], [])


class AccidentWaterRenderTest(unittest.TestCase):
    def test_render_draws_path_symbols_labels_and_legend(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            make_base(run / "plan-base.png", (800, 600))
            spec = {
                "kind": "planpoint",
                "figure_type": "accident_water",
                "title": "事故废水收集和导流图",
                "marker": "accident_water",
                "base": "planpoint/base.png",
                "base_sha256": "",
                "image_size": [800, 600],
                "sufficient": True,
                "role_labels": {"pool": "事故池", "gutter": "导流沟", "berm": "围堰",
                                "valve": "切断阀/阀门", "outlet": "排口"},
                "line_labels": {"accident": "事故废水导流路径"},
                "lines": [
                    {"id": "l1", "role": "accident", "name": "事故废水导流路径",
                     "points": [[0.10, 0.30], [0.50, 0.30], [0.50, 0.70]],
                     "review": "review"},
                ],
                "annotations": [
                    {"id": "a1", "role": "pool", "name": "事故池",
                     "x": 0.55, "y": 0.75, "review": "review"},
                    {"id": "a2", "role": "berm", "name": "危废间围堰",
                     "x": 0.15, "y": 0.15, "review": "review"},
                    {"id": "a3", "role": "gutter", "name": "导流沟",
                     "x": 0.35, "y": 0.20, "review": "review"},
                    {"id": "a4", "role": "valve", "name": "切断阀",
                     "x": 0.70, "y": 0.50, "review": "ok"},
                ],
                "stats": {"annotations": 5, "auto_ok": 1, "review": 4},
            }
            figures = run / "figures"
            base_dir = figures / "planpoint"
            base_dir.mkdir(parents=True)
            (base_dir / "base.png").write_bytes((run / "plan-base.png").read_bytes())
            out = figures / "png" / "fig-accident-water.png"
            render(spec, out)
            self.assertTrue(out.is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (800, 600))
                # 事故废水导流路径沿 y=0.30（180px）绘制橙色虚线，扫描一段应有橙色像素。
                orange = [image.getpixel((x, 180)) for x in range(240, 400)]
                self.assertTrue(any(p[0] > 180 and 80 < p[1] < 170 and p[2] < 100
                                    for p in orange))
                # 围堰符号绘制在 (0.15, 0.15) 附近，应出现棕色系像素。
                berm = [image.getpixel((x, y)) for x in range(100, 140)
                        for y in range(70, 110)]
                self.assertTrue(any(p[0] > p[2] + 20 and p[0] < 200 for p in berm))
                # 右下角应绘制图例面板。
                region = image.crop((600, 420, 800, 600)).convert("RGB")
                diff = ImageChops.difference(
                    region, Image.new("RGB", region.size, "white")).getbbox()
                self.assertIsNotNone(diff)


class AccidentWaterPipelineTest(unittest.TestCase):
    def _lines_patch(self):
        lines = [make_line(0, "事故池", 0.62, 0.72, 0.72, 0.78),
                 make_line(1, "切断阀", 0.70, 0.55, 0.82, 0.60)]
        return patch.object(integration, "run_ocr", return_value=((400, 300), lines))

    def test_plan_and_render_accident_water_through_pipeline(self):
        markdown = "【图件：事故废水收集和导流图】（占位）\n图6.2-2 事故废水收集和导流图"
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
            self.assertEqual(record["extra"]["planpoint"]["figure_type"], "accident_water")
            self.assertEqual(record["extra"]["planpoint"]["lines"], 2)
            self.assertEqual(record["extra"]["planpoint"]["symbols"], 4)
            self.assertIn("导流路径 2 条", record["note"])
            spec = json.loads((figures / record["spec_file"]).read_text(encoding="utf-8"))
            self.assertEqual(spec["figure_type"], "accident_water")
            self.assertEqual(spec["marker"], "accident_water")
            self.assertEqual(len(spec["lines"]), 2)
            self.assertEqual(spec["stats"]["lines"], 2)
            self.assertEqual(spec["stats"]["symbols"], 4)

            rendered = render_index(index, figures)
            record = rendered["figures"][0]
            self.assertEqual(record["status"], "rendered")
            png = figures / record["png_file"]
            self.assertTrue(png.is_file())
            with Image.open(png) as image:
                self.assertEqual(image.size, (400, 300))

    def test_missing_base_keeps_placeholder(self):
        markdown = "【图件：事故废水收集和导流图】（占位）\n图6.2-2 事故废水收集和导流图"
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
        markdown = "【图件：事故废水收集和导流图】（占位）\n图6.2-2 事故废水收集和导流图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_ENABLED": "0"}, clear=False):
            figures = Path(tmp) / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "real")


if __name__ == "__main__":
    unittest.main()
