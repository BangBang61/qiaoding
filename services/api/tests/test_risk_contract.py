import unittest

from app.generation.risk_contract import (
    chapter3_risk_issue, chapter7_issue, required_derived_usage_issue)


class Chapter7ContractTests(unittest.TestCase):
    computed = {'computed': {'grade': '较大', 'scope': 'enterprise'}}
    grade = '本次企业风险等级为较大。'

    def check(self, body, conclusion=computed, entries=None):
        return chapter7_issue(f'〔节标题〕7.3企业等级\n{body}', conclusion, entries)

    def test_parent_keeps_children_and_stops_at_peer(self):
        text = '〔节标题〕7.3 企业等级\n〔小节标题〕7.3.1过程\n说明。\n7.3.2结论\n'
        self.assertIsNone(chapter7_issue(text + self.grade + '\n7.4后续\n企业风险等级为重大。', self.computed))

    def test_child_fallback_stops_at_chapter_eight(self):
        for space in ('', ' '):
            with self.subTest(space=space):
                text = f'7.3.1{space}过程\n说明。\n7.3.2结论\n{self.grade}\n8 后续工作\n企业风险等级为重大。'
                self.assertIsNone(chapter7_issue(text, self.computed))

    def test_parent_stops_at_chapter_eight(self):
        self.assertIsNone(self.check(self.grade + '\n第八章 后续工作\n企业风险等级为重大。'))

    def test_missing_section(self):
        self.assertIn('缺少7.3', chapter7_issue('7.2 评价\n' + self.grade, self.computed))

    def test_current_grade_must_appear(self):
        self.assertIn('须写出', self.check('计算过程详见前文。'))

    def test_all_current_grade_statements_must_agree(self):
        for prefix in (self.grade, '历史报告记载企业风险等级为较大。'):
            with self.subTest(prefix=prefix):
                self.assertIn('不一致', self.check(prefix + '当前综合风险等级为重大。'))

    def test_ignores_source_hypothetical_and_negative_grades(self):
        others = ('原环评记载企业风险等级为重大。若完成整改，企业风险等级可能为一般。'
                  '企业风险等级并非重大。整改后企业风险等级预计为一般。')
        self.assertIsNone(self.check(others + self.grade))

    def test_trial_grade_is_accepted(self):
        self.assertIsNone(self.check('本次试算企业突发环境事件风险等级为较大。'))

    def test_computed_grade_does_not_require_caveat(self):
        self.assertIsNone(self.check('本次评价企业风险等级为较大。'))

    def test_source_q_caveat_is_required_only_without_computed_grade(self):
        conclusion = {'computed': None, 'source_q': {'value': 0.5}}
        body = 'Q=∑(q/Q)，Q=0.5。\n企业风险等级为一般。'
        self.assertIn('试算/待核实', self.check(body, conclusion) or '')
        self.assertIsNone(self.check(body + '按现有资料试算，待核实。', conclusion))

    def test_pending_requires_explanation_and_forbids_current_grade(self):
        self.assertIsNotNone(self.check('正在收集材料。', None))
        self.assertIsNone(self.check('历史资料记载企业风险等级为重大。资料不足，无法确定。', None))
        self.assertIsNotNone(self.check('资料不足。' + self.grade, None))

    def test_rejects_potential_levels_in_both_branches(self):
        for claim in ('风险潜势为Ⅰ级', '环境风险潜势为Ⅰ级', '等级为Ⅰ级', '企业风险等级为1级'):
            for earlier, conclusion in ((self.grade, self.computed), ('资料不足。', None)):
                with self.subTest(claim=claim, conclusion=conclusion):
                    self.assertIn('风险潜势', self.check(earlier + claim + '。', conclusion))

    def test_accepts_contextual_potential_levels(self):
        body = ('原环评记载环境风险潜势为Ⅰ级。不得以风险潜势为Ⅰ级替代企业风险等级。'
                '企业风险等级并非1级。')
        self.assertIsNone(self.check(body + self.grade))
        self.assertIsNone(self.check(body + '资料不足。', None))

    def test_medium_scope_requires_note(self):
        conclusion = {'computed': {'grade': '较大', 'scope': 'medium'}}
        self.assertIn('单介质', self.check(self.grade, conclusion))
        self.assertIsNone(self.check('本次按现有介质评价。' + self.grade, conclusion))

    def test_usable_calculations_require_their_process(self):
        for kind, grade, label in (('q', 'Q0', 'Q计算过程'), ('m', 'M4', 'M评分过程'),
                                    ('e_air', 'E2', 'E受体'), ('e_water', 'E2', 'E受体')):
            with self.subTest(kind=kind):
                entries = {kind: {'kind': kind, 'result': {'values': {'grade': grade}}}}
                self.assertIn(label, self.check(f'{grade[0]}={grade}。' + self.grade, entries=entries))

    def test_q0_requires_only_q_process(self):
        entries = {'q': {'kind': 'q', 'result': {'values': {'grade': 'Q0'}}}}
        self.assertIsNone(self.check('Q=∑(q/Q)，计算结果为Q0。' + self.grade, entries=entries))
        self.assertIsNone(self.check('| 物质 | 临界量 | 比值 |\n| 甲 | 5 | 0.1 |\n' + self.grade, entries=entries))

    def test_m_scoring_and_multiline_e_receivers(self):
        entries = {kind: {'kind': kind} for kind in ('m', 'e_air', 'e_water')}
        body = ('| 评分项目 | 分值 |\n| 工艺 | 10 |\n\n#### 受体敏感程度\n'
                '| 介质 | 人口或敏感受体 | 分档 |\n| 大气 | 100 人 | E2 |\n| 水 | 饮用水源 | E2 |\n')
        self.assertIsNone(self.check(body + self.grade, entries=entries))

    def test_asserted_codes_must_match_ledger(self):
        entries = {'q': {'kind': 'q', 'result': {'values': {'grade': 'Q0'}}}}
        for claim in ('Q=Q3', '属于Q3', '为Q3', '达到Q3', 'Q3-M4-E2', '分档（Q3）'):
            with self.subTest(claim=claim):
                self.assertIn('Q3', self.check(f'Q=∑(q/Q)。{claim}。' + self.grade, entries=entries) or '')

    def test_descriptive_standard_ranges_are_allowed(self):
        entries = {'q': {'kind': 'q', 'result': {'values': {'grade': 'Q0'}}}}
        body = 'Q=∑(q/Q)。按标准，Q≥100时属于Q3。标准分档包括（Q3）。本次为Q0。'
        self.assertIsNone(self.check(body + self.grade, entries=entries))

    def test_every_member_of_asserted_combination_is_checked(self):
        entries = {'q': {'kind': 'q', 'result': {'values': {'grade': 'Q0'}}}}
        self.assertIn('M4', self.check('Q=∑(q/Q)。结果为Q0-M4-E2。' + self.grade, entries=entries) or '')

    def test_standard_explanation_cannot_mask_an_assertion(self):
        entries = {'q': {'kind': 'q', 'result': {'values': {'grade': 'Q0'}}}}
        body = 'Q=∑(q/Q)。按标准Q≥100时属于Q3，但本次为Q2。'
        self.assertIn('Q2', self.check(body + self.grade, entries=entries) or '')

    def test_empty_ledger_does_not_authorize_asserted_codes(self):
        self.assertIn('Q3', self.check('资料不足。Q=Q3。', None, {}) or '')

    def test_source_report_attribution_and_current_claim_in_same_sentence(self):
        text = '根据报告，企业风险等级为重大，但本次综合风险等级为较大。'
        self.assertIsNone(self.check(text))
        self.assertIn('不一致', self.check(text.replace('本次综合风险等级为较大', '本次综合风险等级为一般')))

    def test_pending_clause_cannot_qualify_definitive_grade_in_next_clause(self):
        self.assertIn('确定的企业风险等级', self.check('资料不足，企业风险等级为重大。', None) or '')

    def test_exempt_grade_mentions_do_not_satisfy_computed_grade(self):
        for mention in ('历史报告指出企业等级为较大', '若整改完成，企业风险等级可能为较大',
                        '企业风险等级不是较大'):
            with self.subTest(mention=mention):
                self.assertIn('须写出', self.check(f'{mention}。本次资料不足，无法判定。') or '')

    def test_generic_current_grade_satisfies_medium_conclusion(self):
        conclusion = {'computed': {'grade': '较大', 'scope': 'medium'}}
        self.assertIsNone(self.check('按现有介质评价，评定为较大。', conclusion))

    def test_rejects_numeric_risk_rating(self):
        self.assertIn('风险潜势', self.check('本次企业风险评级为Ⅰ级。' + self.grade) or '')

    def test_unrelated_numeric_level_is_allowed(self):
        unrelated = '消防用电负荷等级为Ⅰ级'
        self.assertIsNone(self.check(unrelated + '。' + self.grade))
        self.assertIn('风险潜势', self.check(unrelated + '且环境风险潜势为Ⅰ级。' + self.grade) or '')

    def test_e_process_accepts_receptor_survey(self):
        entries = {'e': {'kind': 'e_air'}}
        self.assertIsNone(self.check('敏感程度根据周边受体调查确定。' + self.grade, entries=entries))

    def test_e_process_accepts_contiguous_multiline_prose(self):
        entries = {'e': {'kind': 'e_air'}}
        heading = '7.1.3 受体敏感程度\n'
        conclusion = '\n7.3 等级\n' + self.grade
        for evidence in ('周边受体调查资料见本节。', '周边居民人口为800人。'):
            with self.subTest(evidence=evidence):
                self.assertIsNone(chapter7_issue(heading + evidence + conclusion, self.computed, entries))
        self.assertIn('E受体', chapter7_issue('7.1.3 环境受体敏感程度' + conclusion,
                                             self.computed, entries) or '')
        self.assertIn('E受体', chapter7_issue(heading + '\n7.1.4 其他说明\n周边受体调查资料见本节。' + conclusion,
                                             self.computed, entries) or '')

    def test_e_process_accepts_long_heading_and_table_unit(self):
        entries = {'e': {'kind': 'e_water'}}
        body = '### 7.2.3 敏感程度\n\n| 编号 | 描述 |\n| 1 | ' + '调查记录' * 80 + ' |\n| 2 | 饮用水源 |\n'
        self.assertIsNone(chapter7_issue(body + '7.3 等级\n' + self.grade, self.computed, entries))

    def test_q_total_must_match_ledger_per_medium(self):
        entries = {'q': {'kind': 'q', 'medium': 'air', 'applicability': 'applicable',
                         'result': {'values': {'q': 30.0, 'grade': 'Q2'}}}}
        issue = self.check('7.1.1 Q计算\nQ=30.00016。\n' + self.grade, entries=entries)
        self.assertIn('Q值', issue or '')
        self.assertIn('30', issue or '')

    def test_q_table_total_must_match_ledger(self):
        entries = {'q': {'kind': 'q', 'medium': 'air', 'applicability': 'applicable',
                         'result': {'values': {'q': 30.0, 'grade': 'Q2'}}}}
        table = ('7.1.1 Q计算\n'
                 '| 风险物质 | 最大存在量（t） | 临界量（t） | 比值 |\n'
                 '| --- | --- | --- | --- |\n'
                 '| 甲 | 150 | 5 | 30 |\n'
                 '| 合计 | — | — | — | 30.00016 |\n')
        self.assertIn('Q值', self.check(table + self.grade, entries=entries) or '')

    def test_q_display_rounding_is_allowed(self):
        entries = {'q': {'kind': 'q', 'medium': 'air', 'applicability': 'applicable',
                         'result': {'values': {'q': 30.05016, 'grade': 'Q2'}}}}
        self.assertIsNone(self.check('7.1.1 Q计算\nQ=30.05。\n' + self.grade, entries=entries))
        self.assertIn('Q值', self.check('7.1.1 Q计算\nQ=30.0。\n' + self.grade, entries=entries) or '')

    def test_undeclared_penalty_cannot_be_reported_as_none_found(self):
        conclusion = {'computed': {'grade': '较大', 'scope': 'enterprise'},
                      'penalty_undeclared': True}
        body = ('7.3.2 等级调整\n'
                '本次评价未发现近三年适用上述调整情形，风险等级不作上调。\n')
        self.assertIn('7.3.2', self.check(body + self.grade, conclusion) or '')
        allowed = ('7.3.2 等级调整\n近三年因违法排放污染物受到行政处罚的，上调一级；'
                   '无适用处罚的不调整。本次按不调整处理。\n')
        self.assertIsNone(self.check(allowed + self.grade, conclusion))

    def test_out_of_range_codes_are_rejected_but_numeric_quantities_pass(self):
        entries = {'q': {'kind': 'q', 'result': {'values': {'grade': 'Q1'}}}}
        for code in ('Q4', 'M0', 'E10'):
            with self.subTest(code=code):
                self.assertIn(code, self.check(f'Q=4。{code[0]}={code}。' + self.grade, entries=entries) or '')
        self.assertIsNone(self.check('Q=4。本次为Q1。' + self.grade, entries=entries))


