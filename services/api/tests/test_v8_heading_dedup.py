"""V8 渲染：连续重复的结构标题只保留一次。"""
import unittest

from app.exports.v8 import RISK_PROFILE, _build_body_inner


def build(markdown: str) -> str:
    return _build_body_inner(markdown.splitlines(), RISK_PROFILE)


class HeadingDedupTests(unittest.TestCase):
    def test_consecutive_duplicate_chapter_heading_is_removed(self):
        xml = build('〔章标题〕3 资料准备与环境风险识别\n\n〔章标题〕3 资料准备与环境风险识别\n\n正文')
        self.assertEqual(xml.count('3 资料准备与环境风险识别'), 1)

    def test_duplicate_section_heading_is_removed(self):
        xml = build('〔节标题〕5.2 现有措施差距\n\n〔节标题〕5.2 现有措施差距\n\n正文')
        self.assertEqual(xml.count('5.2 现有措施差距'), 1)

    def test_same_heading_after_body_text_is_kept(self):
        xml = build('〔章标题〕3 资料准备\n\n正文\n\n〔章标题〕3 资料准备')
        self.assertEqual(xml.count('3 资料准备'), 2)

    def test_table_between_headings_breaks_dedup(self):
        xml = build('〔节标题〕3.1 企业基本信息\n\n| 项目 | 内容 |\n| --- | --- |\n| 名称 | 测试 |\n\n'
                    '〔节标题〕3.1 企业基本信息')
        self.assertEqual(xml.count('3.1 企业基本信息'), 2)


if __name__ == '__main__':
    unittest.main()
