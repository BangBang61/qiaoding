"""Snapshot reuse carries supplement artifacts forward without re-querying.

``facts_snapshot_run_id`` disables fact/receptor/contact re-supplement, but those
artifacts live in the source run dir (not ``frozen-facts.json``). The new run must
still have ``receptor-lookup.json`` and the contact artifacts so the report keeps the
same receptor/contact data without hitting Fengtu or the contact backend again.
"""
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from app.generation.snapshots import SNAPSHOT_ARTIFACTS, copy_snapshot_artifacts


class CopySnapshotArtifactsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.snapshot = uuid4()
        self.root = self.data_dir / "plans" / "new-run"
        self.root.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def _seed(self, names):
        source = self.data_dir / "plans" / str(self.snapshot)
        source.mkdir(parents=True, exist_ok=True)
        for name in names:
            (source / name).write_text(f"content-{name}", encoding="utf-8")
        return source

    def test_copies_existing_artifacts_and_skips_missing(self):
        self._seed(SNAPSHOT_ARTIFACTS[:2])  # 只放前两个，其余缺失
        copied = copy_snapshot_artifacts(self.data_dir, self.snapshot, self.root)
        self.assertEqual(sorted(copied), sorted(SNAPSHOT_ARTIFACTS[:2]))
        for name in SNAPSHOT_ARTIFACTS[:2]:
            self.assertEqual((self.root / name).read_text(encoding="utf-8"), f"content-{name}")
        for name in SNAPSHOT_ARTIFACTS[2:]:
            self.assertFalse((self.root / name).exists())

    def test_does_not_overwrite_existing_target(self):
        self._seed(SNAPSHOT_ARTIFACTS)
        (self.root / SNAPSHOT_ARTIFACTS[0]).write_text("already-here", encoding="utf-8")
        copied = copy_snapshot_artifacts(self.data_dir, self.snapshot, self.root)
        self.assertNotIn(SNAPSHOT_ARTIFACTS[0], copied)
        self.assertEqual((self.root / SNAPSHOT_ARTIFACTS[0]).read_text(encoding="utf-8"),
                         "already-here")

    def test_empty_source_run_returns_nothing(self):
        copied = copy_snapshot_artifacts(self.data_dir, self.snapshot, self.root)
        self.assertEqual(copied, [])


if __name__ == "__main__":
    unittest.main()
