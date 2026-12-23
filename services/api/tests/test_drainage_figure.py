"""雨污分流管网图：分类、发现清洗、管线/符号校验与线+符号渲染。不联网。"""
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
            {"id": "l1", "role": "rain", "name": "雨水管道",
             "points": [[0.10, 0.20], [0.50, 0.20], [0.90, 0.20]],
             "evidence_type": "ocr", "evidence_ocr": "雨水管道",
             "evidence": "图上标注雨水管道并画有蓝色管线", "confidence": 0.92},
            {"id": "l2", "role": "sewage", "name": "污水管道",
             "points": [[0.20, 0.80], [0.80, 0.80]],
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "图下部红色管线", "confidence": 0.8},
        ],
        "annotations": [
            {"id": "a1", "role": "valve", "name": "切换阀", "x": 0.60, "y": 0.60,
             "evidence_type": "ocr", "evidence_ocr": "切换阀",
             "evidence": "图上标注切换阀", "confidence": 0.9},
            {"id": "a2", "role": "outlet", "name": "雨水排口", "x": 0.90, "y": 0.20,
             "evidence_type": "visual", "evidence_ocr": None,
             "evidence": "厂区东侧雨水排放口", "confidence": 0.85},
        ],
        "excluded": [],
        "gaps": [],
    }


class DrainageClassifyTest(unittest.TestCase):
    def test_drainage_titles_are_planpoint(self):
        for title in ("雨污分流管网图", "厂区雨污路线图", "雨污管网图"):
            self.assertEqual(classify(title), "planpoint", title)
            self.assertEqual(planpoint_kind(title), "drainage", title)

    def test_plain_pipeline_titles_stay_real(self):
        for title in ("雨水管网图", "污水管网图", "厂区平面布置图", "事故废水走向图"):
            self.assertEqual(classify(title), "real", title)


class DrainageDiscoveryCleanTest(unittest.TestCase):
    def test_prompt_mentions_lines_and_symbols(self):
        prompt = discover_module.build_prompt("drainage", [])
        self.assertIn('"lines"', prompt)
        self.assertIn("points", prompt)
        self.assertIn("切换阀", prompt)
        self.assertIn("雨水排口", prompt)

    def test_clean_keeps_valid_lines_and_symbols(self):
        cleaned = discover_module._clean({
            "sufficient": True,
            "reason": "",
            "lines": [
                {"id": "l1", "role": "rain", "name": "雨水管道",
                 "points": [[0.1, 0.2], [0.9, 0.2]], "evidence_type": "ocr",
                 "evidence_ocr": "雨水管道", "evidence": "标注", "confidence": 0.9},
                {"id": "l2", "role": "rain", "name": "点太少",
                 "points": [[0.1, 0.2]], "evidence_type": "visual"},
                {"id": "l3", "role": "weird", "name": "事故废水管线",
                 "points": [[0.1, 0.1], [0.1, 0.1], [0.4, 0.4]], "evidence_type": "visual",
                 "evidence": "橙色虚线", "confidence": 0.7},
            ],
            "annotations": [
                {"id": "a1", "role": "valve", "name": "切换阀", "x": 0.5, "y": 0.5,
                 "evidence_type": "ocr", "evidence_ocr": "切换阀", "evidence": "标注",
                 "confidence": 0.9},
                {"id": "a2", "role": "outlet", "name": "污水排口", "x": 0.8, "y": 0.8,
                 "evidence_type": "ocr", "evidence_ocr": "污水排口", "evidence": "标注",
                 "confidence": 0.8},
                {"id": "a3", "role": "valve", "name": "越界", "x": 1.5, "y": 0.5,
                 "evidence_type": "visual"},
            ],
            "excluded": [{"text": "图例", "reason": "图例说明"}],
            "gaps": [],
        }, "drainage")
        self.assertTrue(cleaned["sufficient"])
        self.assertEqual(len(cleaned["lines"]), 2)
        self.assertEqual(cleaned["lines"][1]["role"], "other")
        self.assertEqual(cleaned["lines"][1]["points"], [[0.1, 0.1], [0.4, 0.4]])
        self.assertEqual([a["name"] for a in cleaned["annotations"]], ["切换阀", "污水排口"])

    def test_clean_without_objects_is_insufficient(self):
        cleaned = discover_module._clean(
            {"sufficient": True, "lines": [], "annotations": [], "gaps": ["底图未标管线"]},
            "drainage")
        self.assertFalse(cleaned["sufficient"])
        self.assertEqual(cleaned["lines"], [])
        self.assertEqual(cleaned["gaps"], ["底图未标管线"])