class MCompletenessContractTests(unittest.TestCase):
    computed = {'computed': {'grade': '较大', 'scope': 'enterprise'}}

    @staticmethod
    def _table(*rows):
        body = '| 序号 | 评分项 | 事实依据 | 得分 |\n|---|---|---|---|\n'
        body += ''.join(f'| {i} | {name} | 依据 | {score} |\n'
                        for i, (name, score) in enumerate(rows, 1))
        body += f'| 合计 | — | — | M={sum(score for _, score in rows)} |\n'
        return body

    def _air_chapter(self, table):
        return ('7.1.1 Q计算\nQ=30。\n7.1.2 M评分\n' + table
                + '\n7.2 水环境分级\n7.2.1 Q计算\nQ=30。\n'
                + '7.3 企业风险等级\n本次企业风险等级为较大。')

    def test_computed_m_table_must_cover_every_air_indicator(self):
        entries = {'m': {'kind': 'm', 'medium': 'air',
                         'result': {'values': {'score': 25, 'grade': 'M2'}}}}
        table = self._table(('厂界泄漏监控预警系统', 25))
        issue = chapter7_issue(self._air_chapter(table), self.computed, entries)
        self.assertIn('符合环评及批复防护距离', issue or '')
        self.assertIn('近三年突发大气环境事件', issue or '')

    def test_complete_air_m_table_passes(self):
        entries = {'m': {'kind': 'm', 'medium': 'air',
                         'result': {'values': {'score': 25, 'grade': 'M2'}}}}
        table = self._table(('厂界泄漏监控预警系统', 25),
                            ('符合环评及批复防护距离', 0),
                            ('近三年突发大气环境事件', 0))
        self.assertIsNone(chapter7_issue(self._air_chapter(table), self.computed, entries))

    def test_blocked_m_requires_pending_and_forbids_score(self):
        section = '因缺少截流措施、事故废水收集措施等6项，M无法评分。'
        text = ('7.2.2 M评分\n' + section
                + '\n7.3 企业风险等级\n本次资料不足，水环境风险等级待补充，无法确定。')
        conclusion = {'computed': None, 'm_blocked': {'water': ['interception']}}
        self.assertIsNone(chapter7_issue(text, conclusion, {}))
        self.assertIn('不得给出M分值',
                      chapter7_issue(text.replace(section, section + 'M=6。'),
                                     conclusion, {}) or '')
        self.assertIn('须说明无法评分或待补充',
                      chapter7_issue(text.replace(section, '详见评分表。'), conclusion, {}) or '')

    def test_computed_water_table_must_cover_every_indicator(self):
        entries = {'m': {'kind': 'm', 'medium': 'water',
                         'result': {'values': {'score': 6, 'grade': 'M1'}}}}
        table = self._table(('工艺过程分', 0), ('废水去向', 6),
                            ('近三年突发水环境事件', 0))
        text = ('7.2.2 M评分\n' + table
                + '\n7.3 企业风险等级\n本次企业风险等级为一般。')
        conclusion = {'computed': {'grade': '一般', 'scope': 'enterprise'}}
        issue = chapter7_issue(text, conclusion, entries)
        self.assertIn('截流措施', issue or '')
        self.assertIn('厂内危险废物环境管理', issue or '')


