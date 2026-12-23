"""应急救援路线图：分类、发现清洗、路线/符号校验、进厂方向渲染与流水线。不联网。"""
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
            {"id": "l1", "role": "main", "name": "进厂救援路线",
             "points": [[0.05, 0.50], [0.50, 0.50], [0.80, 0.50]],
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "由厂区大门沿主通道进厂至事故风险区", "confidence": 0.9},
            {"id": "l2", "role": "alternate", "name": "备用进厂路线",
             "points": [[0.10, 0.80], [0.80, 0.80]],
             "evidence_type": "rule", "evidence_ocr": None,
             "evidence": "厂区次门经消防车道进厂", "confidence": 0.75},
        ],
        "annotations": [
            {"id": "a1", "role": "entry", "name": "厂区大门", "x": 0.05, "y": 0.50,
             "evidence_type": "ocr", "evidence_ocr": "大门",
             "evidence": "图上标注大门", "confidence": 0.92},
            {"id": "a2", "role": "guide", "name": "门卫引导点", "x": 0.50, "y": 0.58,
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "主通道转弯路口设引导点", "confidence": 0.85},
            {"id": "a3", "role": "staging", "name": "救援集结点", "x": 0.80, "y": 0.23,
             "evidence_type": "rule", "evidence_ocr": None,
             "evidence": "厂区空地作为救援车辆集结点", "confidence": 0.7},
        ],
        "excluded": [],
        "gaps": [],
    }


class RescueClassifyTest(unittest.TestCase):
    def test_rescue_titles_are_planpoint(self):
        for title in ("应急救援路线图", "外部救援路线图", "厂区救援路线图", "进厂路线图"):
            self.assertEqual(classify(title), "planpoint", title)
            self.assertEqual(planpoint_kind(title), "rescue", title)

    def test_other_titles_keep_their_kind(self):
        self.assertEqual(planpoint_kind("应急疏散路线图"), "evacuation")
        for title in ("厂区平面布置图", "雨水管网图", "事故废水走向图"):
            self.assertEqual(classify(title), "real", title)


class RescueDiscoveryTest(unittest.TestCase):
    def test_prompt_mentions_direction_lines_and_symbols(self):
        prompt = discover_module.build_prompt("rescue", [])
        self.assertIn('"lines"', prompt)
        self.assertIn("进厂方向", prompt)
        self.assertIn("引导点", prompt)
        self.assertIn("厂区入口", prompt)
        self.assertIn("集结点", prompt)

    def test_clean_keeps_routes_and_symbols(self):
        cleaned = discover_module._clean({
            "sufficient": True,
            "reason": "",
            "lines": [
                {"id": "l1", "role": "main", "name": "进厂救援路线",
                 "points": [[0.05, 0.5], [0.9, 0.5]], "evidence_type": "visual",
                 "evidence": "沿主通道", "confidence": 0.9},
                {"id": "l2", "role": "weird", "name": "",
                 "points": [[0.1, 0.1], [0.1, 0.1], [0.4, 0.4]],
                 "evidence_type": "rule", "evidence": "推断", "confidence": 0.7},
                {"id": "l3", "role": "main", "name": "点太少",
                 "points": [[0.1, 0.2]], "evidence_type": "visual"},
            ],
            "annotations": [
                {"id": "a1", "role": "entry", "name": "厂区大门", "x": 0.05, "y": 0.5,
                 "evidence_type": "ocr", "evidence_ocr": "大门", "evidence": "标注",
                 "confidence": 0.9},
                {"id": "a2", "role": "guide", "name": "引导点", "x": 0.5, "y": 0.45,
                 "evidence_type": "visual", "evidence": "路口引导", "confidence": 0.8},
                {"id": "a3", "role": "warning", "name": "越界", "x": 1.5, "y": 0.5,
                 "evidence_type": "visual"},
            ],
            "excluded": [],
            "gaps": [],
        }, "rescue")
        self.assertTrue(cleaned["sufficient"])
        self.assertEqual(len(cleaned["lines"]), 2)
        self.assertEqual(cleaned["lines"][1]["role"], "other")
        self.assertEqual(cleaned["lines"][1]["name"], "其他路线")
        self.assertEqual(cleaned["lines"][1]["points"], [[0.1, 0.1], [0.4, 0.4]])
        self.assertEqual([a["name"] for a in cleaned["annotations"]], ["厂区大门", "引导点"])

    def test_clean_without_objects_is_insufficient(self):
        cleaned = discover_module._clean(
            {"sufficient": True, "lines": [], "annotations": [], "gaps": ["底图无大门和通道"]},
            "rescue")
        self.assertFalse(cleaned["sufficient"])
        self.assertEqual(cleaned["lines"], [])
        self.assertEqual(cleaned["gaps"], ["底图无大门和通道"])


