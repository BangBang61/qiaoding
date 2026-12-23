"""风险评估第4章同类企业历史事件：DeepSeek 搜索、来源校验、缓存和提示词块。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from app.enterprise_facts.web_search import SearchResult, SearchSettings, _citation_urls
from app.generation.historical_cases import (
    render_prompt_block, search_historical_cases)


def _pack():
    return {
        'task_id': 'task-1',
        'industry': '涂料制造',
        'risk_types': ['火灾', '泄漏'],
        'entities': [
            {'entity_type': 'products', 'name': '隧道防火涂料'},
            {'entity_type': 'materials', 'name': '丙烯酸乳液'},
        ],
        'approved_facts': [{
            'field_path': 'company.address',
            'field': {'status': 'present', 'value': '山东省滨州市阳信县某镇'},
        }],
        'review_required_facts': [],
    }


def _response(cases, citations):
    return SearchResult(
        content=json.dumps({'cases': cases}, ensure_ascii=False),
        citations=citations, usage={}, raw={})


class HistoricalCasesTests(unittest.TestCase):
    def test_gateway_server_tool_sources_are_citations(self):
        data = {'choices': [{'message': {'server_tool_calls': [{'calls': [{
            'sources': [{'url': 'https://x.gov.cn/a#1'},
                        {'url': 'https://x.gov.cn/a#1'}]}]}]}}]}
        self.assertEqual(_citation_urls(data), ['https://x.gov.cn/a'])

    def test_loopback_http_is_allowed_for_local_proxy(self):
        self.assertEqual(SearchSettings(api_key='x', base_url='http://127.0.0.1:18080').model,
                         'deepseek-flash')
        with self.assertRaises(ValueError):
            SearchSettings(api_key='x', base_url='http://example.com')

    def test_valid_cases_require_a_search_citation(self):
        good = {
            'date': '2021-06', 'enterprise_type': '涂料生产企业',
            'location': '山东省某市', 'incident_type': '火灾',
            'substances': '丙烯酸乳液', 'consequences': '消防废水进入雨水管网',
            'source_title': '某市生态环境局通报',
            'source_url': 'https://example.gov.cn/case/1',
        }
        bad = dict(good, source_url='https://example.gov.cn/fake/2')
        with TemporaryDirectory() as tmp:
            with mock.patch('app.generation.historical_cases.search_deepseek',
                            return_value=_response([good, bad],
                                                   ['https://example.gov.cn/case/1'])):
                result = search_historical_cases(
                    _pack(), object(), cache_dir=Path(tmp))
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(len(result['cases']), 1)
        self.assertEqual(result['cases'][0]['source_domain'], 'example.gov.cn')
        self.assertEqual(result['rejected'], 1)

    def test_no_citations_drops_all_cases(self):
        case = {
            'date': '2020', 'incident_type': '泄漏',
            'source_url': 'https://example.gov.cn/case/1',
        }
        with TemporaryDirectory() as tmp:
            with mock.patch('app.generation.historical_cases.search_deepseek',
                            return_value=_response([case], [])):
                result = search_historical_cases(
                    _pack(), object(), cache_dir=Path(tmp))
        self.assertEqual(result['status'], 'no_citations')
        self.assertEqual(result['cases'], [])

    def test_cache_prevents_a_second_call(self):
        case = {
            'date': '2020', 'incident_type': '泄漏',
            'source_url': 'https://example.gov.cn/case/1',
        }
        with TemporaryDirectory() as tmp:
            with mock.patch('app.generation.historical_cases.search_deepseek',
                            return_value=_response([case], ['https://example.gov.cn/case/1'])) as search:
                first = search_historical_cases(_pack(), object(), cache_dir=Path(tmp))
                second = search_historical_cases(_pack(), object(), cache_dir=Path(tmp))
        self.assertEqual(search.call_count, 1)
        self.assertTrue(first.get('cached') is False)
        self.assertTrue(second.get('cached') is True)
        self.assertEqual(len(second['cases']), 1)

    def test_prompt_block_is_empty_without_cases(self):
        self.assertEqual(render_prompt_block({'cases': []}), '')
        self.assertEqual(render_prompt_block(None), '')
        block = render_prompt_block({'cases': [{
            'date': '2021-06', 'enterprise_type': '涂料生产企业',
            'location': '山东省某市', 'incident_type': '火灾',
            'substances': '丙烯酸乳液', 'consequences': '消防废水进入雨水管网',
            'source_title': '某市生态环境局通报',
        }]})
        self.assertIn('【同类企业历史事件检索结果】', block)
        self.assertIn('案例1', block)
        self.assertIn('某市生态环境局通报', block)
        self.assertNotIn('http', block)

    def test_context_missing_returns_without_search(self):
        with mock.patch('app.generation.historical_cases.search_deepseek') as search:
            result = search_historical_cases(
                {'task_id': 't', 'industry': '', 'entities': []}, object())
        self.assertEqual(result['status'], 'context_missing')
        search.assert_not_called()


if __name__ == '__main__':
    unittest.main()
