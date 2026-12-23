import copy
import unittest
from unittest.mock import patch

from app.standard_blocks.registry import load_manifest, load_registry, validate_registry


class StandardRegistryTests(unittest.TestCase):
    def setUp(self):
        self.blocks = load_registry()

    def test_complete_registry_and_manifest(self):
        self.assertEqual(set(self.blocks),
                         {f"B-T{i}" for i in range(1, 8)}
                         | {"B-G1", "B-G2", "B-G3"})
        self.assertEqual(validate_registry(self.blocks), [])
        sections = {s["code"]: s for s in load_manifest()["sections"]}
        self.assertEqual(len(sections), 11)
        self.assertEqual(sections["7.2.2"]["blocks"], ["B-T1", "B-T6", "B-T3"])
        self.assertEqual(sections["7.1.2"]["path"], "q>=1")
        self.assertEqual(sections["7.1.1"]["path"], "always")

    def test_official_provenance_and_blank_company_columns(self):
        for block in self.blocks.values():
            source = block["source"]
            self.assertEqual(len(source["sha256"]), 64)
            if source.get("kind") == "internal_reference":
                self.assertTrue(source.get("reference"))
                continue
            self.assertIn("mee.gov.cn", source["url"])
            self.assertTrue(source["pdf_pages"])
        for block_id in ("B-T1", "B-T2", "B-T6"):
            block = self.blocks[block_id]
            self.assertEqual(block["fill_map"], {"企业情况": "risk_scores.basis", "企业得分": "risk_scores.score"})
            columns = block["fill_column_indices"]
            for row in block["table"]["rows"][block["header_rows"]:]:
                for cell in row["cells"]:
                    if cell["grid_column"] in columns:
                        self.assertEqual(cell["text"], "")
            self.assertEqual(block["fill_policy"]["missing_value"], "未评价")

    def test_full_official_rows_and_scoring_caps(self):
        self.assertEqual([self.blocks[b]["scoring"]["cap"] for b in ("B-T1", "B-T2", "B-T6")], [30, 70, 70])
        self.assertEqual(len(self.blocks["B-T2"]["table"]["rows"]), 9)
        self.assertEqual(len(self.blocks["B-T6"]["table"]["rows"]), 21)
        water = self.blocks["B-T6"]["table"]["rows"]
        self.assertIn("事故排水收集措施不符合", water[4]["cells"][1]["text"])
        self.assertEqual(water[11]["cells"][1]["text"], "无生产废水产生或外排")
        for bid, terms in {
            "B-T4": ("5公里", "500米", "军事禁区", "科研单位", "1000人以下"),
            "B-T7": ("10公里", "24小时", "跨国界", "跨省界", "溶岩", "泄洪区", "泥石流", "基本草原", "边界为准"),
        }.items():
            text = "".join(c["text"] for r in self.blocks[bid]["table"]["rows"] for c in r["cells"])
            for term in terms:
                self.assertIn(term, text)
            for tier in ("E1", "E2", "E3"):
                self.assertIn(tier, text)

    def test_matrix_has_two_headers_and_all_36_official_results(self):
        block = self.blocks["B-T5"]
        self.assertEqual(block["header_rows"], 2)
        self.assertEqual(block["cols"], 6)
        self.assertEqual(block["table"]["rows"][0]["cells"][2]["colspan"], 4)
        results = [[c["text"] for c in r["cells"] if c["grid_column"] >= 2] for r in block["table"]["rows"][2:]]
        self.assertEqual(results, [
            ["较大", "较大", "重大", "重大"], ["较大", "重大", "重大", "重大"], ["重大"] * 4,
            ["一般", "较大", "较大", "重大"], ["较大", "较大", "重大", "重大"], ["较大", "重大", "重大", "重大"],
            ["一般", "一般", "较大", "较大"], ["一般", "较大", "较大", "重大"], ["较大", "较大", "重大", "重大"],
        ])

    def test_shared_placement_and_formula_normalization(self):
        self.assertEqual(self.blocks["B-T1"]["placement"]["primary"], "air.m.process")
        self.assertIn("water.m.process", self.blocks["B-T1"]["placement"]["references"])
        self.assertEqual(self.blocks["B-G2"]["kind"], "rule")
        self.assertIsInstance(self.blocks["B-G2"]["content"]["plain"], str)
        self.assertIn("q1/Q1", self.blocks["B-G1"]["content"]["plain"])
        self.assertIn("w1/W1", self.blocks["B-G1"]["source_content"]["plain"])
        accident = self.blocks["B-G3"]
        self.assertEqual(accident["kind"], "formula")
        self.assertEqual(accident["medium"], "water")
        self.assertEqual(accident["slot"], "water.accident.formula")
        self.assertEqual(accident["applies_when"], "always")
        self.assertIn("V总", accident["content"]["plain"])
        self.assertIn("V_2", accident["content"]["sub_formulas"][0]["latex"])
        symbols = {item["symbol"] for item in accident["content"]["variables"]}
        self.assertEqual(symbols, {"V1", "V2", "Q消", "t消", "V3", "V4", "V5"})

    def test_loaded_data_is_independent(self):
        self.blocks["B-T1"]["title"] = "changed"
        self.assertNotEqual(load_registry()["B-T1"]["title"], "changed")

    def assert_invalid(self, mutate, expected):
        blocks = copy.deepcopy(self.blocks)
        mutate(blocks)
        errors = validate_registry(blocks)
        self.assertTrue(any(expected in error for error in errors), errors)

    def test_rejects_missing_id_duplicate_slot_and_invalid_condition(self):
        self.assert_invalid(lambda b: b.pop("B-T7"), "B-T7")
        self.assert_invalid(lambda b: b["B-T2"].update(slot=b["B-T1"]["slot"]), "slot")
        self.assert_invalid(lambda b: b["B-T1"].update(applies_when="maybe"), "applies_when")
        self.assert_invalid(
            lambda b: b["B-G3"]["source"].update(sha256="0" * 64),
            "internal reference")

    def test_rejects_wrong_medium_kind_and_bad_widths(self):
        self.assert_invalid(lambda b: b["B-T6"].update(medium="air"), "medium")
        self.assert_invalid(lambda b: b["B-T6"].update(kind="rule"), "kind")
        self.assert_invalid(lambda b: b["B-T6"].update(col_widths_cm=[1, 2]), "width")

    def test_rejects_incomplete_scoring_row_mapping(self):
        self.assert_invalid(lambda b: b["B-T6"]["fill_rows"][0]["rows"].pop(0), "scoring")

    def test_loader_rejects_duplicate_ids(self):
        data = {"blocks": list(copy.deepcopy(self.blocks).values())}
        data["blocks"].append(copy.deepcopy(data["blocks"][0]))
        with patch("app.standard_blocks.registry._read_json", return_value=data):
            with self.assertRaisesRegex(ValueError, "duplicate block id"):
                load_registry()

    def test_rejects_overlapping_and_out_of_bounds_grid(self):
        self.assert_invalid(lambda b: b["B-T2"]["table"]["rows"][0]["cells"][1].update(grid_column=0), "overlap")
        self.assert_invalid(lambda b: b["B-T2"]["table"]["rows"][0]["cells"][0].update(colspan=8), "bounds")

    def test_rejects_unpaired_vertical_merge(self):
        self.assert_invalid(lambda b: b["B-T2"]["table"]["rows"][0]["cells"][0].update(vertical_merge="continue"), "merge")
        self.assert_invalid(lambda b: b["B-T2"]["table"]["rows"][1]["cells"][0].update(vertical_merge=None), "merge")

    def test_rejects_populated_company_data_and_wrong_caps(self):
        self.assert_invalid(lambda b: b["B-T1"]["table"]["rows"][1]["cells"][3].update(text="某公司"), "blank")
        self.assert_invalid(lambda b: b["B-T6"]["scoring"].update(cap=60), "cap")

    def test_rejects_truncated_conditions_and_matrix_regression(self):
        self.assert_invalid(lambda b: b["B-T7"]["table"]["rows"][2]["cells"][1].update(text="其他"), "source text")
        self.assert_invalid(lambda b: b["B-T5"]["table"]["rows"][4]["cells"][2].update(text="一般"), "matrix")

    def test_loader_validates_before_returning(self):
        data = {"blocks": list(copy.deepcopy(self.blocks).values())}
        data["blocks"][0]["standard_ref"] = ""
        with patch("app.standard_blocks.registry._read_json", return_value=data):
            with self.assertRaisesRegex(ValueError, "standard_ref"):
                load_registry()

    def test_malformed_data_reports_errors_instead_of_crashing(self):
        for malformed in ([], {"B-T1": None}, {"B-T1": {"kind": "table", "table": {"rows": [None]}}}):
            self.assertTrue(validate_registry(malformed))


if __name__ == "__main__":
    unittest.main()
