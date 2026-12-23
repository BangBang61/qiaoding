import unittest

from app.generation.risk_contract import chapter4_issue


def chapter(token='【标准表：B-G3】', *, extra=''):
    return ('〔章标题〕4 突发环境事件及其后果分析\n'
            '### 4.2 突发环境事件情景源强分析\n'
            '#### 4.2.3 事故废水源强分析〔小节标题〕\n'
            + token + '\n' + extra)


class Chapter4AccidentWaterContractTests(unittest.TestCase):
    def test_new_chapter_requires_the_accident_water_formula_block(self):
        issue = chapter4_issue(chapter(), require_standard=True)
        self.assertIsNone(issue)

    def test_legacy_chapter_without_the_token_still_exports(self):
        self.assertIsNone(chapter4_issue('4.2.3 事故废水源强分析\n定性说明。',
                                         require_standard=False))

    def test_missing_reference_only_wrong_section_and_duplicate_are_rejected(self):
        cases = (
            chapter('', extra='缺参说明。'),
            chapter('【标准表引用：B-G3】'),
            chapter('【标准表：B-G3】',
                    extra='本项目缺少参数，本次不代入计算。\n【标准表：B-G3】'),
            '〔章标题〕4 突发环境事件及其后果分析\n'
            '#### 4.2.2 其他源强〔小节标题〕\n【标准表：B-G3】',
        )
        for text in cases:
            with self.subTest(text=text):
                issue = chapter4_issue(text, require_standard=True)
                self.assertIsNotNone(issue)
                self.assertIn('B-G3', issue)

    def test_handwritten_formula_is_rejected_when_the_block_is_used(self):
        issue = chapter4_issue(
            chapter(extra='V总=(V1+V2+V3)max−V4−V5。'),
            require_standard=True)
        self.assertIn('不得重复手写', issue or '')

    def test_token_must_be_on_its_own_line(self):
        issue = chapter4_issue(
            chapter('说明【标准表：B-G3】'),
            require_standard=True)
        self.assertIn('独占一行', issue or '')


if __name__ == '__main__':
    unittest.main()