class DrainageVerifyTest(unittest.TestCase):
    def test_symbols_allow_outlet_names_but_drop_legend_and_doors(self):
        lines = [make_line(0, "污水排口", 0.40, 0.40, 0.50, 0.45),
                 make_line(1, "图例", 0.80, 0.80, 0.86, 0.84)]
        annotations = [
            {"id": "a1", "role": "outlet", "name": "污水排口", "x": 0.43, "y": 0.42,
             "evidence_type": "ocr", "evidence_ocr": "污水排口", "evidence": "标注",
             "confidence": 0.9},
            {"id": "a2", "role": "other", "name": "图例", "x": 0.82, "y": 0.82,
             "evidence_type": "visual", "evidence": "图例说明", "confidence": 0.6},
            {"id": "a3", "role": "other", "name": "大门", "x": 0.10, "y": 0.10,
             "evidence_type": "visual", "evidence": "出入口", "confidence": 0.6},
        ]
        kept, dropped = verify_module.validate_pass("drainage", annotations, lines, 400)
        self.assertEqual([item["name"] for item in kept], ["污水排口"])
        reasons = " ".join(item["drop_reason"] for item in dropped)
        self.assertIn("图例", reasons)
        self.assertIn("门", reasons)

    def test_lines_validation_and_merging(self):
        ocr_lines = [make_line(0, "雨水管道", 0.20, 0.18, 0.30, 0.22),
                     make_line(1, "污水管道", 0.50, 0.78, 0.60, 0.82)]
        a = [
            {"id": "l1", "role": "rain", "name": "雨水管道",
             "points": [[0.1, 0.2], [0.9, 0.2]], "evidence_type": "ocr",
             "evidence_ocr": "雨水管道", "evidence": "标注", "confidence": 0.9},
            {"id": "l2", "role": "sewage", "name": "污水管道",
             "points": [[0.2, 0.8], [0.8, 0.8]], "evidence_type": "ocr",
             "evidence_ocr": "污水管道", "evidence": "标注", "confidence": 0.8},
            {"id": "l3", "role": "rain", "name": "道路",
             "points": [[0.1, 0.5], [0.9, 0.5]], "evidence_type": "visual",
             "evidence": "路", "confidence": 0.7},
            {"id": "l4", "role": "rain", "name": "过短管线",
             "points": [[0.10, 0.60], [0.11, 0.60]], "evidence_type": "visual",
             "evidence": "短", "confidence": 0.7},
            {"id": "l5", "role": "rain", "name": "图例线",
             "points": [[0.80, 0.80], [0.95, 0.80]], "evidence_type": "visual",
             "evidence": "图例", "confidence": 0.7},
        ]
        kept, dropped = verify_module.validate_lines("drainage", a, ocr_lines, 400, 300)
        self.assertEqual([item["id"] for item in kept], ["l1", "l2"])
        self.assertEqual(kept[0]["review"], "ok")
        self.assertIn("道路", " ".join(item["drop_reason"] for item in dropped))
        self.assertIn("过短", " ".join(item["drop_reason"] for item in dropped))

        b = [dict(kept[0], id="lb1", confidence=0.88),
             {"id": "lb2", "role": "accident", "name": "事故废水管线",
              "points": [[0.1, 0.6], [0.9, 0.6]], "evidence_type": "visual",
              "evidence": "橙色虚线", "confidence": 0.7}]
        merged = verify_module.merge_lines(kept, b)
        by_name = {item["name"]: item for item in merged}
        self.assertEqual(by_name["雨水管道"]["agreement"], "both")
        self.assertEqual(by_name["污水管道"]["agreement"], "single")
        self.assertEqual(by_name["污水管道"]["review"], "review")
        self.assertEqual(by_name["事故废水管线"]["agreement"], "single")

    def test_verify_combines_lines_and_symbols(self):
        ocr_lines = [make_line(0, "雨水管道", 0.20, 0.18, 0.30, 0.22),
                     make_line(1, "切换阀", 0.50, 0.50, 0.60, 0.55)]
        pass_a = {
            "sufficient": True, "reason": "",
            "lines": [{"id": "l1", "role": "rain", "name": "雨水管道",
                       "points": [[0.1, 0.2], [0.9, 0.2]], "evidence_type": "ocr",
                       "evidence_ocr": "雨水管道", "evidence": "标注", "confidence": 0.9}],
            "annotations": [{"id": "a1", "role": "valve", "name": "切换阀",
                             "x": 0.55, "y": 0.52, "evidence_type": "ocr",
                             "evidence_ocr": "切换阀", "evidence": "标注",
                             "confidence": 0.9}],
            "gaps": [],
        }
        pass_b = {
            "sufficient": True, "reason": "",
            "lines": [{"id": "l1", "role": "rain", "name": "雨水管道",
                       "points": [[0.1, 0.2], [0.9, 0.2]], "evidence_type": "ocr",
                       "evidence_ocr": "雨水管道", "evidence": "标注", "confidence": 0.9}],
            "annotations": [{"id": "a1", "role": "valve", "name": "切换阀",
                             "x": 0.55, "y": 0.52, "evidence_type": "ocr",
                             "evidence_ocr": "切换阀", "evidence": "标注",
                             "confidence": 0.9}],
            "gaps": [],
        }
        verdict = verify_module.verify("drainage", pass_a, pass_b, ocr_lines, (400, 300))
        self.assertTrue(verdict["sufficient"])
        self.assertEqual(len(verdict["lines"]), 1)
        self.assertEqual(verdict["lines"][0]["review"], "ok")
        self.assertEqual(len(verdict["annotations"]), 1)
        self.assertEqual(verdict["annotations"][0]["review"], "ok")

        empty = {"sufficient": False, "reason": "", "lines": [], "annotations": [],
                 "gaps": ["底图未标雨污管线"]}
        verdict = verify_module.verify("drainage", empty, empty, ocr_lines, (400, 300))
        self.assertFalse(verdict["sufficient"])
        self.assertEqual(verdict["lines"], [])
        self.assertEqual(verdict["annotations"], [])


