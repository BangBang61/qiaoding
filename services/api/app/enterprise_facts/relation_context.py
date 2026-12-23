"""Conservative context guards shared by rule and model relationship extraction."""
import re


PLANNED = r"拟增设|拟新增|拟设置|拟配备|拟建设|拟建|计划建设|计划新增|计划设置|计划配备"
BLOCKED = re.compile(
    r"并非|非位于|并不|没有|未|不|无|若|如果|假如|一旦|只要|除非|倘|当|情况下|时[，,]|"
    r"可能|曾|原有|历史|公司|企业|外部|邻厂|外厂|周边|相邻|其他单位|供应商|客户|"
    r"示例|案例|范例|假设|预设|模拟|演练|参考"
)
REQUIRED = re.compile(
    r"建议|要求|应当|应该|必须|须|应\s*(?:设置|设立|配备|配置|储存|存放|位于|通向|排入|流入|接入|采用|使用|负责|安装|建|在|由|将)"
)


def blocked_context(text: str, section_path: list[str], names: list[str], *, allow_required=False) -> bool:
    context = text + " ".join(section_path)
    for name in sorted(names, key=len, reverse=True):
        context = context.replace(name, "")
    if BLOCKED.search(context):
        return True
    return not allow_required and bool(REQUIRED.search(context))


def implementation_state(text: str) -> str:
    if re.search(PLANNED, text):
        return "planned"
    if REQUIRED.search(text):
        return "required"
    return "unknown"


def collection_hints(name: str, predicate: str, *, subject: bool) -> list[str]:
    """Search hints only; these never authorize cross-source identity merging."""
    hints = set()
    for pattern, collection in ((r"储罐$", "tanks"), (r"仓库|库房", "warehouses"),
                                (r"装置$|工序$|工艺$", "processes"),
                                (r"事故池$|污水处理站$|收集沟$", "environmental_facilities")):
        if re.search(pattern, name):
            hints.add(collection)
    if predicate == "drains_to":
        hints.add("drainage_connections")
    if predicate in {"stores", "uses"} and not subject:
        hints.add("materials")
    if predicate == "responsible_for" and subject:
        hints.add("emergency_people")
    if predicate == "configured_at" and subject:
        hints.add("resources")
    return sorted(hints)
