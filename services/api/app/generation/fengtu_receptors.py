"""丰图开放平台：企业周边环境风险受体（默认 5 km）查询。

两步实现：
1. 地理编码：企业地址 -> 经纬度。若公司 facts 已带 longitude/latitude 则直接复用。
2. 周边关键字搜索：以企业坐标为中心、radius 米为半径，逐类关键字检索 POI，
   并计算每个受体相对企业的方位（8 方位）与距离（Haversine，米）。

约定（与 .env 注释一致）：
- FENGTU_AK 是丰图开放平台 Web 服务应用密钥，作为 HTTP Header ``AK`` 传递，不放 URL。
- 成功状态码为数字 0（``status == 0``）；默认坐标系 GCJ-02。
- 所有命中结果 review_status=pending（待人工核实），不把 POI 命中直接当作已确认受体，
  与 external_contacts 的待核实策略保持一致。

注意：丰图 Web 服务有两套文档（私有化 ``{IP}:{PORT}`` 与开放平台 ``gis-apis.sf-express.com``），
周边搜索接口的确切路径与鉴权方式请先用 examples/fengtu_receptors_probe.py 做一次连通性验证。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import httpx

PROMPT_VERSION = 'fengtu-receptors-v1'
ARTIFACT = 'receptor-lookup.json'

# 环境风险受体类别 -> 丰图周边搜索关键字（已瘦身：每类只留能靠 type_name 兜住子类的代表词，
# 省额度）。例如「学校」一次即可命中小学/中学/幼儿园（type_name 均含教育/学校）。
RECEPTOR_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('居民区', ('小区', '社区', '花苑', '花园', '公寓', '宿舍', '住宅')),
    ('村庄', ('村',)),
    ('文化教育', ('学校', '幼儿园')),
    ('医疗卫生', ('医院', '卫生院')),
    ('周边企业', ('公司', '工厂', '物流')),
    ('地表水体', ('水库', '河道')),
    ('商业/人口密集', ('商场', '市场')),
)

_8_DIRECTIONS = ('北', '东北', '东', '东南', '南', '西南', '西', '西北')
_EARTH_RADIUS_M = 6371008.8


def haversine_m(lng1: float, lat1: float, lng2: float, lat2: float) -> float:
    """两个 GCJ-02 坐标点之间的球面距离（米）。"""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def bearing_8(ox: float, oy: float, tx: float, ty: float) -> str:
    """目标点相对原点（企业）的 8 方位（以北为 0°）。"""
    lat1, lat2 = math.radians(oy), math.radians(ty)
    dlon = math.radians(tx - ox)
    y = math.sin(dlon) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
    deg = (math.degrees(math.atan2(y, x)) + 360.0) % 360.0
    return _8_DIRECTIONS[int((deg + 22.5) // 45.0) % 8]


def _city_code(adcode: str) -> str:
    """区县 adcode -> 城市编码（周边搜索 region 参数）。

    普通地级市取前 4 位 + '00'（如 620111 -> 620100）；直辖市取前 2 位 + '0000'。
    """
    adcode = (adcode or '').strip()
    if len(adcode) != 6 or not adcode.isdigit():
        return adcode
    if adcode[:2] in {'11', '12', '31', '50'}:
        return adcode[:2] + '0000'
    return adcode[:4] + '00'


_CACHE_VERSION = 1


def default_cache_dir() -> Path:
    """默认缓存目录：后端项目内 ``data/fengtu-cache``，随项目整个文件夹一起拷贝。"""
    try:
        return Path(__file__).resolve().parents[4] / 'data' / 'fengtu-cache'
    except IndexError:
        return Path.cwd() / 'data' / 'fengtu-cache'


def _cache_key(namespace: str, payload: dict) -> str:
    raw = json.dumps([_CACHE_VERSION, namespace, payload], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _cache_load(directory: Path, key: str):
    try:
        return json.loads((directory / f'{key}.json').read_text(encoding='utf-8'))
    except Exception:
        return None


def _cache_save(directory: Path, key: str, value) -> None:
    tmp = None
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix='.tmp')
        os.close(fd)
        Path(tmp).write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        os.replace(tmp, directory / f'{key}.json')
    except Exception:
        if tmp:
            try:
                Path(tmp).unlink(missing_ok=True)
            except Exception:
                pass


USAGE_LOG = 'usage.jsonl'


def usage_log_path(directory: Path) -> Path:
    return directory / USAGE_LOG


_USAGE_LOCK = threading.Lock()


def _log_usage(directory: Path, entry: dict) -> None:
    """追加一行额度记录。cost=1 表示真实调用（耗 1 次额度），0 表示命中缓存/快照。"""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with _USAGE_LOCK:
            with (directory / USAGE_LOG).open('a', encoding='utf-8') as f:
                f.write(json.dumps(entry, ensure_ascii=False) + '\n')
    except Exception:
        pass


def usage_summary(directory: Path) -> dict:
    """统计 usage.jsonl 里各接口真实调用次数（cost=1 的总和）。"""
    summary = {'total': 0, 'by_kind': {}}
    path = directory / USAGE_LOG
    if not path.is_file():
        return summary
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get('cost'):
                summary['total'] += 1
                kind = rec.get('kind') or 'other'
                summary['by_kind'][kind] = summary['by_kind'].get(kind, 0) + 1
    except Exception:
        pass
    return summary


@dataclass(frozen=True)
class FengtuSettings:
    ak: str = field(repr=False)
    base_url: str = 'https://gis-apis.sf-express.com'
    # 丰图开放平台「地理编码 2.0」（/all/api/geocode/geo 是顺丰老网关，新 AK 会报
    # consumer_name is forbidden；2.0 路径才会进入正式鉴权与配额校验）。
    geo_path: str = '/oplbs/v1/geocode/geo'
    # 逆地理编码 3.0：坐标 -> 行政区划。正向地理编码不可用时，用它反查 region。
    rgeo_path: str = '/oplbs/v2/geocode/rgeo'
    # 地址搜索服务（官网 /develop/place-search）：城市+关键词，返回带坐标 POI。
    # 参数 query + region(城市名) + page_num/page_size。
    search_path: str = '/opsearch/v1/place/search'
    radius_m: int = 5000
    page_size: int = 100
    max_pages: int = 2
    max_queries: int = 40
    timeout: float = 15.0
    # 本地缓存（项目内相对目录，随项目一起拷贝）。FENGTU_CACHE=0 可关闭。
    cache_dir: str = ''
    cache_enabled: bool = True

    @classmethod
    def from_env(cls):
        def _int(name, default):
            try:
                return int(os.getenv(name, str(default)))
            except ValueError:
                return default

        return cls(
            ak=os.getenv('FENGTU_AK', '').strip(),
            base_url=os.getenv('FENGTU_BASE_URL', cls.base_url).strip().rstrip('/'),
            geo_path=os.getenv('FENGTU_GEO_PATH', cls.geo_path).strip(),
            rgeo_path=os.getenv('FENGTU_RGEO_PATH', cls.rgeo_path).strip(),
            search_path=os.getenv('FENGTU_SEARCH_PATH', cls.search_path).strip(),
            radius_m=_int('FENGTU_RADIUS_M', 5000),
            page_size=_int('FENGTU_PAGE_SIZE', 100),
            max_pages=_int('FENGTU_MAX_PAGES', 2),
            max_queries=_int('FENGTU_MAX_QUERIES', 40),
            timeout=float(os.getenv('FENGTU_TIMEOUT', '15')),
            cache_dir=os.getenv('FENGTU_CACHE_DIR', '').strip(),
            cache_enabled=os.getenv('FENGTU_CACHE', '1').strip().lower() not in {'0', 'false', 'no'},
        )

    def __post_init__(self):
        if not self.ak.strip():
            raise ValueError('fengtu_ak_missing')
        if not self.base_url.startswith(('http://', 'https://')) or any(c.isspace() for c in self.base_url):
            raise ValueError('fengtu_base_url_invalid')
        if self.radius_m <= 0 or self.page_size <= 0 or self.max_pages <= 0 or self.timeout <= 0:
            raise ValueError('fengtu_settings_invalid')


class FengtuClient:
    """丰图 Web 服务客户端：AK 走 Header，status==0 视为成功。"""

    def __init__(self, settings: FengtuSettings, *, client: httpx.Client | None = None):
        self.settings = settings
        self._client = client

    def _headers(self) -> dict:
        return {'AK': self.settings.ak}

    def _client_ctx(self):
        if self._client is not None:
            return self._client
        # trust_env=False：绕开可能已停用的代理（同 external_contacts）。
        return httpx.Client(timeout=self.settings.timeout, trust_env=False, follow_redirects=False)

    def _cache_dir(self) -> Path | None:
        if not self.settings.cache_enabled:
            return None
        return Path(self.settings.cache_dir) if self.settings.cache_dir else default_cache_dir()

    def _record(self, kind: str, params: dict, hit: bool) -> None:
        """记录一次丰图调用：hit=True 命中缓存（0 额度），否则真实调用（1 次额度）。"""
        directory = self._cache_dir()
        if directory is None:
            return
        _log_usage(directory, {
            't': datetime.now(timezone.utc).isoformat(),
            'kind': kind,
            'params': params,
            'hit': bool(hit),
            'cost': 0 if hit else 1,
        })

    def geocode(self, address: str, city: str | None = None) -> dict:
        """地址 -> 经纬度。返回 {lng, lat, adcode, adname, confidence, standardization}。"""
        cache_dir = self._cache_dir()
        key = _cache_key('geocode', {'base': self.settings.base_url, 'path': self.settings.geo_path,
                                     'address': address, 'city': city or ''})
        if cache_dir is not None:
            cached = _cache_load(cache_dir, key)
            if isinstance(cached, dict):
                self._record('geocode', {'address': address, 'city': city or ''}, True)
                return cached
        params = {'address': address, 'cc': 1}
        if city:
            params['city'] = city
        url = self.settings.base_url + self.settings.geo_path
        with self._client_ctx() as client:
            resp = client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
        if int(data.get('status', 1)) != 0 or not isinstance(data.get('result'), dict):
            raise ValueError('fengtu_geocode_failed')
        self._record('geocode', {'address': address, 'city': city or ''}, False)
        result = data['result']
        lng, lat = result.get('xcoord'), result.get('ycoord')
        if not (isinstance(lng, (int, float)) and isinstance(lat, (int, float))):
            raise ValueError('fengtu_geocode_no_coordinate')
        payload = {
            'lng': float(lng),
            'lat': float(lat),
            # adcode 是区县级（440305）；city_adcode 是城市级（440300），
            # 周边搜索的 region 参数要用城市编码，优先取 city_adcode。
            'adcode': str(result.get('adcode') or ''),
            'city_adcode': str(result.get('city_adcode') or ''),
            'adname': result.get('adname') or [],
            'confidence': result.get('confidence'),
            'standardization': result.get('standardization') or '',
            'src_level_desc': result.get('src_level_desc') or '',
        }
        if cache_dir is not None:
            _cache_save(cache_dir, key, payload)
        return payload

    def reverse_geocode(self, lng: float, lat: float, range_m: int = 1000) -> dict:
        """逆地理编码：坐标 -> 行政区划。返回 adcode(城市级)/regcode(区县级)/name 等。

        实测返回：adcode=371600(滨州市)、regcode=371622(阳信县)。周边搜索的
        region 用城市级 adcode；即使正向地理编码服务不可用，也能靠它拿到 region。
        """
        cache_dir = self._cache_dir()
        key = _cache_key('rgeo', {'base': self.settings.base_url, 'path': self.settings.rgeo_path,
                                  'x': lng, 'y': lat, 'range': range_m})
        if cache_dir is not None:
            cached = _cache_load(cache_dir, key)
            if isinstance(cached, dict):
                self._record('rgeo', {'x': lng, 'y': lat, 'range': range_m}, True)
                return cached
        params = {'x': str(lng), 'y': str(lat), 'range': str(range_m)}
        url = self.settings.base_url + self.settings.rgeo_path
        with self._client_ctx() as client:
            resp = client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
        if int(data.get('status', 1)) != 0 or not isinstance(data.get('result'), dict):
            raise ValueError('fengtu_rgeo_failed')
        self._record('rgeo', {'x': lng, 'y': lat, 'range': range_m}, False)
        result = data['result']
        payload = {
            'adcode': str(result.get('adcode') or ''),    # 城市级，如 371600
            'regcode': str(result.get('regcode') or ''),  # 区县级，如 371622
            'name': result.get('name') or '',
            'province': result.get('province') or '',
            'city': result.get('city') or '',
            'district': result.get('district') or '',
        }
        if cache_dir is not None:
            _cache_save(cache_dir, key, payload)
        return payload

    def search_keyword(self, keyword: str, region: str, page_num: int = 1) -> list[dict]:
        """地址搜索服务：按「城市/区县 + 关键词」搜索，返回带经纬度的 POI。

        该接口无半径参数，返回的是全市/全城结果；半径筛选由调用方按距离完成。
        region 可用城市名、城市名或区县 adcode（如 371622，实测区县码更聚焦）。
        """
        page_size = min(self.settings.page_size, 50)
        cache_dir = self._cache_dir()
        key = _cache_key('search', {'base': self.settings.base_url, 'path': self.settings.search_path,
                                    'q': keyword, 'region': region,
                                    'page': page_num, 'size': page_size})
        if cache_dir is not None:
            cached = _cache_load(cache_dir, key)
            if isinstance(cached, list):
                self._record('search', {'query': keyword, 'region': region, 'page': page_num}, True)
                return cached
        params = {'query': keyword, 'region': region, 'page_size': str(page_size),
                  'page_num': str(page_num)}
        url = self.settings.base_url + self.settings.search_path
        with self._client_ctx() as client:
            resp = client.get(url, params=params, headers=self._headers())
            resp.raise_for_status()
            data = resp.json()
        if int(data.get('status', 1)) != 0:
            raise ValueError('fengtu_search_failed')
        self._record('search', {'query': keyword, 'region': region, 'page': page_num}, False)
        seen: set[str] = set()
        results: list[dict] = []
        for item in data.get('result') or []:
            if not isinstance(item, dict):
                continue
            uid = str(item.get('uid') or item.get('name') or '')
            if not uid or uid in seen:
                continue
            seen.add(uid)
            loc = item.get('location') or {}
            results.append({
                'uid': uid,
                'name': str(item.get('name') or '').strip(),
                'address': str(item.get('address') or '').strip(),
                'lng': loc.get('lng'),
                'lat': loc.get('lat'),
                'type_name': str(item.get('type_name') or '').strip(),
                'exttype': str(item.get('exttype') or '').strip(),
                'adcode': str(item.get('adcode') or '').strip(),
                'cityadcode': str(item.get('cityadcode') or '').strip(),
                'town': str(item.get('town') or '').strip(),
            })
        if cache_dir is not None:
            _cache_save(cache_dir, key, results)
        return results


def _category(type_name: str, name: str = '') -> str:
    """按丰图 POI 类型名归类，name 仅作兜底。

    不能按名称含「河」判水体：本镇地名就是「河流镇」，会把超市/银行/公交站全误判成水体。
    必须依赖 type_name（如 公司企业|公司、科教文化服务|学校、商务住宅|住宅区）。
    """
    type_name = type_name or ''
    name = name or ''
    if '公交' in type_name or '车站' in type_name:
        return '交通设施'
    if '住宅' in type_name:
        return '居民区'
    if '学校' in type_name or '教育' in type_name:
        return '学校'
    if '医疗' in type_name or '医院' in type_name or '诊所' in type_name:
        return '医疗机构'
    if '村庄级地名' in type_name or '村组级地名' in type_name or re.search(r'村$', name):
        return '村庄'
    if '政府' in type_name:
        return '政府机构'
    if '河流' in type_name or '水系' in type_name or '湖泊' in type_name or '水库' in type_name:
        return '水体'
    if '物流' in type_name or '仓储' in type_name:
        return '物流仓储'
    if '公司' in type_name or '企业' in type_name or '工厂' in type_name:
        return '周边企业'
    if '购物' in type_name or '超市' in type_name or '市场' in type_name or '商场' in type_name:
        return '商业场所'
    if '风景名胜' in type_name or '公园' in type_name:
        return '自然/人文景观'
    if re.search(r'(有限公司|公司|工厂|厂)$', name):
        return '周边企业'
    if re.search(r'(水库|河|湖|渠)$', name) and '镇' not in name and '街' not in name:
        return '水体'
    return '其他'


def query_receptors(client: FengtuClient, lng: float, lat: float, *,
                    region: str, town: str | None = None,
                    keywords: Iterable[tuple[str, tuple[str, ...]]] | None = None,
                    workers: int = 6) -> dict:
    """检索 5km 内环境风险受体，合并去重、分类、算方位/距离，按距离升序输出。

    关键：接口是关键词搜索而非空间搜索。直接搜「学校」返回全市按相关度排序的
    top-N，5km 内几乎命中不到；改为「{镇} 学校」这类镇级限定后，命中集中在本镇，
    5km 内可达百余条。因此有镇名时对每个关键词都用镇名限定，并翻页取全。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    groups = list(keywords or RECEPTOR_KEYWORDS)
    flat_words = [word for _, words in groups for word in words]
    terms = ([town] + [f'{town} {word}' for word in flat_words]) if town else flat_words
    if len(terms) > client.settings.max_queries:
        terms = terms[:client.settings.max_queries]
    audit: dict = {'version': PROMPT_VERSION, 'status': 'searched', 'calls': [], 'errors': []}
    merged: dict[str, dict] = {}
    page_size = min(client.settings.page_size, 50)

    def fetch(term: str):
        collected: list[dict] = []
        for page in range(1, client.settings.max_pages + 1):
            try:
                found = client.search_keyword(term, region, page_num=page)
            except Exception as exc:
                return term, collected, type(exc).__name__
            collected.extend(found)
            if len(found) < page_size:
                break
        return term, collected, None

    # 各检索词互不依赖，并发拉取（I/O 密集，线程池即可）
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(fetch, term) for term in terms]
        for future in as_completed(futures):
            term, collected, error = future.result()
            audit['calls'].append({'keyword': term, 'hits': len(collected)})
            if error:
                audit['errors'].append({'keyword': term, 'error_type': error})
                continue
            for item in collected:
                key = item['uid']
                if key not in merged:
                    item['category'] = _category(item.get('type_name', ''), item.get('name', ''))
                    merged[key] = item

    rows = []
    for item in merged.values():
        if not isinstance(item.get('lng'), (int, float)) or not isinstance(item.get('lat'), (int, float)):
            continue
        distance = haversine_m(lng, lat, float(item['lng']), float(item['lat']))
        if distance > client.settings.radius_m * 1.05:
            continue
        rows.append({
            'category': item.get('category') or '其他',
            'name': item.get('name'),
            'type_name': item.get('type_name') or '',
            'address': item.get('address') or '',
            'direction': bearing_8(lng, lat, float(item['lng']), float(item['lat'])),
            'distance_m': round(distance, 0),
            'distance_text': _distance_text(distance),
            'lng': item.get('lng'),
            'lat': item.get('lat'),
            'uid': item.get('uid'),
        })
    rows.sort(key=lambda r: r['distance_m'])
    for index, row in enumerate(rows, start=1):
        row['seq'] = index
    audit['status'] = 'ok' if not audit['errors'] else 'partial'
    audit['total'] = len(rows)
    return {'rows': rows, 'audit': audit}


