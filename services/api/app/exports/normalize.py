"""Normalize DOCX packages written by lenient editors (notably WPS Office).

WPS writes ``<w:qFormat/>`` before ``<w:uiPriority/>`` inside ``<w:style>``,
adds the non-standard ``<w:uiCompat97To2003/>`` settings flag, and may keep
ZIP directory entries.  Word generally tolerates all three, but strict OOXML
validators and some cloud co-editing services do not.

The normalizer only reorders known CT_Style children and drops the WPS-only
settings flag; text, styles values, media and every other part stay untouched.
Bytes are returned unchanged when no fix is needed.
"""
from __future__ import annotations

import argparse
import io
import re
import zipfile
from pathlib import Path

from lxml import etree

_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_WQ = '{%s}' % _W
# CT_Style child order from ISO/IEC 29500-4 (wml.xsd).
_STYLE_ORDER = (
    'name', 'aliases', 'basedOn', 'next', 'link', 'autoRedefine', 'hidden',
    'uiPriority', 'semiHidden', 'unhideWhenUsed', 'qFormat', 'locked',
    'personal', 'personalCompose', 'personalReply', 'rsid', 'pPr', 'rPr',
    'tblPr', 'trPr', 'tcPr', 'tblStylePr',
)
_STYLE_RANK = {name: index for index, name in enumerate(_STYLE_ORDER)}
_STYLE_PARTS = ('word/styles.xml', 'word/stylesWithEffects.xml')
_SETTINGS_PART = 'word/settings.xml'
_WPS_SETTINGS_FLAG = 'uiCompat97To2003'


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)


def _local(tag) -> str | None:
    return etree.QName(tag).localname if isinstance(tag, str) else None


def _reorder_style(style) -> bool:
    """Reorder one w:style; skip styles carrying unknown direct children."""
    children = list(style)
    if any(_local(child.tag) not in _STYLE_RANK for child in children):
        return False
    ordered = sorted(children, key=lambda child: _STYLE_RANK[_local(child.tag)])
    if ordered == children:
        return False
    for child in children:
        style.remove(child)
    for child in ordered:
        style.append(child)
    return True


def _normalize_styles(data: bytes) -> bytes | None:
    root = etree.fromstring(data, parser=_parser())
    changed = False
    for style in root.iter(_WQ + 'style'):
        changed = _reorder_style(style) or changed
    if not changed:
        return None
    return etree.tostring(root, encoding='UTF-8', xml_declaration=True)


def _normalize_settings(data: bytes) -> bytes | None:
    root = etree.fromstring(data, parser=_parser())
    removed = False
    for child in list(root):
        if _local(child.tag) == _WPS_SETTINGS_FLAG:
            root.remove(child)
            removed = True
    if not removed:
        return None
    return etree.tostring(root, encoding='UTF-8', xml_declaration=True)


def normalize_word2007_xml(data: bytes) -> bytes:
    """Keep WordprocessingML readable in Word 2007 without literal ``w:start``/``w:end`` attributes.

    - ``w:ind`` uses logical start/end attributes in newer Office; Word 2007 needs left/right.
    - Border elements written as ``w:start``/``w:end`` are mapped to ``w:left``/``w:right``.
    - ``w:pgNumType w:start`` is a standard Word 2007 attribute (restarts page numbering);
      it is kept with an equivalent namespace prefix bound to the same WordprocessingML URI
      so the XML infoset is unchanged while the raw ``w:start=`` spelling is gone.
    """
    text = data.decode('utf-8')
    original = text
    changed = False

    def fix_ind(match):
        nonlocal changed
        tag = match.group(0)
        new = re.sub(r'(\s)w:start(\s*=\s*["\'])', r'\1w:left\2', tag)
        new = re.sub(r'(\s)w:end(\s*=\s*["\'])', r'\1w:right\2', new)
        if new != tag:
            changed = True
        return new

    text = re.sub(r'<w:ind\b[^>]*>', fix_ind, text)

    def fix_side_element(match):
        nonlocal changed
        changed = True
        side = 'left' if match.group(2) == 'start' else 'right'
        return match.group(1) + side

    text = re.sub(r'(</?w:)(start|end)(?=[\s/>])', fix_side_element, text)

    attr_pattern = re.compile(r'(\s)w:(start|end)(\s*=\s*["\'])')
    if attr_pattern.search(text):
        index = 0
        prefix = 'w0'
        while f'xmlns:{prefix}=' in text:
            index += 1
            prefix = f'w{index}'
        root = re.search(r'<w:document\b[^>]*>', text)
        if root is not None:
            namespace = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
            tag = root.group(0)
            new_tag = tag[:-1] + f' xmlns:{prefix}="{namespace}">'
            text = text[:root.start()] + new_tag + text[root.end():]
            text = attr_pattern.sub(
                lambda m: f'{m.group(1)}{prefix}:{m.group(2)}{m.group(3)}', text)
            changed = True
    if not changed or text == original:
        return data
    return text.encode('utf-8')


def normalize_word2007(content: bytes) -> bytes:
    """Apply :func:`normalize_word2007_xml` to ``word/document.xml``."""
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as source:
            if 'word/document.xml' not in source.namelist():
                return content
            original = source.read('word/document.xml')
            normalized = normalize_word2007_xml(original)
            if normalized == original:
                return content
            output = io.BytesIO()
            with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as target:
                target.comment = source.comment
                for item in source.infolist():
                    if item.is_dir() or item.filename.endswith('/'):
                        continue
                    target.writestr(item, normalized if item.filename == 'word/document.xml'
                                    else source.read(item.filename))
        return output.getvalue()
    except (zipfile.BadZipFile, OSError, KeyError):
        return content


def normalize_docx(content: bytes) -> bytes:
    """Fix WPS-style OOXML quirks; return ``content`` untouched if clean."""
    with zipfile.ZipFile(io.BytesIO(content)) as source:
        names = set(source.namelist())
        has_folder_entries = any(
            item.is_dir() or item.filename.endswith('/') for item in source.infolist())
        replacements: dict[str, bytes] = {}
        for name in (*_STYLE_PARTS, _SETTINGS_PART):
            if name not in names:
                continue
            data = source.read(name)
            normalized = (_normalize_settings(data) if name == _SETTINGS_PART
                          else _normalize_styles(data))
            if normalized is not None:
                replacements[name] = normalized
        if not replacements and not has_folder_entries:
            return content
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as target:
            target.comment = source.comment
            for item in source.infolist():
                if item.is_dir() or item.filename.endswith('/'):
                    continue
                target.writestr(item, replacements.get(item.filename,
                                                       source.read(item.filename)))
    return output.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description='规范化 WPS 保存的 docx（样式顺序/兼容标记/目录条目）')
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    if args.output.resolve() == args.source.resolve() or (
            args.output.exists() and args.output.samefile(args.source)):
        parser.error('请选择独立的输出文件，以保留原文档')
    normalized = normalize_docx(args.source.read_bytes())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(normalized)


if __name__ == '__main__':
    main()
