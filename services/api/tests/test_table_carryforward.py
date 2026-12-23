import unittest

from app.exports.v8 import table as export_table
from app.generation.orchestrator import GenerationOptions, build_query
from app.generation.stages import get_stage
from app.generation.table_carryforward import (build_required_tables, chapter5_issue,
                                                chapter6_issue, extract_ids)


STAGE5 = """### 5.5 需要整改的短期、中期和长期项目内容

表5.5-1 需要整改的短期、中期和长期项目内容清单〔表题〕

| 编号 | 关联情景或差距 | 项目内容 | 优先级 | 分期 | 分期依据 |
| --- | --- | --- | --- | --- | --- |
| Z1 | S1、S5 | 完善防渗与围挡 | 高 | 短期 | 初期控制 |
| Z2 | S1、S5、S6 | 核定事故应急池 | 高 | 短期 | 事故废水 |
| Z3 | S1、S5、S6 | 补充围堵物资 | 高 | 短期 | 物资不足 |
| Z4 | 5.1 | 建立巡检和报告制度 | 高 | 短期 | 制度缺失 |
| Z5 | 5.2 | 调查生产废水 | 中 | 中期 | 补充调查 |
| Z6 | S2 | 完善危废间 | 中 | 中期 | 土建改造 |
| Z7 | S3、S4 | 除尘器运维制度 | 中 | 中期 | 设备采购 |
| Z8 | 5.3 | 应急物资台账 | 中 | 中期 | 管理提升 |
| Z9 | 5.3 | 便携监测设备 | 中 | 中期 | 设备采购 |
| Z10 | 5.3 | 外部救援协议 | 中 | 中期 | 外部协调 |
| Z11 | 5.1 | 岗位责任和培训 | 中 | 长期 | 能力建设 |
| Z12 | 5.4 | 闭环记录制度 | 低 | 长期 | 长效机制 |
"""

CH6_HEADER = ("| **项目编号** | **问题或目标** | **具体措施** | **分期安排** | **完成时限** | "
              "**责任部门或岗位** | **资源保障** | **验收要求** |\n"
              "| --- | --- | --- | --- | --- | --- | --- | --- |\n")


def chapter6_rows(phases=None, extra="", omit=()):
    phases = phases or {}
    rows = []
    for index in range(1, 13):
        code = f"Z{index}"
        if code in omit:
            continue
        phase = phases.get(code, "短期" if index <= 4 else "中期" if index <= 10 else "长期")
        rows.append(f"| {code} | 问题{index} | 措施{index} | {phase} | 时限 | 科室 | 自筹 | 验收 |")
    if extra:
        rows.append(extra)
    return CH6_HEADER + "\n".join(rows) + "\n"


