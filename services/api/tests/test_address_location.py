"""Administrative location parsing: 地区/盟/自治州 are city-level, not county."""
import unittest

from app.generation.contact_catalog import _parts
from app.generation.external_contacts import _location, locality_name


def _field(*values):
    return {'value': None, 'status': 'conflict',
            'candidates': [{'value': value} for value in values]}


def _pack(*pairs):
    return {'enterprise_id': 'e' * 16,
            'review_required_facts': [
                {'field_path': path, 'field': _field(*values)}
                for path, values in pairs]}


class AddressLocationTest(unittest.TestCase):
    def test_region_city_keeps_county(self):
        pack = _pack(
            ('company.site_address',
             ('新疆维吾尔自治区阿克苏地区乌什县托什干河南灌区秋格',
              '新疆维吾尔自治区阿克苏地区乌什县乌什镇九眼泉村')),
            ('company.address', ('阿克苏地区乌什县境内',)),
            ('company.registered_address',
             ('新疆阿克苏地区乌什县乌什镇九眼泉（2）村燕', '子山水电站1号')),
        )
        self.assertEqual(_location(pack), '新疆维吾尔自治区阿克苏地区乌什县')

    def test_city_alias_does_not_block(self):
        pack = _pack(
            ('company.site_address', ('新疆维吾尔自治区阿克苏地区乌什县乌什镇',)),
            ('company.address', ('新疆阿克苏地区乌什县境内',)),
        )
        self.assertEqual(_location(pack), '新疆维吾尔自治区阿克苏地区乌什县')

    def test_different_county_is_ambiguous(self):
        pack = _pack(
            ('company.site_address', ('新疆维吾尔自治区阿克苏地区乌什县乌什镇',)),
            ('company.address', ('新疆维吾尔自治区阿克苏地区温宿县',)),
        )
        self.assertIsNone(_location(pack))

    def test_locality_name_handles_region_and_banner(self):
        self.assertEqual(locality_name('新疆维吾尔自治区阿克苏地区乌什县'), '乌什县')
        self.assertEqual(locality_name('内蒙古自治区锡林郭勒盟正蓝旗'), '正蓝旗')
        self.assertEqual(locality_name('新疆维吾尔自治区伊犁哈萨克自治州察布查尔锡伯自治县'),
                         '察布查尔锡伯自治县')
        self.assertEqual(locality_name('北京市朝阳区'), '朝阳区')
        self.assertEqual(locality_name('新疆维吾尔自治区阿克苏地区乌什县', strip_suffix=True),
                         '乌什')

    def test_catalog_parts_split_region_city(self):
        parts = _parts('新疆维吾尔自治区阿克苏地区乌什县')
        self.assertEqual(parts['province'], '新疆维吾尔自治区')
        self.assertEqual(parts['city'], '阿克苏地区')
        self.assertEqual(parts['county'], '乌什县')


if __name__ == '__main__':
    unittest.main()
