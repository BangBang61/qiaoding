"""区域自然概况：地址字段冲突/缺失时的源文件与坐标回退。

回归：景晟泰三个地址字段分别为 conflict/conflict/乱码，``_location`` 直接
返回 None，区域联网补充（含地质构造）被跳过。
"""
import unittest
from unittest.mock import patch

from app.enterprise_facts.regional_profile import _location


def field(value, status='resolved'):
    return {'value': value, 'status': status, 'candidates': []}


class RegionalProfileLocationTest(unittest.TestCase):
    def test_direct_registered_address(self):
        facts = {'company': {'registered_address': field(
            '山东省淄博市张店区湖田街道九峰路7号')}}
        self.assertEqual(_location(facts), '山东省淄博市张店区湖田街道')

    def test_source_text_fallback_when_company_fields_unusable(self):
        facts = {
            'company': {
                'site_address': field(None, 'conflict'),
                'registered_address': field(None, 'conflict'),
                'address': field('总投资 1600万元 起止年 2025年至2025年'),
            },
            'source_materials': [{
                'text': '建设地点：山东省淄博市张店区湖田街道九峰路7号宏湖产业园A1',
            }],
        }
        self.assertEqual(_location(facts), '山东省淄博市张店区湖田街道')

    def test_coordinate_jurisdiction_fallback(self):
        facts = {'company': {
            'site_address': field(None, 'conflict'),
            'registered_address': field(None, 'conflict'),
            'address': field(None, 'missing'),
        }}
        with patch('app.generation.coordinate_recovery.recovered_location',
                   return_value={'lng': 118.144503, 'lat': 36.813334,
                                 'address': '', 'source': 'source_text'}), \
                patch('app.generation.coordinate_recovery.jurisdiction_from_coordinates',
                      return_value='山东省淄博市张店区'):
            self.assertEqual(_location(facts), '山东省淄博市张店区')

    def test_no_address_or_coordinates_returns_none(self):
        facts = {'company': {
            'site_address': field(None, 'missing'),
            'registered_address': field(None, 'missing'),
            'address': field(None, 'missing'),
        }}
        with patch('app.generation.coordinate_recovery.recovered_location',
                   return_value={'lng': None, 'lat': None, 'address': '',
                                 'source': 'unavailable'}):
            self.assertIsNone(_location(facts))

    def test_spaced_address_variants_are_not_treated_as_conflict(self):
        facts = {'company': {
            'registered_address': field('山东省淄博市张店区湖田街道'),
            'site_address': field('山东省   淄博市   张店区  湖田街道'),
        }}
        self.assertEqual(_location(facts), '山东省淄博市张店区湖田街道')

    def test_project_address_wins_over_registered_county_conflict(self):
        facts = {'company': {
            'registered_address': field('山东省淄博市张店区湖田街道'),
            'site_address': field('山东省淄博市桓台县果里镇'),
        }}
        # 建设地点/厂址决定项目位置；注册地址只在项目地址缺失时兜底。
        self.assertEqual(_location(facts), '山东省淄博市桓台县果里镇')


if __name__ == '__main__':
    unittest.main()
