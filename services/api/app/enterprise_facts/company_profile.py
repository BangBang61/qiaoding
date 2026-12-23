"""联网补充企业工商登记信息：先出候选，身份确认后才写入 facts。

设计口径（2026-12-09 与用户确认）：
- 默认只放开“资料信用代码与检索信用代码精确一致”这一条自动采纳；
- 其余结果写入任务级 ``company-profile-candidates.json``，不进入 facts/正文；
- 与资料已有值冲突的字段一律不采纳；
- 参保人数只作参考，绝不映射为职工人数；注册地址绝不覆盖厂址。

任何失败都不阻断资料提取。
"""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

from app.storage import atomic_json

from .schemas import Evidence, Fact, FactField
from .web_search import SearchSettings, extract_json, search_deepseek

VERSION = "company-profile-v1"
PROMPT_VERSION = "company-profile-prompt-v1"
ARTIFACT = "company-profile-candidates.json"
CACHE_DIR = "company-profile-cache"
MAX_TOKENS = 6000
RETRIES = 1

PREFERRED_HOSTS = (
    "aiqicha.baidu.com", "qcc.com", "tianyancha.com",
    "gsxt.gov.cn", "creditchina.gov.cn", "gov.cn",
)
CREDIT_CODE_RE = re.compile(r"^[0-9A-HJ-NPQRTUWXY]{18}$")
DATE_PATTERNS = (
    re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$"),
    re.compile(r"^(\d{4})年(\d{1,2})月(\d{1,2})日$"),
    re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$"),
)
ABNORMAL_STATUS = ("注销", "吊销", "撤销", "停业", "清算", "迁出")

# key: 模型返回字段；field: facts.company 字段；kind 决定自动采纳后的状态。
FIELD_SPECS = (
    {"key": "credit_code", "field": "credit_code", "label": "统一社会信用代码", "kind": "stable"},
    {"key": "legal_representative", "field": "legal_representative", "label": "法定代表人", "kind": "mutable"},
    {"key": "established_date", "field": "established_date", "label": "成立日期", "kind": "stable"},
    {"key": "registered_address", "field": "registered_address", "label": "注册地址", "kind": "mutable"},
    {"key": "company_type", "field": "nature", "label": "企业类型", "kind": "stable"},
    {"key": "industry", "field": "industry_name", "label": "所属行业", "kind": "review"},
    {"key": "registration_status", "field": "registration_status", "label": "登记状态", "kind": "status"},
    {"key": "registered_capital", "field": "registered_capital", "label": "注册资本", "kind": "mutable"},
    {"key": "insured_count", "field": None, "label": "参保人数", "kind": "reference"},
)
FIELD_BY_KEY = {spec["key"]: spec for spec in FIELD_SPECS}
ANCHOR_KEYS = ("legal_representative", "established_date", "registered_address")
STATUS_BY_KIND = {"stable": "resolved", "mutable": "needs_review", "status": "needs_review"}

PROMPT = """你是企业工商信息核对助手。请联网检索企业「{company}」的工商登记信息。
{clues}
只输出严格 JSON（不要代码块、不要解释）：
{{
  "found": true,
  "matched_name": "检索到的企业全称",
  "ambiguous": false,
  "fields": {{
    "credit_code": {{"value": "", "source_name": "", "source_url": ""}},
    "legal_representative": {{"value": "", "source_name": "", "source_url": ""}},
    "established_date": {{"value": "", "source_name": "", "source_url": ""}},
    "registered_address": {{"value": "", "source_name": "", "source_url": ""}},
    "company_type": {{"value": "", "source_name": "", "source_url": ""}},
    "industry": {{"value": "", "source_name": "", "source_url": ""}},
    "registration_status": {{"value": "", "source_name": "", "source_url": ""}},
    "registered_capital": {{"value": "", "source_name": "", "source_url": ""}},
    "insured_count": {{"value": "", "source_name": "", "source_url": ""}}
  }}
}}

要求：
1. 必须精确匹配企业全称。存在多个同名企业时，用已知信用代码/注册地址消歧；无法确定时 ambiguous=true，fields 全部留空。
2. 每个 value 必须来自本次联网检索到的真实页面；source_name 填该页面上显示的企业全称，source_url 填该页 URL。页面没有显示企业全称、或找不到数据时，该字段留空，禁止推测、补全或引用模型记忆。
3. 只填工商登记信息：registered_address 是注册地址，不是生产地址；insured_count 是参保人数，不是职工人数，不得混用。
4. established_date 统一写成 YYYY-MM-DD；registered_capital 保留原文（含币种、万元等单位）。
5. 优先采用爱企查、企查查、天眼查、国家企业信用信息公示系统、信用中国等来源。
6. 若检索不到该企业，found=false、matched_name 留空，fields 全部留空。"""


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or ""))).strip()


