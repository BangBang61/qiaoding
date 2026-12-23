"""Semantic stage 13 response; layout coordinates never come from the writer."""
import json
import re
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from app.generation.demand_checks import Usage

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20000)]
Items = Annotated[list[Text], Field(max_length=50)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class OnsiteStep(StrictModel):
    action: Text
    measure: Text
    responsible: Text


class OnsiteCharacteristics(StrictModel):
    event_type: Text
    location: Text
    hazard: Text | None = None
    signs: Text
    season: Text
    secondary_impacts: Text


class OnsiteCard(StrictModel):
    scenario_id: Annotated[str, StringConstraints(pattern=r'^onsite-[0-9]{3}$')]
    title: Annotated[Text, StringConstraints(pattern=r'^[^\r\n]+$')]
    layout: Literal['simple', 'steps']
    source_fact_ids: Items
    characteristics: OnsiteCharacteristics
    response_procedure: Text
    response_levels: Items
    steps: Annotated[list[OnsiteStep], Field(min_length=1, max_length=50)]
    precautions: Annotated[Items, Field(min_length=1)]
    first_aid: Items
    firefighting: Items
    communication: Annotated[Items, Field(min_length=1)]


class OnsiteResponse(StrictModel):
    schema_version: Literal['onsite-response-v1']
    cards: Annotated[list[OnsiteCard], Field(max_length=50)]
    review_notes: Items
    usage: Annotated[list[Usage], Field(max_length=5000)]
    kb_unused_reason: Text | None = None

    @model_validator(mode='after')
    def check_response(self):
        ids = [c.scenario_id for c in self.cards]
        if len(ids) != len(set(ids)):
            raise ValueError('onsite_duplicate_id')
        if not self.cards and not any(re.search('依据.*(?:不足|缺|待核实)|场景.*(?:不足|待核实)', n) for n in self.review_notes):
            raise ValueError('onsite_missing_scenario_reason')
        if any(not c.source_fact_ids for c in self.cards) and not any('依据' in n and '待核实' in n for n in self.review_notes):
            raise ValueError('onsite_missing_scenario_reason')
        def visit(value):
            if isinstance(value, str) and re.search(r'<!--\s*onsite:|【(?:现场处置表|复用表|原表)|〔参考资料未采用〕', value):
                raise ValueError('onsite_invalid_response')
            if isinstance(value, dict):
                for child in value.values(): visit(child)
            elif isinstance(value, list):
                for child in value: visit(child)
        visit(self.model_dump())
        return self


def parse_onsite_response(answer: str) -> OnsiteResponse:
    try:
        if len(answer) > 10000000:
            raise ValueError()
        text = answer.strip()
        fence = re.fullmatch(r'```json\s*\n(.*?)\n```', text, re.S)
        data = json.loads(fence.group(1) if fence else text)
        if isinstance(data, dict) and isinstance(data.get('cards'), list):
            for index, card in enumerate(data['cards'], 1):
                if isinstance(card, dict): card.setdefault('scenario_id', f'onsite-{index:03d}')
        return OnsiteResponse.model_validate(data)
    except (ValueError, TypeError) as exc:
        code = next((c for c in ('onsite_duplicate_id', 'onsite_missing_scenario_reason') if c in str(exc)), 'onsite_invalid_response')
        raise ValueError(code) from None
