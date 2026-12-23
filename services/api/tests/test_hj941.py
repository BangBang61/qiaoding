import unittest

from app.calculations.engine import calculate
from app.calculations.hj941 import appendix_a


BASE = {"confirmed_complete": True, "basis": "单元测试"}


def run(kind, **parameters):
    return calculate({"id": kind, "kind": kind, "parameters": parameters})


def row(seq):
    return next(item for item in appendix_a.ROWS if item["seq"] == seq)


class AppendixATests(unittest.TestCase):
    def test_counts_and_sequence(self):
        self.assertEqual(len(appendix_a.ROWS), 392)
        self.assertEqual([item["seq"] for item in appendix_a.ROWS], list(range(1, 393)))
        counts = {}
        for item in appendix_a.ROWS:
            counts[item["part"]] = counts.get(item["part"], 0) + 1
        self.assertEqual(counts, {1: 36, 2: 37, 3: 110, 4: 61, 5: 66, 6: 65, 7: 10, 8: 7})

    def test_lookup_name_alias_and_cas(self):
        self.assertEqual([item["seq"] for item in appendix_a.lookup("75-44-5")], [1])
        self.assertEqual([item["seq"] for item in appendix_a.lookup("氯化氢")], [21])
        self.assertEqual([item["seq"] for item in appendix_a.lookup("盐酸")], [145])
        self.assertEqual([item["seq"] for item in appendix_a.lookup("氯仿")], [151])
        self.assertEqual([item["seq"] for item in appendix_a.lookup("氨")], [28, 180])
        self.assertEqual([item["seq"] for item in appendix_a.lookup("二氯异氰尿酸钠")], [295])

    def test_medium_scope(self):
        self.assertEqual(appendix_a.applicability(row(1), "air"), "yes")     # 光气
        self.assertEqual(appendix_a.applicability(row(1), "water"), "no")
        self.assertEqual(appendix_a.applicability(row(21), "water"), "yes")  # 氯化氢
        self.assertEqual(appendix_a.applicability(row(245), "air"), "no")    # 氰化钠
        self.assertEqual(appendix_a.applicability(row(245), "water"), "yes")
        self.assertEqual(appendix_a.applicability(row(308), "air"), "no")    # 硝酸铵，第五部分
        self.assertEqual(appendix_a.applicability(row(387), "air"), "no")    # 高氨氮废液
        self.assertEqual(appendix_a.applicability(row(392), "air"), "conditional")
        self.assertEqual(appendix_a.applicability(row(392), "water"), "yes")

    def test_threshold_marks(self):
        self.assertEqual(row(244)["threshold_mark"], "*")
        self.assertEqual(row(308)["threshold_mark"], "**")
        self.assertIn("GB 18218", row(244)["threshold_basis"])
        self.assertIn("塞维索", row(308)["threshold_basis"])