class RescueVerifyTest(unittest.TestCase):
    def test_entry_and_guide_names_are_allowed(self):
        lines = [make_line(0, "大门", 0.03, 0.48, 0.09, 0.52),
                 make_line(1, "图例", 0.80, 0.80, 0.86, 0.84)]
        annotations = [
            {"id": "a1", "role": "entry", "name": "厂区大门", "x": 0.06, "y": 0.50,
             "evidence_type": "ocr", "evidence_ocr": "大门", "evidence": "标注",
             "confidence": 0.9},
            {"id": "a2", "role": "guide", "name": "门前引导点", "x": 0.40, "y": 0.45,
             "evidence_type": "ocr", "evidence_ocr": "人民路", "evidence": "道路引导",
             "confidence": 0.8},
            {"id": "a3", "role": "other", "name": "图例", "x": 0.82, "y": 0.82,
             "evidence_type": "visual", "evidence": "图例说明", "confidence": 0.6},
        ]
        kept, dropped = verify_module.validate_pass("rescue", annotations, lines, 400)
        self.assertEqual([item["name"] for item in kept], ["厂区大门", "门前引导点"])
        self.assertIn("图例", " ".join(item["drop_reason"] for item in dropped))

    def test_rule_route_is_kept_and_flagged_for_review(self):
        ocr_lines = [make_line(0, "大门", 0.03, 0.48, 0.09, 0.52)]
        raw = [{"id": "l1", "role": "main", "name": "进厂救援路线",
                "points": [[0.05, 0.5], [0.9, 0.5]], "evidence_type": "rule",
                "evidence": "由大门沿主通道进厂至事故风险区", "confidence": 0.75}]
        kept, dropped = verify_module.validate_lines("rescue", raw, ocr_lines, 400, 300)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["review"], "review")
        self.assertIn("标准布置规律", kept[0]["note"])

    def test_opposite_direction_between_passes_is_flagged(self):
        a = [{"id": "l1", "role": "main", "name": "进厂救援路线",
              "points": [[0.05, 0.5], [0.9, 0.5]], "evidence_type": "visual",
              "evidence": "由西向东进厂", "confidence": 0.9, "review": "review"}]
        b = [{"id": "l1", "role": "main", "name": "进厂救援路线",
              "points": [[0.9, 0.5], [0.05, 0.5]], "evidence_type": "visual",
              "evidence": "由东向西进厂", "confidence": 0.8, "review": "review"}]
        merged = verify_module.merge_lines(a, b, "rescue")
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["review"], "review")
        self.assertIn("进厂方向不一致", merged[0]["note"])

    def test_verify_combines_routes_and_symbols(self):
        ocr_lines = [make_line(0, "大门", 0.03, 0.48, 0.09, 0.52)]
        pass_a = {
            "sufficient": True, "reason": "",
            "lines": [{"id": "l1", "role": "main", "name": "进厂救援路线",
                       "points": [[0.05, 0.5], [0.85, 0.5]], "evidence_type": "visual",
                       "evidence": "沿主通道进厂", "confidence": 0.9}],
            "annotations": [{"id": "a1", "role": "entry", "name": "厂区大门",
                             "x": 0.06, "y": 0.5, "evidence_type": "ocr",
                             "evidence_ocr": "大门", "evidence": "标注",
                             "confidence": 0.9}],
            "gaps": [],
        }
        verdict = verify_module.verify("rescue", pass_a, pass_a, ocr_lines, (400, 300))
        self.assertTrue(verdict["sufficient"])
        self.assertEqual(len(verdict["lines"]), 1)
        self.assertEqual(len(verdict["annotations"]), 1)
        self.assertEqual(verdict["annotations"][0]["review"], "ok")

        empty = {"sufficient": False, "reason": "", "lines": [], "annotations": [],
                 "gaps": ["底图无法辨认大门"]}
        verdict = verify_module.verify("rescue", empty, empty, ocr_lines, (400, 300))
        self.assertFalse(verdict["sufficient"])
        self.assertEqual(verdict["lines"], [])