def _distance_text(distance_m: float) -> str:
    if distance_m < 1000:
        return f'{distance_m:.0f} 米'
    return f'{distance_m / 1000:.2f} 千米'


def _town_from_text(text: str) -> str:
    """从地址/地名里取镇名，如「…阳信县河流镇陆港物流园区…」-> 「河流镇」。"""
    match = re.search(r'(?:县|区|市)([一-鿿]{1,4}镇)', text or '')
    return match.group(1) if match else ''


def _company_location(pack: dict, root=None) -> dict | None:
    """统一位置解析：run 产物 → 结构化/原文坐标 → 地址（供地理编码兜底）。"""
    from app.company_location import (
        artifact_point,
        load_artifact,
        resolve_address,
        resolve_project_point,
        source_from_pack,
    )
    record = load_artifact(root) if root else None
    point = artifact_point(record)
    if point is not None:
        return {
            'lng': point['lng'],
            'lat': point['lat'],
            'datum': point.get('datum') or 'wgs84',
            'source': point.get('source') or 'facts',
            'address': (point.get('address')
                        or ((record or {}).get('project') or {}).get('address') or ''),
        }
    view = source_from_pack(pack)
    point = resolve_project_point(view, allow_network=False)
    address = resolve_address(view)
    if point is not None:
        return {
            'lng': point['lng'],
            'lat': point['lat'],
            'datum': point.get('datum') or 'wgs84',
            'source': point.get('source') or 'facts',
            'address': address,
        }
    if not address:
        return None
    return {'lng': None, 'lat': None, 'address': address, 'source': 'geocode',
            'datum': 'wgs84'}


