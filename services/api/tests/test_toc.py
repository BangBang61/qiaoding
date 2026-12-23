"""Word COM TOC update: cache and graceful fallback."""
import io
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import mock

from lxml import etree

from app.exports import toc

_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'


def _package(settings: str | None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('word/document.xml', f'<w:document xmlns:w="{_W}"/>')
        if settings is not None:
            archive.writestr('word/settings.xml', settings)
    return buffer.getvalue()


def _settings(package: bytes):
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        return etree.fromstring(archive.read('word/settings.xml'))


class TocUpdateTests(unittest.TestCase):
    def test_disabled_returns_none(self):
        with mock.patch.object(toc, 'enabled', return_value=False):
            self.assertIsNone(toc.update_toc(b'content'))

    def test_updates_once_then_hits_cache(self):
        def fake_run(args, **kwargs):
            target = Path(args[args.index('-Path') + 1])
            target.write_bytes(b'updated-docx')
            return SimpleNamespace(returncode=0, stderr=b'')

        with TemporaryDirectory() as tmp, \
                mock.patch.object(toc, 'enabled', return_value=True), \
                mock.patch.object(toc.subprocess, 'run', side_effect=fake_run) as run:
            root = Path(tmp)
            first = toc.update_toc(b'original', root=root)
            self.assertEqual(first, b'updated-docx')
            self.assertEqual(run.call_count, 1)
            second = toc.update_toc(b'original', root=root)
            self.assertEqual(second, b'updated-docx')
            self.assertEqual(run.call_count, 1)

    def test_subprocess_failure_keeps_original(self):
        with TemporaryDirectory() as tmp, \
                mock.patch.object(toc, 'enabled', return_value=True), \
                mock.patch.object(toc.subprocess, 'run',
                                  return_value=SimpleNamespace(returncode=1, stderr=b'boom')):
            self.assertIsNone(toc.update_toc(b'original', root=Path(tmp)))

    def test_marks_update_fields_in_schema_order(self):
        content = _package(
            f'<w:settings xmlns:w="{_W}"><w:zoom w:percent="100"/>'
            '<w:hdrShapeDefaults/><w:compat/></w:settings>')
        marked = toc.mark_update_fields(content)
        root = _settings(marked)
        self.assertEqual(
            [etree.QName(child).localname for child in root],
            ['zoom', 'updateFields', 'hdrShapeDefaults', 'compat'])
        self.assertEqual(root.find(f'{{{_W}}}updateFields').get(f'{{{_W}}}val'), 'true')
        with zipfile.ZipFile(io.BytesIO(marked)) as archive:
            self.assertIn('word/document.xml', archive.namelist())

    def test_existing_update_fields_is_kept(self):
        content = _package(
            f'<w:settings xmlns:w="{_W}"><w:updateFields w:val="true"/></w:settings>')
        self.assertIs(toc.mark_update_fields(content), content)

    def test_false_update_fields_is_enabled(self):
        content = _package(
            f'<w:settings xmlns:w="{_W}"><w:updateFields w:val="false"/></w:settings>')
        root = _settings(toc.mark_update_fields(content))
        self.assertEqual(root.find(f'{{{_W}}}updateFields').get(f'{{{_W}}}val'), 'true')

    def test_package_without_settings_is_unchanged(self):
        content = _package(None)
        self.assertIs(toc.mark_update_fields(content), content)

    def test_cache_invalidates_when_content_changes(self):
        outputs = [b'one', b'two']

        def fake_run(args, **kwargs):
            target = Path(args[args.index('-Path') + 1])
            target.write_bytes(outputs.pop(0))
            return SimpleNamespace(returncode=0, stderr=b'')

        with TemporaryDirectory() as tmp, \
                mock.patch.object(toc, 'enabled', return_value=True), \
                mock.patch.object(toc.subprocess, 'run', side_effect=fake_run):
            root = Path(tmp)
            self.assertEqual(toc.update_toc(b'a', root=root), b'one')
            self.assertEqual(toc.update_toc(b'b', root=root), b'two')


if __name__ == '__main__':
    unittest.main()
