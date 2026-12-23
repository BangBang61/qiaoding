import unittest
from types import SimpleNamespace

from app.generation.retrieval import legal_names, resolve_citations, retrieval_prompt, retrieve
from app.generation.weknora_client import WeKnoraError


LEGAL_CONTENT = (
    '# 法律法规清单\n'
    '1. 《中华人民共和国突发事件应对法》（2024年修订）\n'
    '2. 《中华人民共和国安全生产法》（2021年修正）\n'
    '3. 《企业突发环境事件风险分级方法》（HJ941-2018）\n'
    '4. 《企业事业单位突发环境事件应急预案备案管理办法（试行）》（环发〔2015〕4号）\n'
)


def audit(*, legal_configured=True, legal_hits=True):
    hits = [
        {'citation_id': 'KB01-01', 'source_group': 'case', 'knowledge_title': '案例预案',
         'content': '# 1 总则\n# 1.1 编制目的\n为贯彻落实《中华人民共和国环境保护法》，制定本预案。'},
    ]
    if legal_hits:
        hits.append({'citation_id': 'KB01-04', 'source_group': 'legal',
                     'knowledge_title': '法规清单', 'content': LEGAL_CONTENT})
    return {'status': 'matched',
            'legal_knowledge_base_ids': ['legal-kb'] if legal_configured else [],
            'case_knowledge_base_ids': ['case-kb'],
            'has_legal_sources': legal_hits, 'hits': hits}


def chapter(section_one, section_two='', section_three=''):
    return ('〔章标题〕1 总则\n'
            '〔节标题〕1.1 编制目的\n' + section_one + '\n'
            '〔节标题〕1.2 编制依据\n' + section_two + '\n'
            '〔节标题〕1.3 适用范围\n' + section_three)


class LegalSourceTests(unittest.TestCase):
    def test_prompt_requires_legal_library_for_all_sections_including_1_1(self):
        prompt = retrieval_prompt(audit())
        self.assertIn('所有小节（含 1.1「编制目的」）', prompt)
        self.assertIn('不得用案例库编号充当法规依据', prompt)

    def test_prompt_forbids_any_legal_name_when_library_has_no_hits(self):
        prompt = retrieval_prompt(audit(legal_hits=False))
        self.assertIn('第一章所有小节（含 1.1）不得出现任何', prompt)

    def test_case_citation_cannot_support_legal_name(self):
        text = chapter('为贯彻落实《中华人民共和国安全生产法》，制定本预案。[KB01-01]')
        with self.assertRaisesRegex(WeKnoraError, '未在正文原位标注'):
            resolve_citations(text, audit())

    def test_legal_name_without_any_citation_is_rejected(self):
        text = chapter('为贯彻落实《中华人民共和国安全生产法》，制定本预案。')
        with self.assertRaisesRegex(WeKnoraError, '未在正文原位标注'):
            resolve_citations(text, audit())

    def test_legal_name_not_in_cited_fragment_is_rejected(self):
        text = chapter('为贯彻落实《中华人民共和国环境保护法》，制定本预案。[KB01-04]')
        with self.assertRaisesRegex(WeKnoraError, '未见于本章所引'):
            resolve_citations(text, audit())

    def test_names_cited_from_legal_fragment_pass(self):
        text = chapter('为贯彻落实《中华人民共和国突发事件应对法》，制定本预案。[KB01-04]',
                       '1）《中华人民共和国安全生产法》（2021年修正）；[KB01-04]',
                       '本预案适用于跨越《中华人民共和国突发事件应对法》相关情形。[KB01-04]')
        body, refs = resolve_citations(text, audit())
        self.assertEqual([ref['citation_id'] for ref in refs], ['KB01-04'])
        self.assertIn('参考来源', body)

    def test_standard_code_must_come_from_legal_fragment(self):
        text = chapter('风险分级采用《企业突发环境事件风险分级方法》（HJ941-2018）。[KB01-01]')
        with self.assertRaisesRegex(WeKnoraError, '未在正文原位标注'):
            resolve_citations(text, audit())

    def test_no_legal_library_leaves_other_chapters_unchanged(self):
        text = chapter('为贯彻落实《中华人民共和国安全生产法》，制定本预案。[KB01-01]')
        body, refs = resolve_citations(text, audit(legal_configured=False))
        self.assertEqual([ref['citation_id'] for ref in refs], ['KB01-01'])
        self.assertIn('[KB01-01]', body)

    def test_legal_names_detects_title_and_code_variants(self):
        names = legal_names('依据《中华人民共和国安全生产法》和 HJ941-2018，'
                            '以及《中华人民共和国突发事件应对法》。')
        self.assertEqual(names, ['中华人民共和国安全生产法',
                                 '中华人民共和国突发事件应对法', 'HJ941-2018'])

    def test_enterprise_plan_title_is_not_treated_as_legal_instrument(self):
        text = chapter('本预案与《某某公司突发环境事件应急预案》衔接。')
        body, _ = resolve_citations(text, audit())
        self.assertIn('某某公司突发环境事件应急预案', body)