def supplement_receptors(pack: dict, *, output_dir, client: FengtuClient | None = None,
                         requirement_ids: list[str] | None = None) -> dict:
    """查询企业周边受体并落盘为 ARTIFACT，供阶段 02/03 引用。

    requirement_ids 非空时，额外产出 OverlayFact 事实（review_status=pending），
    与 external_contacts 的补充事实同一套机制，便于合并进 overlay。
    """
    from pathlib import Path
    from app.storage import atomic_json

    output_dir = Path(output_dir)
    settings = client.settings if client is not None else FengtuSettings.from_env()
    result: dict = {'rows': [], 'audit': {}, 'facts': [], 'evidence': [],
                    'calls': [], 'status': 'not_needed', 'can_finalize': False,
                    'prompt_version': PROMPT_VERSION}

    def save():
        atomic_json(output_dir / ARTIFACT, result)
        return result

    loc = _company_location(pack, output_dir)
    if not loc or not pack.get('enterprise_id'):
        result['status'] = 'location_unavailable'
        return save()

    try:
        client = client or FengtuClient(settings)
        if loc.get('lng') is None:
            # 坐标缺失时才走正向地理编码；它若不可用则整段失败。
            geo = client.geocode(loc['address'])
            loc['lng'], loc['lat'] = geo['lng'], geo['lat']
            loc['adcode'] = geo.get('city_adcode') or geo['adcode']
            loc['standardization'] = geo['standardization']
            loc['datum'] = 'gcj02'
        # 丰图周边搜索/逆地理编码使用 GCJ-02；报告坐标为 WGS-84/CGCS2000 时先转换。
        from app.company_location import to_gcj02
        lng, lat = to_gcj02(loc['lng'], loc['lat'], loc.get('datum') or 'wgs84')
        loc['lng'], loc['lat'], loc['datum'] = lng, lat, 'gcj02'
        # 镇名让关键词搜索收敛到本镇（否则全市关键词搜索 5km 内几乎命中不到）。
        town = _town_from_text(loc.get('address') or '')
        region = loc.get('adcode') or ''
        district = ''
        if not region or not town:
            rg = client.reverse_geocode(float(loc['lng']), float(loc['lat']))
            region = region or rg.get('city') or rg.get('adcode') or ''
            # regcode 是区县级（371622），比市级 adcode 更聚焦，优先用它当 region。
            district = rg.get('regcode') or ''
            town = town or _town_from_text(rg.get('name') or '')
            loc['standardization'] = loc.get('standardization') or rg.get('name') or ''
            loc['district'] = rg.get('district') or ''
            loc['town'] = town
        search_region = district or (_city_code(region) if len(region) == 6 else region)
        result['location'] = {k: loc.get(k) for k in (
            'lng', 'lat', 'datum', 'source', 'standardization', 'district', 'town')}
        result['region'] = search_region
        response = query_receptors(client, float(loc['lng']), float(loc['lat']),
                                   region=search_region, town=town or None)
        result['rows'] = response['rows']
        result['audit'] = response['audit']
    except Exception as exc:
        result['status'] = 'unavailable'
        result['calls'].append({'purpose': 'fengtu_receptors', 'outcome': 'failed',
                                'error_type': type(exc).__name__})
        return save()

    retrieved_at = datetime.now(timezone.utc).isoformat()
    if requirement_ids:
        for row in result['rows']:
            digest = hashlib.sha256(json.dumps(
                [row['name'], row['lng'], row['lat']], ensure_ascii=False).encode()).hexdigest()[:24]
            eid = 'FT-' + digest
            result['evidence'].append({
                'evidence_id': eid, 'block_id': eid,
                'quote': row.get('address') or '',
                'filename': f'丰图开放平台 POI（待核实；查询于{retrieved_at}）',
                'url': '', 'retrieved_at': retrieved_at,
                'source_kind': 'fengtu_poi', 'review_status': 'pending',
            })
            from .demand_schemas import OverlayFact
            result['facts'].append(OverlayFact(
                fact_id='DF-FT-' + digest, requirement_ids=list(requirement_ids),
                enterprise_id=pack['enterprise_id'], object_key=row['name'],
                property_key='name', field_path='receptors.name',
                raw=row['name'], value=row['name'], unit=None, as_of=None, site_id=None,
                quantity_scope=row['category'], implementation_status='reported',
                evidence_ids=[eid], review_status='pending').model_dump(mode='json'))
    result['status'] = 'searched' if result['rows'] else 'empty'
    result['calls'].append({'purpose': 'fengtu_receptors', 'outcome': result['status'],
                            'rows': len(result['rows']), 'errors': len(result['audit'].get('errors', []))})
    return save()
