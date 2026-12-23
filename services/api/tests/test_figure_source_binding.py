import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image

from app.figures.bindings import lookup_binding
from app.figures.source_catalog import _extract
from app.figures.source_judge import FigureDecision, JudgeResponse, _validate
from app.figures.source_scan import scan_docx

VML_NS = (
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
)


def _noise_png(width=800, height=600):
    raw = os.urandom(width * height * 3)
    image = Image.frombytes("RGB", (width, height), raw)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def _docx_with_vml_image(caption="图4-1 本项目有组织废气走向图"):
    """Build a DOCX whose only image is a VML/OLE ``v:imagedata`` preview.

    Word/Visio often stores the visible preview this way instead of as an
    ``a:blip``; the scan must still find it.
    """
    doc = Document()
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(io.BytesIO(_noise_png()), width=Inches(2))
    blip = paragraph._p.find('.//' + qn('a:blip'))
    rid = blip.get(qn('r:embed'))
    vml = parse_xml(f'<v:imagedata {VML_NS} r:id="{rid}"/>')
    blip.getparent().replace(blip, vml)
    doc.add_paragraph(caption)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _binding(image_id, caption):
    return {
        "image_id": image_id,
        "caption": caption,
        "decision": "structural_reuse",
        "confidence": "medium",
    }


class SourceScanVmlTests(unittest.TestCase):
    def test_scan_reads_vml_imagedata(self):
        result = scan_docx(_docx_with_vml_image(), "source.docx", ocr=False)
        self.assertEqual(result["summary"]["images"], 1)
        image = result["images"][0]
        self.assertEqual((image["width"], image["height"]), (800, 600))
        self.assertEqual(image["caption"]["text"], "图4-1 本项目有组织废气走向图")
        self.assertEqual(image["decision"], "medium")

    def test_scan_hash_matches_catalog_hash(self):
        content = _docx_with_vml_image()
        doc = {
            "document_id": "doc1",
            "sha256": hashlib.sha256(content).hexdigest(),
            "filename": "source.docx",
            "archive_path": "source.docx",
            "material_as_of": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            catalog = _extract(content, doc, Path(tmp))
        scan = scan_docx(content, "source.docx", ocr=False)
        self.assertEqual(len(catalog), 1)
        self.assertEqual(scan["images"][0]["sha256"], catalog[0]["image_sha256"])


class BindingMediaTests(unittest.TestCase):
    def test_exhaust_gas_prefers_exhaust_gas_binding(self):
        bindings = {
            "本项目有组织废气走向图": _binding("right", "图4-1 本项目有组织废气走向图"),
            "阳信清源水务有限公司污水处理工艺流程图": _binding(
                "wrong", "图4-4 阳信清源水务有限公司污水处理工艺流程图"),
        }
        selected = lookup_binding(bindings, "图6.4-1 有组织废气走向图")
        self.assertIsNotNone(selected)
        self.assertEqual(selected["image_id"], "right")

    def test_exhaust_gas_rejects_wastewater_only_binding(self):
        bindings = {
            "阳信清源水务有限公司污水处理工艺流程图": _binding(
                "wrong", "图4-4 阳信清源水务有限公司污水处理工艺流程图"),
        }
        self.assertIsNone(lookup_binding(bindings, "图6.4-1 有组织废气走向图"))

    def test_rain_and_sewage_do_not_cross(self):
        self.assertIsNone(lookup_binding(
            {"雨水管网图": _binding("rain", "图3-1 雨水管网图")},
            "事故废水走向图",
        ))
        self.assertIsNotNone(lookup_binding(
            {"事故废水走向图": _binding("sewage", "图3-2 事故废水走向图")},
            "事故废水走向图",
        ))

    def test_rain_sewage_network_rejects_exhaust_binding(self):
        bindings = {
            "本项目有组织废气走向图": _binding("gas", "图4-1 本项目有组织废气走向图"),
        }
        self.assertIsNone(lookup_binding(bindings, "图11.1-7 雨污分流管网图"))

    def test_rain_sewage_network_accepts_rain_sewage_binding(self):
        bindings = {
            "厂区雨污分流管网图": _binding("net", "图3-1 厂区雨污分流管网图"),
        }
        selected = lookup_binding(bindings, "图11.1-7 雨污分流管网图")
        self.assertIsNotNone(selected)
        self.assertEqual(selected["image_id"], "net")

    def test_mediumless_network_rejects_exhaust_binding(self):
        bindings = {
            "本项目有组织废气走向图": _binding("gas", "图4-1 本项目有组织废气走向图"),
        }
        self.assertIsNone(lookup_binding(bindings, "排水管网图"))


class SourceJudgeSubjectTests(unittest.TestCase):
    def _scan(self, subject_status):
        return {
            "target_names": ["山东省云隧新材料科技有限公司"],
            "captions": [],
            "images": [{
                "image_id": "img1",
                "decision": "medium",
                "caption": {"text": "图4-4 阳信清源水务有限公司污水处理工艺流程图"},
                "ocr": {"text": ""},
                "content": {"observed": ["process"], "expected": ["process"]},
                "candidate_captions": [],
                "subject": {
                    "status": subject_status,
                    "names": ["阳信清源水务有限公司"],
                },
            }],
        }

    def _decision(self):
        return FigureDecision(
            image_id="img1",
            usable=True,
            kind="process",
            confidence="high",
            reason="图题明确且为结构图",
            evidence=["图4-4 阳信清源水务有限公司污水处理工艺流程图"],
        )

    def test_foreign_structural_diagram_is_rejected(self):
        accepted = _validate(
            JudgeResponse(items=[self._decision()]),
            self._scan("review"),
        )
        self.assertNotIn("img1", accepted)

    def test_same_subject_structural_diagram_is_accepted(self):
        accepted = _validate(
            JudgeResponse(items=[self._decision()]),
            self._scan("ok"),
        )
        self.assertIn("img1", accepted)


if __name__ == "__main__":
    unittest.main()
