"""Shared helpers for locating and rasterizing source images in DOCX files.

The source catalog and the source scan must agree on what counts as an image.
In particular, Word/Visio figures are often stored as OLE objects whose visible
preview lives in a VML ``v:imagedata`` (usually an EMF), not in an
``a:blip``.  Scanning only ``a:blip`` silently drops those figures; they then
never reach the AI judge or the caption binding stage.
"""
from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import tempfile
from pathlib import Path

from docx.oxml.ns import qn
from PIL import Image

# ``python-docx``'s qn() has no ``v`` prefix; use the namespace literal.
VML_IMAGE = '{urn:schemas-microsoft-com:vml}imagedata'
# Visio OLE previews are often EMF; rasterize wide enough for an A4 page.
EMF_RASTER_WIDTH = 2400
VECTOR_SUFFIXES = ('.emf', '.wmf')

# Building the catalog and scanning the same document both rasterize the same
# EMF previews.  Cache by original bytes + target width so a document is not
# converted twice in one extraction task.
_RASTER_CACHE: dict[tuple[str, int], bytes] = {}
_RASTER_CACHE_LIMIT = 64


def paragraph_image_refs(paragraph) -> list[str]:
    """Return image relationship IDs from both DrawingML and VML/OLE pictures."""
    refs: list[str] = []
    for node in paragraph.iter(qn('a:blip')):
        ref = node.get(qn('r:embed'))
        if ref and ref not in refs:
            refs.append(ref)
    for node in paragraph.iter(VML_IMAGE):
        ref = node.get(qn('r:id'))
        if ref and ref not in refs:
            refs.append(ref)
    return refs


def is_vector_image(partname: str) -> bool:
    return str(partname).lower().endswith(VECTOR_SUFFIXES)


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _normalize_png(data: bytes, width: int) -> bytes:
    """Composite transparency onto white and normalize the output width."""
    with Image.open(io.BytesIO(data)) as image:
        if image.mode in {'RGBA', 'LA', 'P'}:
            image = image.convert('RGBA')
            background = Image.new('RGB', image.size, 'white')
            background.paste(image, mask=image.split()[-1])
            image = background
        else:
            image = image.convert('RGB')
        if width and image.width != width:
            height = max(1, round(image.height * width / image.width))
            image = image.resize((width, height), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format='PNG')
        return output.getvalue()


def _rasterize_with_soffice(exe: str, blob: bytes, width: int) -> bytes:
    with tempfile.TemporaryDirectory(prefix='emf-') as tmp:
        source = Path(tmp) / 'source.emf'
        profile = Path(tmp) / 'profile'
        source.write_bytes(blob)
        subprocess.run([
            exe, '--headless', '--norestore', '--nologo', '--nodefault',
            f'-env:UserInstallation={profile.as_uri()}',
            '--convert-to', 'png', '--outdir', tmp, str(source),
        ], capture_output=True, text=True, timeout=120)
        target = Path(tmp) / 'source.png'
        if not target.is_file():
            raise RuntimeError('soffice_emf_failed')
        data = target.read_bytes()
    return _normalize_png(data, width)


def _rasterize_with_powershell(exe: str, blob: bytes, width: int) -> bytes:
    with tempfile.TemporaryDirectory(prefix='emf-') as tmp:
        source = Path(tmp) / 'source.emf'
        target = Path(tmp) / 'source.png'
        source.write_bytes(blob)
        script = (
            "Add-Type -AssemblyName System.Drawing;"
            f"$img=[System.Drawing.Image]::FromFile({_ps_quote(str(source))});"
            f"$w={int(width)}; $h=[int]($img.Height*$w/$img.Width);"
            "$bmp=New-Object System.Drawing.Bitmap($w,$h);"
            "$g=[System.Drawing.Graphics]::FromImage($bmp);"
            "$g.SmoothingMode=[System.Drawing.Drawing2D.SmoothingMode]::HighQuality;"
            "$g.InterpolationMode=[System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic;"
            "$g.PixelOffsetMode=[System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality;"
            "$g.Clear([System.Drawing.Color]::White);"
            "$g.DrawImage($img,0,0,$w,$h);"
            f"$bmp.Save({_ps_quote(str(target))},[System.Drawing.Imaging.ImageFormat]::Png);"
            "$g.Dispose(); $bmp.Dispose(); $img.Dispose();"
        )
        subprocess.run([exe, '-NoProfile', '-Command', script],
                       capture_output=True, text=True, timeout=120)
        if not target.is_file():
            raise RuntimeError('emf_rasterize_failed')
        data = target.read_bytes()
    return _normalize_png(data, width)


def rasterize_emf(blob: bytes, width: int = EMF_RASTER_WIDTH) -> tuple[bytes, int, int]:
    """Rasterize an EMF/WMF preview to a high-resolution PNG.

    LibreOffice is preferred because it exists in the Linux API image; a
    PowerShell/System.Drawing fallback keeps Windows-host runs working.
    """
    key = (hashlib.sha256(blob).hexdigest(), int(width))
    cached = _RASTER_CACHE.get(key)
    if cached is not None:
        with Image.open(io.BytesIO(cached)) as image:
            return cached, image.width, image.height

    errors: list[str] = []
    for command in ('soffice', 'libreoffice'):
        exe = shutil.which(command)
        if not exe:
            continue
        try:
            data = _rasterize_with_soffice(exe, blob, width)
            break
        except Exception as exc:
            errors.append(f'{command}:{type(exc).__name__}')
    else:
        exe = shutil.which('powershell') or shutil.which('pwsh')
        if not exe:
            raise RuntimeError('emf_rasterizer_unavailable')
        try:
            data = _rasterize_with_powershell(exe, blob, width)
        except Exception as exc:
            errors.append(f'powershell:{type(exc).__name__}')
            raise RuntimeError('emf_rasterize_failed:' + ','.join(errors)) from exc

    if len(_RASTER_CACHE) >= _RASTER_CACHE_LIMIT:
        _RASTER_CACHE.clear()
    _RASTER_CACHE[key] = data
    with Image.open(io.BytesIO(data)) as image:
        return data, image.width, image.height
