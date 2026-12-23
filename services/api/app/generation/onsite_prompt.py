"""Stage-specific structured output instructions."""
import json


def build_onsite_query(base_query: str, response_schema: dict) -> str:
    boundary = ('【外层API内容生成任务】本次仅返回供调用程序校验的JSON数据。'
        '企业事实、冻结需求与检索已由外层API准备，保存、阶段管理与Word导出由调用程序完成。'
        '不得调用沙箱、shell_exec、阶段管理器或Word导出工具；不得读取或修改沙箱项目状态。'
        '最终回答必须是完整JSON对象本身，不能用进度说明、文件链接或已完成摘要代替。\n')
    heading, separator, remaining = base_query.partition('\n')
    return heading + '\n' + boundary + separator + remaining + '\n【阶段13结构化响应】只输出一个符合以下schema的JSON对象。' + (
        '按企业可见风险场景组织卡片，不固定场景数量，不复制参考企业专属内容。'
        'source_fact_ids和usage.used_fact_ids仅填本阶段review_required_facts/shared_facts条目的id、'
        'overlay_facts条目的fact_id，或inventories.records中列定义为事实ID的值；不得填写entity_id、'
        'source_record_id或evidence_id。实体用于定位场景，其关联事实条目的id才是事实ID。'
        '每个有可见依据的风险场景须在source_fact_ids引用risk_scenarios.event事实的id，'
        '需要时同时引用其worst_case等事实id；无依据时在review_notes说明场景依据待核实。'
        '每步保留责任岗位，未知岗位及联络方式写待核实，不虚构电话。'
        '可选栏目无依据时用空数组；cards为空须说明场景依据不足。'
        'EF及KB原位引用写在文本字段内，内部EF用于审核，公开正文由程序清理。'
        '所有字段只保存语义，不输出XML、HTML、表格坐标或占位符。'
        'usage填写完整冻结需求集合，kb_unused_reason填写未采用说明；JSON外不得追加任何内容。\n'
    ) + json.dumps(response_schema, ensure_ascii=False)