class ContentLimitTests(unittest.TestCase):
    def test_legal_hit_content_is_not_cut_at_case_limit(self):
        content = '法规条目。' * 1000  # 5000 字，超过案例库的 3500 字上限
        prompt = retrieval_prompt({
            'status': 'matched', 'legal_knowledge_base_ids': ['legal-kb'],
            'has_legal_sources': True,
            'hits': [{'citation_id': 'KB01-01', 'source_group': 'legal',
                      'knowledge_title': '法规清单', 'content': content}],
        })
        self.assertIn(content, prompt)

    def test_case_hit_content_is_still_bounded(self):
        content = '案例正文。' * 1000  # 5000 字
        prompt = retrieval_prompt({
            'status': 'matched', 'legal_knowledge_base_ids': [],
            'hits': [{'citation_id': 'KB01-01', 'source_group': 'case',
                      'knowledge_title': '案例', 'content': content}],
        })
        self.assertNotIn(content, prompt)
        self.assertIn(content[:3500], prompt)


class LegalRetrievalQueryTests(unittest.TestCase):
    stage = SimpleNamespace(document_type='emergency_plan', name='第一章 总则', number=1)

    def _client(self, legal_hits):
        def search(query, kb_ids, match_count=6):
            return legal_hits if list(kb_ids) == ['legal-kb'] else []
        return SimpleNamespace(search_knowledge=search)

    def test_legal_query_carries_enterprise_province(self):
        audit = retrieve(self._client([]), self.stage, '', [],
                         legal_kb_ids=['legal-kb'], province='新疆')
        self.assertIn('新疆', audit['legal_query'])
        self.assertNotIn('新疆', audit['query'])

    def test_province_from_enterprise_context_is_used(self):
        audit = retrieve(self._client([]), self.stage, '', [],
                         enterprise_context={'province': '山东'}, legal_kb_ids=['legal-kb'])
        self.assertIn('山东', audit['legal_query'])

    def test_all_legal_hits_are_kept_for_tail_ranked_local_regulations(self):
        hits = [{'id': f'legal-{index}', 'content': f'法规条目 {index}',
                 'knowledge_title': '法规库'} for index in range(9)]
        audit = retrieve(self._client(hits), self.stage, '', [], legal_kb_ids=['legal-kb'])
        legal = [hit for hit in audit['hits'] if hit['source_group'] == 'legal']
        self.assertEqual(len(legal), 9)
        self.assertIn('legal-8', audit['selected_fragment_ids'])

    def test_standards_specific_query_merges_standard_hits(self):
        calls = []

        def search(query, kb_ids, match_count=6):
            calls.append(query)
            if '国家标准' in query or '行业标准' in query:
                return [{'id': 'std-1',
                         'content': '《企业突发环境事件风险分级方法》（HJ 941—2018）',
                         'knowledge_title': '06-行业标准'}]
            return [{'id': 'law-1', 'content': '《中华人民共和国安全生产法》',
                     'knowledge_title': '01-法律'}]

        audit = retrieve(SimpleNamespace(search_knowledge=search), self.stage, '', [],
                         legal_kb_ids=['legal-kb'])
        ids = [hit.get('id') for hit in audit['hits']]
        self.assertIn('std-1', ids)
        self.assertIn('law-1', ids)
        self.assertEqual(len(calls), 2)
        self.assertIn('国家标准', audit['legal_standards_query'])

    def test_deprecated_legal_document_is_filtered(self):
        def search(query, kb_ids, match_count=6):
            return [{'id': 'old-1', 'content': '已废止、禁止引用清单',
                     'knowledge_title': '99-已废止-禁止引用-不要上传'}]

        audit = retrieve(SimpleNamespace(search_knowledge=search), self.stage, '', [],
                         legal_kb_ids=['legal-kb'])
        self.assertEqual(audit['hits'], [])
        self.assertFalse(audit['has_legal_sources'])


