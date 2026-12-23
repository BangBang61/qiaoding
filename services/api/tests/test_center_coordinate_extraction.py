"""Combined "中心坐标：北纬…、东经…" sentences must become company facts."""
import unittest

from app.enterprise_facts.coordinates import centre_coordinate_matches
from app.enterprise_facts.rules import extract_rules
from app.enterprise_facts.schemas import DocumentBinding, Subject, TaskConfig
from app.reference_library.schemas import (Block, ParsedReport, TableCell, TableData,
                                           TableRow)

LAT = 'company.latitude'
LON = 'company.longitude'


def _table(*rows, block_id='t1'):
    return Block(block_id=block_id, order=1, kind='table',
                 text='\t'.join(text for row in rows for text in row),
                 table=TableData(table_id=block_id, rows=[
                     TableRow(cells=[TableCell(cell_id=f'{block_id}:r{r}:c{c}',
                                               text=text, grid_column=c)
                                     for c, text in enumerate(cells)])
                     for r, cells in enumerate(rows)]))


def _task(binding):
    return TaskConfig(task_id='t', target_subject_id='s', report_as_of=None,
                      subjects=[Subject(subject_id='s', name='测试有限公司')],
                      documents=[binding])


class CentreCoordinateMatchTest(unittest.TestCase):
    def test_centre_coordinate_sentence(self):
        text = ('（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）。')
        matches = list(centre_coordinate_matches(text))
        self.assertEqual(len(matches), 1)
        _start, quote, lat_raw, lon_raw = matches[0]
        self.assertEqual(quote, '中心坐标：北纬37°34′33.909″、东经117°37′40.584″')
        self.assertEqual(lat_raw, '北纬37°34′33.909″')
        self.assertEqual(lon_raw, '东经117°37′40.584″')

    def test_reversed_order_and_decimal_degrees(self):
        text = '中心坐标：东经117.627940、北纬37.576086'
        matches = list(centre_coordinate_matches(text))
        self.assertEqual(len(matches), 1)
        _start, _quote, lat_raw, lon_raw = matches[0]
        self.assertEqual(lat_raw, '北纬37.576086')
        self.assertEqual(lon_raw, '东经117.627940')

    def test_header_without_axis_labels_is_ignored(self):
        text = '排气筒底部中心坐标/度\t117.628066\t37.576378'
        self.assertEqual(list(centre_coordinate_matches(text)), [])

    def test_stacked_axis_headers_are_ignored(self):
        text = ('序号\t点源名称\t排气筒底部中心坐标/度\t排气筒高度/m\t内径/m\t'
                '烟气温度/（℃）\t排放标准\n'
                '\t\t经度\t纬度\t\t\t\t\n'
                '1\tDA001排气筒\t117.628066\t37.576378\t15')
        self.assertEqual(list(centre_coordinate_matches(text)), [])

    def test_tab_separated_table_row_is_not_a_sentence(self):
        text = '中心坐标/度\t纬度\t经度\t37.5\t117.6'
        self.assertEqual(list(centre_coordinate_matches(text)), [])

    def test_axis_labels_far_apart_are_not_paired(self):
        text = ('中心坐标：北纬37°34′33.909″。' + '说明' * 120 +
                '东经117°37′40.584″')
        self.assertEqual(list(centre_coordinate_matches(text)), [])


class CentreCoordinateFactTest(unittest.TestCase):
    def test_merged_cell_coordinate_becomes_company_facts(self):
        description = ('一、项目概况\n'
                       '1、建设地点：阳信县河流镇陆港物流园区7号厂房\n'
                       '（中心坐标：北纬37°34′33.909″、东经117°37′40.584″）。')
        table = _table(('建设内容', description))
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[table])
        binding = DocumentBinding(path='source.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        candidates = extract_rules(report, binding, _task(binding)).candidates
        by_field = {item.field_path: item for item in candidates
                    if item.field_path in {LAT, LON}}
        self.assertEqual(set(by_field), {LAT, LON})
        self.assertAlmostEqual(by_field[LAT].value, 37.576086, places=5)
        self.assertAlmostEqual(by_field[LON].value, 117.62794, places=5)
        self.assertEqual(by_field[LAT].raw, '北纬37°34′33.909″')
        self.assertEqual(by_field[LON].raw, '东经117°37′40.584″')
        self.assertIn('coordinate_system_unknown', by_field[LON].issues)
        self.assertEqual(by_field[LAT].record_id, by_field[LON].record_id)


if __name__ == '__main__':
    unittest.main()