class Chapter3RiskGradeContractTests(unittest.TestCase):
    computed = {'source_grades': [], 'computed': {
        'grade': '一般', 'scope': 'enterprise',
        'expression': '一般［一般-大气（Q0）+一般-水（Q0）］'}}

    def check(self, body, heading='### 3.1.4 风险等级', conclusion=None):
        return chapter3_risk_issue(f'{heading}\n{body}', conclusion or self.computed)

    def test_accepts_shared_grade_with_basis(self):
        body = ('依据《企业突发环境事件风险分级方法》（HJ 941-2018），按本次资料评价，'
                '企业突发环境事件风险等级为一般，表征为“一般［一般-大气（Q0）+一般-水（Q0）］”。')
        self.assertIsNone(self.check(body))

    def test_locates_grade_section_by_title_not_number(self):
        body = ('### 3.1.3 环境功能区划及环境质量现状\n空气质量为不达标区。\n'
                '### 3.1.4 风险等级\n'
                '依据HJ 941-2018，按本次资料评价，企业突发环境事件风险等级为一般。')
        self.assertIsNone(chapter3_risk_issue(body, self.computed))

    def test_rejects_pending_conclusion_when_grade_exists(self):
        body = '本次评估尚未形成经确认的企业突发环境事件风险等级结论，风险等级见第7章。'
        self.assertIn('一般', self.check(body) or '')

    def test_rejects_pending_claim_beside_a_grade(self):
        body = '资料不足，企业风险等级为一般。'
        self.assertIn('尚未形成', self.check(body) or '')

    def test_requires_basis(self):
        body = '企业突发环境事件风险等级为一般。'
        self.assertIn('HJ 941-2018', self.check(body) or '')

    def test_missing_section(self):
        self.assertIn('缺少风险等级小节',
                      chapter3_risk_issue('### 3.1.1 企业概况\n测试企业。', self.computed))

    def test_medium_scope_requires_note(self):
        conclusion = {'computed': {'grade': '一般', 'scope': 'medium'}}
        self.assertIn('单介质', self.check('依据HJ 941-2018，本次企业风险等级为一般。',
                                          conclusion=conclusion) or '')
        self.assertIsNone(self.check('依据HJ 941-2018，按现有介质评价，企业风险等级为一般。',
                                     conclusion=conclusion))

    def test_without_grade_requires_pending(self):
        self.assertIsNotNone(chapter3_risk_issue('### 3.1.3 风险等级\n本次资料未形成完整评价。', None))
        self.assertIsNone(chapter3_risk_issue('### 3.1.3 风险等级\n资料不足，风险等级无法判定。', None))

    def test_source_grade_is_preserved(self):
        conclusion = {'source_grades': ['风险潜势Ⅰ级'], 'computed': None}
        self.assertIsNone(chapter3_risk_issue(
            '### 3.1.3 风险等级\n据《环境影响报告书》第6章，环境风险潜势Ⅰ级。', conclusion))
        self.assertIn('来源报告', chapter3_risk_issue('### 3.1.3 风险等级\n详见第7章。', conclusion) or '')