class QTests(unittest.TestCase):
    def test_air_sum_and_q0(self):
        result = run("q_hj941", medium="air", substances=[
            {"name": "氯化氢", "mass_t": 1, "basis": "台账"},
            {"name": "光气", "mass_t": 0.1, "basis": "台账"}], **BASE)
        self.assertEqual(result["status"], "computed")
        self.assertAlmostEqual(result["values"]["q"], 0.8)
        self.assertEqual(result["values"]["grade"], "Q0")

    def test_water_scope_keeps_soluble_parts_one_two(self):
        result = run("q_hj941", medium="water", substances=[
            {"name": "甲胺", "mass_t": 5, "basis": "台账"},
            {"name": "光气", "mass_t": 1, "basis": "台账"}], **BASE)
        values = result["values"]
        self.assertEqual([item["seq"] for item in values["contributions"]], [37])
        self.assertEqual(values["excluded"][0]["seq"], 1)
        self.assertAlmostEqual(values["q"], 1.0)
        self.assertEqual(values["grade"], "Q1")

    def test_part_eight_air_requires_volatile(self):
        result = run("q_hj941", medium="air", substances=[
            {"name": "油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",
             "mass_t": 10, "basis": "台账"}], **BASE)
        self.assertEqual(result["status"], "invalid")
        self.assertIn("volatile", result["error"])

    def test_part_eight_air_volatile_false_is_excluded(self):
        result = run("q_hj941", medium="air", substances=[
            {"name": "油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",
             "mass_t": 10, "volatile": False, "basis": "台账"}], **BASE)
        values = result["values"]
        self.assertEqual(values["contributions"], [])
        self.assertEqual(values["excluded"][0]["seq"], 392)
        self.assertEqual(values["q"], 0)

    def test_part_eight_water_waste_liquid_included(self):
        result = run("q_hj941", medium="water", substances=[
            {"name": "NH3-N 浓度≥2000mg/L 的废液", "mass_t": 10, "basis": "台账"}], **BASE)
        self.assertEqual(result["values"]["contributions"][0]["seq"], 387)
        self.assertAlmostEqual(result["values"]["q"], 2.0)

    def test_purity_converts_to_pure_substance(self):
        result = run("q_hj941", medium="water", substances=[
            {"name": "硫酸", "mass_t": 10, "purity": 0.5, "basis": "台账"}], **BASE)
        contribution = result["values"]["contributions"][0]
        self.assertAlmostEqual(contribution["effective_mass_t"], 5.0)
        self.assertAlmostEqual(contribution["contribution"], 0.5)

    def test_duplicate_cas_same_threshold_uses_lowest_seq(self):
        result = run("q_hj941", medium="air", substances=[
            {"cas": "7719-09-7", "mass_t": 10, "basis": "台账"}], **BASE)
        self.assertEqual(result["values"]["contributions"][0]["seq"], 197)
        self.assertTrue(any("同CAS多条目" in warning for warning in result["warnings"]))

    def test_q_boundaries(self):
        for q, grade in ((0.999, "Q0"), (1, "Q1"), (9.999, "Q1"),
                         (10, "Q2"), (99.999, "Q2"), (100, "Q3")):
            with self.subTest(q=q):
                result = run("q_hj941", medium="water", substances=[
                    {"name": "氰化钠", "mass_t": q * 0.25, "basis": "台账"}], **BASE)
                self.assertEqual(result["values"]["grade"], grade)

    def test_empty_inventory_is_not_q0(self):
        result = run("q_hj941", medium="air", substances=[], **BASE)
        self.assertEqual(result["status"], "invalid")


