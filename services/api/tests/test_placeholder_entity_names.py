"""占位词（无/空/不涉及/— 等）不能被当成实体名称提取。"""
import unittest

from app.enterprise_facts.registry import is_placeholder_entity_name
from app.enterprise_facts.rules import extract_rules
from app.enterprise_facts.schemas import (DocumentBinding, Evidence, Fact, Subject,
                                          TaskConfig)
from app.enterprise_facts.tables import logical_rows
from app.enterprise_facts.validation import resolve_facts
from app.reference_library.schemas import (Block, ParsedReport, TableCell, TableData,
                                           TableRow)


TARGET = 's'


def _task():
    binding = DocumentBinding(path='source.docx', document_role='target_material',
                              subject_id=TARGET, material_as_of=None, version='test')
    task = TaskConfig(task_id='t', target_subject_id=TARGET, report_as_of=None,
                      subjects=[Subject(subject_id=TARGET, name='测试有限公司')],
                      documents=[binding])
    return binding, task


def _table_block(*rows):
    return Block(block_id='t1', order=1, kind='table',
                 text='\t'.join(text for row in rows for text in row),
                 table=TableData(table_id='t1', rows=[
                     TableRow(cells=[TableCell(cell_id=f't1:r{r}:c{c}', text=text,
                                               grid_column=c)
                                     for c, text in enumerate(cells)])
                     for r, cells in enumerate(rows)]))


def _fact(path, record_id, value, quote):
    return Fact(fact_id=f'{path}-{record_id}-{value}', field_path=path,
                record_id=record_id, value=value, raw=str(value), subject_id=TARGET,
                status='needs_review', method='model',
                evidence=[Evidence(document_id='d', filename='source.docx',
                                   parser_version='1.0', section_path=[], block_id='b1',
                                   start=0, end=len(quote), quote=quote)])


class PlaceholderEntityNameTests(unittest.TestCase):
    def test_placeholder_tokens_are_recognized_after_normalization(self):
        for value in ('无', ' 空 ', '暂无', '不涉及', '项目不涉及', 'N/A', '／', '—', '-', '无保护目标'):
            self.assertTrue(is_placeholder_entity_name(value), value)

    def test_names_merely_containing_placeholder_characters_are_kept(self):
        for value in ('空压机', '无锡市某有限公司', '涝淄河', '无铅焊料'):
            self.assertFalse(is_placeholder_entity_name(value), value)

    def test_protection_target_table_drops_placeholder_rows(self):
        block = _table_block(
            ('环境类别', '保护目标', '距离', '环境标准'),
            ('大气环境', '无', '厂界外500m 内无保护目 标',
             '《环境空气质量标准》（GB3095-2012）及修改单中二级标准'),
            ('声环境', '无', '厂界外50m 内无保护目 标',
             '《声环境质量标准》（GB3096-2008）中2类标准'),
            ('地表水环境', '涝淄河', 'SW，5600m',
             '《地表水环境质量标准》（GB3838-2002）V类'),
            ('生态环境', '项目不涉及', '', ''),
        )
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[block])
        binding, task = _task()
        candidates = extract_rules(report, binding, task).candidates
        facts = resolve_facts(task, candidates)
        names = [record.fields['name'].value for record in facts.receptors]
        self.assertEqual(names, ['涝淄河'])
        self.assertFalse(any('厂界外50m' in str(record.fields['distance'].value)
                             for record in facts.receptors))

    def test_placeholder_name_drops_all_fields_of_generic_entity_record(self):
        binding, task = _task()
        candidates = [
            _fact('materials.name', 'm-empty', '空', '空'),
            _fact('materials.annual_usage', 'm-empty', 10, '10'),
            _fact('materials.name', 'm-real', '空压机', '空压机'),
            _fact('materials.annual_usage', 'm-real', 2, '2'),
        ]
        facts = resolve_facts(task, candidates)
        names = [record.fields['name'].value for record in facts.materials]
        self.assertEqual(names, ['空压机'])


if __name__ == '__main__':
    unittest.main()
