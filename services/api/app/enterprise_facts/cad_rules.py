"""Conservative, entity-local candidates from CAD design annotations."""
from __future__ import annotations

import re

from .schemas import BlockCoverage, RuleResult
from .tables import evidence

_BREAK = re.compile(r"[。；;\n]|\^J")
_UNCERTAIN = re.compile(
    r"若|如果|后期|拟建|拟设|计划|建议|仅供|参考|不涉及|不适用|未设|不设|没有|无需|无须|"
    r"不应|不得|禁止|严禁|不能|不(?:再|直接)?(?:采用|排入|排至|接入|流入)|"
    r"应当|应设置|应设|应采用|应符合|应满足|应保证|应保持|应配|应建|必须|须|需设置|需另行|"
    r"假设|假如|历史|原有|示例|案例|邻厂|外厂|周边|相邻|其他单位|供应商|"
    r"(?:无|未产生|不产生)(?:生产|生活)?(?:废水|污水|排水)|当[^。；;\n]*时")
_POOLS = re.compile(r"雨水调蓄池|消防水池|高位消防水箱|事故废水收集池|事故应急池|事故池")
_OTHER_TANK = re.compile(r"(?:生活|中水|清水|生产|饮用水)(?:储水)?(?:水箱|水池)")
_POOL_BRIDGE = re.compile(
    r"(?:\s|[:：,，()（）]|实际|设计|的|共[\d一二三四五六七八九十]*[个座]|"
    r"内贮存有按\d+(?:\.\d+)?\s*[hH]火灾延续时间计算的消防水量即)*")
_CAPACITY = re.compile(
    r"(?:(?:总)?有效容积|总容积|容积|容量|提供)\s*(?:为|是|[:：=])?\s*"
    r"(?P<value>(?:约|不少于|不小于|不大于|不超过|[≥≤><])?\s*\d+(?:\.\d+)?\s*(?:m[³3]|立方米))"
    r"(?![A-Za-z\d]|\s*/|\s*每(?:小时|秒|分钟))")
_FIRE = re.compile(r"室外消火栓(?:系统)?|室内消火栓(?:系统)?|消防水炮(?:系统)?|自动喷淋(?:系统)?|自动喷水灭火系统")
_FLOW = re.compile(r"(?:用水量|流量)\s*(?:为|是|[:：=])?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>L/[sS])\b")
_DURATION = re.compile(r"(?:火灾)?(?:延续|持续)时间\s*(?:为|是|[:：=])?\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>小时|[hH])")
_NODES = re.compile(
    r"(?:园区|市政|室外|室内)(?:雨水|污水|废水|污废水)?(?:排水)?管(?:网|道|线)|"
    r"屋面雨水|地面雨水|生活污废水|生活污水|生产废水|雨水调蓄池|雨水斗|集水坑|化粪池")
_ROUTE = re.compile(r"排至|排入|溢流至|流入|接入")
_PROJECT = re.compile(r"^\s*(?:\d+[.．、]\s*)?(项目名称|建设单位)\s*[:：]\s*(\S[^\n]*)$")


def _sentences(text):
    start = 0
    for match in _BREAK.finditer(text):
        if text[start:match.start()].strip():
            yield start, text[start:match.start()]
        start = match.end()
    if text[start:].strip():
        yield start, text[start:]


