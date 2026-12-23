"""Coverage describes processing, never extraction accuracy."""


def document_coverage(document_id, rows, candidate_count, issues, *, parse_status='processed'):
    parsed = {r.block_id for r in rows}
    rules = {r.block_id for r in rows if r.status == 'rules_extracted'}
    model = {r.block_id for r in rows if r.model_status == 'processed'}
    skipped = {r.block_id for r in rows if r.reason == 'heading_or_empty'}
    warnings = sorted({i.get('code') for i in issues if i.get('document_id') == document_id and i.get('code')})
    if not candidate_count:
        warnings.append('zero_fact_candidates')
    if any(r.model_status == 'limited' for r in rows):
        warnings.append('model_limited')
    if any(r.model_status == 'failed' or r.status == 'failed' for r in rows):
        warnings.append('extraction_failed')
    processed = rules | model
    status = 'none' if not processed else 'covered' if parsed <= processed | skipped else 'partial'
    return {'parse_status': parse_status, 'parsed_blocks': len(parsed),
            'rules_covered_blocks': len(rules), 'model_processed_blocks': len(model),
            'processed_blocks': len(processed), 'candidate_count': candidate_count,
            'unclassified_tables': sum(i.get('code') == 'unclassified_table' and i.get('document_id') == document_id for i in issues),
            'warnings': sorted(set(warnings)), 'extraction_status': status}


def coverage_summary(documents):
    relevant = [d for d in documents if d.get('status') not in {'excluded', 'duplicate'}]
    reports = [d.get('coverage_report', {'parse_status': d.get('status', 'unknown'),
                'extraction_status': 'none', 'warnings': ['coverage_unavailable']}) for d in relevant]
    warnings = sorted({w for r in reports for w in r.get('warnings', [])})
    reliable = bool(reports) and all(r.get('parse_status') == 'processed' and r.get('extraction_status') == 'covered'
                                    and not r.get('warnings') for r in reports)
    return {'available': bool(reports), 'document_count': len(reports),
            'zero_candidate_documents': sum('zero_fact_candidates' in r.get('warnings', []) for r in reports),
            'reliable_for_absence': reliable, 'warnings': warnings,
            'documents': [{'document_id': d.get('document_id'), 'filename': d.get('filename', d.get('path')),
                           **r} for d, r in zip(relevant, reports)]}
