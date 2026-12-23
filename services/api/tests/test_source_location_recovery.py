"""Source-text company location recovery (coordinates/address before reverse geocode).

Oversized tables (``oversized_model_source``) never reach the extraction model, so a
company address or centre coordinate that only appears in a merged cell stays in
``source_materials``. Receptor lookup and the external-contact roster must read that
text before falling back to the network reverse geocoder.
"""
import unittest
from unittest import mock

from app.generation.coordinate_recovery import (
    address_from_sources,
    coordinates_from_sources,
    recovered_location,
)
from app.generation.external_contacts import _location


def pack_with(*texts):
    return {'enterprise_id': 'e' * 16,
            'source_materials': [{'text': text} for text in texts]}


class SourceCoordinateTest(unittest.TestCase):
    def test_dms_pair_near_centre_coordinate(self):
        pack = pack_with('建设地点：阳信县河流镇陆港物流园区7号厂房\n'
                         '（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）。')
        self.assertEqual(coordinates_from_sources(pack), (117.62794, 37.576086))

    def test_reversed_order_pair(self):
        pack = pack_with('东经117°37′40.584″、北纬37°34′33.909″')
        self.assertEqual(coordinates_from_sources(pack), (117.62794, 37.576086))

    def test_ascii_hemisphere_pair(self):
        pack = pack_with('雨水排放口 E117.628067，N37.576354')
        self.assertEqual(coordinates_from_sources(pack), (117.628067, 37.576354))

    def test_no_pair_returns_none(self):
        pack = pack_with('东经117°37′40.584″。', '北纬 待核实')
        self.assertEqual(coordinates_from_sources(pack), (None, None))

    def test_centre_coordinate_beats_unrelated_pair(self):
        pack = pack_with('区域范围东经79°12′09.284″、北纬41°12′45.466″。'
                         '本项目位于…（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）')
        self.assertEqual(coordinates_from_sources(pack), (117.62794, 37.576086))


class SourceAddressTest(unittest.TestCase):
    def test_address_after_project_location(self):
        pack = pack_with('本项目位于山东省滨州市阳信县河流镇陆港物流园区7号厂房，'
                         '位于阳信县陆港物流园区内。')
        self.assertEqual(address_from_sources(pack),
                         '山东省滨州市阳信县河流镇陆港物流园区7号厂房')

    def test_complete_address_beats_county_only(self):
        pack = pack_with('建设地点：阳信县河流镇陆港物流园区7号厂房\n'
                         '本项目位于山东省滨州市阳信县河流镇陆港物流园区7号厂房。')
        self.assertEqual(address_from_sources(pack),
                         '山东省滨州市阳信县河流镇陆港物流园区7号厂房')

    def test_recovered_location_reports_source(self):
        pack = pack_with('建设地点：阳信县河流镇陆港物流园区7号厂房\n'
                         '（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）')
        recovered = recovered_location(pack)
        self.assertEqual(recovered['source'], 'source_text')
        self.assertIsNotNone(recovered['address'])
        self.assertAlmostEqual(recovered['lat'], 37.576086, places=5)


class ContactLocationPriorityTest(unittest.TestCase):
    def test_source_address_wins_without_reverse_geocode(self):
        pack = pack_with('本项目位于山东省滨州市阳信县河流镇陆港物流园区7号厂房，'
                         '（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）')
        with mock.patch('app.generation.coordinate_recovery.jurisdiction_from_coordinates',
                        side_effect=AssertionError('reverse geocode must stay last')):
            self.assertEqual(_location(pack), '山东省滨州市阳信县')

    def test_coordinates_are_last_resort(self):
        pack = pack_with('（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）')
        with mock.patch('app.generation.coordinate_recovery.jurisdiction_from_coordinates',
                        return_value='山东省滨州市阳信县') as reverse:
            self.assertEqual(_location(pack), '山东省滨州市阳信县')
        reverse.assert_called_once()
        self.assertAlmostEqual(reverse.call_args.args[0], 117.62794, places=5)

    def test_structured_address_still_wins(self):
        pack = pack_with('本项目位于山东省滨州市阳信县河流镇陆港物流园区7号厂房')
        pack['review_required_facts'] = [{
            'field_path': 'company.address',
            'field': {'value': '新疆维吾尔自治区阿克苏地区乌什县乌什镇', 'status': 'needs_review',
                      'candidates': []}}]
        with mock.patch('app.generation.coordinate_recovery.jurisdiction_from_coordinates',
                        side_effect=AssertionError('no reverse geocode')):
            self.assertEqual(_location(pack), '新疆维吾尔自治区阿克苏地区乌什县')


if __name__ == '__main__':
    unittest.main()
