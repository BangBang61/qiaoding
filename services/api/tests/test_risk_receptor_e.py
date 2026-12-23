"""Risk trials from generic tables: medium inference and receptor-derived E."""
import unittest
from types import SimpleNamespace

from app.calculations.risk_grading import calculate_risk_chain


def _candidate(value, section_path=(), raw=None):
    return SimpleNamespace(value=value, site_id=None, as_of=None, unit=None,
                           raw=str(value) if raw is None else raw,
                           evidence=[SimpleNamespace(document_id='doc',
                                                     section_path=list(section_path), quote='')])


def _field(value, candidates=None):
    return SimpleNamespace(value=value, unit=None, status='resolved',
                           candidates=candidates or [], issues=[])


def _record(record_id, collection, fields):
    return SimpleNamespace(record_id=record_id, collection=collection, fields=fields)


def _receptor(record_id, name, distance=None, population=None, category='居民区',
              direction='东', scope=''):
    fields = {'name': _field(name, [_candidate(name)]),
              'category': _field(category, [_candidate(category)]),
              'direction': _field(direction, [_candidate(direction)]),
              'scope': _field(scope, [_candidate(scope)])}
    if distance is not None:
        fields['distance'] = _field(distance, [_candidate(distance)])
    if population is not None:
        fields['population'] = _field(population, [_candidate(population)])
    return _record(record_id, 'receptors', fields)


def _facts(receptors, section='3.3 涉及环境风险物质情况'):
    path = [section]
    substance = _record('s1', 'risk_substances', {
        'name': _field('甲醇', [_candidate('甲醇', path)]),
        'mass_t': _field(50, [_candidate(50, path)]),
        'threshold_t': _field(10, [_candidate(10, path)]),
    })
    process = _record('m1', 'risk_scores', {
        'name': _field('生产工艺', [_candidate('生产工艺', path)]),
        'score': _field(10, [_candidate(10, path)]),
    })
    def control(record_id, name, score):
        # 评分项名称本身带“大气/废水”等词，只用于名称校验；raw 置为中性的
        # “评分依据”，避免介质推断把整组评分误判成单一介质。
        return _record(record_id, 'risk_scores', {
            'name': _field(name, [_candidate(name, path, raw='评分依据')]),
            'score': _field(score, [_candidate(score, path)]),
        })
    # 表2 评分项必须完整；历史 20 分用于保持原有 M=30 的断言。
    controls = [control('m2', '厂界泄漏监控预警系统', 0),
                control('m3', '符合环评及批复防护距离', 0),
                control('m4', '近三年突发大气环境事件', 20)]
    return SimpleNamespace(task_id='t1', report_as_of=None, risk_assessments=[],
                           risk_substances=[substance], risk_scores=[process, *controls],
                           receptors=receptors)


def _read_input(facts, row, name, parameter, documents, value_type='number'):
    field = row.fields.get(name)
    source = {'field_path': f'{row.collection}.{name}', 'record_id': row.record_id,
              'fact_ids': [], 'evidence': [], 'issues': []}
    if field is None or not field.candidates:
        return None, source, 'missing', None
    return field.candidates[0].value, source, None, None


def _entries(facts):
    return {(entry['kind'], entry.get('medium')): entry for entry in
            calculate_risk_chain(facts, {}, _read_input, 'engine', 'adapter')}


