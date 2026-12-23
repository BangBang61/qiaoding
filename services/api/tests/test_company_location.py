"""统一企业位置解析：建设地点优先、注册地址兜底、坐标统一转 GCJ-02。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.company_location import (
    ARTIFACT,
    artifact_point,
    build_record,
    ensure_artifact,
    jurisdiction_from_facts,
    jurisdiction_from_pack,
    load_artifact,
    parse_admin,
    resolve_address,
    resolve_project_point,
    source_from_facts,
    source_from_pack,
    to_gcj02,
    wgs84_to_gcj02,
)
from app.generation import coordinate_recovery


def field(value=None, candidates=None, status='resolved'):
    return {'value': value, 'status': status,
            'candidates': [{'value': item} for item in candidates or []]}


SITE_ADDRESS = '山东省淄博市张店区湖田街道办事处九峰路7号宏湖产业园A1'
REGISTERED_ADDRESS = (
    '山东省淄博市张店区湖田街道办事处南焦宋村村委会102路以南1500米路西头厂房第二间')


class ProjectVsRegisteredTest(unittest.TestCase):
    def test_project_address_wins_and_registered_is_recorded_separately(self):
        facts = {'company': {
            'site_address': field(SITE_ADDRESS),
            'registered_address': field(REGISTERED_ADDRESS),
            'longitude': field(118 + 8 / 60 + 40.212 / 3600),
            'latitude': field(36 + 48 / 60 + 48.003 / 3600),
        }}
        view = source_from_facts(facts)
        record = build_record(view, allow_network=False)
        self.assertEqual(record['project']['jurisdiction'], '山东省淄博市张店区湖田街道')
        self.assertEqual(record['project']['jurisdiction_source'], 'structured_fact')
        self.assertEqual(record['registered']['jurisdiction'], '山东省淄博市张店区湖田街道')
        self.assertEqual(record['project']['point']['datum'], 'wgs84')
        self.assertAlmostEqual(record['project']['point']['lng'], 118.144503, places=5)

    def test_registered_address_is_only_a_fallback(self):
        pack = {'review_required_facts': [
            {'field_path': 'company.registered_address',
             'field': field(REGISTERED_ADDRESS)},
        ]}
        self.assertEqual(
            jurisdiction_from_pack(pack, include_town=True),
            '山东省淄博市张店区湖田街道')

    def test_registered_conflict_does_not_block_project_address(self):
        facts = {'company': {
            'site_address': field('山东省淄博市桓台县果里镇'),
            'registered_address': field('山东省淄博市张店区湖田街道'),
        }}
        self.assertEqual(jurisdiction_from_facts(facts, include_town=True),
                         '山东省淄博市桓台县果里镇')

    def test_parse_admin_handles_no_county_and_leading_text(self):
        self.assertEqual(parse_admin('广东省东莞市虎门镇')['city'], '东莞市')
        self.assertEqual(parse_admin('海南省三亚市')['city'], '三亚市')
        parsed = parse_admin('本项目位于山东省淄博市张店区')
        self.assertEqual(parsed['province'], '山东省')
        self.assertEqual(parsed['county'], '张店区')
        self.assertEqual(parse_admin(''), {})

    def test_project_address_conflict_does_not_fall_back_to_registered(self):
        facts = {'company': {
            'site_address': field('山东省淄博市张店区'),
            'address': field('山东省滨州市阳信县'),
            'registered_address': field('山东省济南市历下区'),
        }}
        view = source_from_facts(facts)
        self.assertEqual(resolve_address(view), '')
        record = build_record(view, allow_network=False)
        self.assertEqual(record['project']['address'], '')
        self.assertIsNone(record['project']['point'])

    def test_city_conflict_is_detected_when_county_is_absent(self):
        facts = {'company': {
            'site_address': field('广东省东莞市虎门镇'),
            'address': field('广东省中山市火炬开发区'),
        }}
        view = source_from_facts(facts)
        self.assertEqual(resolve_address(view), '')
        self.assertEqual(build_record(view, allow_network=False)['project']['admin'], {})


class PointResolutionTest(unittest.TestCase):
    def test_registered_address_geocode_fallback_allowed(self):
        pack = {'review_required_facts': [
            {'field_path': 'company.registered_address',
             'field': field(REGISTERED_ADDRESS)},
        ]}
        client = type('Client', (), {})()
        called = []

        def geocode(address):
            called.append(address)
            return {'lng': 118.147804, 'lat': 36.796529}

        client.geocode = geocode
        point = resolve_project_point(source_from_pack(pack), allow_network=True, client=client)
        self.assertEqual(called, [REGISTERED_ADDRESS])
        self.assertEqual(point['datum'], 'gcj02')
        self.assertAlmostEqual(point['lng'], 118.147804, places=5)

    def test_source_text_coordinates_are_recovered_when_structured_missing(self):
        pack = {'source_materials': [
            {'text': '建设地点：阳信县河流镇陆港物流园区7号厂房\n'
                     '（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）'},
        ]}
        point = resolve_project_point(source_from_pack(pack), allow_network=False)
        self.assertEqual(point['source'], 'source_text')
        self.assertEqual(point['datum'], 'wgs84')
        self.assertAlmostEqual(point['lng'], 117.62794, places=5)


class DatumConversionTest(unittest.TestCase):
    def test_reverse_geocode_converts_wgs84_to_gcj02(self):
        seen = []

        class FakeClient:
            def __init__(self, *_args, **_kwargs):
                pass

            def reverse_geocode(self, lng, lat):
                seen.append((lng, lat))
                return {'province': '山东省', 'city': '淄博市', 'district': '张店区'}

        lng, lat = 118.14450333333335, 36.813334166666664
        expected = wgs84_to_gcj02(lng, lat)
        with patch('app.generation.fengtu_receptors.FengtuClient', FakeClient), \
                patch('app.generation.fengtu_receptors.FengtuSettings',
                      type('S', (), {'from_env': staticmethod(lambda: None)})), \
                patch.object(coordinate_recovery, '_JURISDICTION_CACHE', {}):
            result = coordinate_recovery.jurisdiction_from_coordinates(lng, lat)
        self.assertEqual(result, '山东省淄博市张店区')
        self.assertEqual(len(seen), 1)
        self.assertAlmostEqual(seen[0][0], expected[0], places=5)
        self.assertAlmostEqual(seen[0][1], expected[1], places=5)
        self.assertGreater(abs(seen[0][0] - lng), 0.001)

    def test_to_gcj02_keeps_gcj02_unchanged(self):
        self.assertEqual(to_gcj02(118.15, 36.81, 'gcj02'), (118.15, 36.81))


class ArtifactTest(unittest.TestCase):
    def test_ensure_artifact_writes_and_loads_once(self):
        pack = {'review_required_facts': [
            {'field_path': 'company.site_address', 'field': field(SITE_ADDRESS)},
            {'field_path': 'company.longitude', 'field': field(118.144503)},
            {'field_path': 'company.latitude', 'field': field(36.813334)},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = ensure_artifact(pack, root, allow_network=False)
            self.assertIsNotNone(record)
            self.assertTrue((root / ARTIFACT).is_file())
            loaded = load_artifact(root)
            self.assertEqual(loaded['project']['jurisdiction'], '山东省淄博市张店区湖田街道')
            point = artifact_point(loaded)
            self.assertAlmostEqual(point['lng'], 118.144503, places=5)
            # 已存在时不覆盖（快照复用）
            loaded['project']['jurisdiction'] = '已有产物'
            (root / ARTIFACT).write_text(
                __import__('json').dumps(loaded, ensure_ascii=False), encoding='utf-8')
            again = ensure_artifact(pack, root, allow_network=False)
            self.assertEqual(again['project']['jurisdiction'], '已有产物')


if __name__ == '__main__':
    unittest.main()
