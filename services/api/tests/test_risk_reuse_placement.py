"""风险评估的复用表放置：可复用源表统一归入第三章，只 verbatim 进正文。"""
import unittest

from app.reuse.placement import resolve_risk_placements
from app.reuse.service import select_for_stage


def _table(item_id, decision, title, **extra):
    item = {
        "item_id": item_id, "item_type": "table", "decision": decision,
        "confidence": "high", "title": title, "caption": "",
        "rows": 3, "cols": 4,
        "primary_stage": None, "candidate_stages": [], "required_in": [],
    }
    item.update(extra)
    return item


class RiskReusePlacementTest(unittest.TestCase):
    def test_resolve_risk_placements_assigns_stage_three(self):
        catalog = {"items": [
            _table("t1", "verbatim", "产品方案及产能表"),
            _table("t2", "partial", "原辅材料一览表"),
            _table("t3", "regenerate", "区域环境质量现状及评价标准"),
            {"item_id": "i1", "item_type": "image", "decision": "verbatim", "title": "平面图"},
        ]}
        resolve_risk_placements(catalog)
        by_id = {i["item_id"]: i for i in catalog["items"]}
        for tid in ("t1", "t2"):
            self.assertEqual(by_id[tid]["primary_stage"], 3)
            self.assertEqual(by_id[tid]["placement_source"], "risk_rule")
            self.assertEqual(by_id[tid]["placement_status"], "resolved")
        self.assertIsNone(by_id["t3"]["primary_stage"])
        self.assertNotIn("primary_stage", by_id["i1"])

    def test_select_risk_stage_three_returns_verbatim_owner(self):
        catalog = {"items": [
            _table("t1", "verbatim", "产品方案及产能表"),
            _table("t2", "partial", "原辅材料一览表"),
        ]}
        resolve_risk_placements(catalog)
        items = select_for_stage(catalog, 3, document_type="risk_assessment")
        self.assertEqual({i["title"] for i in items}, {"产品方案及产能表"})  # partial 不进正文
        self.assertTrue(all(i["role"] == "owner" for i in items))

    def test_select_risk_other_stage_is_empty(self):
        catalog = {"items": [_table("t1", "verbatim", "产品方案及产能表")]}
        resolve_risk_placements(catalog)
        self.assertEqual(select_for_stage(catalog, 4, document_type="risk_assessment"), [])

    def test_plan_owner_stage_unchanged(self):
        catalog = {"items": [_table("t1", "verbatim", "应急物资台账", primary_stage=8)]}
        items = select_for_stage(catalog, 8)  # 默认 emergency_plan
        self.assertEqual([i["title"] for i in items], ["应急物资台账"])


if __name__ == "__main__":
    unittest.main()