class CompilationNotesLegalTests(unittest.TestCase):
    @staticmethod
    def _audit(stage_number, *, legal_hits=True):
        hits = [
            {'citation_id': f'KB{stage_number:02d}-01', 'source_group': 'case',
             'knowledge_title': '案例预案', 'content': '案例正文。'},
        ]
        if legal_hits:
            hits.append({'citation_id': f'KB{stage_number:02d}-02', 'source_group': 'legal',
                         'knowledge_title': '法规清单', 'content': LEGAL_CONTENT})
        return {'status': 'matched', 'document_type': 'compilation_notes',
                'stage_number': stage_number,
                'legal_knowledge_base_ids': ['legal-kb'],
                'case_knowledge_base_ids': ['case-kb'],
                'has_legal_sources': legal_hits, 'hits': hits}

    def test_stage_two_uses_generic_legal_rules_without_basis_heading(self):
        prompt = retrieval_prompt(self._audit(2))
        self.assertIn('本节引用的法律法规', prompt)
        self.assertNotIn('本节「编制依据与程序」', prompt)
        self.assertNotIn('第一章', prompt)
        self.assertNotIn('1.1「编制目的」', prompt)
        self.assertNotIn('1.2「编制依据」', prompt)

    def test_stage_six_prompt_targets_review_basis(self):
        prompt = retrieval_prompt(self._audit(7))
        self.assertIn('本节「评审依据」', prompt)
        self.assertIn('文号和条款', prompt)
        self.assertNotIn('第一章', prompt)

    def test_no_legal_hits_uses_generic_wording_by_stage(self):
        stage_six = retrieval_prompt(self._audit(7, legal_hits=False))
        self.assertIn('本章不得出现任何具体法规', stage_six)
        self.assertIn('国家有关法律法规及预案管理规定', stage_six)
        self.assertNotIn('第一章', stage_six)
        stage_one = retrieval_prompt(self._audit(2, legal_hits=False))
        self.assertIn('国家有关法律法规及标准规范', stage_one)
        self.assertNotIn('第一章', stage_one)

    def test_stage_six_legal_name_passes_when_cited_from_legal_fragment(self):
        text = ('〔章标题〕6 环境应急预案评审情况说明\n'
                '〔节标题〕6.1 评审依据\n'
                '根据《企业事业单位突发环境事件应急预案备案管理办法（试行）》'
                '（环发〔2015〕4号）第十条，企业应组织评审。[KB07-02]')
        body, refs = resolve_citations(text, self._audit(7))
        self.assertEqual([ref['citation_id'] for ref in refs], ['KB07-02'])
        self.assertIn('参考来源', body)

    def test_stage_six_legal_name_without_citation_is_rejected(self):
        text = ('〔章标题〕6 环境应急预案评审情况说明\n'
                '〔节标题〕6.1 评审依据\n'
                '根据《中华人民共和国安全生产法》组织评审。')
        with self.assertRaisesRegex(WeKnoraError, '未在正文原位标注'):
            resolve_citations(text, self._audit(7))

    def test_stage_one_legal_name_without_legal_hits_is_rejected_as_chapter(self):
        text = ('〔章标题〕1 环境应急预案编制过程概述\n'
                '〔节标题〕1.2 编制依据与程序\n'
                '依据《中华人民共和国安全生产法》开展编制。')
        with self.assertRaisesRegex(WeKnoraError, '本章出现法规/标准名称'):
            resolve_citations(text, self._audit(2, legal_hits=False))

    def test_retrieved_audit_records_stage_identity(self):
        stage = SimpleNamespace(document_type='compilation_notes',
                                name='环境应急预案评审情况说明', number=7)
        client = SimpleNamespace(search_knowledge=lambda query, kb_ids, match_count=6: [])
        audit = retrieve(client, stage, '', [], legal_kb_ids=['legal-kb'])
        self.assertEqual(audit['stage_number'], 7)
        self.assertEqual(audit['stage_name'], '环境应急预案评审情况说明')
        self.assertEqual(audit['legal_knowledge_base_ids'], ['legal-kb'])


class RiskCaseTableSanitizationTests(unittest.TestCase):
    def test_case_table_numbers_are_placeholders_but_legal_text_is_untouched(self):
        prompt = retrieval_prompt({
            'status': 'matched', 'document_type': 'risk_assessment',
            'legal_knowledge_base_ids': ['legal-kb'], 'has_legal_sources': True,
            'hits': [
                {'citation_id': 'KB07-01', 'source_group': 'case',
                 'knowledge_title': '案例报告',
                 'content': '涉气结果见表7.1-1。\n表7.1-1 风险物质表'},
                {'citation_id': 'KB07-02', 'source_group': 'legal',
                 'knowledge_title': 'HJ 941',
                 'content': '依据表1评估，口径见7.1-1。'},
            ]})
        case_part, legal_part = prompt.split('[KB07-02]')
        self.assertIn('表X-Y', case_part)
        self.assertNotIn('表7.1-1', case_part)
        self.assertIn('依据表1评估，口径见7.1-1。', legal_part)
        self.assertIn('不得照抄具体表号', prompt)


if __name__ == '__main__':
    unittest.main()
