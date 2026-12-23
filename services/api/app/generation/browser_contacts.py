"""Bounded browser search and conservative contact rules; no language model."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import html
import ipaddress
import os
import re
import socket
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import httpx

from .external_contacts import (allow_http, government_url, locality_name,
                                organization_in_jurisdiction, read_government_html)

VERSION = 'browser-contacts-v1'
PHONE = re.compile(r'(?<!\d)(?:0\d{2,3}[- ]?\d{7,8}|1[3-9]\d{9}|123\d{2}|110|119|120)(?!\d)')
PURPOSE = re.compile(r'24小时(?:应急)?(?:值班|值守)电话|应急(?:值班|值守)电话|值班电话|值守电话|办公电话|联系电话|联系方式|咨询电话|电话')
ORGANIZATION = re.compile(r'[\u4e00-\u9fff（）()·]{3,70}?(?:人民政府|消防救援大队|消防救援支队|公安局|管理局|分局|环境局|监督管理局|卫生健康委员会|委员会|卫生院|医院|急救中心|救援中心|办公室|局)')


def government_links(hrefs):
    """Bing may wrap target URLs in base64; never follow arbitrary redirects."""
    result = []
    for href in hrefs:
        try:
            parsed = urlparse(href)
            if parsed.hostname in {'www.bing.com', 'cn.bing.com', 'bing.com'} and parsed.path == '/ck/a':
                token = parse_qs(parsed.query).get('u', [''])[0]
                if not token.startswith('a1'):
                    continue
                raw = token[2:]
                href = base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)).decode()
            parsed = urlparse(href)
            href = urlunparse(parsed._replace(fragment=''))
            government_url(href)
            if href not in result:
                result.append(href)
        except (ValueError, TypeError, UnicodeError):
            continue
    return result


def extract_contacts(text, url, location, demands):
    """Only self-contained rows/paragraphs with one phone and one agency.

    Never stitch headings to later rows: ambiguous material is left for review.
    Purpose labels are copied, not inferred to be emergency/24-hour service.
    """
    candidates = []
    for raw in re.split(r'[\r\n。；;]+', text[:60000]):
        quote = raw.strip()
        if not quote or len(quote) > 500:
            continue
        phones = PHONE.findall(quote)
        purpose = PURPOSE.search(quote)
        agencies = ORGANIZATION.findall(quote)
        if len(phones) != 1 or not purpose or len(agencies) != 1:
            continue
        organization = agencies[0]
        if not organization_in_jurisdiction(organization, location):
            continue
        for req in demands:
            expected = req.get('organization_name')
            if expected and expected != organization:
                continue
            candidates.append(dict(requirement_id=req['id'], organization=organization,
                value=organization if req['property_key'] == 'name' else phones[0],
                url=url, quote=quote, purpose=purpose.group()))
    return candidates


def extract_block_contacts(text, url, location):
    """Pair an agency heading with the contact line that follows it.

    Government introduction pages put the unit name in a heading and the phone
    one or two lines below, so the single-line rule in ``extract_contacts``
    never matches there. The quote spans the heading through the phone line and
    is therefore still a contiguous slice of the page text.
    """
    # Official names may use the county stem without the 县/区 suffix
    # (e.g. a city bureau's county branch), or belong to the parent city.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    found = []
    for index, line in enumerate(lines):
        phones = PHONE.findall(line)
        purpose = PURPOSE.search(line)
        end = index
        # 有些页面把“联系方式：”和号码拆成两行；只在下一行是纯号码时合并。
        if not phones and purpose and index + 1 < len(lines):
            following = lines[index + 1]
            following_phones = PHONE.findall(following)
            if len(following_phones) == 1 and len(following) <= 20 and not PURPOSE.search(following):
                phones = following_phones
                line = line + following
                end = index + 1
        # 县政府机构页常把地址、负责人、联系方式、办公时间写在同一行；
        # 120 字符会漏掉这类主联系方式，放宽到 300 字符仍要求只有一个号码。
        if len(phones) != 1 or len(line) > 300:
            continue
        if not purpose:
            continue
        heading = None
        for back in range(index - 1, max(-1, index - 30), -1):
            candidate = lines[back]
            if PHONE.search(candidate) or len(candidate) > 60:
                continue
            match = ORGANIZATION.fullmatch(candidate.strip(' ：:'))
            if match and organization_in_jurisdiction(match.group(), location):
                heading = back
                break
        if heading is None:
            continue
        quote_lines = lines[heading:end + 1]
        if sum(len(part) for part in quote_lines) > 800:
            continue
        found.append(dict(organization=lines[heading].strip(' ：:'), value=phones[0], url=url,
                          quote='\n'.join(quote_lines), purpose=purpose.group()))
    return found


_ANCHOR = re.compile(r'<a\b[^>]*?href\s*=\s*["\']([^"\']+)["\'][^>]*>(.*?)</a\s*>',
                     re.S | re.I)


# Navigation labels that lead to the county's agency directory. Only the label
# vocabulary is fixed; the actual agency names come from the pages themselves.
DIRECTORY_WORDS = ('机构设置', '机构职能', '法定主动公开', '政府信息公开', '政务公开',
                   '县直部门', '部门信息', '公开机构', '政府机构', '组织机构')
# Agencies a county environmental plan normally needs, used only to order which
# directory entries to fetch first when the page count is capped. Departments
# outside these categories (统计、文旅、教育…) fall below the cap.
UNIT_KEYWORDS = ('生态环境', '应急', '消防', '公安', '卫生健康', '人民医院', '医院',
                 '政府办公室', '人民政府', '城乡水务', '水务', '气象', '交通运输',
                 '市场监督', '自然资源', '综合执法', '综合行政')
DIRECTORY_LIMIT, UNIT_LIMIT = 8, 12


def page_links(page, base):
    """Same-page anchors with visible text, resolved to absolute URLs.

    Regex rather than HTMLParser: county portals ship unclosed tags, and a
    stray <script> would otherwise hide every following link.
    """
    links, seen = [], set()
    for href, inner in _ANCHOR.findall(page):
        label = re.sub(r'<[^>]+>', '', inner)
        label = re.sub(r'\s+', '', html.unescape(label))
        href = href.strip()
        if not label or href.lower().startswith(('javascript:', 'mailto:', 'tel:')):
            continue
        url = urlunparse(urlparse(urljoin(base, html.unescape(href)))._replace(fragment=''))
        if url in seen:
            continue
        seen.add(url)
        links.append((url, label))
    return links


def _organization_label(label):
    text = label.strip(' ：:')
    return 3 <= len(text) <= 40 and bool(ORGANIZATION.fullmatch(text))


def _directory_label(label):
    return any(word in label for word in DIRECTORY_WORDS)


def _directory_priority(label):
    """Lower is fetched first; specific agency directories before year reports."""
    for rank, keys in enumerate((('机构设置', '机构职能', '组织机构', '政府机构'),
                                 ('县直部门', '部门信息', '公开机构', '政府部门'),
                                 ('法定主动公开',),
                                 ('政务公开', '政府信息公开'))):
        if any(key in label for key in keys):
            return rank
    return 9


def _unit_url_score(url):
    """Column pages are the department introductions; articles are reports."""
    return 1 if '/col/' in urlparse(url).path else 0


def _purpose_rank(purpose):
    """Higher is better; mirrors the roster rule (office line, never fax)."""
    if '传真' in purpose:
        return -1
    for rank, keys in enumerate((('办公',), ('联系',), ('值班', '值守'),
                                 ('咨询',), ('投诉', '举报'), ('电话',)), start=1):
        if any(key in purpose for key in keys):
            return 10 - rank
    return 0


# Categories that a county-level environmental plan normally lists. Names are
# discovered from government pages; only the category words are fixed here.
DISCOVERY_SEEDS = (
    '生态环境局 电话', '应急管理局 电话', '消防救援大队 电话', '公安局 电话',
    '人民政府 电话', '人民医院 电话', '政府信息公开 机构 联系电话',
    '生态环境分局 电话', '派出所 电话', '机构简介 办公电话',
)


@dataclass(frozen=True)
class BrowserSettings:
    headless: bool = True
    channel: str | None = None
    timeout_ms: int = 15000
    allow_fake_ip: bool = False

    @classmethod
    def from_env(cls):
        channel = os.getenv('EXTERNAL_CONTACT_BROWSER_CHANNEL', '').strip() or None
        if channel not in {None, 'chrome', 'msedge'}:
            raise ValueError('external_browser_channel_invalid')
        return cls(headless=os.getenv('EXTERNAL_CONTACT_BROWSER_HEADLESS', '1').lower() not in {'0', 'false', 'no'},
                   channel=channel,
                   timeout_ms=int(os.getenv('EXTERNAL_CONTACT_BROWSER_TIMEOUT_MS', '15000')),
                   allow_fake_ip=os.getenv('EXTERNAL_CONTACT_BROWSER_ALLOW_FAKE_IP', '0').lower() in {'1', 'true', 'yes'})


class PlaywrightSession:
    """Fresh context, no saved logins, bounded navigation, no CAPTCHA bypass."""
    def __init__(self, settings):
        from playwright.sync_api import sync_playwright
        self.driver = sync_playwright().start()
        self.settings = settings
        try:
            # Chromium silently upgrades http:// to https://; county sites that
            # only serve HTTP then fail as ERR_BLOCKED_BY_CLIENT. Disable the
            # upgrade only when plain HTTP sources are explicitly allowed.
            # 关闭 HTTPS 升级还不够：Edge 仍会把纯 HTTP 的政府站点判为不安全而拦截
            # （ERR_BLOCKED_BY_CLIENT）。仅在显式允许 HTTP 来源时放开不安全内容。
            args = (['--disable-features=HttpsUpgrades,HttpsFirstBalancedModeAutoEnable,'
                     'HttpsFirstModeV2', '--allow-running-insecure-content']
                    if allow_http() else [])
            self.browser = self.driver.chromium.launch(headless=settings.headless,
                                                       channel=settings.channel, args=args)
            self.context = self.browser.new_context(accept_downloads=False, service_workers='block', locale='zh-CN')
            self.context.set_default_timeout(settings.timeout_ms)
            self.context.set_default_navigation_timeout(settings.timeout_ms)
            self.allowed_hosts = set()
            self.addresses = {}
            self.context.route('**/*', self._route)
            self.page = self.context.new_page()
        except Exception:
            self.close()
            raise

    def _route(self, route):
        request = route.request
        try:
            parsed = urlparse(request.url)
            host = parsed.hostname
            https_ok = parsed.scheme == 'https' and parsed.port in (None, 443)
            http_ok = allow_http() and parsed.scheme == 'http' and parsed.port in (None, 80)
            if (not (https_ok or http_ok) or not host or parsed.username or parsed.password):
                return route.abort()
            if request.resource_type in {'image', 'media', 'font'}:
                return route.abort()
            if request.is_navigation_request():
                if self.allowed_hosts:
                    if host not in self.allowed_hosts:
                        return route.abort()
                else:
                    government_url(request.url)
            if host not in self.addresses:
                port = parsed.port or (443 if parsed.scheme == 'https' else 80)
                self.addresses[host] = [item[4][0] for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
            trusted_host = (host == 'gov.cn' or host.endswith('.gov.cn')
                            or host == 'bing.com' or host.endswith('.bing.com'))
            def public(address):
                ip = ipaddress.ip_address(address)
                return ip.is_global or (self.settings.allow_fake_ip and trusted_host
                    and ip.version == 4 and ip in ipaddress.ip_network('198.18.0.0/15'))
            if not self.addresses[host] or any(not public(ip) for ip in self.addresses[host]):
                return route.abort()
            route.continue_()
        except Exception:
            route.abort()

    def search(self, query):
        self.allowed_hosts = {'www.bing.com', 'cn.bing.com', 'bing.com'}
        url = 'https://www.bing.com/search?' + urlencode({'q': query})
        try:
            response = self.page.goto(url, wait_until='domcontentloaded')
        except Exception as exc:  # Bing 重定向/中断时由调用方重建会话重试
            raise ValueError('browser_search_failed') from exc
        if response and response.status >= 400:
            raise ValueError('browser_search_http_error')
        self.page.locator('body').wait_for()
        # Search engines may render links after DOMContentLoaded. A missing
        # result container is handled as empty results, not as source evidence.
        try:
            self.page.locator('#b_results, #b_captcha').first.wait_for(timeout=5000)
        except Exception:
            pass
        anchors = self.page.locator('#b_results h2 a')
        links = anchors.evaluate_all('(links) => links.map(a => a.href)')
        items = anchors.evaluate_all(
            '(links) => links.map(a => ({href: a.href, title: a.innerText || ""}))')
        return dict(url=self.page.url, text=self.page.locator('body').inner_text()[:60000],
                    links=links, items=items)

    def read(self, url):
        government_url(url)
        self.allowed_hosts = set()
        response = self.page.goto(url, wait_until='domcontentloaded')
        if response and (response.status >= 400 or 'text/html' not in response.headers.get('content-type', '')):
            raise ValueError('browser_source_http_error')
        government_url(self.page.url)
        # innerText preserves paragraph/row boundaries; headers are never joined
        # to phone-only paragraphs by the extraction rules.
        text = self.page.locator('body').inner_text()
        if len(text) > 60000:
            text = text[:60000]
        return dict(url=self.page.url, title=self.page.title(), text=text)

    def close(self):
        try:
            if hasattr(self, 'browser'):
                self.browser.close()
        finally:
            self.driver.stop()


def _captcha(snapshot):
    text = snapshot.get('text', '')
    return (bool(re.search(r'captcha|/challenge', snapshot.get('url', ''), re.I))
            or bool(re.search(r'请输入验证码|请完成验证码|验证您是人类|验证你是人类|verify you are human|one last step', text, re.I)))


# 标题里出现这些词的结果更可能是“联系方式”页，优先打开。
_CONTACT_TITLE = re.compile(r'联系方式|联系|电话|机构设置|内设机构|领导|分工|部门职责|政务公开')


def _location_hint(location: str) -> str:
    """把完整地址收敛到市/县一级。

    街道、镇级前缀会把搜索结果带偏（实测会返回无关站点），查询里只用
    “省+市+县/区” 即可。
    """
    text = (location or '').strip()
    cuts = [text.rfind(marker) for marker in ('县', '区', '市') if marker in text]
    return text[: max(cuts) + 1] if cuts else text


class BrowserLookup:
    def __init__(self, settings=None, *, session_factory=None):
        self.settings = settings or BrowserSettings.from_env()
        self.session_factory = session_factory or (lambda: PlaywrightSession(self.settings))
        self.snapshots = {}

    def read_page(self, url):
        return self.snapshots[url]

    def __call__(self, location, demands):
        self.snapshots = {}
        audit = dict(version=VERSION, status='searched', searches=[], pages=[], errors=[])
        result = dict(candidates=[], citations=[], browser=audit)
        hint = _location_hint(location)
        queries = []
        for req in demands:
            topics = [req['organization_name'] + ' 联系电话'] if req.get('organization_name') else [
                '部门 联系电话', '生态环境 联系电话', '应急管理 值班电话']
            for topic in topics:
                # 短查询命中率明显更高：完整地址前缀会把搜索结果带偏。
                for query in (f'{topic} site:gov.cn', f'{hint} {topic} site:gov.cn'):
                    if query not in queries:
                        queries.append(query)
        session = None
        tried, seen, started = set(), set(), time.monotonic()
        retried = False
        try:
            session = self.session_factory()
            for query in queries[:4]:
                if len(tried) >= 3 or time.monotonic() - started >= 60:
                    break
                try:
                    search = session.search(query)
                except ValueError as exc:
                    # Bing 重定向或连接中断：重建一次会话再试同一条查询。
                    if retried or str(exc) != 'browser_search_failed':
                        raise
                    retried = True
                    session.close()
                    session = self.session_factory()
                    search = session.search(query)
                audit['searches'].append(dict(query=query, url=search['url']))
                if _captcha(search):
                    audit['status'] = 'captcha_required'
                    break
                titles = {item.get('href'): item.get('title') or ''
                          for item in (search.get('items') or []) if isinstance(item, dict)}
                links = government_links(search['links'])
                # 标题像“联系方式/机构设置/领导分工”的页面优先打开。
                links.sort(key=lambda url: 0 if _CONTACT_TITLE.search(titles.get(url, '')) else 1)
                if not links:
                    audit['errors'].append(dict(reason='no_government_results'))
                for url in links:
                    if url in tried:
                        continue
                    if len(tried) >= 3 or time.monotonic() - started >= 60:
                        break
                    tried.add(url)
                    try:
                        snapshot = session.read(url)
                        government_url(snapshot['url'])
                        if _captcha(snapshot):
                            audit['status'] = 'captcha_required'
                            return result
                        text = snapshot['text'][:60000]
                        self.snapshots[url] = text
                        result['citations'].append(url)
                        audit['pages'].append(dict(snapshot, requested_url=url, text=text))
                        for item in extract_contacts(text, url, location, demands):
                            marker = tuple(item[key] for key in ('requirement_id', 'organization', 'value', 'url'))
                            if marker not in seen and len(result['candidates']) < 20:
                                seen.add(marker)
                                result['candidates'].append(item)
                    except Exception as exc:
                        audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
        except Exception as exc:
            audit['status'] = 'unavailable'
            audit['errors'].append(dict(error_type=type(exc).__name__))
        finally:
            if session:
                try:
                    session.close()
                except Exception as exc:
                    audit['errors'].append(dict(reason='browser_close_failed', error_type=type(exc).__name__))
        return result

    def discover(self, location, seeds=None, *, max_queries=8, max_pages=8, budget_seconds=180):
        """Find which local agencies publish contacts, then read their numbers.

        Unlike ``__call__`` this does not require the caller to know unit names:
        category words drive the search and the agency name comes from the page.
        """
        self.snapshots = {}
        audit = dict(version=VERSION, status='searched', searches=[], pages=[], errors=[])
        result = dict(candidates=[], citations=[], browser=audit)
        seeds = list(seeds or DISCOVERY_SEEDS)
        # Bing matches county-level queries far better than the full province
        # prefix, which tends to return generic provincial portals.
        locality = locality_name(location)
        queries = [f'{locality} {seed}' for seed in seeds][:max_queries]
        session = None
        tried, seen, started = set(), set(), time.monotonic()
        try:
            session = self.session_factory()
            for query in queries:
                if len(tried) >= max_pages or time.monotonic() - started >= budget_seconds:
                    break
                search = session.search(query)
                audit['searches'].append(dict(query=query, url=search['url']))
                if _captcha(search):
                    audit['status'] = 'captcha_required'
                    break
                links = government_links(search['links'])
                if not links:
                    audit['errors'].append(dict(reason='no_government_results', query=query))
                for url in links[:3]:
                    if url in tried:
                        continue
                    if len(tried) >= max_pages or time.monotonic() - started >= budget_seconds:
                        break
                    tried.add(url)
                    try:
                        snapshot = session.read(url)
                        government_url(snapshot['url'])
                        if _captcha(snapshot):
                            audit['status'] = 'captcha_required'
                            return result
                        text = snapshot['text'][:60000]
                        self.snapshots[url] = text
                        result['citations'].append(url)
                        audit['pages'].append(dict(snapshot, requested_url=url, text=text))
                        for item in (extract_block_contacts(text, url, location)
                                     + extract_contacts(text, url, location, [])):
                            marker = (item['organization'], item['value'], url)
                            if marker not in seen and len(result['candidates']) < 30:
                                seen.add(marker)
                                result['candidates'].append(item)
                    except Exception as exc:
                        audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
        except Exception as exc:
            audit['status'] = 'unavailable'
            audit['errors'].append(dict(error_type=type(exc).__name__))
        finally:
            if session:
                try:
                    session.close()
                except Exception as exc:
                    audit['errors'].append(dict(reason='browser_close_failed', error_type=type(exc).__name__))
        return result


HTTP_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
           '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
_LINK = re.compile(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"', re.I)


class HttpLookup:
    """Parallel Bing + page fetch without a browser.

    County agency pages are static HTML; fetching them over HTTP is much faster
    than driving a browser tab per page, and lets searches/pages run concurrently.
    The same source rules apply: .gov.cn only, public address only, text kept for
    quote verification.
    """

    def __init__(self, *, workers=3, timeout=15.0):
        self.workers, self.timeout, self.snapshots = workers, timeout, {}

    def read_page(self, url):
        return self.snapshots[url]

    def _search(self, client, query):
        response = client.get('https://www.bing.com/search',
                              params={'q': query, 'mkt': 'zh-CN'},
                              headers={'User-Agent': HTTP_UA,
                                       'Accept-Language': 'zh-CN,zh;q=0.9'})
        if response.status_code >= 400:
            raise ValueError('browser_search_http_error')
        if re.search(r'captcha|/challenge|验证您是人类', response.text, re.I):
            raise ValueError('captcha_required')
        return [html.unescape(link) for link in _LINK.findall(response.text)]

    def _read(self, url):
        from .external_contacts import read_government_page
        return read_government_page(url)

    def _read_html(self, url):
        return read_government_html(url)

    def _portal(self, links, locality):
        """Pick the county portal among result hosts, checked by its title."""
        from collections import Counter
        hosts = Counter(urlparse(url).hostname or '' for url in links)
        titles = {}
        for host, _ in hosts.most_common(3):
            sample = next(url for url in links if urlparse(url).hostname == host)
            portal = f'{urlparse(sample).scheme}://{host}/'
            try:
                page = self._read_html(portal)
            except Exception:
                continue
            match = re.search(r'<title[^>]*>(.*?)</title>', page, re.S | re.I)
            title = re.sub(r'\s+', '', html.unescape(match.group(1))) if match else ''
            titles[portal] = title
            if locality in title:
                return portal, page
        return None, None

    def _directory(self, location, links, audit):
        """Crawl the portal's agency directory and read each unit's page.

        County portals publish one "机构设置" page listing every department,
        and each department page carries its own 办公电话. That is a stable,
        complete source; search hits alone only surface a few of them.
        """
        from concurrent.futures import as_completed
        locality = locality_name(location, strip_suffix=True)
        portal, home = self._portal(links, locality)
        if not portal:
            audit.setdefault('directory', {'status': 'portal_not_found'})
            return []
        host = urlparse(portal).hostname
        info = {'portal': portal, 'directories': [], 'units': [], 'status': 'ok'}
        audit['directory'] = info
        units = {}

        def take(page, base):
            for url, label in page_links(page, base):
                if urlparse(url).hostname != host or not _organization_label(label):
                    continue
                # A department's own column page beats a yearly-report article
                # that happens to be headed with its name.
                if label not in units or _unit_url_score(url) > _unit_url_score(units[label]):
                    units[label] = url

        take(home, portal)
        # Portals usually nest the directory two hops down: 政务公开 →
        # 法定主动公开内容 → 机构设置. Visit the most specific labels first;
        # 政府信息公开年报/指南 come last and mostly lead to news lists.
        seen = {portal}
        queue = [(url, label) for url, label in page_links(home, portal)
                 if urlparse(url).hostname == host and _directory_label(label)]
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            while queue and len(info['directories']) < DIRECTORY_LIMIT:
                queue.sort(key=lambda item: _directory_priority(item[1]))
                # Only the best label class available, so generic 政府信息公开
                # pages cannot crowd out 机构设置 before it is discovered.
                best = _directory_priority(queue[0][1])
                batch = [item for item in queue if _directory_priority(item[1]) == best][:2]
                queue = [item for item in queue if item not in batch]
                pending = {pool.submit(self._read_html, url): url for url in
                           [url for url, _ in batch] if url not in seen}
                seen.update(url for url, _ in batch)
                for future in as_completed(pending):
                    url = pending[future]
                    try:
                        page = future.result()
                    except Exception as exc:
                        audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
                        continue
                    info['directories'].append(url)
                    take(page, url)
                    queue.extend((link, label) for link, label in page_links(page, url)
                                 if urlparse(link).hostname == host and link not in seen
                                 and _directory_label(label))
                    # Keep the highest-priority links; a long page can add more
                    # than the cap, and truncation must not drop 机构设置.
                    queue.sort(key=lambda item: _directory_priority(item[1]))
                    deduped = {}
                    for link, label in queue:
                        deduped.setdefault(link, label)
                    queue = sorted(deduped.items(),
                                   key=lambda item: _directory_priority(item[1]))[:10]
        ordered = sorted(units.items(), key=lambda item: 0 if any(
            word in item[0] for word in UNIT_KEYWORDS) else 1)
        info['units'] = [name for name, _ in ordered[:UNIT_LIMIT]]
        candidates = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            pending = {pool.submit(self._read, units[name]): name for name in info['units']}
            for future in as_completed(pending):
                name, url = pending[future], units[pending[future]]
                try:
                    text = future.result()[:60000]
                except Exception as exc:
                    audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
                    continue
                self.snapshots[url] = text
                audit['pages'].append({'url': url, 'text': text})
                found = extract_block_contacts(text, url, location)
                # One row per department page: its own office phone, not the
                # subordinate stations also listed further down the page.
                found.sort(key=lambda item: (0 if name in item['organization']
                                             or item['organization'] in name else 1,
                                             -_purpose_rank(item['purpose'])))
                candidates.extend(found[:1])
        return candidates

    def _collect(self, links, location, audit, demands=None):
        from concurrent.futures import as_completed
        candidates = []
        pages = list(dict.fromkeys(links))
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            pending = {pool.submit(self._read, url): url for url in pages}
            for future in as_completed(pending):
                url = pending[future]
                try:
                    text = future.result()
                    text = text[:60000]
                    self.snapshots[url] = text
                    audit['pages'].append({'url': url, 'text': text})
                    found = extract_block_contacts(text, url, location)
                    if demands:
                        found += extract_contacts(text, url, location, demands)
                    candidates.extend(found)
                except Exception as exc:
                    audit['errors'].append(dict(url=url, error_type=type(exc).__name__))
        return candidates

    def discover(self, location, seeds=None, *, max_queries=10, max_pages=12, budget_seconds=90):
        self.snapshots = {}
        audit = dict(version=VERSION, status='searched', searches=[], pages=[], errors=[])
        result = dict(candidates=[], citations=[], browser=audit)
        locality = locality_name(location)
        queries = [f'{locality} {seed}' for seed in (seeds or DISCOVERY_SEEDS)][:max_queries]
        started = time.monotonic()
        links, errors = [], []
        with httpx.Client(timeout=self.timeout, follow_redirects=True, trust_env=False,
                          limits=httpx.Limits(max_connections=self.workers * 2)) as client:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                pending = {pool.submit(self._search, client, query): query for query in queries}
                from concurrent.futures import as_completed
                for future in as_completed(pending):
                    query = pending[future]
                    try:
                        found = future.result()
                        audit['searches'].append(dict(query=query, results=len(found)))
                        links.extend(government_links(found))
                    except Exception as exc:
                        audit['errors'].append(dict(query=query, error_type=type(exc).__name__))
        if time.monotonic() - started >= budget_seconds:
            audit['status'] = 'time_budget_exceeded'
        links = list(dict.fromkeys(links))[:max_pages]
        for item in self._collect(links, location, audit):
            marker = (item['organization'], item['value'], item['url'])
            if marker in seen_keys(result):
                continue
            result['candidates'].append(item)
            if len(result['candidates']) >= 40:
                break
        # The portal directory is the complete source; search hits alone only
        # surface a few departments.
        for item in self._directory(location, links, audit):
            marker = (item['organization'], item['value'], item['url'])
            if marker in seen_keys(result):
                continue
            result['candidates'].append(item)
        result['citations'] = [page['url'] for page in audit['pages']]
        return result

    def __call__(self, location, demands):
        """Exact-name lookup used for gaps the discovery did not fill."""
        self.snapshots = {}
        audit = dict(version=VERSION, status='searched', searches=[], pages=[], errors=[])
        result = dict(candidates=[], citations=[], browser=audit)
        queries, by_query = [], {}
        for req in demands:
            name = req.get('organization_name') or ''
            if not name:
                continue
            query = f'{location} "{name}" 电话'
            if query not in by_query:
                queries.append(query)
                by_query[query] = [req]
            else:
                by_query[query].append(req)
        links = []
        with httpx.Client(timeout=self.timeout, follow_redirects=True, trust_env=False,
                          limits=httpx.Limits(max_connections=self.workers * 2)) as client:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                pending = {pool.submit(self._search, client, query): query for query in queries[:6]}
                from concurrent.futures import as_completed
                for future in as_completed(pending):
                    query = pending[future]
                    try:
                        found = government_links(future.result())
                        audit['searches'].append(dict(query=query, results=len(found)))
                        links.extend(found)
                    except Exception as exc:
                        audit['errors'].append(dict(query=query, error_type=type(exc).__name__))
        links = list(dict.fromkeys(links))[:8]
        for item in self._collect(links, location, audit):
            for req in demands:
                expected = req.get('organization_name')
                if expected and expected != item['organization']:
                    continue
                value = item['organization'] if req['property_key'] == 'name' else item['value']
                result['candidates'].append(dict(item, requirement_id=req['id'], value=value))
                break
        result['citations'] = [page['url'] for page in audit['pages']]
        return result


def seen_keys(result):
    return {(item['organization'], item['value'], item['url']) for item in result['candidates']}
