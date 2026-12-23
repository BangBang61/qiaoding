"""DeepSeek search finds pages; only numbers verified on the fetched page are kept."""
import unittest

from app.enterprise_facts.web_search import SearchResult, _citation_urls
from app.generation.deepseek_contacts import DeepSeekContactLookup, _embedded_info_urls


LOCATION = '新疆维吾尔自治区阿克苏地区乌什县'
PAGE = """乌什县应急管理局
地址：乌什县新时代衢州创新大厦6楼    联系电话：0997-5322339
负责人：陈国红
乌什县人民政府
主办：乌什县人民政府办公室    政府网站标识码：6529270001    联系电话：0997-5326020
"""


def result(citations):
    return SearchResult(content='', citations=citations, usage={}, raw={})


class CitationParsingTest(unittest.TestCase):
    def test_url_citation_annotations_and_dedupe(self):
        data = {
            'choices': [{'message': {'annotations': [
                {'type': 'url_citation', 'url_citation': {'url': 'https://www.ws.gov.cn/a.html#1'}},
                {'type': 'url_citation', 'url_citation': {'url': 'https://www.ws.gov.cn/a.html#2'}},
                {'type': 'url_citation', 'url_citation': {'url': 'https://www.ws.gov.cn/b.html'}},
            ]}}],
            'citations': ['https://www.ws.gov.cn/c.html'],
        }
        self.assertEqual(_citation_urls(data),
                         ['https://www.ws.gov.cn/a.html', 'https://www.ws.gov.cn/b.html',
                          'https://www.ws.gov.cn/c.html'])


