"""OMML formula conversion used by the Word exporters."""
import io
import unittest
import zipfile

from lxml import etree

from app.exports.docx import export_plan
from app.exports.omml import (
    formula_line,
    latex_to_omml,
    linear_to_omml,
    split_math,
)
from app.exports.v8 import RISK_PROFILE, _build_body_inner

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _fragment(xml: str):
    return etree.fromstring(
        (f'<root xmlns:w="{W}" xmlns:m="{M}">{xml}</root>').encode("utf-8"))


class LinearOmmlTests(unittest.TestCase):
    def test_chapter7_formula_becomes_fraction_and_subscript(self):
        parsed = formula_line("Q = w₁/W₁ + w₂/W₂ + … + wₙ/Wₙ")
        self.assertIsNotNone(parsed)
        label, omml = parsed
        self.assertEqual(label, "")
        root = etree.fromstring(omml.encode("utf-8"))
        self.assertEqual(etree.QName(root).localname, "oMath")
        self.assertEqual(len(root.findall(f".//{{{M}}}f")), 3)
        self.assertEqual(len(root.findall(f".//{{{M}}}sSub")), 6)

    def test_fullwidth_and_ascii_subscript_syntax(self):
        omml = linear_to_omml("Q＝q_1/Q_1＋q_2/Q_2")
        root = etree.fromstring(omml.encode("utf-8"))
        self.assertEqual(len(root.findall(f".//{{{M}}}f")), 2)
        self.assertEqual(len(root.findall(f".//{{{M}}}sSub")), 4)

    def test_sum_function_becomes_nary(self):
        omml = linear_to_omml("Q = sum(mass_t / threshold_t)")
        self.assertIn('<m:nary>', omml)
        self.assertIn('<m:chr m:val="∑"/>', omml)
        self.assertIn("<m:f>", omml)


class LatexOmmlTests(unittest.TestCase):
    def test_sum_with_limits_and_fraction(self):
        omml = latex_to_omml(r"Q=\sum_{i=1}^{n}\frac{q_i}{Q_i}")
        root = etree.fromstring(omml.encode("utf-8"))
        self.assertEqual(etree.QName(root).localname, "oMath")
        nary = root.find(f".//{{{M}}}nary")
        self.assertIsNotNone(nary)
        self.assertEqual(nary.find(f"{{{M}}}naryPr/{{{M}}}chr").get(f"{{{M}}}val"), "∑")
        self.assertIsNotNone(nary.find(f"{{{M}}}e/{{{M}}}f"))

    def test_greek_and_operators(self):
        omml = latex_to_omml(r"V=3.6\times q\times t\leq 10")
        self.assertIn("×", omml)
        self.assertIn("≤", omml)

    def test_sum_keeps_inline_subscript_in_operand(self):
        root = etree.fromstring(latex_to_omml(r"Q=\sum q_i/Q_i").encode("utf-8"))
        nary = root.find(f".//{{{M}}}nary")
        operand = nary.find(f"{{{M}}}e")
        self.assertIsNotNone(operand.find(f"{{{M}}}f"))
        self.assertEqual(len(operand.findall(f".//{{{M}}}sSub")), 2)


class FormulaDetectionTests(unittest.TestCase):
    def test_plain_prose_is_not_a_formula(self):
        self.assertIsNone(formula_line("由表7.1-1，涉气风险物质数量与临界量比值Q=0.04＜1。"))
        self.assertIsNone(formula_line("本章依据《企业突发环境事件风险分级方法》编写。"))

    def test_prefixed_formula_line_is_labelled(self):
        parsed = formula_line("公式：M = min(工艺评分, 30) + ΣM₂")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], "公式：")
        self.assertIn("<m:nary>", parsed[1])

    def test_display_latex_line(self):
        parsed = formula_line(r"$$Q=\frac{q_1}{Q_1}$$")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0], "")
        self.assertIn("<m:f>", parsed[1])

    def test_split_math_preserves_surrounding_text(self):
        segments = split_math(r"约为 $Q=\frac{a}{b}$ 倍")
        self.assertEqual([kind for kind, _ in segments], ["text", "math", "text"])
        self.assertEqual(segments[0][1], "约为 ")
        self.assertEqual(segments[2][1], " 倍")


class RendererIntegrationTests(unittest.TestCase):
    def test_v8_renders_standalone_formula_as_equation(self):
        xml = _build_body_inner(
            ["#### 7.1.1 计算", "Q = w₁/W₁ + w₂/W₂ + … + wₙ/Wₙ", "普通正文。"],
            RISK_PROFILE)
        root = _fragment(xml)
        equations = root.findall(f".//{{{M}}}oMath")
        self.assertEqual(len(equations), 1)
        self.assertEqual(len(root.findall(f".//{{{M}}}f")), 3)

    def test_v8_inline_latex_stays_in_paragraph(self):
        xml = _build_body_inner([r"比值为 $Q=\frac{a}{b}$ 倍。"], RISK_PROFILE)
        root = _fragment(xml)
        self.assertEqual(len(root.findall(f".//{{{M}}}oMath")), 1)
        self.assertEqual(len(root.findall(f".//{{{M}}}f")), 1)

    def test_basic_export_writes_valid_omml(self):
        data = export_plan(
            "测试", "Q = w₁/W₁ + w₂/W₂ + … + wₙ/Wₙ\n\n"
                    "公式：M = ΣM₂ + min(工艺评分, 30)\n\n"
                    r"行内 $Q=\frac{a}{b}$ 结束。")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            document = archive.read("word/document.xml")
        etree.fromstring(document)
        self.assertEqual(document.count(b"<m:oMath"), 3)
        self.assertIn(b"<m:f>", document)


if __name__ == "__main__":
    unittest.main()
