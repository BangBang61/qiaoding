"""Shared API/CLI conversion; reject stale bindings before rendering."""
import io
import json
import re
from pathlib import Path
from docx import Document
from docx.oxml import OxmlElement
from app.generation.onsite_artifacts import blocks, validate_bundle
from app.exports.onsite_table import build_onsite_table


class OnsiteExportError(ValueError):
    pass


def load_onsite_bundle(path: Path):
    if not path.exists(): return None
    try: return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError): raise OnsiteExportError('onsite_artifact_invalid') from None


def prepare_onsite_export(markdown: str, bundle: dict | None, *,
                          binding_markdown: str | None = None) -> tuple[str, dict]:
    """Bind the onsite bundle to the stored draft, then render the export copy.

    ``binding_markdown`` is the Markdown the bundle was generated from; export-only
    rewrites (for example dropping property tables) must not invalidate it.
    """
    binding = binding_markdown if binding_markdown is not None else markdown
    if '<!-- onsite:' not in markdown:
        # Empty-card structured drafts still validate their document binding.
        if bundle is not None:
            try: validate_bundle(binding, bundle)
            except ValueError as exc: raise OnsiteExportError(str(exc)) from None
        return markdown, {}
    if bundle is None: raise OnsiteExportError('onsite_artifact_missing')
    try:
        cards = validate_bundle(binding, bundle)
        matches = blocks(markdown)
    except ValueError as exc: raise OnsiteExportError(str(exc)) from None
    copy = markdown
    for match in reversed(matches):
        title = match[2].splitlines()[0]
        anchor = f'【现场处置表：{match[1]}】（占位）'
        copy = copy[:match.start()] + title + '\n\n' + anchor + copy[match.end():]
    return copy, {'cards': {k: v.model_dump() for k, v in cards.items()}, 'expected_ids': list(cards)}


def insert_onsite_tables(docx_bytes: bytes, prepared: dict) -> tuple[bytes, dict]:
    if not prepared: return docx_bytes, {'inserted': [], 'errors': []}
    document = Document(io.BytesIO(docx_bytes))
    expected = prepared['expected_ids']
    matches = {key: [] for key in expected}
    for p in document.element.xpath('.//w:p'):
        text = ''.join(p.xpath('.//w:t/text()')).strip()
        match = re.fullmatch(r'【现场处置表：(onsite-[0-9]{3})】（占位）', text)
        if not match: continue
        if match[1] not in matches or p.getparent() != document.element.body:
            raise OnsiteExportError('onsite_anchor_invalid')
        matches[match[1]].append(p)
    if any(len(matches[key]) != 1 for key in expected): raise OnsiteExportError('onsite_anchor_missing_or_duplicate')
    for key in expected:
        p = matches[key][0]
        title = p.getprevious()
        while title is not None and not ''.join(title.itertext()).strip(): title = title.getprevious()
        if title is None or title.tag.rsplit('}', 1)[-1] != 'p': raise OnsiteExportError('onsite_title_missing')
        pp = title.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}pPr')
        if pp is None:
            pp = OxmlElement('w:pPr')
            title.insert(0, pp)
        for tag in ('pageBreakBefore', 'keepNext'):
            if not pp.findall('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}' + tag): pp.append(OxmlElement('w:' + tag))
        try: table = build_onsite_table(prepared['cards'][key])
        except (ValueError, TypeError, KeyError): raise OnsiteExportError('onsite_table_invalid') from None
        p.getparent().replace(p, table)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue(), {'inserted': expected, 'errors': []}
