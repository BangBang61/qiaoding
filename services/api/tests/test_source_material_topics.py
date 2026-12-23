"""Source-material topics for compilation notes, isolated from plan/risk."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from app.enterprise_facts.schemas import DocumentBinding, Subject, TaskConfig
from app.enterprise_facts.source_materials import collect_source_materials
from app.generation.materials import select_source_materials
from app.reference_library.schemas import Block, ParsedReport


def _parsed_report(texts):
    return ParsedReport(document_id='doc-1', filename='资料.docx', blocks=[
        Block(block_id=f'p{index}', order=index, kind='paragraph', text=text)
        for index, text in enumerate(texts, 1)
    ])


def _task():
    binding = DocumentBinding(path='资料.docx', document_role='target_material',
                              subject_id='s', material_as_of=None, version='test')
    return binding, TaskConfig(
        task_id='t', target_subject_id='s', report_as_of=None,
        subjects=[Subject(subject_id='s', name='测试有限公司')], documents=[binding])


def _evidence(index):
    return {
        'document_id': 'd' * 32,
        'filename': '资料.pdf',
        'parser_version': 'pdf-1.1',
        'section_path': ['第1章'],
        'block_id': f'page-1-line-{index}',
        'start': 0,
        'end': 10,
        'quote': '示例原文',
    }


def _source(index, topic, text=None):
    return {
        'material_id': f'{index:032x}',
        'kind': 'paragraph',
        'topics': [topic],
        'subject_id': 's' * 16,
        'text': text or f'第{index}条来源：{topic}资料说明。',
        'section_path': ['第1章'],
        'context': [],
        'evidence': [_evidence(index)],
        'status': 'needs_review',
        'issues': [],
    }


def _pack(document_type, items):
    return {
        'document_type': document_type,
        'task_id': 'task-topics-test',
        'enterprise_name': '测试企业',
        'report_as_of': None,
        'scope_note': '',
        'source_materials': items,
        'review_required_facts': [],
        'approved_facts': [],
        'review_required_relations': [],
        'entities': [],
        'evidence': [],
        'calculations': {},
        'missing_fields': [],
        'issues': [],
    }


class SourceMaterialTopicTests(unittest.TestCase):
    def test_process_record_blocks_get_compilation_notes_topics(self):
        texts = [
            '编制说明中的编制小组由总经理任组长，编制计划见附件。',
            '环境应急预案征求意见调查问卷：您是否了解本公司项目建设？',
            '内部审核发现的问题及整改汇总表：审核记录如下。',
            '专家评审意见：评审结论为通过。',
            '桌面推演暴露的问题及解决措施汇总表。',
            '今天天气晴朗，厂区绿化情况良好。',
        ]
        binding, task = _task()
        materials = collect_source_materials(_parsed_report(texts), binding, task)
        by_text = {item['text']: item for item in materials}
        self.assertIn('编制过程', by_text[texts[0]]['topics'])
        self.assertIn('问卷调查', by_text[texts[1]]['topics'])
        self.assertIn('内部审核', by_text[texts[2]]['topics'])
        self.assertIn('整改事项', by_text[texts[2]]['topics'])
        self.assertIn('评审', by_text[texts[3]]['topics'])
        self.assertIn('培训演练', by_text[texts[4]]['topics'])
        self.assertNotIn(texts[5], by_text)


class CompilationNotesTopicSelectionTests(unittest.TestCase):
    def setUp(self):
        self.items = [
            _source(1, '问卷调查'),
            _source(2, '内部审核'),
            _source(3, '评审'),
            _source(4, '培训演练'),
            _source(5, '企业概况'),
            _source(6, '防控与应急措施'),
        ]

    @staticmethod
    def _selected(pack, stage):
        chosen, _manifest, _used = select_source_materials(pack, stage, budget=100000)
        return {chunk['material_id'] for chunk in chosen}

    def test_compilation_notes_stages_select_their_process_topics(self):
        pack = _pack('compilation_notes', self.items)
        survey = self._selected(pack, 4)
        self.assertIn(f'{1:032x}', survey)
        self.assertNotIn(f'{2:032x}', survey)
        self.assertNotIn(f'{3:032x}', survey)
        audit = self._selected(pack, 5)
        self.assertIn(f'{2:032x}', audit)
        review = self._selected(pack, 7)
        self.assertIn(f'{3:032x}', review)
        drill = self._selected(pack, 6)
        self.assertIn(f'{4:032x}', drill)

    def test_plan_and_risk_do_not_select_compilation_notes_only_topics(self):
        for document_type, stage in (('emergency_plan', 12), ('emergency_plan', 13),
                                     ('risk_assessment', 2), ('risk_assessment', 7)):
            with self.subTest(document_type=document_type, stage=stage):
                pack = _pack(document_type, self.items)
                selected = self._selected(pack, stage)
                for index in (1, 2, 3):  # 问卷调查 / 内部审核 / 评审
                    self.assertNotIn(f'{index:032x}', selected)
                self.assertIn(f'{4:032x}', selected)  # 培训演练仍是原主题
                self.assertIn(f'{5:032x}', selected)
                self.assertIn(f'{6:032x}', selected)

    def test_default_source_topics_keep_original_order(self):
        items = [
            _source(1, '企业概况'),
            _source(2, '防控与应急措施', text='厂区应急设施与防控措施说明。'),
        ]
        items[1]['topics'] = ['企业概况', '防控与应急措施', '生产规模与项目']
        chosen, _manifest, _used = select_source_materials(
            _pack('emergency_plan', items), 12, budget=100000)
        self.assertEqual([chunk['material_id'] for chunk in chosen],
                         [f'{1:032x}', f'{2:032x}'])

    def test_explicit_source_topics_rank_by_overlap(self):
        items = [
            _source(1, '问卷调查'),
            _source(2, '问卷调查', text='征求意见调查问卷与采纳情况说明。'),
        ]
        items[1]['topics'] = ['问卷调查', '编制过程']
        chosen, _manifest, _used = select_source_materials(
            _pack('compilation_notes', items), 4, budget=100000)
        self.assertEqual([chunk['material_id'] for chunk in chosen],
                         [f'{2:032x}', f'{1:032x}'])


class BackfillTopicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[3]
        script = root / 'scripts' / 'backfill_source_topics.py'
        spec = importlib.util.spec_from_file_location('backfill_source_topics', script)
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def test_recollect_adds_new_topics_and_preserves_non_report_materials(self):
        report = ParsedReport(document_id='d1', filename='资料.docx', blocks=[
            Block(block_id='p1', order=1, kind='paragraph',
                  text='环境应急预案征求意见调查问卷内容。'),
        ])
        old_report_item = {
            'material_id': 'old-report', 'kind': 'paragraph', 'topics': ['企业概况'],
            'subject_id': 's', 'text': '旧来源段落。', 'section_path': [],
            'table': None, 'context': [], 'status': 'needs_review', 'issues': [],
            'evidence': [{
                'document_id': 'd1', 'filename': '资料.docx', 'parser_version': '1.0',
                'section_path': [], 'block_id': 'old', 'start': 0, 'end': 5,
                'quote': '旧来源段落。',
            }],
        }
        regional_item = {
            'material_id': 'regional-1', 'kind': 'paragraph',
            'topics': ['自然环境', '环境质量与功能区'], 'subject_id': 's',
            'text': '区域气候背景。', 'section_path': [], 'table': None,
            'context': [], 'status': 'needs_review', 'issues': ['web_search_supplement'],
            'evidence': [{
                'document_id': 'regional-1', 'filename': '联网检索', 'parser_version': 'web-search',
                'section_path': [], 'block_id': 'regional-1', 'start': 0, 'end': 6,
                'quote': '区域气候背景。',
            }],
        }
        facts = {
            'task_id': 't', 'target_subject_id': 's', 'report_as_of': None,
            'subjects': [{'subject_id': 's', 'name': '测试有限公司', 'aliases': []}],
            'documents': [{
                'path': '资料.docx', 'document_role': 'target_material', 'subject_id': 's',
                'material_as_of': None, 'version': 'user_upload', 'sha256': None,
                'document_id': 'd1',
            }],
            'source_materials': [old_report_item, regional_item],
        }
        with tempfile.TemporaryDirectory() as tmp:
            task_dir = Path(tmp)
            (task_dir / 'parsed-reports.json').write_text(
                json.dumps([report.model_dump(mode='json')], ensure_ascii=False), encoding='utf-8')
            merged, rebuilt = self.module._recollect(facts, task_dir)
        self.assertEqual(rebuilt, {'d1'})
        by_id = {item['material_id']: item for item in merged}
        self.assertIn('regional-1', by_id)
        self.assertNotIn('old-report', by_id)
        new_items = [item for item in merged if item['material_id'] != 'regional-1']
        self.assertTrue(any('问卷调查' in item['topics'] for item in new_items))


if __name__ == '__main__':
    unittest.main()
