"""HJ 941-2018 Appendix A: structured inventory and medium-scope rules.

The 392 rows are a direct transcription of the published appendix. Which rows
belong to the air or water inventory is derived here from sections 6.1 and 7.1
instead of being repeated per row, so the scope rules have one auditable home.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path


DATA_PATH = Path(__file__).with_name("appendix_a.json")

# Section 6.1: parts 1, 2, 3, 4 and 6 in full; parts 5 and 7 are not in the air
# inventory. Part 8 is limited to gaseous or volatile substances, except the two
# waste liquids that the clause names explicitly.
AIR_PARTS = frozenset({1, 2, 3, 4, 6})
AIR_EXCLUDED_PARTS = frozenset({5, 7})
PART8_AIR_EXCLUDED = frozenset({387, 388})

# Section 7.1: parts 3, 4, 5, 6, 7 and 8 in full; only the named soluble or
# water-reactive entries from parts 1 and 2.
WATER_PARTS = frozenset({3, 4, 5, 6, 7, 8})
PART1_WATER = frozenset({2, 3, 5, 6, 7, 8, 9, 12, 14, 16, 18, 20, 21, 24, 25, 28, 30, 32, 36})
PART2_WATER = frozenset({37, 45, 46, 48, 57, 64})

ALIASES = {
    "氨": ("氨气", "氨水（浓度20%或更高）"),
    "氯仿": ("三氯甲烷",),
    "四氯甲烷": ("四氯化碳",),
    "tdi": ("甲苯-2,4-二异氰酸酯（TDI）",),
    "mdi": ("二苯基亚甲基二异氰酸酯（MDI）",),
    "二氯异氰尿酸钠": ("二氯异腈尿酸钠",),
    "codcr": ("CODCr 浓度≥10000mg/L 的有机废液",),
    "氨氮": ("NH3-N 浓度≥2000mg/L 的废液",),
    "柴油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "汽油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "生物柴油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "矿物油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    # Waste and equipment oils are mineral-oil substances under Appendix A.
    # The source reports usually name them by use, not by the standard wording.
    "废机油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "废润滑油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "废油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "机油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "润滑油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "绝缘油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
    "变压器油": ("油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）",),
}

_THRESHOLD_BASIS = {
    "": "附录A",
    "*": "附录A；临界量参考GB 18218",
    "**": "附录A；临界量参考欧盟《塞维索指令III》（2012/18/EU）",
}


def normalize(value):
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    return re.sub(r"\s+", "", text).casefold()


def normalize_cas(value):
    return re.sub(r"[^0-9-]", "", str(value or ""))


def _load():
    document = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    rows = []
    for raw in document["rows"]:
        row = dict(raw)
        row["name_key"] = normalize(row["name"])
        row["cas_key"] = normalize_cas(row["cas"])
        row["threshold_basis"] = _THRESHOLD_BASIS.get(row.get("threshold_mark", ""), "附录A")
        rows.append(row)
    by_cas, by_name = {}, {}
    for row in rows:
        if row["cas_key"]:
            by_cas.setdefault(row["cas_key"], []).append(row)
        by_name.setdefault(row["name_key"], []).append(row)
    return document, tuple(rows), by_cas, by_name


DOCUMENT, ROWS, BY_CAS, BY_NAME = _load()
PART_NAMES = {int(key): value for key, value in DOCUMENT["parts"].items()}

_SUBSTANCE_MAP_PATH = Path(__file__).with_name("substance_map.json")


def _load_substance_map():
    document = json.loads(_SUBSTANCE_MAP_PATH.read_text(encoding="utf-8"))
    substances = {normalize(name): entry for name, entry in document.get("substances", {}).items()}
    families = []
    for entry in document.get("families", []):
        families.append({
            "regex": re.compile(entry["pattern"], re.I),
            "target": entry["target"],
            "note": entry.get("note", ""),
        })
    return substances, families


SUBSTANCES, FAMILIES = _load_substance_map()


def name_matches(row, name):
    key = normalize(name)
    if not key:
        return False
    if row["name_key"] == key or key in row["name_key"]:
        return True
    return any(normalize(alias) == row["name_key"] for alias in ALIASES.get(key, ()))


def lookup(query):
    """Return every row matching a name, alias or CAS number, ordered by seq."""
    key = normalize(query)
    cas = normalize_cas(query)
    if re.fullmatch(r"\d{2,7}-\d{2}-\d", cas) and cas in BY_CAS:
        return list(BY_CAS[cas])
    if key in BY_NAME:
        return list(BY_NAME[key])
    aliases = []
    for canonical in ALIASES.get(key, ()):
        aliases.extend(BY_NAME.get(normalize(canonical), ()))
    if aliases:
        return sorted({row["seq"]: row for row in aliases}.values(), key=lambda row: row["seq"])
    return [row for row in ROWS if key and key in row["name_key"]]


def by_cas(value):
    return list(BY_CAS.get(normalize_cas(value), []))


def name_exact(name):
    """Exact name or declared alias only; no substring guessing."""
    key = normalize(name)
    rows = list(BY_NAME.get(key, []))
    for canonical in ALIASES.get(key, ()):
        rows.extend(BY_NAME.get(normalize(canonical), ()))
    return sorted({row["seq"]: row for row in rows}.values(), key=lambda row: row["seq"])


def resolve(name=None, cas=None):
    """Resolve a name/CAS pair without guessing across conflicting identifiers."""
    candidates = None
    if cas:
        candidates = by_cas(cas)
    if name:
        named = name_exact(name)
        if candidates is None:
            candidates = named
        else:
            candidates = [row for row in candidates if name_matches(row, name)]
    return sorted(candidates or [], key=lambda row: row["seq"])


def resolve_inferred(name=None, cas=None):
    """Tiered resolution for substance names, returning rows plus provenance.

    Order: exact name/CAS/declared alias -> curated substance dictionary ->
    family keyword patterns.  Returns ``{"rows": [...], "source": str,
    "confidence": str, "note": str}`` or ``None`` when nothing matches; the
    caller may then fall back to :func:`classify_via_model`.
    """
    rows = resolve(name=name, cas=cas)
    if rows:
        if cas and normalize_cas(cas) and by_cas(normalize_cas(cas)):
            source = "cas"
        elif name and normalize(name) in BY_NAME:
            source = "exact"
        else:
            source = "alias"
        return {"rows": rows, "source": source, "confidence": "high", "note": ""}
    key = normalize(name)
    if key in SUBSTANCES:
        entry = SUBSTANCES[key]
        rows = list(BY_NAME.get(normalize(entry["target"]), []))
        if rows:
            return {"rows": rows, "source": "substance", "confidence": "high",
                    "note": entry.get("note", "")}
    for family in FAMILIES:
        if family["regex"].search(name or ""):
            rows = list(BY_NAME.get(normalize(family["target"]), []))
            if rows:
                return {"rows": rows, "source": "family", "confidence": "medium",
                        "note": family.get("note", "")}
    return None


def applicability(row, medium):
    """Return yes, no or conditional for one row and one medium."""
    part = row["part"]
    if medium == "air":
        if part in AIR_PARTS:
            return "yes"
        if part in AIR_EXCLUDED_PARTS:
            return "no"
        if part == 8:
            return "no" if row["seq"] in PART8_AIR_EXCLUDED else "conditional"
    elif medium == "water":
        if part in WATER_PARTS:
            return "yes"
        if part == 1:
            return "yes" if row["seq"] in PART1_WATER else "no"
        if part == 2:
            return "yes" if row["seq"] in PART2_WATER else "no"
    else:
        raise ValueError("medium must be air or water")
    return "no"


def applicability_basis(row, medium):
    part = row["part"]
    status = applicability(row, medium)
    if medium == "air":
        if status == "yes":
            return f"6.1 涉气范围：第{part}部分全部"
        if status == "conditional":
            return "6.1 第八部分仅计气态和可挥发造成大气事件的风险物质"
        if part == 8:
            return "6.1 明确排除：NH3-N≥2000mg/L废液或CODCr≥10000mg/L有机废液"
        return f"6.1 涉气范围不含第{part}部分"
    if status == "yes" and part in WATER_PARTS:
        return f"7.1 涉水范围：第{part}部分全部"
    if status == "yes":
        return "7.1 第一、二部分中溶于水或遇水反应的风险物质"
    return "7.1 第一、二部分未列入溶于水或遇水反应清单"


def row_summary(row):
    return {
        "seq": row["seq"],
        "part": row["part"],
        "part_title": row["part_title"],
        "name": row["name"],
        "cas": row["cas"],
        "threshold_t": row["threshold_t"],
        "threshold_mark": row.get("threshold_mark", ""),
        "threshold_basis": row["threshold_basis"],
        "air": applicability(row, "air"),
        "water": applicability(row, "water"),
        "note": row.get("note", ""),
    }


def _model_prompt(name):
    lines = [
        "请判断下面这个物质在《企业突发环境事件风险分级方法》（HJ 941-2018）附录A中应归入哪个条目。",
        f"物质名称：{name}",
        "",
        "附录A条目清单（序号 名称——临界量t）：",
    ]
    for row in ROWS:
        lines.append(f"{row['seq']} {row['name']}——{row['threshold_t']}t")
    lines += [
        "",
        "归类规则：",
        "1. 名称能精确对应某条（或属于其物质族/常用别名），返回该条的完整名称。",
        "2. 未列名的有机高分子（乳液、树脂、聚合物、胶乳、色浆、颜料、染料、助剂、分散体等）"
        "通常归入「危害水环境物质（急性毒性类别：急性1，慢性毒性类别：慢性1）」或"
        "「危害水环境物质（慢性毒性类别：慢性2）」。",
        "3. 矿物油类归入「油类物质（矿物油类，如石油、汽油、柴油等；生物柴油等）」。",
        "4. 确实无法归类时 matched=false。",
        "只输出一个 JSON 对象，不要解释："
        '{"matched":true,"target":"<附录A条目的完整名称>","confidence":"high|medium|low","note":"<一句理由>"}',
    ]
    return "\n".join(lines)


def _parse_model_json(text):
    text = str(text or "").strip()
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except ValueError:
        return None


def classify_via_model(name, model):
    """Model fallback: classify an unresolved substance against Appendix A.

    ``model`` is any object with ``.invoke(text)`` returning a string or a
    message object with ``.content``.  Returns the same shape as
    :func:`resolve_inferred` with ``source == "model"``, or ``None``.
    """
    if not model or not name:
        return None
    try:
        raw = model.invoke(_model_prompt(name))
        text = raw.content if hasattr(raw, "content") else raw
    except Exception:
        return None
    data = _parse_model_json(text)
    if not isinstance(data, dict) or not data.get("matched"):
        return None
    target = data.get("target")
    if not target:
        return None
    rows = list(BY_NAME.get(normalize(target), []))
    if not rows:
        rows = lookup(target)
    if not rows:
        return None
    confidence = str(data.get("confidence") or "low").lower()
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
    return {"rows": rows, "source": "model", "confidence": confidence,
            "note": str(data.get("note") or "模型按 HJ 941-2018 附录A分类兜底")}