class ReceptorDerivedETests(unittest.TestCase):
    RECEPTORS = [
        _receptor('r1', '居民点', '300m', '600人'),
        _receptor('r2', '学校', '3km', 11400),
        _receptor('r3', '下游饮用水水源保护区', 5000, None, category='饮用水水源保护区',
                  direction='下游'),
    ]

    def test_medium_inferred_from_section_evidence(self):
        entries = _entries(_facts(self.RECEPTORS, section='表3.3-1 涉气风险物质一览表'))
        self.assertEqual(entries[('q', 'air')]['result']['values']['grade'], 'Q1')
        self.assertEqual(entries[('m', 'air')]['result']['values']['grade'], 'M2')
        self.assertEqual(entries[('e_air', 'air')]['result']['values']['grade'], 'E2')
        self.assertFalse(any(kind == 'e_water' for kind, _ in entries))
        self.assertEqual(entries[('risk_grade', 'air')]['result']['values']['grade'], '较大')
        air_inputs = entries[('e_air', 'air')]['inputs']
        self.assertEqual(air_inputs['receptors.population_500m']['value'], 600)
        self.assertEqual(air_inputs['receptors.population_5km']['value'], 12000)
        self.assertFalse(air_inputs['receptors.special_area_5km']['value'])

    def test_unscoped_inventory_trials_both_media(self):
        entries = _entries(_facts(self.RECEPTORS))
        self.assertEqual(entries[('e_air', 'air')]['result']['values']['grade'], 'E2')
        self.assertEqual(entries[('e_water', 'water')]['result']['values']['grade'], 'E1')
        self.assertEqual(entries[('risk_grade', 'air')]['result']['values']['grade'], '较大')
        self.assertIn('assessment_medium_inferred', entries[('q', 'air')]['scope_issues'])
        self.assertEqual(entries[('enterprise_risk', None)]['result']['values']['grade'], '较大')

    def test_wan_in_a_place_name_is_not_a_population_multiplier(self):
        receptors = [_receptor('r6', '万寿路居民点', '300m', '800人')]
        entries = _entries(_facts(receptors, section='涉气风险物质一览表'))
        self.assertEqual(entries[('e_air', 'air')]['inputs']['receptors.population_500m']['value'],
                         800)

    def test_missing_water_e_does_not_block_air_enterprise_grade(self):
        receptors = [row for row in self.RECEPTORS if row.record_id != 'r3']
        entries = _entries(_facts(receptors))
        self.assertEqual(entries[('risk_grade', 'air')]['result']['status'], 'needs_review')
        self.assertEqual(entries[('risk_grade', 'water')]['result']['status'], 'missing_parameters')
        enterprise = entries[('enterprise_risk', None)]
        self.assertEqual(enterprise['result']['status'], 'needs_review')
        self.assertTrue(any('水介质分级缺少必要数据' in warning
                            for warning in enterprise['result']['warnings']))

    def test_survey_process_score_is_not_double_counted_from_score_row(self):
        facts = _facts(self.RECEPTORS, section='涉气风险物质一览表')
        facts.risk_assessments = [_record('a1', 'risk_assessments', {
            'medium': _field('air', [_candidate('air')]),
            'process_score': _field(12, [_candidate(12)]),
        })]
        entries = _entries(facts)
        m = entries[('m', 'air')]
        self.assertEqual(m['result']['values']['process_score'], 12)
        self.assertEqual(m['result']['values']['score'], 32)

    def test_unscoped_scores_attach_to_single_explicit_medium(self):
        facts = _facts(self.RECEPTORS)
        facts.risk_substances[0].fields['medium'] = _field('air', [_candidate('air')])
        entries = _entries(facts)
        self.assertEqual(entries[('m', 'air')]['result']['values']['score'], 30)
        self.assertIn('assessment_medium_inferred', entries[('m', 'air')]['scope_issues'])
        self.assertFalse(any(kind == 'm' and medium == 'water' for kind, medium in entries))

    def test_duplicate_receptor_counted_once(self):
        receptors = [*self.RECEPTORS, _receptor('r4', '居民点', '400m', '800人')]
        entries = _entries(_facts(receptors, section='涉气风险物质一览表'))
        air_inputs = entries[('e_air', 'air')]['inputs']
        self.assertEqual(air_inputs['receptors.population_500m']['value'], 800)
        self.assertEqual(air_inputs['receptors.population_5km']['value'], 12200)

    def test_missing_population_is_noted_not_counted(self):
        receptors = [*self.RECEPTORS, _receptor('r5', '学校（无人口）', '1km', None)]
        entries = _entries(_facts(receptors, section='涉气风险物质一览表'))
        self.assertTrue(any('缺少人口' in warning
                            for warning in entries[('e_air', 'air')]['result']['warnings']))
        self.assertEqual(entries[('e_air', 'air')]['inputs']['receptors.population_5km']['value'],
                         12000)

    def test_no_receptors_keeps_e_blocked(self):
        entries = _entries(_facts([], section='涉气风险物质一览表'))
        self.assertEqual(entries[('e_air', 'air')]['result']['status'], 'missing_parameters')
        self.assertIn('population_500m', entries[('e_air', 'air')]['blocked_inputs'])
        self.assertEqual(entries[('risk_grade', 'air')]['result']['status'], 'missing_parameters')

    def test_score_table_process_row_and_missing_basis(self):
        entries = _entries(_facts(self.RECEPTORS, section='涉气风险物质一览表'))
        self.assertEqual(entries[('m', 'air')]['result']['values']['process_score'], 10)
        self.assertEqual(entries[('m', 'air')]['result']['values']['score'], 30)
        self.assertEqual(entries[('q', 'air')]['inputs']['s1.basis']['value'],
                         '来源表临界量；适用条款待人工核实')
        self.assertEqual(entries[('m', 'air')]['inputs']['m2.basis']['value'],
                         '来源表评分；适用条款待人工核实')


if __name__ == '__main__':
    unittest.main()