class RescueRenderTest(unittest.TestCase):
    def test_render_draws_routes_arrows_symbols_and_legend(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            make_base(run / "plan-base.png", (800, 600))
            spec = {
                "kind": "planpoint",
                "figure_type": "rescue",
                "title": "应急救援路线图",
                "marker": "rescue",
                "base": "planpoint/base.png",
                "base_sha256": "",
                "image_size": [800, 600],
                "sufficient": True,
                "lines": [
                    {"id": "l1", "role": "main", "name": "进厂救援路线",
                     "points": [[0.05, 0.40], [0.90, 0.40]], "review": "review"},
                    {"id": "l2", "role": "alternate", "name": "备用进厂路线",
                     "points": [[0.10, 0.70], [0.90, 0.70]], "review": "review"},
                ],
                "annotations": [
                    {"id": "a1", "role": "entry", "name": "厂区大门",
                     "x": 0.05, "y": 0.40, "review": "ok"},
                    {"id": "a2", "role": "guide", "name": "门卫引导点",
                     "x": 0.40, "y": 0.32, "review": "review"},
                    {"id": "a3", "role": "staging", "name": "救援集结点",
                     "x": 0.90, "y": 0.15, "review": "review"},
                    {"id": "a4", "role": "command", "name": "应急指挥点",
                     "x": 0.70, "y": 0.15, "review": "review"},
                    {"id": "a5", "role": "medical", "name": "医疗救护点",
                     "x": 0.55, "y": 0.15, "review": "review"},
                ],
                "stats": {"annotations": 7, "auto_ok": 1, "review": 6},
            }
            figures = run / "figures"
            base_dir = figures / "planpoint"
            base_dir.mkdir(parents=True)
            (base_dir / "base.png").write_bytes((run / "plan-base.png").read_bytes())
            out = figures / "png" / "fig-rescue.png"
            render(spec, out)
            self.assertTrue(out.is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (800, 600))
                # 进厂主路线位于 y=0.40 -> 240px，颜色偏红。
                main_pixel = image.getpixel((240, 240))
                self.assertGreater(main_pixel[0], main_pixel[2] + 20)
                # 终点附近应有方向箭头（比线更宽，覆盖线上下方的红色像素）。
                arrow_pixel = image.getpixel((712, 238))
                self.assertGreater(arrow_pixel[0], arrow_pixel[2] + 20)
                # 右下角应绘制图例面板。
                region = image.crop((520, 320, 800, 600)).convert("RGB")
                diff = ImageChops.difference(
                    region, Image.new("RGB", region.size, "white")).getbbox()
                self.assertIsNotNone(diff)


class RescuePipelineTest(unittest.TestCase):
    def _lines_patch(self):
        lines = [make_line(0, "大门", 0.03, 0.48, 0.09, 0.52),
                 make_line(1, "引导点", 0.45, 0.40, 0.55, 0.44),
                 make_line(2, "集结点", 0.78, 0.26, 0.86, 0.32)]
        return patch.object(integration, "run_ocr", return_value=((400, 300), lines))

    def test_plan_and_render_rescue_through_pipeline(self):
        markdown = "【图件：应急救援路线图】（占位）\n图11.1-3 应急救援路线图"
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
            self.assertEqual(record["extra"]["planpoint"]["figure_type"], "rescue")
            self.assertEqual(record["extra"]["planpoint"]["lines"], 2)
            self.assertEqual(record["extra"]["planpoint"]["symbols"], 3)
            self.assertIn("进厂路线 2 条", record["note"])
            spec = json.loads((figures / record["spec_file"]).read_text(encoding="utf-8"))
            self.assertEqual(spec["figure_type"], "rescue")
            self.assertEqual(spec["marker"], "rescue")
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
        markdown = "【图件：应急救援路线图】（占位）\n图11.1-3 应急救援路线图"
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
        markdown = "【图件：应急救援路线图】（占位）\n图11.1-3 应急救援路线图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_ENABLED": "0"}, clear=False):
            figures = Path(tmp) / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "real")


if __name__ == "__main__":
    unittest.main()