def extract_cad_rules(report, binding, task, identity):
    # Import at call time: rules delegates here after its shared builders exist.
    from .rules import make_fact, stable_id

    result = RuleResult()
    labels = [(block, _PROJECT.fullmatch(block.text)) for block in report.blocks]
    project_names = {m[2].strip() for _, m in labels if m and m[1] == "项目名称"}
    owners = {m[2].strip() for _, m in labels if m and m[1] == "建设单位"}
    project_unambiguous = len(project_names) == 1 and len(owners) <= 1

    for block in report.blocks:
        count = len(result.candidates)

        def emit(path, raw, record, quote, start, *, unit=None, scope=None):
            fact = make_fact(report, block, binding, task, path, raw,
                [evidence(report, block, quote, start=start)], record_id=record,
                unit=unit, scope=scope, issues=[*identity, "drawing_design_unverified"])
            fact.status = "needs_review"
            if fact.implementation_status == "existing":
                fact.implementation_status = "unknown"
            result.candidates.append(fact)

        label = _PROJECT.fullmatch(block.text)
        if label:
            record = stable_id(report.document_id, "cad-project", None if project_unambiguous else block.block_id)
            emit("projects.name" if label[1] == "项目名称" else "projects.owner",
                 label[2].strip(), record, block.text, 0)

        for start, sentence in _sentences(block.text):
            if _UNCERTAIN.search(sentence):
                continue
            # One quantity belongs only to an explicitly named pool in the same
            # sentence. Distinct names or multiple quantities remain unassigned.
            pools = list(_POOLS.finditer(sentence))
            capacities = list(_CAPACITY.finditer(sentence))
            names = {p[0] for p in pools}
            if len(names) == 1 and len(capacities) == 1 and not _OTHER_TANK.search(sentence):
                name = pools[0][0]
                capacity = capacities[0]
                # A number preceding the named object may belong to another
                # facility. The ordinary "pool ... capacity" order is required.
                bridge = sentence[pools[-1].end():capacity.start()]
                if capacity.start() >= pools[-1].end() and _POOL_BRIDGE.fullmatch(bridge):
                    record = stable_id(report.document_id, block.block_id, start, "pool", name)
                    kind = "雨水调蓄" if "调蓄" in name else "消防供水" if "消防" in name else "事故收集"
                    emit("environmental_facilities.name", name, record, sentence, start)
                    emit("environmental_facilities.type", kind, record, sentence, start)
                    emit("environmental_facilities.capacity", capacity["value"], record, sentence, start,
                         scope="设计/" + capacity[0].split(capacity["value"])[0])
                    emit("environmental_facilities.description", sentence.strip(), record, sentence, start)

            if "雨污分流" in sentence and re.search(r"采用|实行|排水体制", sentence):
                record = stable_id(report.document_id, block.block_id, start, "drainage-system")
                emit("environmental_facilities.name", "排水系统", record, sentence, start)
                emit("environmental_facilities.type", "雨污分流", record, sentence, start)
                emit("environmental_facilities.description", sentence.strip(), record, sentence, start)

            # Parameter records are explicitly scoped to one fire subsystem;
            # no per-building summation or inferred unit repair is performed.
            fire_names = list(_FIRE.finditer(sentence))
            flows = list(_FLOW.finditer(sentence))
            durations = list(_DURATION.finditer(sentence))
            if len(fire_names) == len(flows) == len(durations) == 1:
                name = fire_names[0][0]
                prefix = sentence[fire_names[0].end():flows[0].start()]
                gap = sentence[flows[0].end():durations[0].start()]
                if (fire_names[0].end() <= flows[0].start() < durations[0].start()
                        and re.fullmatch(r"\s*(?:的)?\s*", prefix)
                        and re.fullmatch(r"[，,\s]*(?:设计)?\s*", gap)):
                    record = stable_id(report.document_id, block.block_id, start, "fire", name)
                    emit("environmental_facilities.name", name, record, sentence, start)
                    emit("environmental_facilities.type", "消防用水子系统", record, sentence, start)
                    emit("environmental_facilities.description", sentence.strip(), record, sentence, start)
                    emit("environmental_facilities.fire_flow_l_s", flows[0]["value"], record, sentence, start,
                         unit="L/s", scope=f"设计/{name}")
                    emit("environmental_facilities.fire_duration_h", durations[0]["value"], record, sentence, start,
                         unit="h", scope=f"设计/{name}")

            # A route needs named nodes on both sides of a directional verb in
            # the same entity sentence. It represents textual design evidence,
            # not geometric connectivity verified from linework.
            for verb in _ROUTE.finditer(sentence):
                before = list(_NODES.finditer(sentence[:verb.start()]))
                after = _NODES.match(sentence, verb.end())
                if not before or not after:
                    continue
                origin, destination = before[-1][0], after[0]
                # "roof water via drains ..." retains the actual water source,
                # unless an explicit intermediate collection facility is named.
                if origin == "雨水斗" and "屋面雨水" in sentence[:verb.start()]:
                    origin = "屋面雨水"
                if origin == destination:
                    continue
                record = stable_id(report.document_id, block.block_id, start, verb.start(), "route")
                emit("drainage_connections.from", origin, record, sentence, start)
                emit("drainage_connections.to", destination, record, sentence, start)
                emit("drainage_connections.relation", verb[0], record, sentence, start,
                     scope="图纸文字描述/未核实管线连通")

        extracted = len(result.candidates) > count
        result.coverage.append(BlockCoverage(document_id=report.document_id, block_id=block.block_id,
            status="rules_extracted" if extracted else "not_extracted",
            reason=None if extracted else "no_registered_cad_rule_match"))
    return result