class DerivedUsageContractTests(unittest.TestCase):
    def setUp(self):
        self.match = {'requirement_id': 'r1', 'fact_ids': ['calc-1'], 'status': 'matched'}
        self.prepared = {
            'requirements': [{'id': 'r1', 'kind': 'derived_value', 'stage_keys': ['06_response'],
                              'property_key': 'required_m3'}],
            'matches': [self.match],
        }

    def check(self, results):
        return required_derived_usage_issue(6, results, self.prepared)

    def test_matching_used_id_satisfies_requirement(self):
        self.assertIsNone(self.check([{'requirement_id': 'r1', 'disposition': 'used',
                                      'used_fact_ids': ['other', 'calc-1']}]))

    def test_missing_or_wrong_usage_blocks(self):
        for rows in (None, [], [{'requirement_id': 'other', 'disposition': 'used', 'used_fact_ids': ['calc-1']}],
                     [{'requirement_id': 'r1', 'disposition': 'used', 'used_fact_ids': ['other']}],
                     [{'requirement_id': 'r1', 'disposition': 'ignored', 'used_fact_ids': ['calc-1']}]):
            with self.subTest(rows=rows):
                issue = self.check(rows) or ''
                self.assertIn('事故废水收集容积', issue)
                self.assertIn('calc-1', issue)

    def test_unresolved_and_missing_calculations_do_not_block(self):
        for status in ('unresolved', 'not_found'):
            self.match['status'] = status
            self.assertIsNone(self.check([]))
        self.match.update(status='matched', fact_ids=[])
        self.assertIsNone(self.check([]))
        self.assertIsNone(required_derived_usage_issue(6, [], None))
