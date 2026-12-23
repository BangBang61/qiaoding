"""Derive a Q inventory from documented hazardous-waste storage capacity."""
import unittest

from app.calculations.risk_grading import risk_conclusion
from app.calculations.risk_inventory import derive_risk_inventory, with_derived_risk_inventory
from app.calculations.writing_facts import calculate_writing_facts
from app.enterprise_facts.schemas import (Evidence, Fact, FactField, FactSet,
                                          Record, Subject)


TARGET = 'subject-1'


def _evidence(document_id='doc', quote='1.0', block_id='p50', start=0):
    return Evidence(document_id=document_id, filename='环评.pdf', parser_version='1.0',
                    section_path=[], block_id=block_id, page=50,
                    start=start, end=start + len(quote), quote=quote)


def _fact(path, record_id, value, *, unit=None, evidence, method='model', issues=None):
    return Fact(fact_id='f-' + path + str(value), field_path=path, record_id=record_id,
                value=value, raw=str(value), unit=unit, subject_id=TARGET,
                status='needs_review', method=method, implementation_status='existing',
                evidence=evidence, issues=list(issues or []))


def _field(value, unit, fact, issues=None):
    return FactField(value=value, unit=unit, status='needs_review',
                     candidates=[fact], issues=list(issues or []))


def _warehouse(capacity=1.0, capacity_unit='t', name='危险废物专用暂存区'):
    name_ev = _evidence(quote=name)
    capacity_ev = _evidence(quote=f'{capacity:g}')
    header_ev = _evidence(quote='最大贮存容量（t）')
    return Record(record_id='wh-1', collection='warehouses', fields={
        'name': _field(name, None, _fact('warehouses.name', 'wh-1', name,
                                         evidence=[name_ev])),
        'max_storage': _field(capacity, capacity_unit,
                              _fact('warehouses.max_storage', 'wh-1', capacity, unit=capacity_unit,
                                    evidence=[capacity_ev, header_ev],
                                    issues=['ambiguous_entity', 'model_semantics_review']),
                              issues=['ambiguous_entity', 'model_semantics_review']),
    })


def _waste(name='废机油'):
    ev = _evidence(quote=name)
    return Record(record_id='waste-1', collection='wastes', fields={
        'name': _field(name, None, _fact('wastes.name', 'waste-1', name, evidence=[ev])),
        'hw_category': _field('HW08', None,
                              _fact('wastes.hw_category', 'waste-1', 'HW08', evidence=[ev])),
    })


def _facts(*, capacity=1.0, capacity_unit='t', name='危险废物专用暂存区',
           explicit=None):
    return FactSet(
        task_id='task-1', target_subject_id=TARGET, report_as_of=None,
        subjects=[Subject(subject_id=TARGET, name='测试企业')],
        documents=[{'document_id': 'doc', 'status': 'processed',
                    'document_role': 'target_material', 'subject_id': TARGET}],
        warehouses=[_warehouse(capacity, capacity_unit, name)],
        wastes=[_waste()],
        risk_substances=list(explicit or []),
    )


def _entries(facts):
    return {entry['kind']: entry for entry in calculate_writing_facts(facts)['entries']}


class DerivedInventoryTests(unittest.TestCase):
    def test_derives_mass_from_hazardous_waste_storage_capacity(self):
        facts = _facts()
        records = derive_risk_inventory(facts)
        self.assertEqual(len(records), 1)
        fields = records[0].fields
        self.assertEqual(fields['name'].value, '废机油')
        self.assertEqual(fields['mass_t'].value, 1.0)
        self.assertEqual(fields['mass_t'].unit, 't')
        self.assertIn('设计最大贮存容量', fields['basis'].value)
        self.assertIn('derived_capacity_upper_bound', fields['mass_t'].issues)

    def test_explicit_inventory_is_never_augmented(self):
        explicit = Record(record_id='explicit', collection='risk_substances', fields={
            'name': _field('甲醇', None, _fact('risk_substances.name', 'explicit', '甲醇',
                                               evidence=[_evidence(quote='甲醇')])),
            'mass_t': _field(0.1, 't', _fact('risk_substances.mass_t', 'explicit', 0.1,
                                              unit='t', evidence=[_evidence()])),
        })
        facts = with_derived_risk_inventory(_facts(explicit=[explicit]))
        self.assertEqual([record.record_id for record in facts.risk_substances], ['explicit'])

    def test_ocr_variants_collapse_to_one_substance(self):
        facts = _facts()
        facts.wastes.append(_waste('危险废物（废机油）'))
        records = derive_risk_inventory(facts)
        self.assertEqual([record.fields['name'].value for record in records], ['废机油'])

    def test_non_hazardous_storage_does_not_derive(self):
        facts = _facts(name='一般物料仓库')
        self.assertEqual(derive_risk_inventory(facts), [])

    def test_derived_upper_bound_below_threshold_gives_q0(self):
        entries = _entries(with_derived_risk_inventory(_facts()))
        self.assertEqual(entries['q']['result']['status'], 'needs_review')
        self.assertAlmostEqual(entries['q']['result']['values']['q'], 0.0004)
        self.assertEqual(entries['q']['result']['values']['grade'], 'Q0')
        self.assertEqual(entries['risk_grade']['result']['values']['grade'], '一般')
        self.assertEqual(entries['enterprise_risk']['result']['values']['grade'], '一般')
        self.assertTrue(any('设计容量上限' in warning
                            for warning in entries['q']['result']['warnings']))

    def test_derived_upper_bound_above_threshold_is_inconclusive(self):
        entries = _entries(with_derived_risk_inventory(_facts(capacity=5000)))
        self.assertEqual(entries['q']['result']['values']['grade'], 'Q1')
        self.assertEqual(entries['risk_grade']['result']['status'], 'missing_parameters')
        self.assertEqual(entries['risk_grade']['blocked_inputs']['q'],
                         'derived_upper_bound_not_conclusive')
        self.assertIsNone(risk_conclusion({
            'task_id': 'task-1',
            'calculations': {'entries': list(entries.values())}})['computed'])

    def test_missing_unit_on_capacity_does_not_derive(self):
        facts = _facts(capacity_unit=None)
        self.assertEqual(derive_risk_inventory(facts), [])


if __name__ == '__main__':
    unittest.main()