class TableCarryForwardTests(unittest.TestCase):
    def required(self):
        return build_required_tables("risk_assessment", 6, {5: STAGE5})

    def test_extracts_all_rectification_ids_and_phases(self):
        required = self.required()
        self.assertEqual(len(required), 1)
        item = required[0]
        self.assertEqual(item["mode"], "table")
        self.assertEqual(item["ids"], [f"Z{i}" for i in range(1, 13)])
        self.assertEqual(item["phases"]["Z1"], "短期")
        self.assertEqual(item["phases"]["Z11"], "长期")
        self.assertIn("| Z12 |", item["markdown"])

    def test_chapter6_matching_passes(self):
        self.assertIsNone(chapter6_issue(chapter6_rows(), self.required()))

    def test_chapter6_missing_and_extra_ids_are_blocked(self):
        missing = chapter6_issue(chapter6_rows(omit={"Z12"}), self.required())
        self.assertIn("缺少", missing)
        self.assertIn("Z12", missing)
        extra = chapter6_issue(
            chapter6_rows(extra="| Z13 | 新增 | 措施 | 短期 | 时限 | 科室 | 自筹 | 验收 |"),
            self.required())
        self.assertIn("多出", extra)
        self.assertIn("Z13", extra)

    def test_chapter6_phase_mismatch_is_blocked(self):
        issue = chapter6_issue(chapter6_rows(phases={"Z5": "短期"}), self.required())
        self.assertIn("分期", issue)
        self.assertIn("Z5", issue)

    def test_chapter6_grouped_ids_are_blocked(self):
        rows = chapter6_rows(omit={"Z2"})
        rows = rows.replace("| Z1 | 问题1 | 措施1 |", "| Z1、Z2 | 问题1 | 措施1 |")
        issue = chapter6_issue(rows, self.required())
        self.assertIn("独占一行", issue)

    def test_no_required_table_keeps_legacy_behavior(self):
        self.assertIsNone(chapter6_issue(chapter6_rows(omit={f"Z{i}" for i in range(1, 13)}), []))
        self.assertIsNone(chapter6_issue("本章无整改项目。", []))

    def test_prose_fallback_does_not_require_ids(self):
        prose = "### 5.5 需要整改的项目\n\n现有资料不足，需补充调查。\n"
        required = build_required_tables("risk_assessment", 6, {5: prose})
        self.assertEqual(required[0]["mode"], "prose")
        self.assertEqual(required[0]["ids"], [])
        self.assertIsNone(chapter6_issue("第六章按前文说明。", required))

    def test_chapter5_unknown_scenario_is_blocked(self):
        stage4 = """表4.3-1 情景—污染物—扩散途径—受体—防控措施—资源对应表〔表题〕

| 情景编号 | 主要污染物 | 扩散途径 | 主要受体 |
| --- | --- | --- | --- |
| S1 | 丙烯酸乳液 | 地面漫流 | 东支流 |
| S5 | 烟尘 | 大气扩散 | 汪家村 |
| S6 | 事故废水 | 雨水管网 | 东支流 |
"""
        required = build_required_tables("risk_assessment", 5, {4: stage4})
        self.assertEqual(required[0]["ids"], ["S1", "S5", "S6"])
        stage5 = """表5.2-1 环境风险防控与应急措施差距分析表〔表题〕

| 序号 | 评估事项 | 现有能力 | 对应情景 | 差距 |
| --- | --- | --- | --- | --- |
| 1 | 截流 | 无 | S1、S5 | 差距 |
| 2 | 排水 | 无 | S9 | 差距 |
"""
        issue = chapter5_issue(stage5, required)
        self.assertIn("S9", issue)

    def test_build_query_injects_required_table(self):
        stage = get_stage(6, "risk_assessment")
        options = GenerationOptions(agent_id="agent", report_title="报告")
        options.required_tables = self.required()
        query = build_query(stage, "本阶段要求", options)
        self.assertIn("【必须逐项承接的前序表格】", query)
        self.assertIn("| Z12 |", query)
        self.assertIn("必须承接的编号：", query)
        self.assertIn("【第六章承接边界】", query)

    def test_export_strips_bold_headers_and_uses_smaller_wide_table_font(self):
        rows = [["**项目编号**", "**具体措施**", "**分期安排**"]]
        xml = export_table(rows)
        self.assertNotIn("**", xml)
        self.assertIn("项目编号", xml)

        wide = [["项目编号", "问题或目标", "具体措施", "分期安排", "完成时限",
                 "责任部门或岗位", "资源保障", "验收要求"]]
        wide.append([f"Z{i}" for i in range(1, 9)])
        xml = export_table(wide)
        self.assertIn('<w:sz w:val="18"/>', xml)
        self.assertNotIn('<w:sz w:val="21"/>', xml)

    def test_extract_ids_ignores_summary_rows(self):
        rows = [["编号", "内容"], ["Z1", "甲"], ["合计", "—"], ["Z2", "乙"]]
        self.assertEqual(extract_ids(rows), ["Z1", "Z2"])


if __name__ == "__main__":
    unittest.main()
