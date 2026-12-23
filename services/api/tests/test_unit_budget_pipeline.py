"""build_facts wires the water-filling quotas without reordering documents."""
import hashlib
import tempfile
import unittest
from pathlib import Path

from app.enterprise_facts.model import make_model_units
from app.enterprise_facts.pipeline import allocate_unit_quotas, build_facts
from app.enterprise_facts.schemas import DocumentBinding, Subject, TaskConfig
from app.reference_library.schemas import Block, ParsedReport


class FakeModel:
    def __init__(self):
        self.binds = 0
        self.calls = 0

    def bind(self, **kwargs):
        self.binds += 1
        return self

    def invoke(self, messages):
        self.calls += 1
        return type("R", (), {"content": '{"candidates": [], "empty_reason": "无相关内容"}'})()


class UnitBudgetPipelineTest(unittest.TestCase):
    def _batch(self, root: Path, lengths):
        subject = Subject(subject_id="S1", name="测试企业有限公司")
        documents, reports = [], {}
        for index, length in enumerate(lengths):
            name = f"doc{index}.docx"
            content = f"batch-{index}-{length}".encode()
            (root / name).write_bytes(content)
            digest = hashlib.sha256(content).hexdigest()
            documents.append(DocumentBinding(
                path=name, document_role="target_material", subject_id="S1",
                material_as_of=None, version="test", sha256=digest))
            text = ("本企业基本情况说明，车间与设备运行正常。" * (length // 20 + 1))[:length]
            reports[name] = ParsedReport(document_id=digest, filename=name, blocks=[
                Block(block_id=f"b{index}", order=1, kind="paragraph", text=text)])
        task = TaskConfig(task_id="t1", target_subject_id="S1", report_as_of=None,
                          subjects=[subject], documents=documents)
        return task, reports

    def _build(self, lengths, budget):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        task, reports = self._batch(root, lengths)
        counts = [len(make_model_units(reports[doc.path])[0]) for doc in task.documents]
        model = FakeModel()
        facts, _ = build_facts(task, root, model=model, max_model_units=budget,
                               unit_ceiling=budget, auto_scale_units=False,
                               preparsed_reports=reports)
        return counts, facts, model

    def test_large_first_document_keeps_its_water_level(self):
        counts, facts, model = self._build([50000, 200, 200, 200, 200], 8)
        expected = allocate_unit_quotas(counts, 8)
        self.assertEqual([d["model_quota_units"] for d in facts.documents], expected)
        self.assertGreater(expected[0], 0)          # the large first file is not starved
        self.assertEqual([d["filename"] for d in facts.documents],
                         [f"doc{i}.docx" for i in range(5)])
        self.assertLessEqual(sum(expected), 8)
        self.assertEqual(model.calls, sum(expected))
        self.assertEqual(model.binds, sum(1 for quota in expected if quota > 0))

    def test_zero_budget_never_calls_the_model(self):
        counts, facts, model = self._build([50000, 200, 200], 0)
        self.assertEqual([d["model_quota_units"] for d in facts.documents], [0, 0, 0])
        self.assertEqual(model.calls, 0)
        self.assertEqual(model.binds, 0)
        self.assertEqual(facts.run["model_budget"]["requested_units"], 0)
        self.assertEqual(facts.run["model_budget"]["limited_units"], sum(counts))

    def test_rules_only_path_still_processes_every_document(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        task, reports = self._batch(root, [200, 200])
        facts, parsed = build_facts(task, root, model=None, max_model_units=None,
                                    preparsed_reports=reports)
        self.assertEqual([d["status"] for d in facts.documents], ["processed", "processed"])
        self.assertEqual([d["model_units"] for d in facts.documents], [0, 0])
        self.assertEqual(facts.run["mode"], "rules_only")
        self.assertEqual(facts.run["model_budget"]["max_units"], None)
        self.assertEqual(len(parsed), 2)


if __name__ == '__main__':
    unittest.main()
