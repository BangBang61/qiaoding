import unittest

from app.generation.risk_contract import chapter7_issue


class StandardChapter7ContractTests(unittest.TestCase):
    conclusion = {'computed': {'grade': '较大', 'scope': 'enterprise'}}

    @staticmethod
    def entry(kind, medium, **values):
        return {'kind': kind, 'medium': medium,
                'result': {'status': 'computed', 'values': values}}

    def entries(self):
        return {
            'qa': self.entry('q_hj941', 'air', q=30, grade='Q2'),
            'ma': self.entry('m_air', 'air', score=25, grade='M2'),
            'ea': self.entry('e_air', 'air', grade='E2'),
            'qw': self.entry('q', 'water', q=0.1, grade='Q0'),
        }

    def chapter(self):
        return (
            '7.1.1 Q计算\n【标准表：B-G1】\n【标准表：B-G2】\nQ=30，本次为Q2。\n'
            '7.1.2 M评分\n【标准表：B-T1】\n【标准表：B-T2】\n【标准表：B-T3】\n'
            '根据企业工艺和防控调查，M=25，本次为M2。\n'
            '7.1.3 环境受体敏感程度\n【标准表：B-T4】\n周边居民人口为800人，本次为E2。\n'
            '7.1.4 风险等级\n【标准表：B-T5】\n'
            '7.2.1 Q计算\n【标准表引用：B-G1】\n【标准表引用：B-G2】\nQ=0.1，本次为Q0。\n'
            '7.2.4 风险等级\n一般-水（Q0）。\n'
            '7.3 企业等级\n本次企业风险等级为较大。')

    def check(self, text=None, entries=None, conclusion=None):
        return chapter7_issue(text if text is not None else self.chapter(),
                              conclusion if conclusion is not None else self.conclusion,
                              entries if entries is not None else self.entries())

    def test_standard_m_criteria_replace_markdown_completeness(self):
        self.assertIsNone(self.check())

    def test_enterprise_score_label_is_checked_against_the_ledger(self):
        text = self.chapter().replace('M=25', '企业得分99分')
        self.assertIn('M分值与计算台账不一致', self.check(text) or '')

    def test_new_chapter_requires_standard_tokens(self):
        legacy = ('〔节标题〕7.3 企业等级\n'
                  'Q=∑(q/Q)，Q=30。企业风险等级为较大。')
        self.assertIsNone(chapter7_issue(legacy, self.conclusion, {}))
        self.assertIn('标准表占位', chapter7_issue(
            legacy, self.conclusion, {}, require_standard=True) or '')

    def test_formula_token_supplies_q_formula_display(self):
        entries = {'qa': self.entry('q', 'air', q=0.2, grade='Q0')}
        text = ('7.1.1 Q计算\n【标准表：B-G1】\n【标准表：B-G2】\n'
                '本次为Q0。\n7.3 企业等级\n本次企业风险等级为较大。')
        self.assertIsNone(self.check(text, entries))

    def test_missing_m_block_is_rejected(self):
        for block in ('B-T1', 'B-T2', 'B-T3'):
            with self.subTest(block=block):
                self.assertIn(block, self.check(self.chapter().replace(f'【标准表：{block}】', '')) or '')

    def test_missing_e_matrix_and_q_blocks_are_rejected(self):
        for block in ('B-G2', 'B-T4', 'B-T5'):
            with self.subTest(block=block):
                text = self.chapter().replace(f'【标准表：{block}】', '')
                text = text.replace(f'【标准表引用：{block}】', '')
                self.assertIn(block, self.check(text) or '')

    def test_dangling_reference_is_rejected(self):
        text = self.chapter().replace('【标准表：B-T1】', '【标准表引用：B-T1】')
        self.assertIn('主表', self.check(text) or '')

    def test_q_blocks_written_only_as_references_are_rejected(self):
        text = self.chapter().replace(
            '【标准表：B-G1】\n【标准表：B-G2】',
            '【标准表引用：B-G1】\n【标准表引用：B-G2】')
        issue = self.check(text) or ''
        self.assertIn('B-G1', issue)
        self.assertIn('主块', issue)
        self.assertIn('【标准表：', issue)
        self.assertIn('【标准表引用：', issue)

    def test_water_only_chapter_accepts_q_primary_in_water_subsection(self):
        text = ('7.2.1 Q计算\n【标准表：B-G1】\n【标准表：B-G2】\nQ=0.1，本次为Q0。\n'
                '7.3 企业等级\n本次企业风险等级为较大。')
        entries = {'qw': self.entry('q', 'water', q=0.1, grade='Q0')}
        self.assertIsNone(self.check(text, entries))

    def test_cross_medium_tokens_are_rejected(self):
        text = self.chapter().replace('【标准表：B-T2】', '【标准表：B-T6】')
        self.assertIn('介质', self.check(text) or '')

    def test_q0_cannot_have_m_e_or_matrix_tokens(self):
        for block in ('B-T1', 'B-T3', 'B-T5', 'B-T6', 'B-T7'):
            with self.subTest(block=block):
                text = self.chapter().replace('7.2.4 风险等级',
                    f'【标准表：{block}】\n7.2.4 风险等级')
                self.assertIn('Q0', self.check(text) or '')

    def test_shared_water_references_resolve_and_t3_is_allowed(self):
        entries = self.entries()
        entries.update(qw=self.entry('q', 'water', q=30, grade='Q2'),
                       mw=self.entry('m_water', 'water', score=6, grade='M1'),
                       ew=self.entry('e_water', 'water', grade='E2'))
        water = ('7.2.2 M评分\n【标准表引用：B-T1】\n【标准表：B-T6】\n'
                 '【标准表引用：B-T3】\n根据企业调查，M=6，本次为M1。\n'
                 '7.2.3 环境受体敏感程度\n【标准表：B-T7】\n下游受体为饮用水源，本次为E2。\n'
                 '7.2.4 风险等级\n【标准表引用：B-T5】')
        text = self.chapter().replace('Q=0.1，本次为Q0。', 'Q=30，本次为Q2。')
        text = text.replace('7.2.4 风险等级', water).replace('一般-水（Q0）。', '')
        self.assertIsNone(self.check(text, entries))

    def test_tokens_do_not_supply_enterprise_m_or_e_process(self):
        cases = (
            ('根据企业工艺和防控调查，M=25，本次为M2。', 'M评分过程'),
            ('周边居民人口为800人，本次为E2。', 'E受体'),
        )
        for sentence, label in cases:
            with self.subTest(label=label):
                self.assertIn(label, self.check(self.chapter().replace(sentence, '')) or '')

    def test_m_score_must_match_the_ledger(self):
        for assertion in ('M=6', 'M值为6', 'M评分为6分', '企业M=6',
                          'M分值为6', 'M总分6', 'M得分：6'):
            with self.subTest(assertion=assertion):
                self.assertIn('台账', self.check(self.chapter().replace('M=25', assertion)) or '')

    def test_authoritative_q0_skips_m_and_e_only_for_that_medium(self):
        entries = self.entries()
        entries.update(mw=self.entry('m_water', 'water', score=6, grade='M1'),
                       ew=self.entry('e_water', 'water', grade='E2'))
        self.assertIsNone(self.check(entries=entries))
        self.assertIn('M评分过程', self.check(
            self.chapter().replace('根据企业工艺和防控调查，M=25，本次为M2。', ''), entries) or '')

    def test_source_or_text_q0_does_not_skip_m(self):
        entries = {'m': self.entry('m_air', 'air', score=25, grade='M2')}
        text = '7.1.1 Q计算\nQ=0.1。\n7.3 企业等级\n本次企业风险等级为较大。'
        self.assertIn('M评分小节', self.check(text, entries,
            dict(self.conclusion, source_q={'value': 0.1})) or '')

    def test_blocked_m_tokens_do_not_permit_an_asserted_value(self):
        entries = self.entries()
        del entries['ma']
        conclusion = dict(self.conclusion, m_blocked={'air': ['distance']})
        pending = self.chapter().replace('根据企业工艺和防控调查，M=25，本次为M2。',
                                         'M缺少企业事实，待补充。')
        self.assertIsNone(self.check(pending, entries, conclusion))
        for assertion in ('M=25', 'M值为25', 'M评分为25分'):
            with self.subTest(assertion=assertion):
                self.assertIn('不得给出M分值', self.check(
                    pending.replace('M缺少企业事实，待补充。',
                                    'M缺少企业事实，待补充。' + assertion + '。'), entries, conclusion) or '')

    def test_unusable_or_conflicting_q0_cannot_bypass_m(self):
        text = '7.1.1 Q计算\nQ=0.1。\n7.3 企业等级\n本次企业风险等级为较大。'
        for change in ('status', 'blocked', 'conflicting', 'inconsistent', 'not_applicable'):
            with self.subTest(change=change):
                entries = {'q': self.entry('q', 'air', q=0.1, grade='Q0'),
                           'm': self.entry('m_air', 'air', score=25, grade='M2')}
                if change == 'status':
                    entries['q']['result']['status'] = 'missing_parameters'
                elif change == 'blocked':
                    entries['q']['blocked_inputs'] = {'mass_t': 'missing'}
                elif change == 'conflicting':
                    entries['other'] = self.entry('q', 'air', q=30, grade='Q2')
                elif change == 'inconsistent':
                    entries['q']['result']['values']['q'] = 30
                else:
                    entries['q']['applicability'] = 'not_applicable'
                self.assertIn('M评分小节', self.check(text, entries) or '')

    def test_historical_m_value_does_not_override_current_ledger(self):
        text = self.chapter().replace('根据企业工艺和防控调查，M=25',
                                     '原报告记载 M=6。根据企业工艺和防控调查，M=25')
        self.assertIsNone(self.check(text))

    def test_normative_m_value_is_not_an_enterprise_assertion(self):
        text = self.chapter().replace('根据企业工艺和防控调查，M=25',
            '标准分档包括 M=0。根据企业工艺和防控调查，M=25')
        self.assertIsNone(self.check(text))

    def test_arithmetic_m_expression_uses_the_final_value(self):
        text = self.chapter().replace('M=25', 'M=0+25=25')
        self.assertIsNone(self.check(text))
        mismatched = self.chapter().replace('M=25', 'M=0+25=6')
        self.assertIn('M分值与计算台账不一致', self.check(mismatched) or '')

    def test_new_chapter_rejects_handwritten_chapter_table_numbers(self):
        text = self.chapter().replace(
            'Q=30，本次为Q2。',
            '表7.1-1 Q计算表〔表题〕\nQ=30，本次为Q2。')
        self.assertIn('不得手写固定表号', chapter7_issue(
            text, self.conclusion, self.entries(), require_standard=True) or '')
        # Legacy chapters keep their saved numbering.
        self.assertIsNone(self.check(text))

    def test_cross_chapter_table_reference_is_still_allowed(self):
        text = self.chapter().replace(
            'Q=30，本次为Q2。', '受体分布见表3.2-1。\nQ=30，本次为Q2。')
        self.assertIsNone(chapter7_issue(
            text, self.conclusion, self.entries(), require_standard=True))

    def test_new_chapter_rejects_caption_on_a_reference(self):
        text = self.chapter().replace(
            '7.2.1 Q计算\n【标准表引用：B-G1】',
            '7.2.1 Q计算\n表X-Y Q公式〔表题〕\n【标准表引用：B-G1】')
        self.assertIn('不得另写表题', chapter7_issue(
            text, self.conclusion, self.entries(), require_standard=True) or '')

    def _single_medium_chapter(self, active, declaration):
        sections = {}
        for medium, prefix, label in (('air', '7.1', '大气'), ('water', '7.2', '水')):
            sections[medium] = f'{prefix} {label}环境分级\n'
            if medium == active:
                sections[medium] += (f'{prefix}.1 Q计算\n【标准表：B-G1】\n'
                                     '【标准表：B-G2】\nQ=0.1，本次为Q0。\n')
            else:
                sections[medium] += declaration + '\n'
        return (sections['air'] + sections['water']
                + '7.3 企业等级\n按现有介质评价，本次企业风险等级为较大。')

    def test_single_medium_explicit_non_involvement_omits_other_blocks(self):
        for active, absent, label in (('air', 'water', '水'), ('water', 'air', '大气')):
            for declaration in ('不涉及。', f'本次不涉及{label}环境风险。'):
                with self.subTest(active=active, declaration=declaration):
                    text = self._single_medium_chapter(active, declaration)
                    entries = {'q': self.entry('q', active, q=0.1, grade='Q0')}
                    self.assertIsNone(self.check(text, entries))

    def test_non_involvement_does_not_override_active_ledger_or_tokens(self):
        for active, absent, prefix in (('air', 'water', '7.2.1'), ('water', 'air', '7.1.1')):
            with self.subTest(active=active):
                text = self._single_medium_chapter(active, '不涉及。')
                entries = {'q': self.entry('q', active, q=0.1, grade='Q0')}
                for kind in ('q', 'm', 'e_' + absent):
                    entries['other'] = self.entry(kind, absent, q=0.1, grade='Q0')
                    self.assertIn(prefix, self.check(text, entries) or '')
                del entries['other']
                text = text.replace('不涉及。', '不涉及。\n【标准表引用：B-G1】')
                self.assertIn(prefix, self.check(text, entries) or '')

    def test_non_involved_medium_ignores_explicitly_inapplicable_entries(self):
        for active, absent in (('air', 'water'), ('water', 'air')):
            with self.subTest(active=active):
                entries = {'q': self.entry('q', active, q=0.1, grade='Q0')}
                for kind in ('q', 'm', 'e_' + absent):
                    entries[kind + '_absent'] = dict(
                        self.entry(kind, absent, score=25, grade='M2'),
                        applicability='not_applicable')
                self.assertIsNone(self.check(
                    self._single_medium_chapter(active, '不涉及。'), entries))

    def test_unscoped_substance_non_involvement_cannot_exempt_medium(self):
        entries = {'q': self.entry('q', 'air', q=0.1, grade='Q0')}
        for declaration in ('本次不涉及有毒有害气体。', '7.2.2 企业工艺\n不涉及。'):
            with self.subTest(declaration=declaration):
                text = self._single_medium_chapter('air', declaration)
                self.assertIn('7.2.1', self.check(text, entries) or '')


if __name__ == '__main__':
    unittest.main()
