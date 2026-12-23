"""Optional ODA -> DXF path for DWG versions LibreDWG cannot decode."""
from collections import Counter
import os
from pathlib import Path
import shutil
import tempfile
import time

import ezdxf

from .backend import DrawingReadError, conversion_slot, run_bounded


def executable() -> str | None:
    configured = os.environ.get("ODA_FILE_CONVERTER", "").strip()
    found = shutil.which(configured or "ODAFileConverter")
    if configured and not found:
        raise DrawingReadError("oda_backend_unavailable")
    return found


def _handle(value):
    return [0, 0, int(value, 16)] if value else [0, 0]


def dxf_payload(path: Path) -> tuple[dict, dict]:
    """Use ezdxf's DXF decoder; retain only the fields consumed by our reader."""
    try:
        doc = ezdxf.readfile(path)
    except (ezdxf.DXFError, UnicodeError, ValueError) as exc:
        raise DrawingReadError("dwg_conversion_failed") from exc
    objects = [{"object": "LAYER", "handle": _handle(layer.dxf.handle), "name": layer.dxf.name}
               for layer in doc.layers]
    layer_handles = {layer.dxf.name: _handle(layer.dxf.handle) for layer in doc.layers}
    for block in doc.blocks:
        objects.append({"object": "BLOCK_HEADER", "name": block.name,
                        "handle": _handle(block.block_record_handle),
                        "blkisxref": bool(block.block.dxf.flags & 4),
                        "xref_pname": block.block.dxf.get("xref_path", "")})
    counts = Counter()
    for entity in doc.entitydb.values():
        kind = entity.dxftype()
        if entity.is_alive and entity.dxf.is_supported("layer"):
            counts[kind] += 1
        if kind not in {"TEXT", "MTEXT", "ATTRIB", "INSERT", "MINSERT", "DIMENSION"}:
            continue
        item = {"entity": "DIMENSION_DXF" if kind == "DIMENSION" else kind,
                "handle": _handle(entity.dxf.handle), "ownerhandle": _handle(entity.dxf.get("owner")),
                "layer": layer_handles.get(entity.dxf.get("layer"), [0, 0]),
                "invisible": entity.dxf.get("invisible", 0)}
        if kind == "MTEXT":
            item["text"] = entity.text
        elif kind in {"TEXT", "ATTRIB"}:
            item["text_value"] = entity.dxf.get("text", "")
            if kind == "ATTRIB":
                item.update(tag=entity.dxf.get("tag"), flags=entity.dxf.get("flags", 0))
        elif kind == "DIMENSION":
            item.update(user_text=entity.dxf.get("text", ""),
                        act_measurement=entity.dxf.get("actual_measurement"))
        point = entity.dxf.get("text_midpoint") if kind == "DIMENSION" else entity.dxf.get("insert")
        if point is not None:
            item["ins_pt"] = list(point)
        objects.append(item)
    return {"FILEHEADER": {"version": doc.dxfversion}, "HEADER": {"INSUNITS": doc.units},
            "OBJECTS": objects, "CLASSES": list(doc.classes)}, dict(counts)


def read_oda_payload(content: bytes, command: str, *, timeout: float):
    with conversion_slot(), tempfile.TemporaryDirectory(prefix="oda-read-") as directory:
        root = Path(directory)
        source, destination = root / "source", root / "converted"
        source.mkdir()
        destination.mkdir()
        (source / "input.dwg").write_bytes(content)
        env = dict(os.environ)
        # The Windows distribution includes qwindows.dll, not qoffscreen.dll.
        env["QT_QPA_PLATFORM"] = "windows" if os.name == "nt" else "offscreen"
        deadline = time.monotonic() + timeout
        try:
            for audit in (0, 1):
                # Audit only the temporary copy, and retain a separate output so
                # a failed retry can never reuse the first truncated DXF.
                target = destination if not audit else root / "audited"
                target.mkdir(exist_ok=True)
                output, log = target / "input.dxf", root / f"stderr-{audit}.log"
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DrawingReadError("dwg_timeout")
                try:
                    code = run_bounded([command, str(source), str(target), "ACAD2018", "DXF", "0", str(audit), "*.dwg"],
                        output=output, log=log, cwd=Path(command).parent, timeout=remaining, env=env)
                    if code != 0 or not output.is_file():
                        raise DrawingReadError("dwg_conversion_failed")
                    diagnostics = list(target.glob("*.err"))
                    warned = bool(audit) or log.stat().st_size > 0 or any(p.stat().st_size > 0 for p in diagnostics)
                    data, counts = dxf_payload(output)
                    if audit:
                        data["_oda_audited"] = True
                    return data, counts, warned
                except DrawingReadError as exc:
                    if audit or exc.code != "dwg_conversion_failed":
                        raise
        except OSError as exc:
            raise DrawingReadError("dwg_io_error") from exc
