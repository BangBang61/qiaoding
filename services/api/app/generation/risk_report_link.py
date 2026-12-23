"""把一次已完成风险评估报告的最终等级结论关联给编制说明使用。

编制说明第 2 节表2「环境风险评估」要求写出企业风险等级及表征。默认情况下
该结论由当前企业事实任务的冻结计算台账重算（``risk_conclusion(fact_view)``）；
当请求显式提供 ``risk_assessment_run_id`` 时，以那次风险评估报告运行冻结的
结论作为唯一来源，不再回退到当前任务台账或来源报告陈述。
"""
from __future__ import annotations

import json
from pathlib import Path

from app.calculations.risk_grading import risk_conclusion

RISK_CONCLUSION_ARTIFACT = 'risk-assessment-conclusion.json'
# 第七章是最终等级章；仅当旧运行缺少第七章准备产物时退回第三章。
_PREPARATION_STAGES = ('07', '03')


class RiskAssessmentLinkError(ValueError):
    """关联的风险评估运行不存在、类型不符或缺少可提取的结论。"""


def _read_json(path: Path):
    return json.loads(path.read_text(encoding='utf-8'))


def load_risk_assessment_conclusion(data_dir, run_id) -> dict:
    """读取风险评估运行冻结的最终风险等级结论。

    返回结构与 ``risk_conclusion`` 兼容（``computed`` / ``source_grades``），
    并附带来源运行元数据供提示词、校验与运行产物留档。
    """
    run_id = str(run_id)
    root = Path(data_dir) / 'plans' / run_id
    manifest_path = root / 'manifest.json'
    if not manifest_path.is_file():
        raise RiskAssessmentLinkError(
            f'risk_assessment_run_not_found: 未找到风险评估运行 {run_id}')
    try:
        manifest = _read_json(manifest_path)
    except (OSError, ValueError) as exc:
        raise RiskAssessmentLinkError(
            'risk_assessment_run_invalid: 风险评估运行清单无法读取') from exc
    if manifest.get('document_type') != 'risk_assessment':
        raise RiskAssessmentLinkError(
            'risk_assessment_run_type_mismatch: 关联运行不是风险评估报告')
    computed = None
    extracted_from = None
    for stage in _PREPARATION_STAGES:
        path = root / 'preparation' / f'{stage}.json'
        if not path.is_file():
            continue
        try:
            prepared = _read_json(path)
            text = (prepared.get('fact_view') or {}).get('text')
            if not text:
                continue
            conclusion = risk_conclusion(json.loads(text))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise RiskAssessmentLinkError(
                'risk_assessment_run_invalid: 风险评估冻结资料无法解析') from exc
        computed = conclusion.get('computed') or None
        extracted_from = f'preparation/{stage}.json'
        break
    if extracted_from is None:
        raise RiskAssessmentLinkError(
            'risk_assessment_conclusion_unavailable: 风险评估运行缺少冻结准备资料')
    cover = manifest.get('cover') if isinstance(manifest.get('cover'), dict) else {}
    return {
        'run_id': run_id,
        'report_title': str(manifest.get('title') or ''),
        'company_name': str(cover.get('company_name') or manifest.get('company_name') or ''),
        'facts_task_id': manifest.get('facts_task_id'),
        'source': 'risk_assessment_run',
        'source_section': '第七章 7.3 企业突发环境事件风险等级',
        'extracted_from': extracted_from,
        'computed': computed,
        # 关联报告时结论只取自该次风险评估报告，不携带来源报告等级陈述。
        'source_grades': [],
        'media_grades': [],
    }


def load_linked_conclusion(data_dir, run_id, root=None) -> dict:
    """优先读取本次运行留档的关联结论，缺失时回到风险评估运行目录。"""
    if root is not None:
        artifact = Path(root) / RISK_CONCLUSION_ARTIFACT
        if artifact.is_file():
            try:
                saved = _read_json(artifact)
            except (OSError, ValueError):
                saved = None
            if isinstance(saved, dict):
                return saved
    return load_risk_assessment_conclusion(data_dir, run_id)
