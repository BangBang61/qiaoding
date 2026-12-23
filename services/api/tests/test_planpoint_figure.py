"""平面图落点接入图件流水线的离线测试。不联网：OCR/模型均用桩替代。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app.figures.contracts import classify, planpoint_kind
from app.figures.planpoint import integration
from app.figures.planpoint.ocr import OcrLine
from app.figures.planner import plan_figures
from app.figures.render import render
from app.figures.service import render_index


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
        "annotations": [
            {"id": "a1", "role": "hazardous_storage", "name": "危废间",
             "x": 0.15, "y": 0.42, "evidence_type": "ocr",
             "evidence_ocr": "危废间", "evidence": "图上文字标注", "confidence": 0.9},
            {"id": "a2", "role": "process", "name": "生产车间",
             "x": 0.5, "y": 0.5, "evidence_type": "visual",
             "evidence_ocr": None, "evidence": "图中部厂房", "confidence": 0.8},
        ],
        "excluded": [],
        "gaps": [],
    }


class PlanpointClassifyTest(unittest.TestCase):
    def test_risk_and_materials_are_planpoint(self):
        self.assertEqual(classify("环境风险源分布图"), "planpoint")
        self.assertEqual(planpoint_kind("环境风险源分布图"), "risk")
        self.assertEqual(classify("应急物资分布图"), "planpoint")
        self.assertEqual(planpoint_kind("应急物资分布图"), "materials")

    def test_other_base_maps_stay_real(self):
        for title in ("厂区平面布置图", "雨水管网图", "事故废水走向图"):
            self.assertEqual(classify(title), "real", title)


class PlanpointBaseDiscoveryTest(unittest.TestCase):
    def test_base_from_run_root_is_staged_inside_figures(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": ""}, clear=False):
            run = Path(tmp)
            make_base(run / "plan-base.png")
            figures = run / "figures"
            staged = integration.prepare_base_image(figures)
            self.assertEqual(staged[0], "planpoint/base.png")
            self.assertTrue((figures / "planpoint" / "base.png").is_file())
            self.assertEqual(integration.prepare_base_image(figures), staged)

    def test_base_from_source_catalog_layout_image(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": ""}, clear=False):
            data_dir = Path(tmp) / "data"
            task_catalog = data_dir / "enterprise-facts" / "t1" / "reuse-figures"
            layout = make_base(task_catalog / "source-images" / "layout.png")
            make_base(task_catalog / "source-images" / "risk.png")
            (task_catalog / "source-catalog.json").write_text(json.dumps({
                "images": [
                    {"image_id": "1", "semantic_label": "图6.1-1 风险源分布图",
                     "png_file": "source-images/risk.png"},
                    {"image_id": "2", "semantic_label": "图2.1-1 厂区平面布置图",
                     "png_file": "source-images/layout.png"},
                ]
            }, ensure_ascii=False), encoding="utf-8")
            figures = Path(tmp) / "run" / "figures"
            found = integration.find_base_image(figures, data_dir=data_dir, task_id="t1")
            self.assertEqual(found, layout.resolve())

    def test_missing_base_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": ""}, clear=False):
            self.assertIsNone(integration.find_base_image(Path(tmp) / "figures"))


class PlanpointAnalyzeRenderTest(unittest.TestCase):
    def test_analyze_and_render_overlay(self):
        lines = [make_line(0, "危废间", 0.10, 0.40, 0.20, 0.45)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": ""}, clear=False):
            run = Path(tmp)
            make_base(run / "plan-base.png")
            figures = run / "figures"
            base_relative, _digest = integration.prepare_base_image(figures)
            spec = integration.analyze_planpoint(
                "risk", base_relative, figures, lines=lines,
                passes=2, discover_fn=fake_discover)
            self.assertEqual(spec["kind"], "planpoint")
            self.assertEqual(spec["marker"], "hazard")
            self.assertTrue(spec["sufficient"])
            self.assertEqual(len(spec["annotations"]), 2)
            ocr_annotation = next(a for a in spec["annotations"] if a["id"] == "a1")
            self.assertGreater(ocr_annotation["x"], 0.20)   # 已吸附到文字框右侧
            self.assertEqual(ocr_annotation["evidence_type"], "ocr")
            self.assertEqual(spec["stats"], {"annotations": 2, "auto_ok": 1, "review": 1})

            out = figures / "png" / "fig-planpoint.png"
            render(spec, out)
            self.assertTrue(out.is_file())
            with Image.open(out) as image:
                self.assertEqual(image.size, (400, 300))
                # a2 五角/爆炸标中心位于 (0.5, 0.5)，应画上红色标记。
                pixel = image.getpixel((200, 150))
                self.assertGreater(pixel[0], 150)
                self.assertLess(pixel[1], 120)
            # debug png 位于 figures/ 下也能找到底图
            out2 = figures / "direct.png"
            render(spec, out2)
            self.assertTrue(out2.is_file())


class PlanpointPipelineTest(unittest.TestCase):
    def _lines_patch(self):
        lines = [make_line(0, "危废间", 0.10, 0.40, 0.20, 0.45)]
        return patch.object(integration, "run_ocr",
                            return_value=((400, 300), lines))

    def test_plan_and_render_through_pipeline(self):
        markdown = "【图件：环境风险源分布图】（占位）\n图6.3-1 环境风险源分布图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": "", "PLANPOINT_ENABLED": "1"},
                           clear=False):
            run = Path(tmp)
            make_base(run / "plan-base.png")
            figures = run / "figures"
            with self._lines_patch(), patch.object(integration, "discover", fake_discover):
                index = plan_figures(markdown, out_dir=figures, model=None)
            self.assertEqual(len(index["figures"]), 1)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "needs_review")
            self.assertTrue((figures / record["spec_file"]).is_file())
            spec = json.loads((figures / record["spec_file"]).read_text(encoding="utf-8"))
            self.assertEqual(spec["kind"], "planpoint")
            self.assertEqual(spec["figure_type"], "risk")
            self.assertEqual(record["extra"]["planpoint"]["annotations"], 2)
            self.assertIn("人工复核", record["note"])

            rendered = render_index(index, figures)
            record = rendered["figures"][0]
            self.assertEqual(record["status"], "rendered")
            self.assertTrue((figures / record["png_file"]).is_file())

    def test_missing_base_keeps_placeholder_without_calling_model(self):
        markdown = "【图件：应急物资分布图】（占位）\n图6.3-2 应急物资分布图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": "", "PLANPOINT_ENABLED": "1"},
                           clear=False), \
                patch.object(integration, "discover",
                             side_effect=AssertionError("should not call model")):
            figures = Path(tmp) / "run" / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "placeholder")
            self.assertEqual(record["error"], "planpoint_base_missing")
            self.assertIsNone(record["spec_file"])
            self.assertEqual(record["extra"]["planpoint"]["reason"], "missing_base")

    def test_model_failure_degrades_to_placeholder_without_leaking_message(self):
        markdown = "【图件：环境风险源分布图】（占位）\n图6.3-1 环境风险源分布图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_BASE_IMAGE": "", "PLANPOINT_ENABLED": "1"},
                           clear=False):
            run = Path(tmp)
            make_base(run / "plan-base.png")
            figures = run / "figures"
            with self._lines_patch(), \
                    patch.object(integration, "discover",
                                 side_effect=RuntimeError("boom sk-secret-key")):
                index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["status"], "placeholder")
            self.assertEqual(record["error"], "planpoint_failed:RuntimeError")
            self.assertNotIn("sk-secret-key", json.dumps(record, ensure_ascii=False))

    def test_disabled_flag_keeps_real_placeholder(self):
        markdown = "【图件：环境风险源分布图】（占位）\n图6.3-1 环境风险源分布图"
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict("os.environ", {"PLANPOINT_ENABLED": "0"}, clear=False):
            figures = Path(tmp) / "figures"
            index = plan_figures(markdown, out_dir=figures, model=None)
            record = index["figures"][0]
            self.assertEqual(record["kind"], "planpoint")
            self.assertEqual(record["status"], "real")


if __name__ == "__main__":
    unittest.main()
