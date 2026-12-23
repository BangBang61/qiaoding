"""章/表引用清理：前向引用改写与重复章引用收敛。"""
import unittest

from app.generation.references import (
    collapse_repeated_chapter_references,
    limit_forward_references,
)


class LimitForwardReferencesTest(unittest.TestCase):
    def test_later_table_reference_becomes_chapter_pointer(self):
        text = '〔章标题〕3 风险评价\n见表8.1-2。\n'
        self.assertIn('见第8章。', limit_forward_references(text))

    def test_same_chapter_reference_is_kept(self):
        text = '〔章标题〕3 风险评价\n见表3.1-1。\n'
        self.assertIn('见表3.1-1。', limit_forward_references(text))


class CollapseRepeatedChapterReferencesTest(unittest.TestCase):
    def test_adjacent_repeated_reference_is_collapsed(self):
        self.assertEqual(collapse_repeated_chapter_references('见第8章、第8章。'), '见第8章。')
        self.assertEqual(collapse_repeated_chapter_references('见第8章和第8章。'), '见第8章。')
        self.assertEqual(collapse_repeated_chapter_references('见第8章第8章。'), '见第8章。')
        self.assertEqual(collapse_repeated_chapter_references('见第8章、第8章和第8章。'), '见第8章。')

    def test_chinese_numerals_and_spacing(self):
        self.assertEqual(collapse_repeated_chapter_references('见第八章、第八章。'), '见第八章。')
        self.assertEqual(collapse_repeated_chapter_references('见第 8 章、第 8 章。'), '见第 8 章。')

    def test_different_or_non_adjacent_chapters_are_unchanged(self):
        text = '见第8章、第9章；另见第8章。'
        self.assertEqual(collapse_repeated_chapter_references(text), text)
        self.assertEqual(collapse_repeated_chapter_references('见第8章和第9章第9章。'),
                         '见第8章和第9章。')

    def test_lines_are_preserved(self):
        text = '见第8章、第8章。\n\n见第9章、第9章。'
        self.assertEqual(collapse_repeated_chapter_references(text),
                         '见第8章。\n\n见第9章。')


if __name__ == '__main__':
    unittest.main()
