"""Project-composition tables and location demands must become usable facts."""
import json
import unittest

from app.enterprise_facts.model import ModelUnit, _run_model_unit
from app.enterprise_facts.rules import extract_rules
from app.enterprise_facts.schemas import DocumentBinding, Subject, TaskConfig
from app.enterprise_facts.targeted import _selected_units, _terms
from app.reference_library.schemas import (Block, ParsedReport, TableCell, TableData,
                                           TableRow)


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


class CompositionTableExtractionTest(unittest.TestCase):
    def test_warehouse_location_and_area_from_generic_headers(self):
        description = ('1座，1层高11m，位于生产车间东侧，占地面积1650m2，'
                       '位于车间内部，设置投料口、提升机、粉料罐用于原料存放、投料')
        table = _table(
            ('名称', '内容', '备注'),
            ('储运工程', '原料仓库', description, '租赁现有'),
        )
        caption = Block(block_id='p1', order=0, kind='paragraph',
                        text='表2-2 项目组成一览表')
        report = ParsedReport(document_id='d', filename='source.docx',
                              blocks=[caption, table])
        binding = DocumentBinding(path='source.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        candidates = extract_rules(report, binding, _task(binding)).candidates
        by_field = {item.field_path: item for item in candidates
                    if item.field_path.startswith('warehouses.')}
        self.assertEqual(by_field['warehouses.name'].value, '原料仓库')
        self.assertEqual(by_field['warehouses.location'].value, '生产车间东侧')
        self.assertEqual(by_field['warehouses.area'].value, 1650)
        self.assertEqual(by_field['warehouses.area'].unit, 'm²')
        self.assertIn('原料存放', by_field['warehouses.description'].value)
        record_ids = {item.record_id for item in by_field.values()}
        self.assertEqual(len(record_ids), 1)

    def test_targeted_location_terms_match_narrative_wording(self):
        requirement = {
            'id': 'r1', 'object_selector': {}, 'property_key': 'location',
            'field_path': 'warehouses.location',
        }
        objects, terms = _terms(requirement)
        self.assertEqual(objects, [])
        self.assertIn('位于', terms)
        self.assertIn('东侧', terms)

    def test_name_requirement_does_not_add_narrative_terms(self):
        requirement = {
            'id': 'r2', 'object_selector': {}, 'property_key': 'name',
            'field_path': 'warehouses.name',
        }
        _objects, terms = _terms(requirement)
        self.assertNotIn('位于', terms)

    def test_targeted_retrieval_selects_composition_table_for_location(self):
        table = _table(
            ('名称', '内容', '备注'),
            ('储运工程', '原料仓库', '位于生产车间东侧，占地面积1650m2', '租赁现有'),
        )
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[table])
        sources = {
            'target': {'subject_id': 's', 'name': '测试有限公司', 'aliases': []},
            'documents': [{'document_id': 'd', 'document_role': 'target_material',
                           'subject_id': 's', 'filename': 'source.docx'}],
            'reports': [report.model_dump(mode='json')],
        }
        requirement = {
            'id': 'r3', 'object_selector': {}, 'property_key': 'location',
            'field_path': 'warehouses.location',
        }
        selected = _selected_units([requirement], sources)
        self.assertTrue(selected)
        self.assertTrue(any('r3' in ids and '原料仓库' in unit.content
                            for _report, _document, unit, ids in selected))


class _FakeResponse:
    def __init__(self, payload):
        self.content = json.dumps(payload, ensure_ascii=False)
        self.usage_metadata = None


class _FakeModel:
    def __init__(self, payload):
        self.payload = payload

    def invoke(self, _messages):
        return _FakeResponse(self.payload)


class CandidateRejectionTest(unittest.TestCase):
    def test_one_bad_candidate_does_not_fail_the_unit(self):
        block = Block(block_id='p1', order=1, kind='paragraph',
                      text='原料仓库位于生产车间东侧。')
        report = ParsedReport(document_id='d', filename='source.docx', blocks=[block])
        binding = DocumentBinding(path='source.docx', document_role='target_material',
                                  subject_id='s', material_as_of=None, version='test')
        task = _task(binding)
        unit = ModelUnit(json.dumps({'sources': [{'block_id': 'p1', 'kind': 'paragraph',
                                                  'start': 0, 'text': block.text}]},
                                    ensure_ascii=False),
                         spans={'p1': [(0, len(block.text))]})
        model = _FakeModel({'candidates': [{
            'field_path': 'warehouses.name', 'block_id': 'p1',
            'row': None, 'grid_column': None,
            'raw_value': '原料仓库', 'quote': '不存在的原文',
            'subject_name': '测试有限公司', 'record_key': '原料仓库',
        }], 'empty_reason': None})
        candidates, issues, block_ids, failed = _run_model_unit(
            0, unit, report, binding, task, model)
        self.assertEqual(candidates, [])
        self.assertEqual(block_ids, {'p1'})
        self.assertFalse(failed)
        self.assertEqual(issues[0]['code'], 'evidence_mismatch')


if __name__ == '__main__':
    unittest.main()
