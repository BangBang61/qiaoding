"""Drawing annotations keep original entity identifiers and local coordinates."""
from pydantic import BaseModel, Field

from app.reference_library.schemas import Issue


class Annotation(BaseModel):
    handle: str
    entity_type: str
    layer: str | None = None
    layer_handle: str | None = None
    owner_handle: str | None = None
    space: str = "unknown"
    block_name: str | None = None
    position: list[float | None] = Field(default_factory=list)
    coordinate_scope: str = "entity_native_untransformed"
    invisible: bool = False
    raw_text: str = ""
    text: str = ""
    attribute_tag: str | None = None
    measurement: float | None = None


class Drawing(BaseModel):
    schema_version: str = "1.0"
    parser_version: str = "dwg-text-1.0"
    filename: str
    document_id: str
    dwg_version: str | None = None
    backend: str = "LibreDWG/dwgread"
    units_code: int | None = None
    units: str = "unknown"
    entity_counts: dict[str, int] = Field(default_factory=dict)
    layers: list[dict] = Field(default_factory=list)
    texts: list[Annotation] = Field(default_factory=list)
    dimensions: list[Annotation] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    status: str = "needs_review"
    scope_note: str = (
        "仅提取图纸文字与标注；坐标为实体原始坐标，未展开或变换块实例。"
        "实体数量不代表实有设施数量；标注测量值未应用尺寸样式换算。"
        "未判断管线连通、流向、现场实施状态，不能据此确认设施已建或可用。"
    )