class MScoreTests(unittest.TestCase):
    def test_air_cap_and_full_control(self):
        result = run("m_air", listed_count=2, high_temp_pressure_count=1, obsolete_count=1,
                     gas_monitoring="none", protection_distance_compliant=False,
                     accident_history="major_or_above", **BASE)
        values = result["values"]
        self.assertEqual(values["process_score_raw"], 30)
        self.assertEqual(values["process_score"], 30)
        self.assertEqual(values["control_score"], 70)
        self.assertEqual(values["score"], 100)
        self.assertEqual(values["grade"], "M4")

    def test_air_clean_is_m1(self):
        result = run("m_air", listed_count=0, high_temp_pressure_count=0, obsolete_count=0,
                     gas_monitoring="not_involved", protection_distance_compliant=True,
                     accident_history="none", **BASE)
        self.assertEqual(result["values"]["score"], 0)
        self.assertEqual(result["values"]["grade"], "M1")

    def test_water_all_noncompliant(self):
        result = run("m_water", listed_count=0, high_temp_pressure_count=0, obsolete_count=0,
                     interception_compliant=False, accident_water_collection_compliant=False,
                     clean_wastewater_compliant=False, rainwater_system_compliant=False,
                     production_wastewater_treatment_compliant=False,
                     wastewater_destination="direct_or_unpermitted",
                     hazardous_waste_management_compliant=False,
                     accident_history="major_or_above", **BASE)
        self.assertEqual(result["values"]["control_score"], 70)
        self.assertEqual(result["values"]["score"], 70)
        self.assertEqual(result["values"]["grade"], "M4")

    def test_water_clean_is_m1(self):
        result = run("m_water", listed_count=0, high_temp_pressure_count=0, obsolete_count=0,
                     interception_compliant=True, accident_water_collection_compliant=True,
                     clean_wastewater_compliant=True, rainwater_system_compliant=True,
                     production_wastewater_treatment_compliant=True,
                     wastewater_destination="none", hazardous_waste_management_compliant=True,
                     accident_history="none", **BASE)
        self.assertEqual(result["values"]["score"], 0)
        self.assertEqual(result["values"]["grade"], "M1")

    def test_generic_m_rejects_incomplete_air_set(self):
        # 典型缺陷：只给厂界监控一项就求和 → 25 分、M2，实际缺 2 项。
        result = run("m", medium="air", process_score=0, confirmed_complete=True,
                     indicators=[
                         {"name": "厂界泄漏监控预警系统", "score": 25, "basis": "不具备"}])
        self.assertEqual(result["status"], "missing_parameters")
        self.assertIn("indicators.protection_distance", result["missing_parameters"])
        self.assertIn("indicators.accident_history", result["missing_parameters"])

    def test_generic_m_accepts_complete_air_set(self):
        result = run("m", medium="air", process_score=0, confirmed_complete=True,
                     indicators=[
                         {"name": "厂界泄漏监控预警系统", "score": 25, "basis": "不具备"},
                         {"name": "符合环评及批复防护距离", "score": 0, "basis": "符合"},
                         {"name": "近三年突发大气环境事件", "score": 0, "basis": "未发生"}])
        self.assertEqual(result["status"], "computed")
        self.assertEqual(result["values"]["score"], 25)
        self.assertEqual(result["values"]["grade"], "M2")

    def test_generic_m_rejects_incomplete_water_set(self):
        # 云隧报告的实际形态：水环境只有“废水去向 6 分”就算出 M1。
        result = run("m", medium="water", process_score=0, confirmed_complete=True,
                     indicators=[
                         {"name": "废水去向", "score": 6, "basis": "纳管"}])
        self.assertEqual(result["status"], "missing_parameters")
        for key in ("interception", "accident_water_collection", "clean_wastewater",
                    "rainwater_system", "production_wastewater_treatment",
                    "hazardous_waste_management", "accident_history"):
            self.assertIn(f"indicators.{key}", result["missing_parameters"])


class GradeCheckTests(unittest.TestCase):
    def test_matching_grade_and_expression(self):
        result = run("grade_check", medium="air", q=5, m_score=30, e_grade="E2",
                     declared_grade="较大", declared_expression="较大-大气（Q1-M2-E2）", **BASE)
        values = result["values"]
        self.assertTrue(values["grade_matches"])
        self.assertTrue(values["expression_matches"])
        self.assertEqual(values["issues"], [])
        self.assertEqual(result["status"], "computed")

    def test_mismatch_is_reported(self):
        result = run("grade_check", medium="air", q=5, m_score=30, e_grade="E2",
                     declared_grade="重大", declared_expression="重大-大气（Q1-M2-E2）", **BASE)
        values = result["values"]
        self.assertFalse(values["grade_matches"])
        self.assertFalse(values["expression_matches"])
        self.assertEqual(len(values["issues"]), 2)
        self.assertEqual(result["status"], "needs_review")

    def test_q0_needs_no_m_or_e(self):
        result = run("grade_check", medium="water", q=0.5,
                     declared_grade="一般", declared_expression="一般-水（Q0）", **BASE)
        self.assertTrue(result["values"]["grade_matches"])
        self.assertEqual(result["values"]["expected_expression"], "一般-水（Q0）")

    def test_q_ge_one_requires_m_and_e(self):
        result = run("grade_check", medium="water", q=5,
                     declared_grade="较大", declared_expression="较大-水（Q1-M2-E2）", **BASE)
        self.assertEqual(result["status"], "missing_parameters")
        self.assertIn("m_score", result["missing_parameters"])


class LookupOperationTests(unittest.TestCase):
    def test_lookup_operation(self):
        result = run("substance_lookup", query="氨", **BASE)
        self.assertEqual(result["status"], "computed")
        self.assertEqual([item["seq"] for item in result["values"]["matches"]], [28, 180])

    def test_unknown_substance_is_invalid(self):
        result = run("substance_lookup", query="不存在的物质", **BASE)
        self.assertEqual(result["status"], "invalid")


if __name__ == "__main__":
    unittest.main()
