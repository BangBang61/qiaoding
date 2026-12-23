"""Coordinate parsing must not depend on one punctuation style.

Real report samples include `°′″`, Chinese `度分秒`, full-width `＇”`, ASCII quotes,
tabs/spaces and OCR-split decimals. Parsing counts numeric tokens instead.
"""
import unittest

from app.enterprise_facts.quantities import normalize_value
from app.generation.coordinate_recovery import (
    company_fields_from_pack,
    coordinate_value,
)


LON = 'company.longitude'
LAT = 'company.latitude'


def value_of(raw, path=LON):
    return normalize_value(path, raw)


class CoordinateParseTest(unittest.TestCase):
    def assertCoordinate(self, raw, expected, path=LON, places=5):
        result = value_of(raw, path)
        self.assertIsInstance(result.value, (int, float), f'{raw!r} -> {result}')
        self.assertAlmostEqual(result.value, expected, places=places, msg=raw)

    def test_prime_and_quotes_variants(self):
        self.assertCoordinate('东经79°12′09.284″', 79.202578)
        self.assertCoordinate('东经79°12＇06.754”', 79.201876)
        self.assertCoordinate("东经79°12'09.284\"", 79.202578)
        self.assertCoordinate('东经 79°12′09.284″', 79.202578)
        self.assertCoordinate('东经\t79°12′09.284″', 79.202578)

    def test_chinese_units_and_optional_seconds(self):
        self.assertCoordinate('经度\t117度37分40.584秒', 117.627940)
        self.assertCoordinate('东经79°13′', 79.216667)
        self.assertCoordinate('东经117°15′', 117.250000)

    def test_ocr_split_decimal_and_decimal_degrees(self):
        self.assertCoordinate('东经 79°12′09.2 84″', 79.202578)
        self.assertCoordinate('79.2025788888889', 79.202579)
        self.assertCoordinate('东经79.2025', 79.202500)

    def test_latitude_variants(self):
        self.assertCoordinate('北纬41°12＇46.123”', 41.212812, LAT)
        self.assertCoordinate("北纬41°12'45.466\"", 41.212629, LAT)
        self.assertCoordinate('纬度\t37度34分33.909秒', 37.576086, LAT)

    def test_axis_is_selected_inside_mixed_text(self):
        raw = '东经79°12′09.284″，北纬41°12′45.466″'
        self.assertCoordinate(raw, 79.202578, LON)
        self.assertCoordinate(raw, 41.212629, LAT)

    def test_ascii_hemisphere_markers(self):
        self.assertCoordinate('E117°37′40.584″', 117.627940)
        self.assertCoordinate('117°37′40.584″E', 117.627940)
        self.assertCoordinate('N41°12′45.466″', 41.212629, LAT)

    def test_range_is_not_a_point(self):
        for raw in ('东经117°15′～117°52′', '北纬37°26′～37°43′'):
            result = value_of(raw, LAT if raw.startswith('北纬') else LON)
            self.assertIsNone(result.value, raw)
            self.assertIn('coordinate_range_not_point', result.issues)
            self.assertEqual(result.status, 'needs_review')

    def test_wrong_axis_is_reported(self):
        result = value_of('北纬41°12′', LON)
        self.assertIn('coordinate_axis_mismatch', result.issues)

    def test_prose_after_coordinate_is_ignored(self):
        self.assertCoordinate('东经79°12′09.284″，距县城5km', 79.202578)


class CoordinateRecoveryTest(unittest.TestCase):
    def field(self, *raws, values=None):
        candidates = []
        for index, raw in enumerate(raws):
            value = values[index] if values else None
            candidates.append({'value': value, 'raw': raw})
        return {'value': None, 'status': 'conflict', 'candidates': candidates}

    def test_candidates_on_same_site_are_recovered(self):
        field = self.field('东经79°12＇06.754”', '东经79°12′09.284″')
        value, meta = coordinate_value(field, LON)
        self.assertIsNotNone(value)
        self.assertAlmostEqual(value, 79.202228, places=5)
        self.assertEqual(meta['source'], 'candidates')

    def test_candidates_on_different_sites_stay_unresolved(self):
        field = self.field('东经79°12′09.284″', '东经88°00′00″')
        value, meta = coordinate_value(field, LON)
        self.assertIsNone(value)
        self.assertEqual(meta['source'], 'conflict')

    def test_pack_company_fields_are_recovered(self):
        pack = {'review_required_facts': [
            {'field_path': LON, 'field': self.field('东经79°12＇06.754”', '东经79°12′09.284″')},
            {'field_path': LAT, 'field': self.field('北纬41°12＇46.123”', '北纬41°12′45.466″')},
        ]}
        from app.generation.fengtu_receptors import _company_location
        company = company_fields_from_pack(pack)
        self.assertIn('longitude', company)
        location = _company_location(pack)
        self.assertEqual(location['source'], 'facts')
        self.assertAlmostEqual(location['lng'], 79.202228, places=5)
        self.assertAlmostEqual(location['lat'], 41.212721, places=5)


if __name__ == '__main__':
    unittest.main()
