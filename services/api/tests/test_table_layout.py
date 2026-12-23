import io
import re
import tempfile
import unittest
from pathlib import Path

import docx
from docx.oxml.ns import qn

from app.exports.table_layout import (
    allocate_content_tw,
    cm_to_tw,
    source_width_tw,
    table_geometry_issues,
)
from app.reference_library.parser import parse_report
from app.reuse.backfill import backfill
from app.reuse.insert import table_xml


class TableLayoutTests(unittest.TestCase):
    def test_native_widths_sum_to_page_and_favour_long_column(self):
        rows = [
            ["序号", "内容", "备注"],
            ["1", "项目主体工程为一座钢构生产车间，占地面积4955平方米。" * 3, "新建"],
        ]
        widths = allocate_content_tw(rows)
        self.assertEqual(sum(widths), 9000)
        self.assertGreater(widths[1], widths[0])
        self.assertGreater(widths[1], widths[2])

    def test_short_topic_column_is_not_crushed_by_long_prose_column(self):
        rows = [
            ["序号", "内容", "备注"],
            ["1", "应急预案评审、发布和更新", "很长的说明" * 120],
        ]
        widths = allocate_content_tw(rows)
        self.assertEqual(sum(widths), 9000)
        # Ten CJK characters must fit in one line, not collapse to 1.1 cm.
        self.assertGreaterEqual(widths[1], cm_to_tw(3.8))
        self.assertGreater(widths[2], widths[1])

    def test_questionnaire_option_columns_fit_short_options(self):
        rows = [
            ["姓名", "", "电话", ""],
            ["了解本公司编制应急预案的主要内容后，预案是否合理可行？",
             "合理可行", "部分合理", "不合理"],
            ["备注", "请在选项后打√", "", ""],
        ]
        widths = allocate_content_tw(rows)
        self.assertEqual(sum(widths), 9000)
        self.assertGreaterEqual(widths[2], cm_to_tw(1.4))
        self.assertGreaterEqual(widths[3], cm_to_tw(1.4))
        self.assertGreater(widths[0], widths[2])

    def test_source_widths_keep_proportions_and_lift_short_column(self):
        rows = [
            ["序号", "名称", "内容"],
            ["1", "主体工程", "很长的内容" * 30],
        ]
        widths = source_width_tw(rows, [400, 1100, 7500])
        self.assertEqual(sum(widths), 9000)
        self.assertGreaterEqual(widths[0], cm_to_tw(1.15))
        self.assertGreater(widths[2], widths[1])

    def test_numeric_token_column_gets_room_to_stay_on_one_line(self):
        rows = [
            ["序号", "风险物质", "识别依据", "最大存在量（t）", "临界量（t）", "分项比值"],
            ["1", "机油", "HJ 941—2018附录A", "0.2", "2500", "0.00008"],
        ]
        widths = allocate_content_tw(rows)
        self.assertEqual(sum(widths), 9000)
        # 7 ASCII chars at 10.5pt + both margins + padding.
        self.assertGreaterEqual(widths[5], 7 * 105 + 170 + 20)
        self.assertEqual(table_geometry_issues(
            '<w:tbl xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            '<w:tblGrid><w:gridCol w:w="%d"/></w:tblGrid>'
            '<w:tr><w:tc><w:p><w:r><w:rPr><w:sz w:val="21"/></w:rPr>'
            '<w:t>0.00008</w:t></w:r></w:p></w:tc></w:tr></w:tbl>' % widths[5]), [])

    def test_reuse_explicit_widths_are_normalized_and_lift_serial_column(self):
        header = ["序号", "保护类别", "名称", "相对公司方位", "距离（m）",
                  "规模（人数）", "属性", "环境级别"]
        item = {
            "cols": 8,
            "table": {"rows": [
                {"cells": [{"text": text, "grid_column": index, "colspan": 1}
                           for index, text in enumerate(header)]},
                {"cells": [{"text": text, "grid_column": index, "colspan": 1}
                           for index, text in enumerate(
                               ["100", "环境空气", "后张村", "NW", "4997", "/",
                                "居民区", "《环境空气质量标准》二级"])]},
            ]},
            "col_widths_cm": [0.74, 1.29, 4.49, 1.34, 1.55, 1.38, 1.49, 3.72],
        }
        xml = table_xml(item)
        grid = xml.split("<w:tblGrid>")[1].split("</w:tblGrid>")[0]
        widths = [int(value) for value in re.findall(r'<w:gridCol w:w="(\d+)"', grid)]
        self.assertEqual(sum(widths), 9000)
        # 8 columns use 9pt: "100" is 3 digits + both margins + padding.
        self.assertGreaterEqual(widths[0], 3 * 90 + 170 + 20)
        self.assertIn('<w:sz w:val="18"/>', xml)
        self.assertNotIn('<w:sz w:val="21"/>', xml)
        self.assertEqual(table_geometry_issues(xml), [])

    def test_reuse_table_uses_source_widths_and_fixed_layout(self):
        item = {
            "cols": 3,
            "table": {"rows": [
                {"cells": [
                    {"text": "序号", "grid_column": 0, "colspan": 1},
                    {"text": "名称", "grid_column": 1, "colspan": 1},
                    {"text": "内容", "grid_column": 2, "colspan": 1},
                ]},
                {"cells": [
                    {"text": "1", "grid_column": 0, "colspan": 1},
                    {"text": "主体工程", "grid_column": 1, "colspan": 1},
                    {"text": "很长的内容" * 30, "grid_column": 2, "colspan": 1},
                ]},
            ]},
            "col_widths_twips": [400, 1100, 7500],
        }
        xml = table_xml(item)
        self.assertIn('<w:tblLayout w:type="fixed"/>', xml)
        grid = xml.split("<w:tblGrid>")[1].split("</w:tblGrid>")[0]
        widths = [int(value) for value in re.findall(r'<w:gridCol w:w="(\d+)"', grid)]
        self.assertEqual(sum(widths), 9000)
        self.assertGreaterEqual(widths[0], cm_to_tw(1.15))

    def test_parser_captures_source_grid_widths(self):
        document = docx.Document()
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "名称"
        table.cell(0, 1).text = "内容"
        table.cell(1, 0).text = "主体工程"
        table.cell(1, 1).text = "生产车间"
        grid = table._tbl.find(qn("w:tblGrid"))
        cols = grid.findall(qn("w:gridCol"))
        cols[0].set(qn("w:w"), "3000")
        cols[1].set(qn("w:w"), "6000")
        buffer = io.BytesIO()
        document.save(buffer)
        report = parse_report("sample.docx", buffer.getvalue())
        widths = [block.table.grid_cols for block in report.blocks if block.table]
        self.assertIn([3000, 6000], widths)

    def test_backfill_matches_source_table(self):
        document = docx.Document()
        table = document.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "名称"
        table.cell(0, 1).text = "内容"
        table.cell(1, 0).text = "主体工程"
        table.cell(1, 1).text = "生产车间"
        grid = table._tbl.find(qn("w:tblGrid"))
        cols = grid.findall(qn("w:gridCol"))
        cols[0].set(qn("w:w"), "3000")
        cols[1].set(qn("w:w"), "6000")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.docx"
            document.save(source)
            catalog = {"items": [{
                "item_type": "table",
                "decision": "verbatim",
                "filename": "source.docx",
                "title": "样例表",
                "col_widths_cm": None,
                "col_widths_twips": None,
                "table": {"rows": [
                    {"cells": [
                        {"text": "名称", "grid_column": 0, "colspan": 1, "vertical_merge": None},
                        {"text": "内容", "grid_column": 1, "colspan": 1, "vertical_merge": None},
                    ]},
                    {"cells": [
                        {"text": "主体工程", "grid_column": 0, "colspan": 1, "vertical_merge": None},
                        {"text": "生产车间", "grid_column": 1, "colspan": 1, "vertical_merge": None},
                    ]},
                ]},
            }]}
            result, report = backfill(catalog, directory)
            self.assertEqual(report["matched"], 1)
            self.assertEqual(result["items"][0]["col_widths_twips"], [3000, 6000])


if __name__ == "__main__":
    unittest.main()
