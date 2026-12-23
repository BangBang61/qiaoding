"""Validated input for report generation, separate from HTTP transport."""
from typing import Annotated, Literal
from uuid import UUID
import re
from pydantic import (
    BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator)

from app.document_types import SPECIAL_DIRECTIONS, get_spec

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class PlanInputError(ValueError):
    """A public, non-sensitive task/request mismatch."""


class RunInProgressError(Exception):
    """A run with this id is still generating; callers should poll status, not re-submit."""


class ChapterRegenerationRequest(BaseModel):
    """单章重写输入：只接受本章修改要求，不重新指定阶段或企业资料。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    instruction: str = Field(
        min_length=1, max_length=2000,
        description='本章修改要求，例如“保留组织架构，细化各岗位职责，减少重复描述”。')


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    document_type: str = Field(default='emergency_plan', description='已登记的报告类型，见 /plans/stages')
    facts_snapshot_run_id: UUID | None = Field(default=None, description='复用已有运行的冻结企业事实，须同一企业任务；不再补查事实。')
    risk_assessment_run_id: UUID | None = Field(
        default=None,
        description='编制说明专用：关联一次已完成的风险评估报告运行，以其最终风险等级结论作为唯一来源。')
    title: str = Field(min_length=1, max_length=200)
    company_name: Text | None = Field(default=None, description='V8 通用模板企业名称；省略时仅从标准预案标题推导。')
    plan_version: Text | None = Field(default=None, description='封面预案版本号；未提供显示待填写。')
    compilation_date: Text | None = Field(default=None, description='封面编制日期原文；未提供显示待填写，不代填批准或发布日期。')
    facts: str = Field(default="", max_length=200000)
    facts_task_id: UUID | None = None
    run_id: UUID | None = Field(default=None, description='客户端指定的运行 id（幂等键）；同 id 已完成时直接返回已生成结果。')
    generation_mode: Literal['task', 'legacy'] = Field(default='task',
        description='正式生成须绑定企业事实任务；legacy 显式兼容旧文本/旧编排，不代表通用流程验收。')
    demand_driven: bool = Field(
        default_factory=lambda data: data.get('generation_mode') == 'task',
        description='正式模式必须开启章节需求准备；旧编排须显式 generation_mode=legacy。')
    supplement_facts: bool = Field(
        default_factory=lambda data: data.get('demand_driven', False),
        description='需求模式下默认开启有限定向补提取；显式 false 仅匹配已有事实。')
    supplement_external_contacts: bool = Field(
        default_factory=lambda data: data.get('demand_driven', False) and get_spec(data.get('document_type') or 'emergency_plan').allow_external_contacts,
        description='8.1节外部联络缺项查询政府官网，需求模式下默认开启；仅回填本次资料包并待人工核实。')
    supplement_external_receptors: bool = Field(
        default_factory=lambda data: data.get('demand_driven', False) and get_spec(data.get('document_type') or 'emergency_plan').allow_external_receptors,
        description='用丰图查询企业5km环境风险受体；若复用目录已有 verbatim 受体表则跳过。')
    supplement_historical_cases: bool | None = Field(
        default=None,
        description='风险评估第4章用 DeepSeek 联网检索同类企业历史事件；默认风评且包含第4章时开启。')

    stages: list[Annotated[int, Field(strict=True, ge=1, le=99)]] = Field(
        default_factory=lambda data: list(range(
            1, len(get_spec(data.get('document_type') or 'emergency_plan').stages) + 1)),
        min_length=1, max_length=99)
    directions: list[Text] = Field(default_factory=list, max_length=20,
        description='阶段12固定为 SPECIAL_DIRECTIONS（大气污染、水、土壤污染、危险废物）；调用方传入值会被覆盖。')

    @field_validator('document_type')
    @classmethod
    def validate_document_type(cls, value: str) -> str:
        try:
            get_spec(value)
        except KeyError as exc:
            raise ValueError(str(exc)) from None
        return value

    @model_validator(mode="after")
    def validate_plan(self):
        spec = get_spec(self.document_type)
        maximum = len(spec.stages)
        if any(n > maximum for n in self.stages):
            raise ValueError(f'{spec.label}章节须在 1..{maximum} 范围内')
        if self.supplement_historical_cases is None:
            self.supplement_historical_cases = bool(
                self.demand_driven and spec.web_case_stages
                and any(stage in spec.web_case_stages for stage in self.stages))
        if self.supplement_historical_cases and not self.demand_driven:
            raise ValueError('supplement_historical_cases requires demand_driven')
        if not spec.allow_legacy and self.generation_mode != 'task':
            raise ValueError(f'{spec.label}须使用正式模式')
        if not spec.allow_directions and self.directions:
            raise ValueError(f'{spec.label}不支持专项方向')
        if not spec.allow_external_contacts and self.supplement_external_contacts:
            raise ValueError(f'{spec.label}不使用外部联络补查')
        if not spec.allow_external_receptors and self.supplement_external_receptors:
            raise ValueError(f'{spec.label}不使用外部受体补查')
        if spec.require_ordered_stages and self.stages != sorted(self.stages):
            raise ValueError(f'{spec.label}章节须按顺序生成')
        if self.facts_snapshot_run_id and self.generation_mode != 'task':
            raise ValueError('冻结快照仅用于正式生成')
        if self.risk_assessment_run_id is not None and self.document_type != 'compilation_notes':
            raise ValueError('risk_assessment_run_id 仅用于编制说明')
        if self.demand_driven and self.facts_task_id is None:
            raise ValueError('demand_driven requires facts_task_id')
        if self.supplement_facts and not self.demand_driven:
            raise ValueError('supplement_facts requires demand_driven')
        if self.supplement_external_contacts and not self.demand_driven:
            raise ValueError('supplement_external_contacts requires demand_driven')
        if self.generation_mode == 'task':
            if self.facts_task_id is None:
                raise ValueError('正式生成 requires facts_task_id；先上传原件，旧文本须显式 generation_mode=legacy')
            if not self.demand_driven:
                raise ValueError('正式生成必须启用 demand_driven；旧编排须显式 generation_mode=legacy')
            if self.facts:
                raise ValueError('正式生成不接受未登记的 facts 文本；请将补充资料随原件上传并关联任务')
        elif self.demand_driven:
            raise ValueError('legacy 模式不得启用 demand_driven；请使用正式 task 模式')
        if not self.facts and self.facts_task_id is None:
            raise ValueError("提供企业事实文本或已提取的 facts_task_id")
        if spec.direction_stage is not None and spec.direction_stage in self.stages:
            self.directions = list(spec.special_directions)
        if len(set(self.stages)) != len(self.stages) or len(set(self.directions)) != len(self.directions):
            raise ValueError("阶段及专项方向不能重复")
        if any(re.search(r'[\\/:*?"<>|\x00-\x1f]', d) or d in {".", ".."} for d in self.directions):
            raise ValueError("专项方向包含非法文件名字符")
        return self