def normalize_date(text: str) -> str | None:
    text = str(text or "").strip()
    for pattern in DATE_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        year, month, day = (int(part) for part in match.groups())
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    return None


def _credit_char_value(char: str) -> int:
    return "0123456789ABCDEFGHJKLMNPQRTUWXY".index(char)


def valid_credit_code(text: str) -> bool:
    code = normalize(text).upper()
    if not CREDIT_CODE_RE.match(code):
        return False
    weights = (1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28)
    try:
        total = sum(_credit_char_value(code[index]) * weights[index] for index in range(17))
    except ValueError:
        return False
    check = 31 - (total % 31)
    check = 0 if check == 31 else check
    return "0123456789ABCDEFGHJKLMNPQRTUWXY"[check] == code[17]


def _host(url: str) -> str:
    try:
        return (urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return ""


def source_class(url: str) -> str:
    host = _host(url)
    if not host:
        return "missing"
    if any(host == item or host.endswith("." + item) for item in PREFERRED_HOSTS):
        return "preferred"
    return "other"


def _same_value(key: str, left, right) -> bool:
    left, right = str(left or "").strip(), str(right or "").strip()
    if not left or not right:
        return False
    if key == "credit_code":
        return normalize(left).upper() == normalize(right).upper()
    if key == "established_date":
        return normalize_date(left) is not None and normalize_date(left) == normalize_date(right)
    if key == "registered_capital":
        def capital(value: str) -> str:
            value = normalize(value)
            for token in ("人民币", "RMB", "rmb", "整", "元"):
                value = value.replace(token, "")
            match = re.match(r"^(\d+(?:\.\d+)?)(.*)$", value)
            if not match:
                return value
            number = float(match.group(1))
            number_text = str(int(number)) if number.is_integer() else str(number)
            return number_text + match.group(2)
        return capital(left) == capital(right)
    return normalize(left) == normalize(right)


def _field_values(facts, field_name: str) -> list[str]:
    field = (getattr(facts, "company", None) or {}).get(field_name)
    if field is None:
        return []
    values = []
    if getattr(field, "value", None) is not None:
        values.append(str(field.value))
    for candidate in getattr(field, "candidates", None) or []:
        if getattr(candidate, "value", None) is not None:
            values.append(str(candidate.value))
    return [value for value in dict.fromkeys(values) if value.strip()]


def _field_missing(facts, field_name: str) -> bool:
    field = (getattr(facts, "company", None) or {}).get(field_name)
    if field is None:
        return True
    if field.value is not None:
        return False
    return not (getattr(field, "candidates", None) or [])


def _cache_path(cache_dir: Path, company: str, credit: str, address: str) -> Path:
    digest = hashlib.sha256(
        f"{normalize(company)}|{normalize(credit).upper()}|{normalize(address)}|{VERSION}".encode("utf-8")
    ).hexdigest()[:20]
    return cache_dir / f"{digest}.json"


def _load_cache(path: Path) -> dict | None:
    try:
        import json
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    return data


def search_company_profile(company: str, settings, *, credit: str = "", address: str = "",
                           cache_dir: Path | None = None, searcher=None) -> dict:
    """一次联网检索 + 严格 JSON 解析；失败自动重试，结果按企业名缓存。"""
    path = _cache_path(cache_dir, company, credit, address) if cache_dir else None
    if path is not None:
        cached = _load_cache(path)
        if cached is not None:
            return {**cached, "from_cache": True}

    prompt = PROMPT.format(company=company, clues="\n".join(
        part for part in (
            f"已知统一社会信用代码：{credit}" if credit else "",
            f"已知注册地址：{address}" if address else "",
        ) if part) or "（无其他线索）")
    search = searcher or search_deepseek
    attempts, last_error, last_result = [], None, None
    for attempt in range(RETRIES + 1):
        try:
            result = search(prompt, settings, max_tokens=MAX_TOKENS)
        except Exception as exc:
            return {"version": VERSION, "error": f"{type(exc).__name__}: {exc}",
                    "attempts": attempts, "from_cache": False}
        last_result = result
        try:
            parsed = extract_json(result.content)
            attempts.append({"attempt": attempt + 1, "parse": "ok", "usage": result.usage})
            data = {"version": VERSION, "prompt_version": PROMPT_VERSION,
                    "parsed": parsed, "citations": result.citations,
                    "usage": result.usage, "attempts": attempts, "from_cache": False}
            if path is not None:
                try:
                    atomic_json(path, data)
                except OSError:
                    pass
            return data
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            attempts.append({"attempt": attempt + 1, "parse": "failed",
                             "error": last_error, "usage": result.usage})
    return {"version": VERSION, "error": last_error, "raw_content": getattr(last_result, "content", ""),
            "citations": getattr(last_result, "citations", []), "attempts": attempts,
            "from_cache": False}


def _validate_item(key: str, company: str, item: dict) -> tuple[str, str]:
    """Return (validation_status, normalized_value)."""
    value = str(item.get("value") or "").strip()
    source_name = str(item.get("source_name") or "").strip()
    source_url = str(item.get("source_url") or "").strip()
    if not value:
        return "empty", ""
    if not source_name:
        return "source_name_missing", value
    if normalize(source_name) != normalize(company):
        return "source_name_mismatch", value
    if not source_url:
        return "source_url_missing", value
    if source_class(source_url) == "missing":
        return "source_url_invalid", value
    if key == "credit_code":
        if not valid_credit_code(value):
            return "credit_code_invalid", normalize(value).upper()
        return "ok", normalize(value).upper()
    if key == "established_date":
        normalized = normalize_date(value)
        if normalized is None:
            return "date_invalid", value
        return "ok", normalized
    return "ok", value


def _status_for(spec: dict) -> str | None:
    return STATUS_BY_KIND.get(spec["kind"])


def _abnormal_status(value: str) -> bool:
    return any(token in str(value or "") for token in ABNORMAL_STATUS)


def decide(facts, company: str, search: dict, *, auto_mode: str = "credit_code") -> dict:
    parsed = search.get("parsed") or {}
    found = bool(parsed.get("found"))
    ambiguous = bool(parsed.get("ambiguous"))
    matched_name = str(parsed.get("matched_name") or "").strip()
    name_match = bool(found and not ambiguous and matched_name and normalize(matched_name) == normalize(company))
    fields = parsed.get("fields") if isinstance(parsed.get("fields"), dict) else {}

    web_credit = _validate_item("credit_code", company, fields.get("credit_code") or {})
    credit_confirmed = False
    if web_credit[0] == "ok":
        doc_credit = _field_values(facts, "credit_code")
        credit_confirmed = any(_same_value("credit_code", value, web_credit[1]) for value in doc_credit)

    anchors = []
    for key in ANCHOR_KEYS:
        if key == "credit_code":
            continue
        validation, normalized = _validate_item(key, company, fields.get(key) or {})
        if validation != "ok":
            continue
        if any(_same_value(key, value, normalized) for value in _field_values(facts, FIELD_BY_KEY[key]["field"])):
            anchors.append(key)
    anchors_confirmed = bool(name_match and len(anchors) >= 2)

    if auto_mode == "credit_code":
        identity_confirmed = credit_confirmed
    elif auto_mode == "anchors":
        identity_confirmed = credit_confirmed or anchors_confirmed
    else:
        identity_confirmed = False

    rows, accepted, conflicts = [], [], []
    for spec in FIELD_SPECS:
        item = fields.get(spec["key"]) or {}
        value = str(item.get("value") or "").strip()
        source_name = str(item.get("source_name") or "").strip()
        source_url = str(item.get("source_url") or "").strip()
        validation, normalized = _validate_item(spec["key"], company, item)
        doc_values = _field_values(facts, spec["field"]) if spec["field"] else []

        if not found or ambiguous or not name_match:
            decision, reason = "rejected", "company_not_confirmed"
        elif validation != "ok":
            decision, reason = "rejected", validation
        elif doc_values:
            if any(_same_value(spec["key"], doc_value, normalized) for doc_value in doc_values):
                decision, reason = "corroborated", "matches_document"
            else:
                decision, reason = "conflict", "differs_from_document"
                conflicts.append(f"company.{spec['field']}")
        elif spec["field"] is None:
            decision, reason = "candidate", "reference_only"
        elif not identity_confirmed:
            decision, reason = "candidate", "identity_not_confirmed"
        elif spec["key"] == "industry":
            decision, reason = "candidate", "industry_requires_review"
        elif spec["key"] == "registration_status" and _abnormal_status(value):
            decision, reason = "candidate", "registration_status_abnormal"
        elif source_class(source_url) != "preferred":
            decision, reason = "candidate", "source_not_preferred"
        else:
            decision, reason = "auto_accept", "identity_confirmed"

        status = _status_for(spec) if decision == "auto_accept" else None
        row = {
            "key": spec["key"], "field": f"company.{spec['field']}" if spec["field"] else None,
            "label": spec["label"], "value": value, "normalized": normalized,
            "source_name": source_name, "source_url": source_url,
            "source_host": _host(source_url), "source_class": source_class(source_url),
            "validation": validation, "decision": decision, "reason": reason,
            "status": status,
        }
        rows.append(row)
        if decision == "auto_accept":
            accepted.append(row)

    return {
        "version": VERSION, "prompt_version": PROMPT_VERSION,
        "company": company, "retrieved_at": date.today().isoformat(),
        "auto_accept": auto_mode,
        "search": {
            "found": found, "ambiguous": ambiguous, "matched_name": matched_name,
            "from_cache": bool(search.get("from_cache")),
            "citations": search.get("citations") or [],
            "usage": search.get("usage") or {},
            "attempts": search.get("attempts") or [],
        },
        "identity": {
            "name_match": name_match,
            "credit_code_confirmed": credit_confirmed,
            "anchors": anchors,
            "anchors_confirmed": anchors_confirmed,
            "confirmed": identity_confirmed,
        },
        "fields": rows,
        "accepted": accepted,
        "conflicts": conflicts,
        "counts": {
            decision: sum(1 for row in rows if row["decision"] == decision)
            for decision in ("auto_accept", "corroborated", "candidate", "conflict", "rejected")
        },
    }


def _evidence(field_path: str, value: str, source_url: str) -> Evidence:
    digest = hashlib.sha256(f"{field_path}|{value}|{source_url}".encode("utf-8")).hexdigest()[:16]
    host = _host(source_url) or "未知来源"
    filename = f"工商登记信息：{source_url}" if source_url else f"工商登记信息（{host}）"
    return Evidence(
        document_id=f"web-{digest}", filename=filename,
        parser_version="web-search", section_path=[], block_id=f"web-{digest}",
        paragraph_id=None, page=None, start=0, end=len(value), quote=value,
        table_id=None, row=None, grid_column=None, cell_id=None,
        merge_anchor=None, inherited_from=None,
    )


def apply_accepted(facts, artifact: dict) -> list[str]:
    """把身份确认后的字段写入 facts.company；只补缺失，不覆盖资料值。"""
    applied = []
    for row in artifact.get("accepted") or []:
        field_name = FIELD_BY_KEY[row["key"]]["field"]
        if field_name is None:  # insured_count 等参考值不进入 facts
            continue
        existing = (getattr(facts, "company", None) or {}).get(field_name)
        if existing is not None and (existing.value is not None or existing.candidates):
            continue
        value = row.get("normalized") or row.get("value")
        status = row.get("status") or "needs_review"
        field_path = f"company.{field_name}"
        issue_list = ["web_search_supplement"]
        if status == "needs_review":
            issue_list.append("web_value_needs_review")
        fact = Fact(
            fact_id=f"web-{hashlib.sha256(f'{field_path}|{value}'.encode('utf-8')).hexdigest()[:16]}",
            field_path=field_path, value=value, raw=str(row.get("value") or value),
            subject_id=getattr(facts, "target_subject_id", None),
            as_of=date.today().isoformat(), status=status, method="web",
            implementation_status="existing", evidence=[_evidence(field_path, str(value), row.get("source_url") or "")],
            issues=issue_list,
        )
        facts.company[field_name] = FactField(
            value=fact.value, unit=None, status=fact.status,
            evidence=list(fact.evidence), candidates=[fact], issues=list(fact.issues),
        )
        applied.append(field_path)
    if applied:
        facts.missing_fields = [path for path in facts.missing_fields if path not in applied]
    return applied


def render_markdown(artifact: dict) -> str:
    lines = ["## 企业工商信息联网候选（不自动进入正文）", ""]
    company = artifact.get("company") or ""
    identity = artifact.get("identity") or {}
    lines.append(f"企业：{company}；检索日期 {artifact.get('retrieved_at') or ''}。")
    if identity.get("credit_code_confirmed"):
        lines.append("身份确认：资料信用代码与检索结果一致。")
    elif identity.get("anchors_confirmed"):
        lines.append("身份确认：名称 + 两个以上资料锚点一致。")
    else:
        lines.append("身份确认：未确认，所有字段仅作候选。")
    lines.append("")
    lines.append("| 字段 | 检索值 | 来源企业 | 来源 | 判定 |")
    lines.append("|---|---|---|---|---|")
    for row in artifact.get("fields") or []:
        source = row.get("source_host") or "-"
        if row.get("source_class") == "preferred":
            source = f"主源:{source}"
        lines.append(f"| {row['label']} | {row.get('value') or '-'} | "
                     f"{row.get('source_name') or '-'} | {source} | "
                     f"{row.get('decision')}/{row.get('reason')} |")
    lines.append("")
    lines.append("仅 `auto_accept` 字段写入 facts 并可能进入正文；其余仅候选，需人工确认。")
    return "\n".join(lines)


def _auto_mode() -> str:
    value = os.getenv("COMPANY_PROFILE_AUTO_ACCEPT", "credit_code").strip().lower()
    return value if value in {"credit_code", "anchors", "off"} else "credit_code"


def apply_artifact(facts, artifact: dict) -> list[str]:
    """Apply accepted fields, conflicts and summary to facts (main-thread step)."""
    applied = apply_accepted(facts, artifact)
    artifact["applied"] = applied
    for field_path in artifact.get("conflicts") or []:
        facts.issues.append({
            "stage": "company_profile", "code": "company_profile_conflict",
            "field": field_path,
            "message": "资料值与联网检索不一致，未采纳联网值。",
        })
    facts.run["company_profile"] = {
        "version": VERSION, "status": "searched",
        "auto_accept": artifact.get("auto_accept") or _auto_mode(),
        "identity_confirmed": artifact["identity"]["confirmed"],
        "applied": applied, "candidates": artifact["counts"]["candidate"],
        "conflicts": artifact["counts"]["conflict"],
        "from_cache": artifact["search"]["from_cache"],
    }
    return applied


def enrich_company_profile(facts, company_name: str, data_dir: Path, *,
                           task_id: str | None = None, settings=None,
                           searcher=None, cache_dir: Path | None = None,
                           apply: bool = True) -> dict | None:
    """提取阶段入口：检索 → 判定 → 写入已确认字段；失败返回摘要，不抛异常。"""
    if os.getenv("COMPANY_PROFILE_ENABLED", "1").strip().lower() in {"0", "false", "no", ""}:
        return None
    company = str(company_name or "").strip()
    if not company:
        return None
    if not any(_field_missing(facts, spec["field"]) for spec in FIELD_SPECS if spec["field"]):
        return None

    auto_mode = _auto_mode()
    try:
        if searcher is None:
            settings = settings or SearchSettings.from_env()
        credit = (_field_values(facts, "credit_code") or [""])[0]
        address = (_field_values(facts, "registered_address") or [""])[0]
        if cache_dir is None:
            cache_dir = Path(data_dir) / CACHE_DIR
        search = search_company_profile(company, settings, credit=credit, address=address,
                                        cache_dir=cache_dir, searcher=searcher)
        if search.get("error"):
            summary = {"version": VERSION, "task_id": task_id, "company": company,
                       "status": "failed", "error_type": str(search.get("error", "")).split(":", 1)[0],
                       "from_cache": bool(search.get("from_cache"))}
            facts.run["company_profile"] = summary
            return summary
        artifact = decide(facts, company, search, auto_mode=auto_mode)
        artifact["task_id"] = task_id
        if apply:
            apply_artifact(facts, artifact)
        return artifact
    except Exception as exc:
        summary = {"version": VERSION, "task_id": task_id, "company": company,
                   "status": "failed", "error_type": type(exc).__name__}
        try:
            facts.run["company_profile"] = summary
        except Exception:
            pass
        return summary


__all__ = ["ARTIFACT", "VERSION", "apply_artifact", "decide", "enrich_company_profile",
           "render_markdown", "search_company_profile", "valid_credit_code",
           "normalize_date", "source_class"]
