import unittest

from app.calculations.risk_grading import risk_conclusion
from app.enterprise_facts.q_tables import extract_q_assertions
from app.enterprise_facts.rules import make_fact, stable_id
from app.enterprise_facts.schemas import DocumentBinding, Subject, TaskConfig
from app.enterprise_facts.tables import header_field
from app.generation.demand_checks import _is_quantity_requirement
from app.generation.risk_contract import chapter7_issue
from app.reference_library.schemas import Block, ParsedReport, TableCell, TableData, TableRow


def _q_report():
    text = (
        "序号\t名称\t临界量（t）Q1\t本项目最大储量（t）q1\tq1/Q1\n"
        "1\t机油\t2500\t0.2\t0.00008\n"
        "2\t废机油\t2500\t0.2\t0.00008\n"
        "Q\t0.00016"
    )

    def row(cells):
        return TableRow(cells=[
            TableCell(cell_id=f"t:r{index}:c{cell[0]}", text=cell[1], grid_column=cell[0], colspan=cell[2])
            for index, cell in enumerate(cells)
        ])

    table = TableData(table_id="t", rows=[
        row([(0, "序号", 1), (1, "名称", 1), (2, "临界量（t）Q1", 1),
             (3, "本项目最大储量（t）q1", 1), (4, "q1/Q1", 1)]),
        row([(0, "1", 1), (1, "机油", 1), (2, "2500", 1), (3, "0.2", 1), (4, "0.00008", 1)]),
        row([(0, "2", 1), (1, "废机油", 1), (2, "2500", 1), (3, "0.2", 1), (4, "0.00008", 1)]),
        row([(0, "Q", 4), (4, "0.00016", 1)]),
    ])
    block = Block(block_id="table-q", order=1, kind="table", text=text,
                  table=table, position={"style": "Normal"}, section_path=["测试"])
    report = ParsedReport(document_id="doc-q", filename="test.docx", blocks=[block])
    binding = DocumentBinding(path="test.docx", document_role="target_material",
                              subject_id="s1", material_as_of=None, version="1")
    task = TaskConfig(task_id="task-q", target_subject_id="s1", report_as_of=None,
                      subjects=[Subject(subject_id="s1", name="测试企业")],
                      documents=[binding])
    return report, block, binding, task


class QTableTests(unittest.TestCase):
    def test_header_normalizes_formula_suffixes_and_project_prefix(self):
        self.assertEqual(header_field("risk_substances", "临界量（t）Q1"), "threshold_t")
        self.assertEqual(header_field("risk_substances", "本项目最大储量（t）q1"), "mass_t")

    def test_extracts_q_total_as_source_assertion(self):
        report, block, binding, task = _q_report()
        facts = extract_q_assertions(report, block, binding, task, make_fact, stable_id, [])
        q_facts = [f for f in facts if f.field_path == "source_assertions.q_expression"]
        self.assertEqual(len(q_facts), 1)
        self.assertEqual(str(q_facts[0].value), "0.00016")
        self.assertEqual(q_facts[0].method, "rule")
        self.assertIn("0.00016", [e.quote for e in q_facts[0].evidence])

    def test_source_q_is_available_to_chapter_seven(self):
        view = {
            "task_id": "task-q",
            "calculations": {"entries": []},
            "review_required_facts": [{
                "path": "source_assertions.q_expression",
                "value": "0.00016",
                "candidates": [{"value": "0.00016"}],
                "issues": [],
            }],
        }
        conclusion = risk_conclusion(view)
        self.assertIsNotNone(conclusion["source_q"])
        self.assertAlmostEqual(conclusion["source_q"]["value"], 0.00016)

        chapter = (
            "### 7.1 突发大气环境事件风险分级\n\n"
            "| 序号 | 名称 | 临界量（t） | 最大存在量（t） | 分项比值 |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| 1 | 机油 | 2500 | 0.2 | 0.00008 |\n"
            "| Q |  |  |  | 0.00016 |\n\n"
            "### 7.3 企业突发环境事件风险等级确定与调整\n\n"
            "企业突发环境事件风险等级为一般环境风险。按现有资料试算，结论待核实。\n"
        )
        self.assertIsNone(chapter7_issue(chapter, conclusion, {}))
        vague = chapter.replace("企业突发环境事件风险等级为一般环境风险。", "")
        self.assertIsNotNone(chapter7_issue(vague, conclusion, {}))

    def test_only_quantity_properties_trigger_quantity_check(self):
        self.assertTrue(_is_quantity_requirement({"property_key": "mass_t"}))
        self.assertTrue(_is_quantity_requirement({"property_key": "threshold_t"}))
        for key in ("year", "site", "medium", "basis", "assessment_id"):
            self.assertFalse(_is_quantity_requirement({"property_key": key}))


if __name__ == "__main__":
    unittest.main()
