"""用 DeepSeek 联网搜索发现县乡应急联络单位，再抓政府原文核对。

搜索只负责找到“哪个单位、哪个页面”；电话和用途必须来自抓取到的政府页面，
搜索引用的 URL 过期（404）时回退到 Sogou/Baidu 找当前页面。结果仍按待核实处理。
"""
from __future__ import annotations

from concurrent.futures import (FIRST_COMPLETED, ThreadPoolExecutor,
                                TimeoutError as FuturesTimeout, as_completed, wait)
import html
import inspect
import json
import os
import re
import threading
import time
from urllib.parse import urlparse

import httpx

from app.enterprise_facts.web_search import SearchSettings, search_deepseek

from .browser_contacts import DISCOVERY_SEEDS, extract_block_contacts, extract_contacts
from .external_contacts import (
    allow_http,
    government_url,
    jurisdiction_prefixes,
    locality_name,
    organization_in_jurisdiction,
    read_government_html,
    read_government_page,
)


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _accepts_fetch_options(fetcher) -> bool:
    try:
        params = inspect.signature(fetcher).parameters
    except (TypeError, ValueError):
        return False
    return 'timeout' in params or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in params.values())


def _search_prefixes(location: str) -> list[str]:
    """先查目标县区，再查所属地级市（可用 EXTERNAL_CONTACT_CITY_LOOKUP=0 关闭）。"""
    prefixes = jurisdiction_prefixes(location)
    if os.getenv('EXTERNAL_CONTACT_CITY_LOOKUP', '1').strip().lower() in {'0', 'false', 'no'}:
        prefixes = prefixes[:1]
    return prefixes or [locality_name(location)]


VERSION = 'deepseek-contacts-v1'
_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
       '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
_GOV_URL = re.compile(r'https?://[^\s"\'<>]*gov\.cn[^\s"\'<>]*', re.I)
_FOOTER = ('政府网站标识码', '主办：', '承办：', '网站标识码')
_BAD_QUOTE = ('项目联系人', '项目联系电话', '采购单位联系方式', '中标', '招标公告',
              '公告时间', '评审专家')


def _gov_url(url: str) -> str | None:
    try:
        return government_url(html.unescape(url).rstrip('.,;)]}'))
    except ValueError:
        return None


def _extract_gov_links(page: str) -> list[str]:
    links = []
    for raw in _GOV_URL.findall(page or ''):
        url = _gov_url(raw)
        if url and url not in links:
            links.append(url)
    return links


_INFO_OBJECT = re.compile(r'\{[^{}]*"(?:infoUrl|infourl)"[^{}]*\}')
_RELEVANT = ('应急', '公安', '消防', '生态环境', '环境', '卫生健康', '医院', '医疗',
             '水利', '自然资源', '政府办公室', '人民政府')


def _embedded_info_entries(page: str, host: str) -> list[dict]:
    """xjcms 类门户把频道文章列表内嵌成 JSON（infoUrl），据此拿全机构页。"""
    entries = []
    for raw in _INFO_OBJECT.findall(page or ''):
        try:
            item = json.loads(raw)
        except (ValueError, TypeError):
            continue
        value = (item.get('infoUrl') or item.get('infourl') or '').replace('\\/', '/')
        try:
            government_url(value)
        except ValueError:
            continue
        if urlparse(value).hostname != host:
            continue
        if any(entry['url'] == value for entry in entries):
            continue
        entries.append({'url': value, 'title': str(item.get('title') or '')})
    return entries


def _embedded_info_urls(page: str, host: str) -> list[str]:
    return [entry['url'] for entry in _embedded_info_entries(page, host)]


def _relevance(entry: dict) -> int:
    title = entry.get('title') or ''
    return next((index for index, word in enumerate(_RELEVANT) if word in title),
                len(_RELEVANT))


