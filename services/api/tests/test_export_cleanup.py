"""Export cleanup: empty tables are removed together with their captions."""
import io
import unittest
import zipfile

from docx import Document
from lxml import etree

from app.exports.cleanup import clean_docx, strip_empty_tables

_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'


def _clean_to_xml(document) -> etree._Element:
    stream = io.BytesIO()
    document.save(stream)
    with zipfile.ZipFile(io.BytesIO(clean_docx(stream.getvalue()))) as archive:
        return etree.fromstring(archive.read('word/document.xml'))


class StripEmptyTablesTests(unittest.TestCase):
    def test_removes_header_only_and_placeholder_tables_with_captions(self):
        markdown = (
            '正文一，详见表3.1-1和表3.1—2；另见表3.1-3。\n'
            '表3.1-1 仅表头〔表题〕\n'
            '| 名称 | 数量 |\n| --- | --- |\n'
            '正文二，参见表 3.1-2。\n'
            '表3.1-2 全占位〔表题〕\n'
            '| 名称 | 数量 |\n| --- | --- |\n| — | / |\n|  |  |\n'
            '表3.1-3 正常表〔表题〕\n'
            '| 名称 | 数量 |\n| --- | --- |\n| 甲 | 3 |\n'
        )
        result = strip_empty_tables(markdown)
        self.assertNotIn('仅表头', result)
        self.assertNotIn('全占位', result)
        self.assertIn('正文一，详见相关资料和相关资料；另见表3.1-1。', result)
        self.assertIn('正文二，参见相关资料。', result)
        self.assertIn('表3.1-1 正常表〔表题〕', result)
        self.assertIn('| 甲 | 3 |', result)


class CleanDocxEmptyTableTests(unittest.TestCase):
    def test_removes_empty_tables_and_captions(self):
        document = Document()
        document.add_paragraph('有关内容见表3-1及表3-3。')
        document.add_paragraph('表3-1 仅表头空表')
        header_only = document.add_table(rows=1, cols=2)
        header_only.rows[0].cells[0].text = '名称'
        header_only.rows[0].cells[1].text = '数量'
        document.add_paragraph('表3-2 待核实空表')
        traced = document.add_table(rows=2, cols=2)
        traced.rows[0].cells[0].text = '名称'
        traced.rows[0].cells[1].text = '数量'
        traced.rows[1].cells[0].text = '待核实'
        traced.rows[1].cells[1].text = '数据待补充'
        document.add_paragraph('表3-3 正常表')
        normal = document.add_table(rows=2, cols=2)
        normal.rows[0].cells[0].text = '名称'
        normal.rows[0].cells[1].text = '数量'
        normal.rows[1].cells[0].text = '甲'
        normal.rows[1].cells[1].text = '3'
        root = _clean_to_xml(document)
        tables = root.findall(f'.//{_W}tbl')
        self.assertEqual(len(tables), 1)
        texts = [''.join(table.itertext()) for table in tables]
        self.assertIn('甲3', texts[0])
        paragraphs = [''.join(p.itertext()) for p in root.find(f'.//{_W}body').findall(_W + 'p')]
        self.assertNotIn('表3-1 仅表头空表', paragraphs)
        self.assertNotIn('表3-2 待核实空表', paragraphs)
        self.assertIn('表3-1 正常表', paragraphs)
        self.assertNotIn('表3-3 正常表', paragraphs)
        self.assertIn('有关内容见相关资料及表3-1。', paragraphs)


class ReviewFindingTableCleanupTests(unittest.TestCase):
    def test_need_verify_in_problem_column_is_preserved(self):
        document = Document()
        document.add_paragraph('表4 内部审核发现的问题及整改汇总表')
        table = document.add_table(rows=3, cols=3)
        headers = ['发现的问题', '采纳情况', '整改内容']
        for index, text in enumerate(headers):
            table.cell(0, index).text = text
        table.cell(1, 0).text = '风险物质最大存在量及临界量需核实'
        table.cell(1, 1).text = '已核实'
        table.cell(1, 2).text = '核对了机油、废机油的最大存在量及临界量'
        table.cell(2, 0).text = '企业基本信息需核实'
        table.cell(2, 1).text = '待补充'
        table.cell(2, 2).text = '补充了企业中心坐标'
        root = _clean_to_xml(document)
        cells = [''.join(tc.itertext()) for tc in root.findall(f'.//{_W}tbl//{_W}tc')]
        self.assertIn('风险物质最大存在量及临界量需核实', cells)
        self.assertIn('企业基本信息需核实', cells)
        # Other review-trace wording in the same table still gets cleaned.
        self.assertNotIn('待补充', cells)
        self.assertIn('—', cells)


class FlatTableCleanupTests(unittest.TestCase):
    def test_skeleton_plan_table_and_flat_renumbering(self):
        from app.exports.cleanup import renumber_flat_tables, strip_empty_tables
        nl = chr(10)
        markdown = nl.join([
            "具体见表1，另见表2、表3和表4。",
            "",
            "表1 环境应急预案编制计划表〔表题〕",
            "| 职务 | 姓名 | 任务 | 进度计划 | 经费预算 |",
            "| --- | --- | --- | --- | --- |",
            "| 组长 |  |  |  |  |",
            "| 组员 |  |  |  |  |",
            "",
            "表2汇总了主要内容。",
            "表2 环境预案编制重点内容表〔表题〕",
            "| 序号 | 内容 | 备注 |",
            "| --- | --- | --- |",
            "| 1 | 基本情况 | 说明 |",
            "",
            "由表4可知情况。",
            "表4 环境应急预案编制意见汇总表〔表题〕",
            "【固定表：编制说明表4】",
            "",
            "表5 内部审核表〔表题〕",
            "| 问题 | 整改 |",
            "| --- | --- |",
            "| 问题一 | 已改 |",
        ])
        cleaned = renumber_flat_tables(strip_empty_tables(markdown))
        self.assertNotIn("表1 环境应急预案编制计划表", cleaned)
        self.assertIn("表1 环境预案编制重点内容表", cleaned)
        self.assertIn("表2 环境应急预案编制意见汇总表", cleaned)
        self.assertIn("表3 内部审核表", cleaned)
        self.assertIn("具体见相关资料，另见表1、相关资料和表2。", cleaned)
        self.assertIn("表1汇总了主要内容。", cleaned)
        self.assertIn("由表2可知情况。", cleaned)
        self.assertIn("【固定表：编制说明表4】", cleaned)

    def test_plan_table_profile_rejects_skeleton_rows(self):
        from app.generation.orchestrator import GenerationOptions
        from app.generation.profiles import get_profile
        from app.generation.stages import get_stage
        nl = chr(10)
        profile = get_profile('compilation_notes')
        stage = get_stage(2, 'compilation_notes')
        text = nl.join([
            "表1 环境应急预案编制计划表〔表题〕",
            "| 职务 | 姓名 | 任务 | 进度计划 | 经费预算 |",
            "| --- | --- | --- | --- | --- |",
            "| 组长 |  |  |  |  |",
            "| 组员 |  |  |  |  |",
        ])
        issue = profile.validate_chapter(text, stage, GenerationOptions(agent_id='t'), None, None)
        self.assertIn('表1', issue or '')
        self.assertIsNone(profile.validate_chapter('本节只写编制缘由。', stage,
                                                   GenerationOptions(agent_id='t'), None, None))


if __name__ == '__main__':
    unittest.main()
