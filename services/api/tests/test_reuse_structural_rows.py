"""Full-width merged group rows are structure, not data rows to split."""
import json
import unittest

from app.reuse.catalog import (
    _apply_structural_row_guard,
    _is_structural_row,
    build_reuse_catalog,
)
from app.reuse.prompt import _item_payload


def _cell(text: str, column: int, span: int = 1) -> dict:
    return {
        "text": text,
        "grid_column": column,
        "colspan": span,
        "vertical_merge": None,
        "merge_anchor": None,
    }


def _row(*cells: dict) -> dict:
    return {"grid_before": 0, "grid_after": 0, "cells": list(cells)}


HEADER = _row(
    _cell("序号", 0),
    _cell("原料名称", 1),
    _cell("规格型号", 2),
    _cell("年用量", 3),
    _cell("储存方式", 4),
    _cell("备注", 5),
)
GROUP = _row(_cell("厚型非膨胀型隧道防火涂料-水泥基（7.5万吨/a）", 0, 6))
DATA_1 = _row(
    _cell("1", 0),
    _cell("硅酸盐水泥", 1),
    _cell("抗压强度≥42.5MPa", 2),
    _cell("31503.76t", 3),
    _cell("仓库，粉料罐", 4),
    _cell("外购", 5),
)
DATA_2 = _row(
    _cell("2", 0),
    _cell("膨胀珍珠岩", 1),
    _cell("3mm以下", 2),
    _cell("5250t", 3),
    _cell("仓库，吨包袋装", 4),
    _cell("外购", 5),
)


def _facts() -> dict:
    return {
        "source_materials": [{
            "material_id": "mat-raw-materials",
            "table": {"rows": [HEADER, GROUP, DATA_1, DATA_2]},
            "topics": ["原辅材料与储运"],
            "section_path": ["原辅材料"],
            "evidence": [{
                "document_id": "doc-1",
                "filename": "山东省云隧新材料科技有限公司应急预案资料清单.docx",
            }],
            "as_of": None,
        }],
        "subjects": [],
    }


class StructuralRowDetectionTests(unittest.TestCase):
    def test_full_width_merged_row_is_structural(self):
        self.assertTrue(_is_structural_row(GROUP, 6))

    def test_data_row_is_not_structural(self):
        self.assertFalse(_is_structural_row(DATA_1, 6))

    def test_group_row_after_empty_index_column_is_structural(self):
        row = _row(_cell("分组", 1, 5))
        self.assertTrue(_is_structural_row(row, 6))

    def test_partial_width_merged_row_is_not_structural(self):
        row = _row(_cell("分组", 1, 4))
        self.assertFalse(_is_structural_row(row, 6))

    def test_catalog_excludes_group_row_from_data_sample(self):
        catalog = build_reuse_catalog(_facts(), model=None)
        item = catalog["items"][0]
        self.assertEqual(item["decision"], "verbatim")
        self.assertEqual(
            item["structural_rows"],
            [{"row": 2, "text": "厚型非膨胀型隧道防火涂料-水泥基（7.5万吨/a）"}],
        )
        self.assertEqual(item["header"], ["序号 | 原料名称 | 规格型号 | 年用量 | 储存方式 | 备注"])
        self.assertNotIn("厚型非膨胀型隧道防火涂料-水泥基（7.5万吨/a）", item["sample_rows"])
        self.assertTrue(item["sample_rows"][0].startswith("1 | 硅酸盐水泥"))

    def test_classifier_payload_carries_structural_rows(self):
        catalog = build_reuse_catalog(_facts(), model=None)
        payload = _item_payload(catalog["items"][0])
        self.assertEqual(
            payload["structural_rows"],
            [{"row": 2, "text": "厚型非膨胀型隧道防火涂料-水泥基（7.5万吨/a）"}],
        )


class StructuralRowGuardTests(unittest.TestCase):
    def _item(self, risks):
        return {
            "item_type": "table",
            "decision": "partial",
            "confidence": "medium",
            "structural_rows": [{"row": 2, "text": "某产品分组（7.5万吨/a）"}],
            "risks": list(risks),
            "reason": "原辅材料表整体可用，但含产品方案分组行与年用量，需人工确认。",
        }

    def test_group_row_and_quantity_advisory_restore_verbatim(self):
        item = self._item(["no_caption", "含产品分组行需拆分", "年用量需核对"])
        _apply_structural_row_guard(item, "verbatim")
        self.assertEqual(item["decision"], "verbatim")
        self.assertNotIn("含产品分组行需拆分", item["risks"])
        self.assertIn("年用量需核对", item["risks"])
        self.assertEqual(item["decided_by"], "agent_structural_guard")

    def test_real_blocker_keeps_partial(self):
        item = self._item(["foreign_subject"])
        _apply_structural_row_guard(item, "verbatim")
        self.assertEqual(item["decision"], "partial")

    def test_blocking_reason_keeps_partial(self):
        item = self._item(["含产品分组行需拆分"])
        item["reason"] = "含产品分组行，需删除其他企业的数据行后复用。"
        _apply_structural_row_guard(item, "verbatim")
        self.assertEqual(item["decision"], "partial")

    def test_unknown_risk_keeps_partial(self):
        item = self._item(["rows_need_update"])
        _apply_structural_row_guard(item, "verbatim")
        self.assertEqual(item["decision"], "partial")

    def test_unclear_source_time_keeps_partial(self):
        item = self._item(["来源时点不明"])
        _apply_structural_row_guard(item, "verbatim")
        self.assertEqual(item["decision"], "partial")

    def test_no_structural_rows_keeps_partial(self):
        item = self._item(["含产品分组行需拆分"])
        item["structural_rows"] = []
        _apply_structural_row_guard(item, "verbatim")
        self.assertEqual(item["decision"], "partial")

    def test_non_verbatim_rule_keeps_partial(self):
        item = self._item(["含产品分组行需拆分"])
        _apply_structural_row_guard(item, "regenerate")
        self.assertEqual(item["decision"], "partial")


class _FakePartialModel:
    """Return partial for the raw-material table, as deepseek-flash did."""

    def invoke(self, messages):
        payload = json.loads(messages[1].content)
        items = []
        for item in payload.get("items") or []:
            header = " ".join(item.get("header") or [])
            if item.get("item_type") == "table" and "原料名称" in header:
                items.append({
                    "item_id": item["item_id"],
                    "item_type": "table",
                    "decision": "partial",
                    "confidence": "medium",
                    "reason": "含产品方案分组行与年用量，需按本次预案口径核对后人工确认。",
                    "risks": ["含产品分组行需拆分", "年用量需核对"],
                    "evidence": [item["header"][0]],
                    "title": "原辅材料及储存方式表",
                })

        class _Response:
            content = json.dumps({"items": items}, ensure_ascii=False)
            usage = None

        return _Response()


class StructuralRowModelFlowTests(unittest.TestCase):
    def test_model_partial_caused_by_group_rows_is_restored(self):
        catalog = build_reuse_catalog(_facts(), model=_FakePartialModel())
        item = catalog["items"][0]
        self.assertEqual(item["decision"], "verbatim")
        self.assertEqual(item["decided_by"], "agent_structural_guard")
        self.assertNotIn("含产品分组行需拆分", item["risks"])
        self.assertIn("年用量需核对", item["risks"])


if __name__ == "__main__":
    unittest.main()