class DeepSeekDiscoveryTest(unittest.TestCase):
    def lookup(self, searcher, fetcher, link_searcher=None):
        return DeepSeekContactLookup(
            settings=type('S', (), {'model': 'x'})(), fetcher=fetcher,
            searcher=searcher, link_searcher=link_searcher or (lambda query: []),
            html_fetcher=lambda url: (_ for _ in ()).throw(ValueError('offline')))

    def test_candidate_comes_from_fetched_page_not_model_answer(self):
        url = 'https://www.ws.gov.cn/zwgk/zfjg/20261101/i40620.html'
        lookup = self.lookup(lambda query, settings: result([url]),
                             lambda target: PAGE)
        found = lookup.discover(LOCATION, seeds=['应急管理局 电话'])
        values = {(item['organization'], item['value']) for item in found['candidates']}
        self.assertIn(('乌什县应急管理局', '0997-5322339'), values)
        self.assertNotIn(('乌什县人民政府', '0997-5326020'), values)  # footer line skipped
        self.assertEqual(lookup.read_page(url), PAGE)
        self.assertEqual(found['citations'], [url])

    def test_search_falls_back_when_citations_are_missing(self):
        url = 'https://www.ws.gov.cn/zwgk/zfjg/20261101/i40620.html'
        lookup = self.lookup(lambda query, settings: result([]),
                             lambda target: PAGE,
                             link_searcher=lambda query: [url])
        found = lookup.discover(LOCATION, seeds=['应急管理局 电话'])
        self.assertEqual(found['candidates'][0]['value'], '0997-5322339')
        self.assertTrue(found['browser']['fallback'])

    def test_non_gov_citation_is_ignored(self):
        lookup = self.lookup(lambda query, settings: result(['https://example.com/a']),
                             lambda target: PAGE)
        found = lookup.discover(LOCATION, seeds=['应急管理局 电话'])
        self.assertEqual(found['candidates'], [])

    def test_portal_directory_recovers_when_citations_are_stale(self):
        stale = 'https://www.ws.gov.cn/zwgk/jgsz/20250520/i1173665.html'
        article = 'https://www.ws.gov.cn/zwgk/zfjg/20261101/i40620.html'
        directory = ('{"infoUrl":"https:\\/\\/www.ws.gov.cn\\/zwgk\\/zfjg\\/20261101\\/i40620.html"}')
        html = {f'https://www.ws.gov.cn{path}': directory
                for path in ('/zwgk/zfjg/', '/zwgk/zfjg/index.html')}

        def fetch(url):
            if url == article:
                return PAGE
            raise ValueError('stale')

        def html_fetch(url):
            if url in html:
                return html[url]
            raise ValueError('missing')

        lookup = DeepSeekContactLookup(
            settings=type('S', (), {'model': 'x'})(), fetcher=fetch,
            searcher=lambda query, settings: result([stale]),
            link_searcher=lambda query: [], html_fetcher=html_fetch)
        found = lookup.discover(LOCATION, seeds=['应急管理局 电话'])
        self.assertEqual(found['candidates'][0]['value'], '0997-5322339')
        self.assertEqual(found['browser']['directory']['articles'], 1)

    def test_directory_timeout_does_not_starve_seed_searches(self):
        import os
        import time as _time
        from unittest.mock import patch
        url = 'https://www.ws.gov.cn/zwgk/zfjg/20261101/i40620.html'

        def slow_html(target):
            _time.sleep(0.5)
            raise ValueError('slow')

        lookup = DeepSeekContactLookup(
            settings=type('S', (), {'model': 'x'})(),
            fetcher=lambda target: PAGE,
            searcher=lambda query, settings: result([url]),
            link_searcher=lambda query: [],
            html_fetcher=slow_html)
        with patch.dict(os.environ, {'EXTERNAL_CONTACT_DIRECTORY_BUDGET': '0.1',
                                     'EXTERNAL_CONTACT_DIRECTORY_TIMEOUT': '0.1'}):
            found = lookup.discover(LOCATION, seeds=['应急管理局 电话'])
        self.assertEqual(found['candidates'][0]['value'], '0997-5322339')
        self.assertTrue(any('应急管理局' in item['query']
                            for item in found['browser']['searches']))

    def test_city_level_queries_fill_directions_missing_at_county_level(self):
        city = '阿克苏地区'
        city_url = 'https://www.aks.gov.cn/zwgk/zfjg/yjglj.html'
        city_page = '阿克苏地区应急管理局\n联系电话：0997-2123456\n'
        calls = []

        def search(query, settings):
            calls.append(query)
            if query.startswith(city) and '应急管理局' in query:
                return result([city_url])
            return result([])

        lookup = DeepSeekContactLookup(
            settings=type('S', (), {'model': 'x'})(),
            fetcher=lambda target: city_page if target == city_url else (_ for _ in ()).throw(ValueError('no')),
            searcher=search,
            link_searcher=lambda query: [],
            html_fetcher=lambda url: (_ for _ in ()).throw(ValueError('offline')))
        found = lookup.discover(LOCATION, seeds=['应急管理局 电话'])
        values = {(item['organization'], item['value']) for item in found['candidates']}
        self.assertIn(('阿克苏地区应急管理局', '0997-2123456'), values)
        self.assertTrue(any(query.startswith('乌什县') for query in calls))
        self.assertTrue(any(query.startswith(city) for query in calls))

    def test_exact_lookup_binds_requirement_id(self):
        url = 'https://www.ws.gov.cn/zwgk/zfjg/20261101/i40620.html'
        lookup = self.lookup(lambda query, settings: result([url]),
                             lambda target: PAGE)
        response = lookup(LOCATION, [{'id': 'req-1', 'property_key': 'phone',
                                      'organization_name': '乌什县应急管理局'}])
        self.assertEqual(response['candidates'][0]['requirement_id'], 'req-1')
        self.assertIn(url, response['citations'])

    def test_embedded_info_urls_reads_xjcms_payload(self):
        page = ('{"title":"x","infoUrl":"https:\\/\\/www.ws.gov.cn\\/a\\/i1.html"},'
                '{"infoUrl":"https://example.com/i2.html"}')
        self.assertEqual(_embedded_info_urls(page, 'www.ws.gov.cn'),
                         ['https://www.ws.gov.cn/a/i1.html'])


if __name__ == '__main__':
    unittest.main()
