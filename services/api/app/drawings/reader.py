"""Extract annotations without inferring engineering meaning from CAD geometry."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
import re

from app.reference_library.schemas import Block, Issue, ParsedReport

from .backend import DrawingReadError, MAX_DWG_BYTES, convert, validate_content
from .schemas import Annotation, Drawing

MAX_TEXT_CHARACTERS = 1_000_000
MAX_OBJECTS = 500_000
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|(?<![\w.])[-+]?(?:nan|inf|infinity)\b', re.IGNORECASE)
_UNITS = {0: "unitless", 1: "inch", 2: "foot", 4: "mm", 5: "cm", 6: "m", 7: "km"}


def load_payload(text: str) -> tuple[dict, bool]:
    """LibreDWG can emit lowercase nan; repair numeric tokens, never quoted text."""
    repaired = False

    def constant(value):
        nonlocal repaired
        repaired = True
        return None

    try:
        try:
            data = json.loads(text, parse_constant=constant)
        except json.JSONDecodeError:
            def replace(match):
                nonlocal repaired
                if match[0].startswith('"'):
                    return match[0]
                repaired = True
                return "null"
            data = json.loads(_JSON_TOKEN.sub(replace, text), parse_constant=constant)
        if not isinstance(data, dict):
            raise ValueError("root")
    except (ValueError, RecursionError) as exc:
        raise DrawingReadError("dwg_invalid_json") from exc
    return data, repaired


def _handle(value, *, reference=False) -> str | None:
    if not isinstance(value, list) or not value:
        return None
    # Object handles are [code, size, absolute]; references with an absolute
    # resolved value have four fields. Do not mistake unresolved offsets for IDs.
    number = value[-1] if len(value) >= 4 else (value[2] if len(value) == 3 and
                  (not reference or value[0] in (0, 2, 3, 4, 5)) else None)
    return format(number, "X") if isinstance(number, int) and number > 0 else None


def plain_text(raw: str) -> str:
    """Common AutoCAD escapes and MTEXT formatting; the raw value is also kept."""
    text = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m[1], 16)), raw)
    # Pair surrogates produced by two AutoCAD unicode escapes.
    text = text.encode("utf-16", errors="surrogatepass").decode("utf-16", errors="replace")
    text = re.sub(r"%%[dDpPcC]", lambda m: {"d": "°", "p": "±", "c": "Ø"}[m[0][-1].lower()], text)
    text = text.replace(r"\\", "\x00").replace(r"\{", "\x01").replace(r"\}", "\x02")
    text = text.replace(r"\P", "\n").replace(r"\~", " ").replace(r"\X", "\n")
    text = re.sub(r"\\[fFACHQTWpq][^;\n]*;", "", text)
    text = re.sub(r"\\S([^;]*);", lambda m: re.sub(r"[#^]", "/", m[1]), text)
    text = re.sub(r"\\[LlOoKk]", "", text)
    text = text.replace("{", "").replace("}", "")
    return text.replace("\x00", "\\").replace("\x01", "{").replace("\x02", "}").strip()


def _point(value) -> list[float | None]:
    if not isinstance(value, list):
        return []
    return [float(n) if isinstance(n, (float, int)) and math.isfinite(n) else None for n in value[:3]]


def drawing_from_payload(filename: str, content: bytes, data: dict) -> Drawing:
    objects = data.get("OBJECTS")
    if not isinstance(objects, list) or any(not isinstance(o, dict) for o in objects):
        raise DrawingReadError("dwg_invalid_json")
    if len(objects) > MAX_OBJECTS:
        raise DrawingReadError("dwg_output_too_large")
    layers = {_handle(o.get("handle")): o for o in objects if o.get("object") == "LAYER"}
    owners = {_handle(o.get("handle")): o for o in objects if o.get("object") in {"BLOCK_HEADER", "INSERT", "MINSERT"}
              or o.get("entity") in {"INSERT", "MINSERT"}}
    counts = Counter(str(o["entity"]) for o in objects if "entity" in o)
    units = data.get("HEADER", {}).get("INSUNITS")
    drawing = Drawing(
        filename=filename, document_id=hashlib.sha256(content).hexdigest(),
        dwg_version=data.get("FILEHEADER", {}).get("version"),
        units_code=units if isinstance(units, int) else None, units=_UNITS.get(units, "unknown"),
        entity_counts=dict(counts),
        layers=[{"handle": handle, "name": layer.get("name", "")} for handle, layer in layers.items() if handle],
        issues=[Issue(code="cad_geometry_uninterpreted", affects_completeness=True,
                      message="未解释几何连通、块实例展开、流向、图形符号或现场实施状态；文字顺序不是图面阅读顺序。")],
    )
    characters = 0
    for index, obj in enumerate(objects):
        kind = obj.get("entity", "")
        is_dimension = kind.startswith("DIMENSION_")
        if kind not in {"TEXT", "MTEXT", "ATTRIB"} and not is_dimension:
            continue
        raw = obj.get("user_text", "") if is_dimension else obj.get("text_value", obj.get("text", ""))
        if not isinstance(raw, str):
            raise DrawingReadError("dwg_invalid_json")
        characters += len(raw)
        if characters > MAX_TEXT_CHARACTERS:
            raise DrawingReadError("dwg_output_too_large")
        text = plain_text(raw)
        if not is_dimension and not text:
            continue
        owner_handle = _handle(obj.get("ownerhandle"), reference=True)
        owner = owners.get(owner_handle, {}) if owner_handle else {}
        # Attributes belong to INSERT, whose parent identifies the space.
        if owner.get("entity") in {"INSERT", "MINSERT"}:
            owner = owners.get(_handle(owner.get("ownerhandle"), reference=True), {})
        name = owner.get("name")
        if isinstance(name, str) and name.lower().startswith("*model_space"):
            space = "model"
        elif isinstance(name, str) and name.lower().startswith("*paper_space"):
            space = "paper"
        elif name:
            space = "block_definition"
        else:
            space = {1: "paper", 2: "model"}.get(obj.get("entmode"), "unknown")
        layer_handle = _handle(obj.get("layer"), reference=True)
        annotation = Annotation(
            handle=_handle(obj.get("handle")) or f"index-{index}", entity_type=kind,
            raw_text=raw, text=text, layer=layers.get(layer_handle, {}).get("name"),
            layer_handle=layer_handle, owner_handle=owner_handle, block_name=name, space=space,
            position=_point(obj.get("ins_pt", obj.get("text_midpt", []))),
            invisible=bool(obj.get("invisible", 0) or (kind == "ATTRIB" and obj.get("flags", 0) & 1)),
            attribute_tag=obj.get("tag") if kind == "ATTRIB" else None,
        )
        measurement = obj.get("act_measurement")
        if is_dimension:
            if isinstance(measurement, (int, float)) and math.isfinite(measurement):
                annotation.measurement = measurement
            drawing.dimensions.append(annotation)
        else:
            drawing.texts.append(annotation)
    if not drawing.texts:
        drawing.issues.append(Issue(code="cad_no_text", message="未读到文字实体；文字可能已炸开为线条、在图片或专有对象中。", affects_completeness=True))
    if any("PROXY" in kind or kind.startswith("UNKNOWN") for kind in counts) or data.get("CLASSES"):
        drawing.issues.append(Issue(code="cad_proxy_objects", message="存在自定义类或代理实体，可能有未读取的专有内容。", affects_completeness=True))
    if any(o.get("blkisxref") or o.get("xref_pname") for o in objects if o.get("object") == "BLOCK_HEADER"):
        drawing.issues.append(Issue(code="cad_external_references", message="图纸含外部参照，未读取外部文件。", affects_completeness=True))
    if any(t.space in {"unknown", "block_definition"} or t.invisible for t in drawing.texts):
        drawing.issues.append(Issue(code="cad_text_scope_unverified", message="含块定义、未知空间或隐藏文字；这些文字保留供核查，不自动送入事实提取。", affects_completeness=True))
    if any("\ufffd" in t.raw_text for t in drawing.texts):
        drawing.issues.append(Issue(code="cad_encoding_loss", message="部分文字含编码替代字符，请对照原图。", affects_completeness=True))
    return drawing


def read_drawing(path: Path, *, filename: str | None = None, timeout: float = 120) -> Drawing:
    path = Path(path)
    try:
        if path.stat().st_size > MAX_DWG_BYTES:
            raise DrawingReadError("dwg_too_large")
        with path.open("rb") as source:
            content = source.read(MAX_DWG_BYTES + 1)
    except OSError as exc:
        raise DrawingReadError("dwg_io_error") from exc
    validate_content(content)
    from .oda import executable as oda_executable, read_oda_payload
    oda_command = oda_executable()
    if oda_command:
        data, counts, warned = read_oda_payload(content, oda_command, timeout=timeout)
        drawing = drawing_from_payload(filename or path.name, content, data)
        drawing.dwg_version = content[:6].decode("ascii")
        drawing.backend = "ODAFileConverter/ezdxf"
        drawing.entity_counts = counts
        drawing.issues.append(Issue(code="cad_converted_to_dxf", message="经 ODA 转为临时 DXF 读取；实体编号与坐标来自转换结果，核查时需对照原 DWG。", affects_completeness=True))
        if data.get("_oda_audited"):
            drawing.issues.append(Issue(code="cad_audited_copy", message="初次转换失败后，对临时副本执行 ODA 审计并重新转换；修复可能删除或改变异常对象，原 DWG 未修改，须核对读取覆盖。", affects_completeness=True))
        if warned:
            drawing.issues.append(Issue(code="cad_backend_warnings", message="转换器报告诊断信息，结果可能不完整。", affects_completeness=True))
        return drawing
    text, warned = convert(content, timeout=timeout)
    data, repaired = load_payload(text)
    if not data.get("OBJECTS"):
        raise DrawingReadError("dwg_conversion_failed")
    drawing = drawing_from_payload(filename or path.name, content, data)
    if warned:
        drawing.issues.append(Issue(code="cad_backend_warnings", message="解析器报告警告或可恢复错误，读取结果可能不完整。", affects_completeness=True))
    if repaired:
        drawing.issues.append(Issue(code="cad_nonfinite_values", message="解析器返回了非有限数值，已转为空值；请核查相关标注。", affects_completeness=True))
    return drawing


def to_parsed_report(drawing: Drawing) -> ParsedReport:
    blocks = []
    for annotation in drawing.texts:
        if annotation.space not in {"model", "paper"} or annotation.invisible:
            continue
        blocks.append(Block(
            block_id=f"cad-{annotation.handle}", order=len(blocks) + 1, kind="paragraph",
            text=annotation.text,
            section_path=[f"CAD/{annotation.space}", f"图层/{annotation.layer or '未知'}"],
            position={"entity_handle": annotation.handle, "entity_type": annotation.entity_type,
                      "layer": annotation.layer or "", "owner_handle": annotation.owner_handle or "",
                      "space": annotation.space, "coordinates": json.dumps(annotation.position),
                      "coordinate_scope": annotation.coordinate_scope},
        ))
    return ParsedReport(document_id=drawing.document_id, filename=drawing.filename,
                        parser_version=drawing.parser_version, blocks=blocks, issues=drawing.issues)
