"""用 Word COM 更新 docx 目录域，并缓存结果。

应急预案样稿的目录域只带一句“目录待更新，请在 Word 中更新域”；风险评估样稿
恰好缓存了目录条目。导出后调用 Word 更新域，两种报告都能得到与正文一致的
目录和页码。Word 不可用（非 Windows、未安装、无桌面会话）时返回 ``None``，
导出继续使用原占位符，不阻断下载。

此时由 :func:`mark_update_fields` 给文档打上 ``w:updateFields``：接收方在 Word
中打开时自动刷新目录和页码，避免风险评估样稿里缓存的旧目录被当作成品交付。
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path

from lxml import etree

logger = logging.getLogger(__name__)

_SCRIPT = Path(__file__).with_name('update_toc.ps1')
_LOCK = threading.Lock()

_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_WQ = '{%s}' % _W
_SETTINGS_PART = 'word/settings.xml'
# CT_Settings 中排在 updateFields 之后的元素；据此按 schema 顺序插入。
_SETTINGS_AFTER_UPDATE_FIELDS = frozenset({
    'hdrShapeDefaults', 'footnotePr', 'endnotePr', 'compat', 'docVars', 'rsids',
    'mathPr', 'attachedSchema', 'themeFontLang', 'clrSchemeMapping',
    'doNotIncludeSubdocsInStats', 'doNotAutoCompressPictures', 'forceUpgrade',
    'captions', 'readModeInkLockDown', 'smartTagType', 'schemaLibrary',
    'shapeDefaults', 'doNotEmbedSmartTags', 'decimalSymbol', 'listSeparator',
})


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)


def enabled() -> bool:
    if os.name != 'nt':
        return False
    value = os.getenv('TOC_UPDATE_VIA_WORD', '1').strip().lower()
    return value not in {'0', 'false', 'no', ''}


def _cache_paths(root: Path) -> tuple[Path, Path]:
    return root / 'document-toc.docx', root / 'document-toc.sha256'


def _cached(root: Path | None, digest: str) -> bytes | None:
    if root is None:
        return None
    docx_path, hash_path = _cache_paths(root)
    try:
        if docx_path.is_file() and hash_path.read_text(encoding='utf-8').strip() == digest:
            return docx_path.read_bytes()
    except OSError:
        return None
    return None


def _store(root: Path | None, digest: str, content: bytes) -> None:
    if root is None:
        return
    docx_path, hash_path = _cache_paths(root)
    try:
        tmp = docx_path.with_suffix('.docx.tmp')
        tmp.write_bytes(content)
        os.replace(tmp, docx_path)
        hash_path.write_text(digest, encoding='utf-8')
    except OSError:
        logger.warning('目录缓存写入失败', exc_info=True)


def mark_update_fields(content: bytes) -> bytes:
    """标记 Word 打开文档时刷新域（目录、页码等）。

    Word COM 不可用或更新失败时导出继续使用样稿里的目录缓存；风险评估样稿
    缓存的是旧页码，而应急预案样稿只有占位提示。写入 ``w:updateFields`` 后
    接收方用 Word 打开即自动刷新，不依赖导出机上的 Word。

    没有 settings 部件或已请求更新时原样返回 ``content``。
    """
    if not content:
        return content
    with zipfile.ZipFile(io.BytesIO(content)) as source:
        if _SETTINGS_PART not in source.namelist():
            return content
        root = etree.fromstring(source.read(_SETTINGS_PART), parser=_parser())
        existing = root.find(_WQ + 'updateFields')
        if existing is not None:
            value = (existing.get(_WQ + 'val') or 'true').strip().lower()
            if value not in {'0', 'false', 'off'}:
                return content
            existing.set(_WQ + 'val', 'true')
        else:
            element = etree.Element(_WQ + 'updateFields')
            element.set(_WQ + 'val', 'true')
            anchor = next(
                (child for child in root
                 if isinstance(child.tag, str)
                 and etree.QName(child).localname in _SETTINGS_AFTER_UPDATE_FIELDS),
                None,
            )
            if anchor is not None:
                anchor.addprevious(element)
            else:
                root.append(element)
        settings = etree.tostring(root, encoding='UTF-8', xml_declaration=True)
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as target:
            target.comment = source.comment
            for item in source.infolist():
                if item.is_dir() or item.filename.endswith('/'):
                    continue
                target.writestr(item, settings if item.filename == _SETTINGS_PART
                                else source.read(item.filename))
    return output.getvalue()


def update_toc(content: bytes, *, root: Path | None = None,
               timeout: float = 180.0) -> bytes | None:
    """返回更新目录后的 docx；失败或未启用时返回 None。"""
    from .normalize import normalize_word2007

    if not content or not enabled():
        return None
    digest = hashlib.sha256(content).hexdigest()
    cached = _cached(root, digest)
    if cached is not None:
        normalized = normalize_word2007(cached)
        if normalized != cached:
            _store(root, digest, normalized)
        return normalized
    with _LOCK:
        # 并发导出时只让一个请求启动 Word；其余命中刚写好的缓存。
        cached = _cached(root, digest)
        if cached is not None:
            normalized = normalize_word2007(cached)
            if normalized != cached:
                _store(root, digest, normalized)
            return normalized
        try:
            with tempfile.TemporaryDirectory(prefix='toc-', ignore_cleanup_errors=True) as tmp:
                target = Path(tmp) / 'document.docx'
                target.write_bytes(content)
                completed = subprocess.run(
                    ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                     '-File', str(_SCRIPT), '-Path', str(target)],
                    capture_output=True, timeout=timeout,
                )
                if completed.returncode != 0:
                    error = (completed.stderr or b'').decode('utf-8', 'ignore').strip()
                    logger.warning('目录域更新失败，保留占位：%s', error[:300])
                    return None
                updated = target.read_bytes()
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning('目录域更新不可用，保留占位：%s', type(exc).__name__)
            return None
        if updated == content:
            return None
        updated = normalize_word2007(updated)
        _store(root, digest, updated)
        return updated


__all__ = ['enabled', 'mark_update_fields', 'update_toc']
