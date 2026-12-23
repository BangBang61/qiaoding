"""外部联络候选的辖区校验：允许省+县页面，拒绝无上级信息的页面。"""
import os
import unittest
from unittest.mock import patch

from app.generation.external_contacts import _jurisdiction_verified, public_source_ip

LOCATION = '山东省淄博市张店区'


class JurisdictionVerificationTest(unittest.TestCase):
    def test_parent_city_on_page_passes(self):
        ok, reason = _jurisdiction_verified(
            '淄博市张店区应急管理局 电话 0533-1234567',
            '张店区应急管理局', LOCATION)
        self.assertTrue(ok)
        self.assertEqual(reason, 'parent_city')

    def test_province_and_county_without_city_passes(self):
        ok, reason = _jurisdiction_verified(
            '山东省张店区应急管理局 电话 0533-1234567',
            '张店区应急管理局', LOCATION)
        self.assertTrue(ok)
        self.assertEqual(reason, 'province_county')

    def test_province_stem_and_county_without_city_passes(self):
        ok, reason = _jurisdiction_verified(
            '山东 张店区应急管理局 电话 0533-1234567',
            '张店区应急管理局', LOCATION)
        self.assertTrue(ok)
        self.assertEqual(reason, 'province_county')

    def test_county_only_page_is_rejected_without_gov_url(self):
        ok, reason = _jurisdiction_verified(
            '张店区应急管理局 电话 0533-1234567',
            '张店区应急管理局', LOCATION)
        self.assertFalse(ok)
        self.assertEqual(reason, 'parent_jurisdiction_unverified')

    def test_county_only_gov_page_passes_as_lower_confidence(self):
        ok, reason = _jurisdiction_verified(
            '张店区应急管理局 电话 0533-1234567',
            '张店区应急管理局', LOCATION,
            'http://www.zhangdian.gov.cn/col/col123/index.html')
        self.assertTrue(ok)
        self.assertEqual(reason, 'county_only_gov_page')

    def test_county_only_non_gov_page_is_rejected(self):
        ok, reason = _jurisdiction_verified(
            '张店区应急管理局 电话 0533-1234567',
            '张店区应急管理局', LOCATION,
            'https://example.com/contact')
        self.assertFalse(ok)
        self.assertEqual(reason, 'parent_jurisdiction_unverified')

    def test_city_level_organization_is_accepted_on_parent_city_page(self):
        ok, reason = _jurisdiction_verified(
            '山东省淄博市 淄博市应急管理局 电话 0533-1234567',
            '淄博市应急管理局', LOCATION)
        self.assertTrue(ok)
        self.assertEqual(reason, 'parent_city')

    def test_other_city_organization_is_rejected(self):
        ok, reason = _jurisdiction_verified(
            '山东省济南市 济南市应急管理局 电话 0531-1234567',
            '济南市应急管理局', LOCATION)
        self.assertFalse(ok)
        self.assertEqual(reason, 'organization_jurisdiction_mismatch')


class PublicSourceIpTest(unittest.TestCase):
    ENV = {'EXTERNAL_CONTACT_ALLOW_FAKE_IP': '0',
           'EXTERNAL_CONTACT_BROWSER_ALLOW_FAKE_IP': '0'}

    def test_global_address_is_accepted(self):
        with patch.dict(os.environ, self.ENV, clear=False):
            self.assertTrue(public_source_ip('220.181.38.148', 'www.yangxin.gov.cn'))

    def test_fake_ip_rejected_by_default(self):
        with patch.dict(os.environ, self.ENV, clear=False):
            self.assertFalse(public_source_ip('198.18.0.93', 'www.yangxin.gov.cn'))

    def test_fake_ip_trusted_for_gov_host_when_enabled(self):
        with patch.dict(os.environ, {**self.ENV, 'EXTERNAL_CONTACT_ALLOW_FAKE_IP': '1'}, clear=False):
            self.assertTrue(public_source_ip('198.18.0.93', 'www.yangxin.gov.cn'))

    def test_browser_flag_also_enables_http_path(self):
        with patch.dict(os.environ, {**self.ENV, 'EXTERNAL_CONTACT_BROWSER_ALLOW_FAKE_IP': '1'}, clear=False):
            self.assertTrue(public_source_ip('198.18.0.93', 'www.yangxin.gov.cn'))

    def test_fake_ip_rejected_for_non_gov_host(self):
        with patch.dict(os.environ, {**self.ENV, 'EXTERNAL_CONTACT_ALLOW_FAKE_IP': '1'}, clear=False):
            self.assertFalse(public_source_ip('198.18.0.93', 'example.com'))

    def test_other_private_addresses_stay_rejected(self):
        with patch.dict(os.environ, {**self.ENV, 'EXTERNAL_CONTACT_ALLOW_FAKE_IP': '1'}, clear=False):
            self.assertFalse(public_source_ip('10.0.0.1', 'www.yangxin.gov.cn'))
            self.assertFalse(public_source_ip('127.0.0.1', 'www.yangxin.gov.cn'))


if __name__ == '__main__':
    unittest.main()