def _engine_links(url: str, params: dict) -> list[str]:
    try:
        with httpx.Client(timeout=15, trust_env=False, follow_redirects=True,
                          headers={'User-Agent': _UA, 'Accept-Language': 'zh-CN,zh;q=0.9'}) as client:
            response = client.get(url, params=params)
            response.raise_for_status()
            return _extract_gov_links(response.text)
    except Exception:
        return []


def search_links(query: str) -> list[str]:
    """Bing 被反爬时的链接来源：Sogou 优先，Baidu 兜底。"""
    for links in (_engine_links('https://www.sogou.com/web', {'query': query}),
                  _engine_links('https://www.baidu.com/s', {'wd': query})):
        if links:
            return links
    return []


class DeepSeekContactLookup:
    """Discovery backend: search with DeepSeek, verify every number on a gov page."""

    def __init__(self, settings: SearchSettings | None = None, *, fetcher=None,
                 searcher=None, link_searcher=None, html_fetcher=None):
        self.settings = settings or SearchSettings.from_env()
        self.fetcher = fetcher or read_government_page
        self.searcher = searcher or search_deepseek
        self.link_searcher = link_searcher or search_links
        self.html_fetcher = html_fetcher or read_government_html
        self._page_fetch_options = _accepts_fetch_options(self.fetcher)
        self._html_fetch_options = _accepts_fetch_options(self.html_fetcher)
        self.page_timeout = _env_float('EXTERNAL_CONTACT_PAGE_TIMEOUT', 8.0)
        self.snapshots = {}
        self._lock = threading.RLock()

    def _fetch_html_bounded(self, url: str, timeout: float):
        if self._html_fetch_options:
            return self.html_fetcher(url, timeout=timeout, max_redirects=2)
        return self.html_fetcher(url)

    def _fetch_page_bounded(self, url: str):
        if self._page_fetch_options:
            return self.fetcher(url, timeout=self.page_timeout, max_redirects=2)
        return self.fetcher(url)

    def _fetch_parallel(self, urls: list[str], timeout: float,
                        deadline: float | None, workers: int) -> dict[str, str]:
        """Fetch directory URLs concurrently within a bounded wall-clock budget."""
        results: dict[str, str] = {}
        pending = [url for url in urls
                   if deadline is None or time.monotonic() < deadline]
        if not pending:
            return results
        pool = ThreadPoolExecutor(max_workers=max(1, workers))
        futures = {pool.submit(self._fetch_html_bounded, url, timeout): url
                   for url in pending}
        try:
            wait = timeout + 2
            if deadline is not None:
                wait = min(wait, max(0.1, deadline - time.monotonic()))
            for future in as_completed(futures, timeout=wait):
                url = futures[future]
                try:
                    results[url] = future.result()
                except Exception:
                    continue
        except FuturesTimeout:
            pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        return results

    def read_page(self, url):
        return self.snapshots[url]

    def __call__(self, location, demands):
        """Exact-name lookup for catalog gaps, using the same search+verify rules."""
        audit = dict(version=VERSION, status='searched', searches=[], pages=[],
                     errors=[], fallback=[])
        result = dict(candidates=[], citations=[], browser=audit)
        locality = locality_name(location)
        seen, tried, cited = set(), set(), []
        for req in (demands or [])[:10]:
            name = (req.get('organization_name') or '').strip()
            if not name:
                continue
            query = f'{locality} "{name}" 电话'
            urls = []
            try:
                response = self.searcher(query, self.settings)
                urls = [url for url in response.citations if _gov_url(url)]
                audit['searches'].append(dict(query=query, citations=len(response.citations)))
            except Exception as exc:
                audit['errors'].append(dict(query=query, error_type=type(exc).__name__))
            if not urls:
                urls = [link for link in self.link_searcher(f'{locality} {name} 电话')
                        if _gov_url(link)]
                audit['fallback'].append(dict(query=query, urls=len(urls)))
            for url in urls[:3]:
                if url in tried:
                    continue
                tried.add(url)
                cited.append(url)
                before = len(result['candidates'])
                self._ingest(url, location, audit, seen, result)
                for item in result['candidates'][before:]:
                    item['requirement_id'] = req['id']
        for page in audit['pages']:
            if page['url'] not in cited:
                cited.append(page['url'])
        result['citations'] = cited
        return result

    def _extract_candidates(self, text, url, location, expected_title=None):
        found = (extract_block_contacts(text, url, location)
                 + extract_contacts(text, url, location, []))
        items = []
        for item in found:
            quote = item.get('quote') or ''
            organization = item.get('organization') or ''
            if any(marker in quote for marker in _FOOTER):
                continue
            if any(marker in quote for marker in _BAD_QUOTE):
                continue
            if not organization_in_jurisdiction(organization, location):
                continue
            # 机构频道给出了文章标题；页脚/上一篇里的其他单位名不能冒充本页单位。
            if expected_title and organization not in expected_title and expected_title not in organization:
                continue
            items.append(item)
        return items

    def _commit_ingest(self, url, text, items, audit, seen, result):
        """Store one page's text and deduplicated candidates; caller holds the lock."""
        self.snapshots[url] = text
        audit['pages'].append(dict(url=url, text=text))
        added = 0
        for item in items:
            marker = (item['organization'], item['value'], url)
            if marker in seen:
                continue
            if len(result['candidates']) >= 40:
                break
            seen.add(marker)
            result['candidates'].append(item)
            added += 1
        return added

    def _ingest(self, url, location, audit, seen, result, expected_title=None):
        """Fetch one gov page and keep only contacts extractable from its text."""
        try:
            text = self._fetch_page_bounded(url)[:60000]
        except Exception as exc:
            with self._lock:
                audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
            return 0
        items = self._extract_candidates(text, url, location, expected_title)
        with self._lock:
            return self._commit_ingest(url, text, items, audit, seen, result)

    def _ingest_many(self, entries, location, audit, seen, result, *, tried,
                     page_cap, deadline=None, budget_deadline=None, workers=3):
        """Fetch and ingest a batch of ``(url, expected_title)`` pairs concurrently."""
        claimed = []
        for url, title in entries:
            with self._lock:
                if len(tried) >= page_cap or len(result['candidates']) >= 40:
                    break
                now = time.monotonic()
                if ((deadline is not None and now >= deadline)
                        or (budget_deadline is not None and now >= budget_deadline)):
                    break
                if url in tried:
                    continue
                tried.add(url)
                claimed.append((url, title))
        if not claimed:
            return

        def over_budget():
            now = time.monotonic()
            return ((deadline is not None and now >= deadline)
                    or (budget_deadline is not None and now >= budget_deadline))

        def one(pair):
            url, title = pair
            if over_budget():
                # 未抓取的 URL 不占用 tried，把名额和时间留给后续定向搜索。
                with self._lock:
                    tried.discard(url)
                return
            try:
                text = self._fetch_page_bounded(url)[:60000]
            except Exception as exc:
                with self._lock:
                    audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
                return
            items = self._extract_candidates(text, url, location, title)
            with self._lock:
                self._commit_ingest(url, text, items, audit, seen, result)

        if workers > 1 and len(claimed) > 1:
            with ThreadPoolExecutor(max_workers=min(workers, len(claimed))) as pool:
                list(pool.map(one, claimed))
        else:
            for pair in claimed:
                one(pair)

    def _portal_directory(self, hosts, audit, *, deadline=None, timeout=6.0, workers=3):
        """Read the portal's agency/institution channels; xjcms embeds article lists."""
        by_url, sources = {}, []
        paths = ('/zwgk/zfjg/', '/zwgk/zfjg/index.html',
                 '/zwgk/ggqsydwxxgk/', '/zwgk/ggqsydwxxgk/index.html')
        normalized = [entry if isinstance(entry, dict) else {'host': str(entry), 'scheme': 'https'}
                      for entry in hosts or []]
        for entry in normalized[:2]:
            host = str(entry.get('host') or '').strip()
            if not host:
                continue
            primary = str(entry.get('scheme') or 'https').lower()
            schemes = [primary]
            alternate = 'http' if primary == 'https' else 'https'
            if alternate == 'http' and not allow_http():
                alternate = None
            if alternate and alternate not in schemes:
                schemes.append(alternate)
            host_found = False
            for scheme in schemes:
                if deadline is not None and time.monotonic() >= deadline:
                    break
                urls = [f'{scheme}://{host}{path}' for path in paths]
                fetched = self._fetch_parallel(urls, timeout, deadline, workers)
                for url in urls:
                    page = fetched.get(url)
                    if not page:
                        continue
                    entries = _embedded_info_entries(page, host)
                    if entries:
                        host_found = True
                        sources.append(url)
                        for item in entries:
                            by_url.setdefault(item['url'], item)
                if host_found:
                    break
        if by_url:
            found = sorted(by_url.values(), key=_relevance)
            audit['directory'] = dict(urls=sources, articles=len(found))
            return found
        audit['directory'] = dict(status='not_found')
        return []

    def _portal_hosts(self, location, audit):
        """Reveal county and parent-city portal hosts together with their schemes."""
        entries = []

        def host_entry(url):
            if not _gov_url(url):
                return None
            parsed = urlparse(url)
            if not parsed.hostname:
                return None
            return (parsed.hostname, (parsed.scheme or 'https').lower())

        def search(prefix):
            query = f'{prefix} 人民政府 官网'
            found = []
            try:
                response = self.searcher(query, self.settings)
                with self._lock:
                    audit['searches'].append(dict(query=query, citations=len(response.citations)))
                for url in response.citations or []:
                    entry = host_entry(url)
                    if entry:
                        found.append(entry)
            except Exception as exc:
                with self._lock:
                    audit['errors'].append(dict(query=query, error_type=type(exc).__name__))
            return found

        prefixes = _search_prefixes(location)
        if len(prefixes) > 1:
            with ThreadPoolExecutor(max_workers=len(prefixes)) as pool:
                for found in pool.map(search, prefixes):
                    entries.extend(found)
        else:
            for found in map(search, prefixes):
                entries.extend(found)
        if not entries:
            query = f'{locality_name(location)} 人民政府'
            links = [link for link in self.link_searcher(query) if _gov_url(link)]
            with self._lock:
                audit['fallback'].append(dict(query=query, urls=len(links)))
            for url in links:
                entry = host_entry(url)
                if entry:
                    entries.append(entry)
        hosts, seen = [], set()
        for host, scheme in entries:
            if host in seen:
                continue
            seen.add(host)
            hosts.append({'host': host, 'scheme': scheme})
        return hosts

    @staticmethod
    def _covered(seed, candidates):
        organizations = ' '.join(item.get('organization') or '' for item in candidates)
        for key, marker in (('消防', '消防'), ('公安', '公安'), ('应急', '应急'),
                            ('生态环境', '生态环境'), ('医院', '医院'),
                            ('人民政府', '人民政府')):
            if key in seed:
                return marker in organizations
        return re.sub(r'\s*电话$', '', seed) in organizations

    def discover(self, location, seeds=None, *, max_queries=10, max_pages=12,
                 budget_seconds=None):
        budget_seconds = (float(budget_seconds) if budget_seconds is not None
                          else _env_float('EXTERNAL_CONTACT_DISCOVERY_BUDGET', 300.0))
        directory_budget = min(
            budget_seconds,
            _env_float('EXTERNAL_CONTACT_DIRECTORY_BUDGET', 60.0))
        directory_timeout = _env_float('EXTERNAL_CONTACT_DIRECTORY_TIMEOUT', 6.0)
        workers = _env_int('EXTERNAL_CONTACT_HTTP_WORKERS', 3)
        search_workers = _env_int('EXTERNAL_CONTACT_SEARCH_WORKERS', 4)
        audit = dict(version=VERSION, status='searched', searches=[], pages=[],
                     errors=[], fallback=[])
        result = dict(candidates=[], citations=[], browser=audit)
        prefixes = _search_prefixes(location)
        seeds = list(seeds or DISCOVERY_SEEDS)[:max_queries]
        page_cap = max(max_pages, 40)
        started = time.monotonic()
        budget_deadline = started + budget_seconds

        # 门户目录只占独立子预算，超时即放弃，把剩余时间留给下方定向搜索。
        directory_deadline = started + directory_budget
        tried, seen = set(), set()
        hosts = self._portal_hosts(location, audit)
        if hosts:
            entries = self._portal_directory(
                hosts, audit, deadline=directory_deadline,
                timeout=directory_timeout, workers=workers)
            self._ingest_many(
                [(entry['url'], entry.get('title')) for entry in entries[:40]],
                location, audit, seen, result, tried=tried, page_cap=page_cap,
                deadline=directory_deadline, budget_deadline=budget_deadline,
                workers=workers)

        # 机构目录不覆盖的单位再做定向搜索：先县区，未被覆盖的方向再补查所属市。
        # 同层级方向相互独立，按小并发执行；每完成一个再根据已得候选决定下一个
        # 是否仍需查询，保留“已覆盖则跳过”的省调用逻辑和整体时间预算。
        def run_seed(prefix, seed):
            if time.monotonic() >= budget_deadline:
                return
            with self._lock:
                if len(tried) >= page_cap or self._covered(seed, result['candidates']):
                    return
            query = f'{prefix} {seed} 政府官网'
            urls = []
            try:
                response = self.searcher(query, self.settings)
                urls = [url for url in response.citations if _gov_url(url)]
                with self._lock:
                    audit['searches'].append(dict(query=query, citations=len(response.citations)))
            except Exception as exc:
                with self._lock:
                    audit['errors'].append(dict(query=query, error_type=type(exc).__name__))
            tried_fallback = False
            pending = list(dict.fromkeys(urls))[:2]
            if not pending:
                tried_fallback = True
                fallback = [link for link in self.link_searcher(f'{prefix} {seed}')
                            if _gov_url(link)]
                with self._lock:
                    audit['fallback'].append(dict(query=query, urls=len(fallback)))
                pending = fallback[:2]
            index = 0
            while index < len(pending):
                with self._lock:
                    if (len(tried) >= page_cap
                            or time.monotonic() >= budget_deadline):
                        break
                    url = pending[index]
                    index += 1
                    if url in tried:
                        continue
                    tried.add(url)
                added = self._ingest(url, location, audit, seen, result)
                # 引用过期（404）或页面没有可核对号码时，用当前搜索补链接再抓一次。
                if added == 0 and not tried_fallback:
                    tried_fallback = True
                    fallback = [link for link in self.link_searcher(f'{prefix} {seed}')
                                if _gov_url(link)]
                    with self._lock:
                        audit['fallback'].append(dict(query=query, urls=len(fallback)))
                    pending.extend(link for link in fallback[:2] if link not in tried)

        for prefix in prefixes:
            if time.monotonic() >= budget_deadline:
                break
            pending_seeds = list(seeds)
            in_flight = {}
            with ThreadPoolExecutor(max_workers=max(1, search_workers)) as pool:
                def submit_next():
                    while pending_seeds and len(in_flight) < max(1, search_workers):
                        if time.monotonic() >= budget_deadline:
                            pending_seeds.clear()
                            break
                        seed = pending_seeds.pop(0)
                        with self._lock:
                            if len(tried) >= page_cap:
                                pending_seeds.clear()
                                break
                            if self._covered(seed, result['candidates']):
                                continue
                        future = pool.submit(run_seed, prefix, seed)
                        in_flight[future] = seed
                submit_next()
                while in_flight:
                    done, _ = wait(list(in_flight), return_when=FIRST_COMPLETED)
                    for future in done:
                        in_flight.pop(future)
                        future.result()
                    submit_next()
        result['citations'] = [page['url'] for page in audit['pages']]
        return result
