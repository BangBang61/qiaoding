"""企业位置统一解析：项目位置（厂址）与注册地址分开，坐标系统一收口。

环评报告的“建设地点/项目地址”与“注册地址”往往不是同一个地址：
- 建设地点与报告表头的地理坐标（厂界中心）配对，用于受体、地图、联络辖区等；
- 注册地址属于工商登记信息，仅在项目位置无法解析时作为兜底。

本模块把资料提取、报告生成、图件三条路径的字段读取与兜底顺序收成一套：
结构化项目字段 → 源文件原文地址 → 坐标逆地理编码 → 注册地址兜底。
坐标默认按报告常用的 WGS-84/CGCS2000 处理，送入丰图或对照 GCJ-02 数据前统一转换。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re

ARTIFACT = "company-location.json"
VERSION = "company-location-v1"
DEFAULT_REPORT_DATUM = "wgs84"

_ADDRESS = re.compile(
    r'(?P<province>.+?(?:省|自治区|特别行政区))?'
    r'(?P<city>.+?(?:市|地区|盟|自治州))?'
    r'(?P<county>.+?(?:县|旗|(?<!地)区))?'
    r'(?P<town>.+?(?:镇|乡|街道))?')

# 地址字段有时带引导语（“本项目位于山东省…”“地址：…”），会污染省级捕获。
_ADDRESS_NOISE = re.compile(
    r'^(?:[\s，,。；;]*(?:本项目|该项目|项目|该公司|公司|厂区|企业)?'
    r'(?:位于|坐落于|地处|选址于|地址位于|建设地点|项目地址|项目地点|厂址|地址)'
    r'[\s：:为是]*)+')

_PROJECT_ADDRESS_FIELDS = ("site_address", "address")
_REGISTERED_FIELD = "registered_address"


# --------------------------------------------------------------------------
# 坐标系转换（GCJ-02 算法与天地图模块共用，此处为单一实现）
# --------------------------------------------------------------------------
_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323


def _out_of_china(lng: float, lat: float) -> bool:
    return not (72.004 <= lng <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lng(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lng: float, lat: float) -> tuple[float, float]:
    """WGS-84/CGCS2000 → GCJ-02。"""
    lng, lat = float(lng), float(lat)
    if _out_of_china(lng, lat):
        return lng, lat
    dlat = _transform_lat(lng - 105.0, lat - 35.0)
    dlng = _transform_lng(lng - 105.0, lat - 35.0)
    radlat = lat / 180.0 * math.pi
    magic = math.sin(radlat)
    magic = 1 - _GCJ_EE * magic * magic
    sqrtmagic = math.sqrt(magic)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1 - _GCJ_EE)) / (magic * sqrtmagic) * math.pi)
    dlng = (dlng * 180.0) / (_GCJ_A / sqrtmagic * math.cos(radlat) * math.pi)
    return lng + dlng, lat + dlat


def gcj02_to_wgs84(lng: float, lat: float) -> tuple[float, float]:
    """GCJ-02 → WGS-84；一次反解误差 < 1 m。"""
    lng, lat = float(lng), float(lat)
    if _out_of_china(lng, lat):
        return lng, lat
    wlng, wlat = lng, lat
    for _ in range(2):
        glng, glat = wgs84_to_gcj02(wlng, wlat)
        wlng -= glng - lng
        wlat -= glat - lat
    return wlng, wlat


def normalize_datum(datum: str | None) -> str:
    value = str(datum or "").strip().lower()
    return "gcj02" if value in {"gcj02", "gcj-02"} else "wgs84"


def to_gcj02(lng, lat, datum: str | None = DEFAULT_REPORT_DATUM) -> tuple[float, float]:
    """把任意已知坐标系点统一转成 GCJ-02（丰图/高德系接口输入）。"""
    lng, lat = float(lng), float(lat)
    if normalize_datum(datum) == "gcj02":
        return lng, lat
    return wgs84_to_gcj02(lng, lat)


def to_wgs84(lng, lat, datum: str | None = DEFAULT_REPORT_DATUM) -> tuple[float, float]:
    lng, lat = float(lng), float(lat)
    if normalize_datum(datum) == "wgs84":
        return lng, lat
    return gcj02_to_wgs84(lng, lat)


# --------------------------------------------------------------------------
# 输入适配：Facts / pack / frozen facts 统一成同一份字段 + 原文
# --------------------------------------------------------------------------
@dataclass
class LocationSource:
    fields: dict[str, dict] = field(default_factory=dict)
    texts: list[str] = field(default_factory=list)
    _recovered_memo: dict | None = field(default=None, repr=False, compare=False)


def _material_texts(materials) -> list[str]:
    texts: list[str] = []
    for item in materials or []:
        if isinstance(item, dict):
            text = item.get("text")
        else:
            text = getattr(item, "text", None)
        if isinstance(text, str) and text.strip():
            texts.append(text)
    return texts


def _field_dict(field) -> dict:
    if hasattr(field, "model_dump"):
        try:
            field = field.model_dump(mode="json")
        except Exception:
            return {}
    if isinstance(field, dict):
        value = field.get("value")
        if isinstance(value, str):
            value = value.strip()
        candidates = []
        for candidate in field.get("candidates") or []:
            if hasattr(candidate, "model_dump"):
                try:
                    candidate = candidate.model_dump(mode="json")
                except Exception:
                    continue
            if isinstance(candidate, dict):
                candidate_value = candidate.get("value")
                if isinstance(candidate_value, str):
                    candidate_value = candidate_value.strip()
                candidates.append({"value": candidate_value, "raw": candidate.get("raw")})
            elif isinstance(candidate, (str, int, float)):
                candidates.append({"value": candidate})
        return {"value": value, "status": field.get("status") or "", "candidates": candidates}
    if isinstance(field, bool):
        return {"value": field, "status": "resolved", "candidates": []}
    if isinstance(field, (int, float)):
        # 经纬度等数值字段保持数值类型，coordinate_value 只接受 int/float。
        return {"value": field, "status": "resolved", "candidates": []}
    if isinstance(field, str):
        return {"value": field.strip(), "status": "resolved", "candidates": []}
    return {}


def _merge_field(fields: dict[str, dict], name: str, raw) -> None:
    normalized = _field_dict(raw)
    if not normalized:
        return
    existing = fields.get(name)
    if not existing:
        fields[name] = normalized
        return
    if existing.get("value") in (None, "") and normalized.get("value") not in (None, ""):
        existing["value"] = normalized["value"]
        if normalized.get("status"):
            existing["status"] = normalized["status"]
    seen = {json.dumps(item, ensure_ascii=False, sort_keys=True)
            for item in existing.get("candidates") or []}
    for item in normalized.get("candidates") or []:
        signature = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if signature not in seen:
            existing.setdefault("candidates", []).append(item)
            seen.add(signature)


def source_from_facts(facts) -> LocationSource:
    """资料提取阶段的 Facts 模型或 facts.json 字典。"""
    if isinstance(facts, dict):
        company = facts.get("company") or {}
        materials = facts.get("source_materials")
    else:
        company = getattr(facts, "company", None) or {}
        materials = getattr(facts, "source_materials", None)
    fields: dict[str, dict] = {}
    if isinstance(company, dict):
        for name, field in company.items():
            _merge_field(fields, name, field)
    elif hasattr(company, "model_dump"):
        try:
            company = company.model_dump(mode="json")
        except Exception:
            company = {}
        if isinstance(company, dict):
            for name, field in company.items():
                _merge_field(fields, name, field)
    return LocationSource(fields=fields, texts=_material_texts(materials))


def source_from_pack(pack: dict) -> LocationSource:
    """报告生成阶段的 pack（approved/review_required facts + 原文）。"""
    fields: dict[str, dict] = {}
    if isinstance(pack, dict):
        company = pack.get("company")
        if hasattr(company, "model_dump"):
            try:
                company = company.model_dump(mode="json")
            except Exception:
                company = None
        if isinstance(company, dict):
            for name, field in company.items():
                _merge_field(fields, name, field)
        for key in ("approved_facts", "review_required_facts"):
            for attribute in pack.get(key) or []:
                if not isinstance(attribute, dict):
                    continue
                path = attribute.get("field_path") or ""
                if not path.startswith("company."):
                    continue
                _merge_field(fields, path.split(".", 1)[1], attribute.get("field") or {})
        texts = _material_texts(pack.get("source_materials"))
    else:
        texts = []
    return LocationSource(fields=fields, texts=texts)


def source_from_frozen(frozen: dict) -> LocationSource:
    """图件阶段的 frozen-facts.json（优先 base_pack）。"""
    if isinstance(frozen, dict) and isinstance(frozen.get("base_pack"), dict):
        return source_from_pack(frozen["base_pack"])
    return source_from_pack(frozen if isinstance(frozen, dict) else {})


# --------------------------------------------------------------------------
# 地址解析
# --------------------------------------------------------------------------
def parse_admin(value: str) -> dict:
    text = re.sub(r"\s+", "", str(value or "").strip())
    text = _ADDRESS_NOISE.sub("", text)
    match = _ADDRESS.match(text)
    if not match:
        return {}
    parsed = {key: part for key, part in match.groupdict().items() if part}
    return parsed if parsed else {}


def _field_values(field) -> list[str]:
    if not isinstance(field, dict):
        return []
    if field.get("status") == "missing" and field.get("value") is None and not field.get("candidates"):
        return []
    values: list[str] = []
    raw_values = [field.get("value")]
    raw_values.extend(candidate.get("value") if isinstance(candidate, dict) else candidate
                      for candidate in field.get("candidates") or [])
    for value in raw_values:
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def _parse_values(values) -> list[dict]:
    parsed = []
    for value in values:
        item = parse_admin(value)
        if item:
            parsed.append(item)
    return parsed


def _pick_admin(parsed: list[dict]) -> tuple[dict | None, bool]:
    if not parsed:
        return None, False
    best = max(parsed, key=lambda item: (sum(len(v) for v in item.values()), len(item)))
    for item in parsed:
        for key in ("province", "county"):
            if key in item and key in best and item[key] != best[key]:
                return None, True
        # 缺区县（如东莞市、三亚市）时地级市就是实际归属层级；允许
        # “新疆阿克苏地区 / 阿克苏地区”这类前缀差异，其余不同市视为冲突。
        city, best_city = item.get("city"), best.get("city")
        if city and best_city and not (
                city == best_city or city.endswith(best_city) or best_city.endswith(city)):
            return None, True
    return best, False


def format_admin(admin: dict | None, *, include_town: bool = False) -> str | None:
    if not isinstance(admin, dict) or not admin:
        return None
    keys = ("province", "city", "county", "town") if include_town else ("province", "city", "county")
    text = "".join(str(admin.get(key) or "") for key in keys)
    return text or None


def _recovered(view: LocationSource) -> dict:
    """源文件原文恢复（地址/坐标）；保留对 coordinate_recovery 的调用点便于降级。"""
    if view._recovered_memo is not None:
        return view._recovered_memo
    try:
        from app.generation import coordinate_recovery
        pack_like = {"source_materials": [{"text": text} for text in view.texts]}
        result = coordinate_recovery.recovered_location(pack_like) or {}
    except Exception:
        result = {}
    view._recovered_memo = result
    return result


def _structured_project_values(view: LocationSource) -> list[str]:
    values: list[str] = []
    for name in _PROJECT_ADDRESS_FIELDS:
        values.extend(_field_values(view.fields.get(name)))
    return values


def _registered_values(view: LocationSource) -> list[str]:
    return _field_values(view.fields.get(_REGISTERED_FIELD))


def _project_address_info(view: LocationSource, recovered: dict | None = None) -> tuple[str, bool]:
    values = _structured_project_values(view)
    if values:
        parsed = _parse_values(values)
        _admin, conflict = _pick_admin(parsed)
        if not parsed:
            return max(values, key=len), False
        if conflict:
            return "", True
        return max(values, key=len), False
    recovered = recovered if recovered is not None else _recovered(view)
    address = str(recovered.get("address") or "").strip()
    if address:
        return address, False
    return "", False


def project_address_text(view: LocationSource) -> str:
    address, _conflict = _project_address_info(view)
    return address


def resolve_address(view: LocationSource) -> str:
    """项目地址优先；仅项目地址确实缺失时回退注册地址（用于完整地址地理编码）。"""
    address, conflict = _project_address_info(view)
    if conflict:
        # 项目地址候选互相矛盾时不能悄悄换成注册地址，否则检索/编码会落到另一地。
        return ""
    if address:
        return address
    values = _registered_values(view)
    if values:
        parsed = _parse_values(values)
        _admin, reg_conflict = _pick_admin(parsed)
        if not reg_conflict:
            return max(values, key=len)
    return ""


# --------------------------------------------------------------------------
# 坐标解析
# --------------------------------------------------------------------------
def _local_point(view: LocationSource, recovered: dict | None = None) -> dict | None:
    try:
        from app.generation import coordinate_recovery
    except Exception:
        return None
    lng, _lng_meta = coordinate_recovery.coordinate_value(
        view.fields.get("longitude"), "company.longitude")
    lat, _lat_meta = coordinate_recovery.coordinate_value(
        view.fields.get("latitude"), "company.latitude")
    if lng is not None and lat is not None:
        return {"lng": float(lng), "lat": float(lat),
                "datum": DEFAULT_REPORT_DATUM, "source": "facts"}
    recovered = recovered if recovered is not None else _recovered(view)
    if recovered.get("lng") is not None and recovered.get("lat") is not None:
        return {"lng": float(recovered["lng"]), "lat": float(recovered["lat"]),
                "datum": DEFAULT_REPORT_DATUM, "source": "source_text"}
    return None


def _geocode(address: str, client=None) -> dict | None:
    if not address:
        return None
    try:
        if client is None:
            from app.generation import fengtu_receptors
            client = fengtu_receptors.FengtuClient(fengtu_receptors.FengtuSettings.from_env())
        geo = client.geocode(address)
    except Exception:
        return None
    lng, lat = (geo or {}).get("lng"), (geo or {}).get("lat")
    if isinstance(lng, bool) or isinstance(lat, bool):
        return None
    if not isinstance(lng, (int, float)) or not isinstance(lat, (int, float)):
        return None
    return {"lng": float(lng), "lat": float(lat), "datum": "gcj02",
            "source": "geocode", "address": address}


def resolve_project_point(view: LocationSource, *, allow_network: bool = True,
                          client=None) -> dict | None:
    recovered = _recovered(view)
    point = _local_point(view, recovered)
    if point is not None:
        return point
    if not allow_network:
        return None
    address, conflict = _project_address_info(view, recovered)
    if conflict:
        return None
    if not address:
        address = _registered_fallback_address(view)
    if not address:
        return None
    return _geocode(address, client=client)


def _registered_admin_info(view: LocationSource) -> tuple[dict | None, bool]:
    values = _registered_values(view)
    parsed = _parse_values(values)
    return _pick_admin(parsed)


def _registered_fallback_address(view: LocationSource) -> str:
    values = _registered_values(view)
    if not values:
        return ""
    _admin, conflict = _registered_admin_info(view)
    if conflict:
        return ""
    return max(values, key=len)


def _reverse_jurisdiction(point: dict, *, allow_network: bool = True) -> str | None:
    if not allow_network:
        return None
    try:
        from app.generation import coordinate_recovery
        return coordinate_recovery.jurisdiction_from_coordinates(
            point["lng"], point["lat"], datum=point.get("datum") or DEFAULT_REPORT_DATUM)
    except Exception:
        return None


def _resolve_project_admin_info(view: LocationSource, *, allow_network: bool = True,
                                recovered: dict | None = None) -> tuple[dict | None, str, list[str]]:
    warnings: list[str] = []
    values = _structured_project_values(view)
    parsed = _parse_values(values)
    if values:
        admin, conflict = _pick_admin(parsed)
        if conflict:
            return None, "conflict", ["project_address_conflict"]
        if admin:
            return admin, "structured_fact", warnings
    recovered = recovered if recovered is not None else _recovered(view)
    address = str(recovered.get("address") or "").strip()
    if address:
        parsed = _parse_values([address])
        admin, conflict = _pick_admin(parsed)
        if admin:
            return admin, "source_text", warnings
        if conflict:
            return None, "conflict", ["source_address_conflict"]
    point = _local_point(view, recovered)
    if point is not None:
        jurisdiction = _reverse_jurisdiction(point, allow_network=allow_network)
        if jurisdiction:
            admin = parse_admin(jurisdiction)
            if admin:
                return admin, "reverse_geocode", warnings
    reg_admin, reg_conflict = _registered_admin_info(view)
    if reg_admin:
        return reg_admin, "registered_fallback", ["fallback_from_registered"]
    if reg_conflict:
        warnings.append("registered_address_conflict")
    return None, "unavailable", warnings


def resolve_project_admin(view: LocationSource, *, allow_network: bool = True) -> dict | None:
    admin, _source, _warnings = _resolve_project_admin_info(view, allow_network=allow_network)
    return admin


def resolve_project_jurisdiction(view: LocationSource, *, include_town: bool = False,
                                 allow_network: bool = True) -> str | None:
    admin, _source, _warnings = _resolve_project_admin_info(view, allow_network=allow_network)
    return format_admin(admin, include_town=include_town)


def jurisdiction_from_facts(facts, *, include_town: bool = False,
                            allow_network: bool = True) -> str | None:
    return resolve_project_jurisdiction(
        source_from_facts(facts), include_town=include_town, allow_network=allow_network)


def jurisdiction_from_pack(pack, *, include_town: bool = False,
                           allow_network: bool = True) -> str | None:
    return resolve_project_jurisdiction(
        source_from_pack(pack), include_town=include_town, allow_network=allow_network)


def admin_from_pack(pack, *, allow_network: bool = True) -> dict | None:
    return resolve_project_admin(source_from_pack(pack), allow_network=allow_network)


# --------------------------------------------------------------------------
# 任务级产物 company-location.json
# --------------------------------------------------------------------------
def build_record(view: LocationSource, *, allow_network: bool = True) -> dict:
    recovered = _recovered(view)
    admin, admin_source, warnings = _resolve_project_admin_info(
        view, allow_network=allow_network, recovered=recovered)
    point = resolve_project_point(view, allow_network=allow_network)
    reg_admin, reg_conflict = _registered_admin_info(view)
    project_values = _structured_project_values(view)
    address, conflict = _project_address_info(view, recovered)
    if conflict:
        project_address = ""
    else:
        project_address = address or (max(project_values, key=len) if project_values else "")
    return {
        "version": VERSION,
        "resolved_at": datetime.now(timezone.utc).isoformat(),
        "project": {
            "address": project_address or "",
            "admin": admin or {},
            "jurisdiction": format_admin(admin, include_town=True),
            "jurisdiction_source": admin_source,
            "point": point,
            "warnings": warnings,
        },
        "registered": {
            "address": max(_registered_values(view), key=len) if _registered_values(view) else "",
            "admin": reg_admin or {},
            "jurisdiction": format_admin(reg_admin, include_town=True),
            "conflict": bool(reg_conflict),
        },
    }


def load_artifact(root) -> dict | None:
    try:
        data = json.loads((Path(root) / ARTIFACT).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    return data


def ensure_artifact(pack: dict, root, *, allow_network: bool = True) -> dict | None:
    """确保 run 目录存在统一位置产物；已存在则不覆盖（快照复用）。"""
    existing = load_artifact(root)
    if existing is not None:
        return existing
    try:
        record = build_record(source_from_pack(pack), allow_network=allow_network)
    except Exception:
        return None
    project = record.get("project") or {}
    registered = record.get("registered") or {}
    if not (project.get("admin") or project.get("point") or registered.get("admin")):
        return None
    try:
        from app.storage import atomic_json
        atomic_json(Path(root) / ARTIFACT, record)
    except Exception:
        pass
    return record


def artifact_admin(record: dict | None) -> dict | None:
    admin = ((record or {}).get("project") or {}).get("admin")
    return admin if isinstance(admin, dict) and admin else None


def artifact_jurisdiction(record: dict | None, *, include_town: bool = False) -> str | None:
    return format_admin(artifact_admin(record), include_town=include_town)


def artifact_point(record: dict | None) -> dict | None:
    point = ((record or {}).get("project") or {}).get("point")
    if not isinstance(point, dict):
        return None
    lng, lat = point.get("lng"), point.get("lat")
    if isinstance(lng, bool) or isinstance(lat, bool):
        return None
    if not isinstance(lng, (int, float)) or not isinstance(lat, (int, float)):
        return None
    return {
        "lng": float(lng),
        "lat": float(lat),
        "datum": normalize_datum(point.get("datum")),
        "source": str(point.get("source") or "artifact"),
        "address": str(point.get("address") or ""),
    }
