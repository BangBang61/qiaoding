"""联络表与受体表同一复用口径：程序生成、冻结、两报告共用。"""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.generation.contact_table import (
    HEADER, ITEM_ID, TITLE, add_generated_contact_table, build_contact_item,
    has_reusable_contact, roster_from_artifacts)
from app.generation.demands import load_catalog
from app.reuse.placement import resolve_risk_placements
from app.reuse.service import select_for_stage


def _table(item_id, title, **extra):
    item = {
        'item_id': item_id, 'item_type': 'table', 'decision': 'verbatim',
        'confidence': 'high', 'title': title, 'caption': title,
        'rows': 3, 'cols': 3, 'origin': 'source',
    }
    item.update(extra)
    return item


class ContactTableTests(unittest.TestCase):
    def test_risk_catalog_declares_roster_requirements(self):
        catalog = load_catalog('risk_assessment')
        rows = [entry for entry in catalog['stages']['03']
                if entry.get('quantity_scope') == 'roster']
        self.assertEqual({entry['property_key'] for entry in rows}, {'name', 'phone'})
        self.assertTrue(all(entry.get('list_level') for entry in rows))

    def test_build_item_keeps_name_and_phone_core_first(self):
        item = build_contact_item([
            {'name': '某镇人民政府', 'phone': '0734-1234567', 'priority': 'optional'},
            {'name': '县应急管理局', 'phone': '0734-7654321', 'priority': 'core'},
            {'name': '县应急管理局', 'phone': '重复行', 'priority': 'core'},
            {'name': '无电话单位', 'phone': '', 'priority': 'optional'},
        ], (3,))
        self.assertEqual(item['item_id'], ITEM_ID)
        self.assertEqual(item['title'], TITLE)
        self.assertEqual(item['header'], HEADER)
        self.assertEqual(item['cols'], 3)
        self.assertEqual(item['rows'], 7)  # 表头 + 110/119/120 + 3 个单位
        rows = item['table']['rows']
        self.assertEqual(rows[0]['cells'][0]['text'], '序号')
        self.assertEqual([rows[i]['cells'][1]['text'] for i in (1, 2, 3)],
                         ['公安报警', '消防救援', '医疗急救'])
        self.assertEqual([rows[i]['cells'][2]['text'] for i in (1, 2, 3)],
                         ['110', '119', '120'])
        self.assertEqual(rows[4]['cells'][1]['text'], '县应急管理局')
        self.assertEqual(rows[4]['cells'][2]['text'], '0734-7654321')
        self.assertEqual(rows[6]['cells'][2]['text'], '')

    def test_universal_alarm_numbers_are_not_duplicated(self):
        item = build_contact_item([
            {'name': '县公安局', 'phone': '110', 'priority': 'core'},
            {'name': '县消防救援大队', 'phone': '119', 'priority': 'core'},
        ], (3,))
        rows = item['table']['rows'][1:]
        names = [row['cells'][1]['text'] for row in rows]
        phones = [row['cells'][2]['text'] for row in rows]
        self.assertEqual(names[0], '医疗急救')
        self.assertNotIn('公安报警', names)
        self.assertNotIn('消防救援', names)
        self.assertEqual(phones.count('110'), 1)
        self.assertEqual(phones.count('119'), 1)

        combined = build_contact_item([
            {'name': '某单位', 'phone': '110/119', 'priority': 'core'}], (3,))
        self.assertEqual([row['cells'][1]['text']
                          for row in combined['table']['rows'][1:]],
                         ['医疗急救', '某单位'])

    def test_empty_roster_still_has_universal_alarm_numbers(self):
        item = build_contact_item([], (3,))
        self.assertIsNotNone(item)
        self.assertEqual(item['rows'], 4)  # 表头 + 110/119/120
        rows = item['table']['rows'][1:]
        self.assertEqual([row['cells'][1]['text'] for row in rows],
                         ['公安报警', '消防救援', '医疗急救'])
        self.assertEqual([row['cells'][2]['text'] for row in rows], ['110', '119', '120'])

    def test_reusable_source_wins_but_generated_and_internal_do_not(self):
        source = {'items': [_table('t1', '当地突发环境事件应急救援力量联系方式一览表')]}
        self.assertTrue(has_reusable_contact(source))
        generated = {'items': [_table('t2', '当地突发环境事件应急救援力量联系方式一览表',
                                      origin='generated')]}
        self.assertFalse(has_reusable_contact(generated))
        internal = {'items': [_table('t3', '公司应急人员通讯录')]}
        self.assertFalse(has_reusable_contact(internal))
        external = {'items': [_table('t4', '外部单位联系方式表')]}
        self.assertTrue(has_reusable_contact(external))

    def test_add_generated_table_replaces_old_generated_item(self):
        catalog = {'items': [_table(ITEM_ID, TITLE, origin='generated'),
                             _table('t1', '产品方案表')]}
        overlay = {'contact_roster': [{'name': '县应急管理局', 'phone': '12345',
                                       'priority': 'core'}]}
        self.assertTrue(add_generated_contact_table(catalog, overlay, (3,)))
        generated = [i for i in catalog['items'] if i['item_id'] == ITEM_ID]
        self.assertEqual(len(generated), 1)
        self.assertEqual(sum(1 for i in catalog['items']
                             if i['item_id'] == 't1'), 1)

    def test_source_table_skips_generation(self):
        catalog = {'items': [_table('t1', '当地突发环境事件应急救援力量联系方式一览表')]}
        overlay = {'contact_roster': [{'name': '县应急管理局', 'phone': '12345'}]}
        self.assertFalse(add_generated_contact_table(catalog, overlay, (8,)))

    def test_risk_placement_is_stage_three_section_3_7(self):
        catalog = {'items': [build_contact_item(
            [{'name': '县应急管理局', 'phone': '12345', 'priority': 'core'}], (3,))]}
        resolve_risk_placements(catalog)
        item = catalog['items'][0]
        self.assertEqual(item['primary_stage'], 3)
        self.assertEqual(item['primary_section'], '3.7')
        self.assertEqual([i['title'] for i in select_for_stage(
            catalog, 3, document_type='risk_assessment')], [TITLE])

    def test_generated_contact_table_follows_document_type_owner_stage(self):
        from app.document_types import get_spec
        from app.generation.service import place_generated_contact_item
        from app.reuse.placement import resolve_table_placements
        item = build_contact_item(
            [{'name': '县应急管理局', 'phone': '12345', 'priority': 'core'}], (5,))
        catalog = {'version': 1, 'items': [item]}
        # Plan-catalog resolution would move the table to chapter 8.
        probe = {'items': [item]}
        resolve_table_placements(probe, model=None, allow_model=False)
        self.assertEqual(item.get('primary_stage'), 8)
        place_generated_contact_item(item, get_spec('resource_survey'))
        self.assertEqual(item['primary_stage'], 5)
        self.assertEqual(item['placement_source'], 'contact_rule')
        self.assertEqual(item['candidate_stages'], [5])
        self.assertEqual(item['required_in'], [5])
        self.assertEqual([row['title'] for row in select_for_stage(
            catalog, 5, document_type='resource_survey')], [TITLE])
        self.assertEqual(select_for_stage(catalog, 8, document_type='resource_survey'), [])
        self.assertEqual(select_for_stage(catalog, 8, document_type='emergency_plan'), [])

    def test_risk_stage_three_view_gets_roster_other_stages_do_not(self):
        from app.generation.materials import generation_pack
        pack = {'task_id': 't', 'enterprise_name': 'x', 'report_as_of': None,
                'scope_note': '', 'source_materials': [], 'review_required_facts': [],
                'approved_facts': [], 'review_required_relations': [], 'entities': [],
                'evidence': [], 'calculations': {}, 'missing_fields': [], 'issues': [],
                'document_type': 'risk_assessment'}
        overlay = {'contact_roster': [{'name': '县应急管理局', 'phone': '12345',
                                       'priority': 'core'}],
                   'facts': [], 'evidence': [], 'requirements': []}
        self.assertIn('external_contact_roster',
                      generation_pack(pack, 3, requirement_ids=[], overlay=overlay))
        self.assertNotIn('external_contact_roster',
                         generation_pack(pack, 2, requirement_ids=[], overlay=overlay))

    def test_roster_from_artifacts_merges_catalog_discovery_and_lookup(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'external-contact-catalog.json').write_text(json.dumps({
                'units': [{'name': '县应急管理局', 'phone': '', 'priority': 'core'},
                          {'name': '镇政府', 'phone': '', 'priority': 'optional'}]}),
                encoding='utf-8')
            (root / 'external-contact-discovery.json').write_text(json.dumps({
                'units': [{'name': '县应急管理局', 'phone': '2222', 'priority': 'core'},
                          {'name': '消防大队', 'phone': '119', 'priority': 'core'}]}),
                encoding='utf-8')
            (root / 'external-contact-lookup.json').write_text(json.dumps({
                'facts': [{'object_key': '镇政府', 'property_key': 'phone',
                           'value': '3333'}]}), encoding='utf-8')
            roster = roster_from_artifacts(root)
            by_name = {unit['name']: unit for unit in roster}
            self.assertEqual(by_name['县应急管理局']['phone'], '2222')
            self.assertEqual(by_name['镇政府']['phone'], '3333')
            self.assertEqual(by_name['消防大队']['phone'], '119')
            self.assertEqual(len(roster), 3)


if __name__ == '__main__':
    unittest.main()