class DrainageRenderTest(unittest.TestCase):
    def test_render_draws_lines_symbols_labels_and_legend(self):
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            make_base(run / "plan-base.png", (800, 600))
            spec = {
                "kind": "planpoint",
                "figure_type": "drainage",
                "title": "雨污分流管网图",
                "marker": "drainage",
                "base": "planpoint/base.png",
                "base_sha256": "",
                "image_size": [800, 600],
                "sufficient": True,
                "lines": [
                    {"id": "l1", "role": "rain", "name": "雨水管道",
                     "points": [[0.10, 0.30], [0.90, 0.30]], "review": "ok"},
                    {"id": "l2", "role": "sewage", "name": "污水管道",
                     "points": [[0.10, 0.70], [0.90, 0.70]], "review": "ok"},
                    {"id": "l3", "role": "accident", "name": "事故废水管线",
                     "points": [[0.10, 0.50], [0.45, 0.50], [0.45, 0.85]], "review": "review"},
                ],
                "annotations": [
                    {"id": "a1", "role": "valve", "name": "切换阀",
                     "x": 0.50, "y": 0.50, "review": "ok"},
                    {"id": "a2", "role": "outlet", "name": "雨水排口",
                     "x": 0.90, "y": 0.30, "review": "ok"},
                    {"id": "a3", "role": "pool", "name": "事故池",
                     "x": 0.55, "y": 0.85, "review": "ok"},
                    {"id": "a4", "role": "manhole", "name": "检查井",
                     "x": 0.30, "y": 0.70, "review": "ok"},
                    {"id": "a5", "role": "gutter", "name": "雨水槽",
                     "x": 0.30, "y": 0.30, "review": "ok"},
                ],
                "stats": {"annotations": 8, "auto_ok": 7, "review": 1},
            }
            figures = run / "figures"
            base_dir = figures / "planpoint"
            base_dir.mkdir(parents=True)
            (base_dir / "base.png").write_bytes((run / "plan-base.png").read_bytes())
            out = figures / "png" / "fig-drainage.png"
            render(spec, out)
            self.assertTrue(out.is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (800, 600))
                # 雨水线中段位于 (0.5, 0.30)；避开标签，检查线上颜色偏蓝。
                rain_pixel = image.getpixel((320, 180))
                self.assertGreater(rain_pixel[2], rain_pixel[0] + 20)
                # 污水线位于 (0.5, 0.70)：偏红。
                sewage_pixel = image.getpixel((320, 420))
                self.assertGreater(sewage_pixel[0], sewage_pixel[2] + 20)
                # 右下角应绘制图例面板（该区域出现非白像素：面板边框、样线或文字）。
                region = image.crop((600, 420, 800, 600)).convert("RGB")
                diff = ImageChops.difference(
                    region, Image.new("RGB", region.size, "white")).getbbox()
                self.assertIsNotNone(diff)


class DrainagePipelineTest(unittest.TestCase):
    def _lines_patch(self):
        lines = [make_line(0, "雨水管道", 0.10, 0.16, 0.30, 0.22),
                 make_line(1, "切换阀", 0.55, 0.55, 0.70, 0.60)]
        return patch.object(integration, "run_ocr", return_value=((400, 300), lines))

    def test_plan_and_render_drainage_through_pipeline(self):
        markdown = "【图件：雨污分流管网图】（占位）\n图6.2-1 雨污分流管网图"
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
            self.assertEqual(record["extra"]["planpoint"]["figure_type"], "drainage")
            self.assertEqual(record["extra"]["planpoint"]["lines"], 2)
            self.assertEqual(record["extra"]["planpoint"]["symbols"], 2)
            spec = json.loads((figures / record["spec_file"]).read_text(encoding="utf-8"))
            self.assertEqual(len(spec["lines"]), 2)
            self.assertEqual(spec["stats"]["lines"], 2)
            self.assertEqual(spec["stats"]["symbols"], 2)
            self.assertEqual(callable(integration.discover), True)

            rendered = render_index(index, figures)
            record = rendered["figures"][0]
            self.assertEqual(record["status"], "rendered")
            png = figures / record["png_file"]
            self.assertTrue(png.is_file())
            with Image.open(png) as image:
                self.assertEqual(image.size, (400, 300))

    def test_missing_base_keeps_placeholder(self):
        markdown = "【图件：雨污分流管网图】（占位）\n图6.2-1 雨污分流管网图"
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
        markdown = "【图件：雨污分流管网图】（占位）\n图6.2-1 雨污分流管网图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_ENABLED": "0"}, clear=False):
            figures = Path(tmp) / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "real")


if __name__ == "__main__":
    unittest.main()
