"""Structural guard for frozen reuse tables (page frames and column collapse)."""
import unittest
from io import BytesIO

from docx import Document

from app.reuse.insert import insert_tables
from app.reuse.quality import malformed_table_reason


def row(*texts):
    return {"cells": [{"text": text, "grid_column": index} for index, text in enumerate(texts)]}


LABOR_HEADER = row("岗位类别", "人数    资质要求       备注")
LABOR_ROWS = [
    LABOR_HEADER,
    row("运行管理人员", "9 人  多年水电运维经验    两站共用"),
    row("高压电工", "4 人   特种作业操作证     持证上岗"),
    row("合计", "12 人      —      满足两站运行需求"),
]


def collapsed_item():
    return {
        "item_id": "tbl-collapsed",
        "item_type": "table",
        "title": "劳动定员配置一览表",
        "decision": "verbatim",
        "confidence": "high",
        "rows": 8,
        "cols": 2,
        "primary_stage": 3,
        "table": {"rows": LABOR_ROWS + [
            row("污", "环"),
            row("染", "境"),
            row("型", "响"),
            row("员工生活污水，源于日常洗", "经化粪池预处理后，定期拉"),
        ]},
    }


def normal_labor_item():
    return {
        "item_id": "tbl-normal",
        "item_type": "table",
        "title": "劳动定员配置一览表",
        "decision": "verbatim",
        "confidence": "high",
        "rows": 4,
        "cols": 4,
        "primary_stage": 3,
        "table": {"rows": [
            row("岗位类别", "人数", "资质要求", "备注"),
            row("运行管理人员", "9 人", "多年水电运维经验", "两站共用"),
            row("高压电工", "4 人", "特种作业操作证", "持证上岗"),
            row("合计", "12 人", "—", "满足两站运行需求"),
        ]},
    }


class MalformedTableReasonTests(unittest.TestCase):
    def test_collapsed_two_column_table_is_rejected(self):
        self.assertEqual(
            malformed_table_reason(collapsed_item()), "collapsed_columns")

    def test_page_frame_one_row_table_is_rejected(self):
        item = {
            "item_type": "table", "cols": 2,
            "table": {"rows": [row("", "整页正文" * 200)]},
        }
        self.assertEqual(
            malformed_table_reason(item), "empty_left_page_frame")

    def test_normal_four_column_table_passes(self):
        self.assertIsNone(malformed_table_reason(normal_labor_item()))

    def test_normal_wide_table_passes(self):
        item = {
            "item_type": "table", "cols": 6,
            "table": {"rows": [row("序号", "名称", "规格", "数量", "单位", "备注")] + [
                row(str(index), "原辅材料", "袋装", "1", "t", "—")
                for index in range(1, 10)
            ]},
        }
        self.assertIsNone(malformed_table_reason(item))

    def test_single_character_row_without_header_mismatch_passes(self):
        item = {
            "item_type": "table", "cols": 2,
            "table": {"rows": [row("类型", "结果")] + [
                row("废水", "有"),
                row("是", "否"),
                row("噪声", "无"),
                row("固废", "有"),
            ]},
        }
        self.assertIsNone(malformed_table_reason(item))


class InsertGuardTests(unittest.TestCase):
    def _document(self):
        document = Document()
        document.add_paragraph("表3-1 劳动定员配置一览表〔表题〕")
        document.add_paragraph("【复用表：劳动定员配置一览表】（占位）")
        return document

    def test_insert_skips_collapsed_candidate(self):
        output, report = insert_tables(self._document(), {"items": [collapsed_item()]})
        self.assertEqual(len(Document(BytesIO(output)).tables), 0)
        self.assertEqual(report["skipped"][0]["reason"],
                         "malformed_table:collapsed_columns")

    def test_insert_keeps_normal_candidate(self):
        output, report = insert_tables(self._document(), {"items": [normal_labor_item()]})
        self.assertEqual(len(Document(BytesIO(output)).tables), 1)
        self.assertEqual(report["inserted"][0]["item_id"], "tbl-normal")


if __name__ == "__main__":
    unittest.main()
