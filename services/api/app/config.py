"""Application settings for emergency-plan authoring through WeKnora."""
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
from urllib.parse import urlparse


def load_dotenv(start: Path | None = None) -> Path | None:
    """极简 .env 加载：向上查找，已存在的环境变量优先，不覆盖。"""
    path = (start or Path.cwd()).resolve()
    for directory in (path, *path.parents):
        env = directory / ".env"
        if env.is_file():
            for line in env.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key, value = key.strip(), value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
            return env
    return None


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    # 导出 Word 时额外存档的目录（EXPORT_DIR）；留空则只返回给浏览器下载，不落盘。
    export_dir: Path | None = None
    max_upload_bytes: int = 50 * 1024 * 1024
    weknora_base_url: str = "http://localhost:8080/api/v1"
    weknora_api_key: str = field(default="", repr=False)
    weknora_agent_id: str = ""
    weknora_risk_assessment_agent_id: str = ""
    weknora_compilation_notes_agent_id: str = ""
    weknora_resource_survey_agent_id: str = ""
    weknora_knowledge_base_ids: tuple[str, ...] = ()
    # 法律法规标准库。非空时，使用「案例库 + 法规库」知识库组的章节（应急预案
    # 第1章、风险评估第2章、编制说明第6节（阶段7），由 kb_stage_alias 指向阶段1）同时检索
    # weknora_knowledge_base_ids（案例库，沿用原文档写法）和这些库（法规/标准引用）；
    # 其他章节仍只使用 weknora_knowledge_base_ids。
    weknora_chapter1_knowledge_base_ids: tuple[str, ...] = ()
    # 法规库文档版本（LEGAL_KB_VERSION）。法规库在同一 KB 内换文档时 ID 不变，
    # 用它参与共用编制依据的缓存键，避免继续复用旧文档生成的条目。
    legal_kb_version: str = ""
    weknora_timeout: float = 300.0
    max_batch_upload_bytes: int = 100 * 1024 * 1024
    # 事实模型单批单元上限（整批合计，按各文档单元数做整数水位分配）。
    # 接口与命令行共用；资料单元更多时可用 EXTRACT_MAX_FACT_UNITS 调高。
    extract_max_fact_units: int = 1000
    # 按资料量自动定预算：解析出的单元数不超过上限时跑满全部单元，
    # 不再被请求里的期望值（默认 200）截断；关掉后只按请求值执行。
    extract_auto_fact_units: bool = True
    v8_template_docx: Path | None = None
    v8_risk_template_docx: Path | None = None
    v8_compilation_notes_template_docx: Path | None = None
    v8_resource_survey_template_docx: Path | None = None
    fact_shared_char_budget: int = 8000
    fact_detail_char_budget: int = 24000
    fact_prior_char_budget: int = 4000
    chapter3_query_char_budget: int = 60000
    demand_max_supplement_units: int = 20
    reuse_enabled: bool = True
    reuse_max_items: int = 80
    reuse_min_confidence: str = "medium"
    # 逐章生成前用模型从完整目录中选择复用表主位置；关闭后只用确定性规则兜底。
    reuse_placement_ai: bool = True
    reuse_overrides_path: str | None = None
    # 提取阶段联网补充企业所在县/镇的区域自然概况（2.3 自然概况 6 个区域背景项）。
    regional_profile_enabled: bool = True
    figures_enabled: bool = False
    figures_width_cm: float = 16.0
    figures_max_height_cm: float = 23.0
    figures_max_calls: int = 20
    weknora_figure_agent_id: str = ""
    # AI 审核：按需审核已生成的整篇预案，只出报告，不改正文、不影响导出。
    ai_review_model: str = ""
    ai_review_timeout: float = 180.0
    ai_review_max_chunk_chars: int = 30000
    ai_review_facts_char_budget: int = 16000
    ai_review_requirements_char_budget: int = 6000
    ai_review_workers: int = 3

    def __post_init__(self):
        if type(self.chapter3_query_char_budget) is not int or self.chapter3_query_char_budget <= 0:
            raise ValueError('CHAPTER3_QUERY_CHAR_BUDGET 必须为正整数')
        if not math.isfinite(self.figures_width_cm) or self.figures_width_cm <= 0:
            raise ValueError('FIGURES_WIDTH_CM 必须为正数')
        if not math.isfinite(self.figures_max_height_cm) or self.figures_max_height_cm <= 0:
            raise ValueError('FIGURES_MAX_HEIGHT_CM 必须为正数')
        if type(self.figures_max_calls) is not int or not 1 <= self.figures_max_calls <= 20:
            raise ValueError('FIGURES_MAX_CALLS 必须为 1 到 20 的整数')
        if type(self.demand_max_supplement_units) is not int or not 1 <= self.demand_max_supplement_units <= 20:
            raise ValueError('DEMAND_MAX_SUPPLEMENT_UNITS must be between 1 and 20')
        if type(self.reuse_max_items) is not int or not 1 <= self.reuse_max_items <= 500:
            raise ValueError('REUSE_MAX_ITEMS 必须为 1 到 500 的整数')
        if self.reuse_min_confidence not in {'high', 'medium', 'low'}:
            raise ValueError('REUSE_MIN_CONFIDENCE 必须为 high、medium 或 low')
        if (type(self.ai_review_max_chunk_chars) is not int
                or not 4000 <= self.ai_review_max_chunk_chars <= 120000):
            raise ValueError('AI_REVIEW_MAX_CHUNK_CHARS 必须为 4000 到 120000 的整数')
        if (type(self.ai_review_facts_char_budget) is not int
                or not 1000 <= self.ai_review_facts_char_budget <= 60000):
            raise ValueError('AI_REVIEW_FACTS_CHAR_BUDGET 必须为 1000 到 60000 的整数')
        if (type(self.ai_review_requirements_char_budget) is not int
                or not 500 <= self.ai_review_requirements_char_budget <= 30000):
            raise ValueError('AI_REVIEW_REQUIREMENTS_CHAR_BUDGET 必须为 500 到 30000 的整数')
        if type(self.ai_review_workers) is not int or not 1 <= self.ai_review_workers <= 6:
            raise ValueError('AI_REVIEW_WORKERS 必须为 1 到 6 的整数')
        if not math.isfinite(self.ai_review_timeout) or self.ai_review_timeout <= 0:
            raise ValueError('AI_REVIEW_TIMEOUT_SECONDS 必须为正数')
        parsed = urlparse(self.weknora_base_url)
        if (parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username
                or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("WEKNORA_BASE_URL 必须为不含凭据或查询参数的 HTTP(S) API 根地址")
        if self.max_upload_bytes <= 0 or self.max_batch_upload_bytes <= 0 or not math.isfinite(self.weknora_timeout) or self.weknora_timeout <= 0:
            raise ValueError("上传限制和 WeKnora 超时必须为正数")
        if type(self.extract_max_fact_units) is not int or not 1 <= self.extract_max_fact_units <= 5000:
            raise ValueError('EXTRACT_MAX_FACT_UNITS 必须为 1 到 5000 的整数')
        if type(self.extract_auto_fact_units) is not bool:
            raise ValueError('EXTRACT_AUTO_FACT_UNITS 必须为 true/false')
        object.__setattr__(self, "data_dir", Path(self.data_dir))
        object.__setattr__(self, "export_dir",
                           Path(self.export_dir) if self.export_dir else None)
        if min(self.fact_shared_char_budget, self.fact_detail_char_budget, self.fact_prior_char_budget) <= 0:
            raise ValueError("事实资料字符预算必须为正数")
        if self.fact_prior_char_budget < 100:
            raise ValueError("前章结构化上下文字符预算至少为100")
        object.__setattr__(self, "v8_template_docx",
                           Path(self.v8_template_docx) if self.v8_template_docx else None)
        object.__setattr__(self, "v8_risk_template_docx",
                           Path(self.v8_risk_template_docx) if self.v8_risk_template_docx else None)
        object.__setattr__(self, "v8_compilation_notes_template_docx",
                           Path(self.v8_compilation_notes_template_docx)
                           if self.v8_compilation_notes_template_docx else None)
        object.__setattr__(self, "v8_resource_survey_template_docx",
                           Path(self.v8_resource_survey_template_docx)
                           if self.v8_resource_survey_template_docx else None)

    @property
    def weknora_configured(self) -> bool:
        return bool(self.weknora_api_key.strip() and self.weknora_agent_id.strip())

    def agent_id_for_document(self, document_type: str = 'emergency_plan') -> str:
        from app.document_types import get_spec
        return getattr(self, get_spec(document_type).agent_field).strip()

    def knowledge_base_groups_for_stage(self, stage_number: int) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """返回（案例库, 法律法规标准库）两组检索来源。

        阶段号 1 的知识库组同时使用案例库和法律法规标准库：案例库沿用原文档写法，
        法规库只用于法律、法规、规章和标准的引用。两组分开检索，避免案例库命中挤占
        法规结果。各报告类型通过 ``DocumentTypeSpec.kb_stage_alias`` 指定哪些章节
        使用该组（应急预案第1章、风险评估第2章、编制说明第6节/阶段7）。
        """
        if stage_number == 1 and self.weknora_chapter1_knowledge_base_ids:
            legal = tuple(dict.fromkeys(self.weknora_chapter1_knowledge_base_ids))
            case = tuple(kb for kb in self.weknora_knowledge_base_ids if kb not in legal)
            return case, legal
        return self.weknora_knowledge_base_ids, ()

    def knowledge_base_ids_for_stage(self, stage_number: int) -> tuple[str, ...]:
        """该阶段 agent-chat / 正文写作可用的全部知识库（第一章为两库并集）。"""
        case, legal = self.knowledge_base_groups_for_stage(stage_number)
        return tuple(dict.fromkeys((*case, *legal)))

    @classmethod
    def from_env(cls):
        return cls(data_dir=Path(os.getenv("DATA_DIR", "data")),
                   export_dir=(os.getenv("EXPORT_DIR", "").strip() or None),
                   max_upload_bytes=int(os.getenv("MAX_UPLOAD_MB", "50")) * 1024 * 1024,
                   max_batch_upload_bytes=int(os.getenv("MAX_BATCH_UPLOAD_MB", "100")) * 1024 * 1024,
                   extract_max_fact_units=int(os.getenv("EXTRACT_MAX_FACT_UNITS", "1000")),
                   extract_auto_fact_units=os.getenv('EXTRACT_AUTO_FACT_UNITS', '1').strip().lower()
                   not in ('0', 'false', 'no', ''),
                   weknora_base_url=os.getenv("WEKNORA_BASE_URL", cls.weknora_base_url),
                   weknora_api_key=os.getenv("WEKNORA_API_KEY", ""),
                   weknora_agent_id=os.getenv("WEKNORA_AGENT_ID", ""),
                   weknora_risk_assessment_agent_id=os.getenv("WEKNORA_RISK_ASSESSMENT_AGENT_ID", ""),
                   weknora_compilation_notes_agent_id=os.getenv("WEKNORA_COMPILATION_NOTES_AGENT_ID", ""),
                   weknora_resource_survey_agent_id=os.getenv("WEKNORA_RESOURCE_SURVEY_AGENT_ID", ""),
                   weknora_knowledge_base_ids=tuple(x.strip() for x in os.getenv("WEKNORA_KB_IDS", "").split(",") if x.strip()),
                   weknora_chapter1_knowledge_base_ids=tuple(
                       x.strip() for x in os.getenv("WEKNORA_CHAPTER1_KB_IDS", "").split(",") if x.strip()),
                   legal_kb_version=os.getenv("LEGAL_KB_VERSION", "").strip(),
                   weknora_timeout=float(os.getenv("WEKNORA_TIMEOUT", "300")),
                   fact_shared_char_budget=int(os.getenv("FACT_SHARED_CHAR_BUDGET", "8000")),
                   fact_detail_char_budget=int(os.getenv("FACT_DETAIL_CHAR_BUDGET", "24000")),
                   fact_prior_char_budget=int(os.getenv("FACT_PRIOR_CHAR_BUDGET", "4000")),
                   chapter3_query_char_budget=int(os.getenv('CHAPTER3_QUERY_CHAR_BUDGET', '60000')),
                   demand_max_supplement_units=int(os.getenv('DEMAND_MAX_SUPPLEMENT_UNITS', '20')),
                   reuse_enabled=os.getenv('REUSE_ENABLED', '1').strip().lower() not in ('0', 'false', 'no', ''),
                   reuse_max_items=int(os.getenv('REUSE_MAX_ITEMS', '80')),
                   reuse_min_confidence=os.getenv('REUSE_MIN_CONFIDENCE', 'medium').strip().lower(),
                   reuse_placement_ai=os.getenv('REUSE_PLACEMENT_AI', '1').strip().lower() not in ('0', 'false', 'no', ''),
                   reuse_overrides_path=(os.getenv('REUSE_OVERRIDES_PATH', '').strip() or None),
                   regional_profile_enabled=os.getenv('REGIONAL_PROFILE_ENABLED', '1').strip().lower() not in ('0', 'false', 'no', ''),
                   figures_enabled=os.getenv('FIGURES_ENABLED', '0').strip().lower() not in ('0', 'false', 'no', ''),
                   figures_width_cm=float(os.getenv('FIGURES_WIDTH_CM', '16.0')),
                   figures_max_height_cm=float(os.getenv('FIGURES_MAX_HEIGHT_CM', '23.0')),
                   figures_max_calls=int(os.getenv('FIGURES_MAX_CALLS', '20')),
                   weknora_figure_agent_id=os.getenv('WEKNORA_FIGURE_AGENT_ID', '').strip(),
                   ai_review_model=os.getenv('AI_REVIEW_MODEL', '').strip(),
                   ai_review_timeout=float(os.getenv('AI_REVIEW_TIMEOUT_SECONDS', '180')),
                   ai_review_max_chunk_chars=int(os.getenv('AI_REVIEW_MAX_CHUNK_CHARS', '30000')),
                   ai_review_facts_char_budget=int(os.getenv('AI_REVIEW_FACTS_CHAR_BUDGET', '16000')),
                   ai_review_requirements_char_budget=int(
                       os.getenv('AI_REVIEW_REQUIREMENTS_CHAR_BUDGET', '6000')),
                   ai_review_workers=int(os.getenv('AI_REVIEW_WORKERS', '3')),
                   v8_template_docx=(os.getenv("V8_TEMPLATE_DOCX", "").strip() or None),
                   v8_risk_template_docx=(os.getenv("V8_RISK_TEMPLATE_DOCX", "templates/v8-risk-template.docx").strip() or None),
                   v8_compilation_notes_template_docx=(
                       os.getenv("V8_COMPILATION_NOTES_TEMPLATE_DOCX",
                                 "templates/v8-compilation-notes-template.docx").strip() or None),
                   v8_resource_survey_template_docx=(
                       os.getenv("V8_RESOURCE_SURVEY_TEMPLATE_DOCX",
                                 "templates/v8-resource-survey-template.docx").strip() or None))
