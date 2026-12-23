"""Verified, task-bound source views; historical archives are never modified."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3

from app.reference_library.parser import parse_report
from app.reference_library.schemas import ParsedReport
from app.storage import atomic_json
from .repository import KnowledgeRepository
from .schemas import Subject


def _hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _inside(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute() or PureWindowsPath(relative).is_absolute():
        raise ValueError('unsafe_archive_path')
    # Reject drive-relative Windows paths as well as traversal on either OS.
    if PureWindowsPath(relative).drive or '..' in relative.replace('\\', '/').split('/'):
        raise ValueError('unsafe_archive_path')
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError('unsafe_archive_path')
    return path


def load_source_catalog(data_dir, task_id: str, *, cache_dir=None) -> dict:
    """Read only registered target materials, verifying every original first.

    External CLI directories do not implicitly become repository tasks. Missing
    snapshots can be reparsed only with an explicit run-owned cache directory.
    Coverage describes available parsed blocks, never an exhaustive fact search.
    """
    result = {'task_id': task_id, 'target': None, 'documents': [], 'blocks': [], 'reports': [],
              'coverage': {'status': 'unavailable', 'search_status': 'not_searched',
                           'issues': [], 'excluded_document_ids': []}}

    def issue(code, document_id=None, detail=None):
        row = {'code': code, 'document_id': document_id}
        if detail:
            row['detail'] = detail
        result['coverage']['issues'].append(row)

    def finish():
        if result['blocks']:
            result['coverage']['status'] = 'incomplete' if result['coverage']['issues'] else 'available'
        result['coverage']['document_count'] = len(result['documents'])
        result['coverage']['block_count'] = len(result['blocks'])
        result['version'] = _hash(result)
        return result

    if not isinstance(task_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', task_id):
        issue('invalid_task_id')
        return finish()
    repository = KnowledgeRepository(Path(data_dir))
    try:
        with repository.connection() as db:
            row = db.execute('SELECT enterprise_id,facts_json FROM extraction_runs WHERE task_id=?', (task_id,)).fetchone()
        if row is None:
            issue('task_not_found')
            return finish()
        facts = json.loads(row['facts_json'])
        if (not isinstance(facts, dict) or not isinstance(facts.get('subjects'), list)
            or not all(isinstance(subject, dict) for subject in facts['subjects'])
            or not isinstance(facts.get('documents'), list)
            or not all(isinstance(binding, dict) for binding in facts['documents'])):
            raise ValueError('invalid task metadata')
        subject_id = facts['target_subject_id']
        subjects = [s for s in facts['subjects'] if s.get('subject_id') == subject_id]
        if facts.get('task_id') != task_id or len(subjects) != 1:
            issue('target_identity_unresolved')
            return finish()
        target = Subject.model_validate(subjects[0]).model_dump(mode='json')
        result['target'] = {**target, 'enterprise_id': row['enterprise_id']}
    except (KeyError, ValueError, TypeError, sqlite3.DatabaseError):
        issue('task_metadata_unavailable')
        return finish()

    base = Path(data_dir).resolve() / 'enterprise-facts'
    root = (base / task_id).resolve()
    if not root.is_relative_to(base.resolve()):
        issue('unsafe_task_path')
        return finish()
    try:
        manifest = _read(_inside(root, 'source-manifest.json'))
        if not isinstance(manifest, list):
            raise ValueError('invalid manifest')
    except (OSError, ValueError):
        issue('source_unavailable')
        return finish()
    eligible = {}
    for binding in facts.get('documents', []):
        doc_id = binding.get('document_id')
        if binding.get('document_role') != 'target_material' or binding.get('subject_id') != subject_id:
            result['coverage']['excluded_document_ids'].append(doc_id)
            continue
        # CLI bindings may omit the optional declared hash; document_id is the
        # original-byte SHA256 persisted by the parser, not a filename identity.
        digest = binding.get('sha256') or doc_id
        if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest) or doc_id != digest:
            issue('source_identity_invalid', doc_id)
            continue
        entries = [m for m in manifest if isinstance(m, dict) and m.get('sha256') == digest]
        if len(entries) != 1:
            issue('source_manifest_ambiguous' if entries else 'source_unavailable', doc_id)
            continue
        entry = entries[0]
        try:
            path = _inside(root, entry.get('archive_path'))
            content = path.read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                issue('source_hash_mismatch', doc_id)
                continue
        except ValueError:
            issue('unsafe_archive_path', doc_id)
            continue
        except OSError:
            issue('source_unavailable', doc_id)
            continue
        # Use registered/display names only for parser suffix, never for opening.
        filename = binding.get('filename') or entry.get('filename') or path.name
        eligible[doc_id] = {'document_id': doc_id, 'sha256': digest,
                            'filename': filename, 'archive_path': entry['archive_path'],
                            'document_role': 'target_material', 'subject_id': subject_id,
                            'material_as_of': binding.get('material_as_of')}

    reports = []
    snapshot_missing = False
    try:
        reports = _read(_inside(root, 'parsed-reports.json'))
        if not isinstance(reports, list):
            raise ValueError('invalid parsed reports')
    except (OSError, ValueError):
        snapshot_missing = True
        if cache_dir is None:
            issue('parsed_snapshot_unavailable')
        else:
            cache = Path(cache_dir).resolve()
            if cache == base.resolve() or cache.is_relative_to(base.resolve()):
                issue('unsafe_cache_directory')
            else:
                for doc_id, doc in eligible.items():
                    try:
                        path = _inside(root, doc['archive_path'])
                        content = path.read_bytes()
                        if hashlib.sha256(content).hexdigest() != doc_id:
                            issue('source_hash_mismatch', doc_id)
                            continue
                        if path.suffix.lower() == '.dwg':
                            from app.drawings.reader import read_drawing, to_parsed_report
                            report = to_parsed_report(read_drawing(path, filename=doc['filename']))
                        else:
                            report = parse_report(doc['filename'], content)
                        if report.document_id != doc_id:
                            issue('source_identity_invalid', doc_id)
                            continue
                        reports.append(report.model_dump(mode='json'))
                    except Exception as exc:
                        issue('parse_incomplete', doc_id, type(exc).__name__)
                atomic_json(cache / 'parsed-reports.json', reports)

    report_counts = {}
    valid_reports = []
    for raw in reports:
        if (not isinstance(raw, dict) or not isinstance(raw.get('document_id'), str)
            or not isinstance(raw.get('blocks', []), list)):
            issue('parsed_snapshot_invalid')
            continue
        doc_id = raw.get('document_id')
        report_counts[doc_id] = report_counts.get(doc_id, 0) + 1
        valid_reports.append(raw)
    for raw in valid_reports:
        doc_id = raw.get('document_id')
        if doc_id not in eligible:
            # Expected exclusions are not errors; unexpected foreign reports are.
            if doc_id not in result['coverage']['excluded_document_ids']:
                issue('report_document_not_in_task', doc_id)
            continue
        if report_counts[doc_id] != 1:
            issue('duplicate_document_report', doc_id)
            continue
        if any(b.get('document_id', doc_id) != doc_id for b in raw.get('blocks', []) if isinstance(b, dict)):
            issue('block_document_not_in_task', doc_id)
            continue
        try:
            report = ParsedReport.model_validate(raw)
            block_ids = [b.block_id for b in report.blocks]
            if len(block_ids) != len(set(block_ids)):
                raise ValueError('duplicate block ids')
        except ValueError:
            issue('parsed_snapshot_invalid', doc_id)
            continue
        result['documents'].append({**eligible[doc_id], 'parser_version': report.parser_version,
                                    'reparsed': snapshot_missing})
        result['reports'].append(report.model_dump(mode='json'))
        for block in report.blocks:
            result['blocks'].append({**block.model_dump(mode='json'), 'document_id': doc_id,
                                     'subject_id': subject_id, 'document_role': 'target_material',
                                     'filename': eligible[doc_id]['filename']})
        for warning in report.issues:
            if warning.affects_completeness:
                issue('parse_incomplete', doc_id, warning.code)
    present = {doc['document_id'] for doc in result['documents']}
    for doc_id in eligible.keys() - present:
        issue('parsed_document_unavailable', doc_id)
    return finish()
