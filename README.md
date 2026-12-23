# 环境应急预案编制文件生成后端

面向企业突发环境事件应急预案及配套文件的生成后端服务。输入企业资料后，系统完成资料提取、阶段化内容生成、确定性校验、图表规划与 Word 导出，支持四类报告使用同一企业任务。

## 支持的文档类型

| `document_type` | 文档 | 结构 |
|---|---|---|
| `emergency_plan` | 环境应急预案 | 13 个阶段 |
| `risk_assessment` | 环境风险评估报告 | 7 个阶段 |
| `compilation_notes` | 环境应急预案编制说明 | 6 节（固定表 1～表 6） |
| `resource_survey` | 环境应急资源调查报告 | 7 个阶段（6 节 + 无编号附件） |

## 主要能力

- **企业资料提取**：上传资料解析为结构化企业事实（企业基本信息、风险物质、应急资源、应急人员等），供四类报告共用。
- **文档类型注册与阶段编排**：报告差异集中在 `services/api/app/document_types.py` 与 `generation/profiles/`，统一由 orchestrator 调度；支持续跑、单章重写、AI 审核与质量报告。
- **法规库版本约束**：编制依据与引用法规从 WeKnora 法规库目录对齐与校验，目录外引用退回重写；法规库源文件见 `legal-library/`。
- **图表规划与自动出图**：位置图、周边受体图、风险源/物资分布图、雨污分流图、疏散与救援路线图、应急指挥体系图等，支持平面图落点（OCR + 模型识别 + 证据校验，自动结果标记为待人工复核）。
- **联络表复用**：属地应急联络清单在预案、风险评估、资源调查报告间复用，固定补齐 110/119/120 并按号码去重。
- **水平与完整性校验**：HJ 941 评分项完整性、风险等级一致性、报告专属约束、空表清洗、表号同步、Markdown 引用校验。
- **Word 导出**：四套独立 `.docx` 模板，支持目录域更新、页码、表格样式与 LaTeX→OMML 公式。
- **运行监视与用量统计**：`stage-times.jsonl`、`usage-summary.json` 记录各阶段耗时与 token 用量。

## 技术栈

- Python 3.12、FastAPI、Uvicorn
- WeKnora 智能体与知识库（写作、法规检索、案例检索）
- DeepSeek 兼容接口（事实提取、补全、审核、图件识别）
- python-docx / Word COM（Windows 目录更新）
- RapidOCR、LibreOffice、Tesseract（可选，用于 OCR 与格式转换）

## 目录结构

```text
.
├── services/api/
│   ├── app/
│   │   ├── document_types.py          # 四类文档注册表
│   │   ├── enterprise_facts/          # 企业资料提取与事实
│   │   ├── generation/                # 阶段编排、检索、校验、各报告 profile
│   │   │   ├── requirements/                  # 应急预案需求与目录
│   │   │   ├── risk_assessment_requirements/  # 风险评估需求与目录
│   │   │   ├── compilation_notes_requirements/# 编制说明需求与目录
│   │   │   └── resource_survey_requirements/  # 资源调查报告需求与目录
│   │   ├── calculations/              # Q 值、M/E 评分、风险分级
│   │   ├── exports/                   # Word 导出、目录、空表清洗
│   │   ├── figures/                   # 图件规划、地图、平面图落点
│   │   └── standard_blocks/           # HJ 941 第七章标准块
│   └── tests/                         # 离线回归测试
├── templates/                         # 四套 Word 样稿
├── legal-library/                     # 法规库源文件与按章上传包
├── examples/                          # 四类生成请求示例
├── scripts/                           # 辅助脚本（含交付打包）
├── docs/                              # 增量变更与方案文档
├── run_extract.py                     # 资料提取脚本
├── Dockerfile / compose.yaml          # 容器部署
├── requirements*.txt                  # 依赖清单
├── .env.example                       # 配置样例
└── 交接说明.md                         # 部署、运维与验收说明
```

## 快速开始

### Docker

```powershell
Copy-Item .env.example .env
# 编辑 .env，配置 WeKnora、DeepSeek 等
docker compose up -d --build
```

接口文档：`http://127.0.0.1:8001/docs`，健康检查：`http://127.0.0.1:8001/health`。

### 本地运行

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env
$env:PYTHONPATH = "$PWD/services/api"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

### 主要配置

| 配置 | 说明 |
|---|---|
| `WEKNORA_BASE_URL`、`WEKNORA_API_KEY` | WeKnora 地址与凭证 |
| `WEKNORA_AGENT_ID` | 应急预案智能体 |
| `WEKNORA_RISK_ASSESSMENT_AGENT_ID` | 风险评估智能体 |
| `WEKNORA_COMPILATION_NOTES_AGENT_ID` | 编制说明智能体 |
| `WEKNORA_RESOURCE_SURVEY_AGENT_ID` | 环境应急资源调查报告智能体 |
| `WEKNORA_KB_IDS` | 案例知识库 ID |
| `WEKNORA_CHAPTER1_KB_IDS`、`LEGAL_KB_VERSION` | 法规库与版本标识 |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`CHAT_MODEL` | 模型接口 |
| `V8_*_TEMPLATE_DOCX` | 四类 Word 样稿路径 |

完整配置见 `.env.example`。外部智能体、知识库与模型服务需自行准备；法规库上传说明见 `legal-library/README.md`。

## 使用流程

1. 上传资料并提取企业事实：

```powershell
curl.exe -X POST http://127.0.0.1:8001/enterprise-facts/extract -F "company_name=示例企业" -F "files=@C:/资料/企业资料.docx"
# 或
python run_extract.py --doc-dir "C:/资料" --company "示例企业" --model
```

2. 用返回的 `task_id` 替换 `examples/` 中请求示例的 `facts_task_id`，发起生成：

```powershell
curl.exe --max-time 7200 -X POST http://127.0.0.1:8001/plans/generate -H "Content-Type: application/json" --data-binary "@examples/generate-request.json" -o emergency-result.json
```

四类请求示例分别为 `generate-request.json`、`risk-assessment-request.json`、`compilation-notes-request.json`、`resource-survey-request.json`。也可使用 CLI：

```powershell
$env:PYTHONPATH = "$PWD/services/api"
python -m app.generation.cli generate --document-type emergency_plan --facts-task-id TASK_ID --company-name "示例企业" --stage all
```

3. 通过 `run_id` 查看记录、质量报告与下载 Word：`GET /plans/{run_id}`、`/quality-report`、`/material-gaps`、`/requirement-matrix`、`/document`。

## 测试

```powershell
$env:PYTHONPATH = "$PWD/services/api"
python -m unittest discover -s services/api/tests
```

离线回归不依赖外部服务；真实生成需连通 WeKnora 与模型接口。

## 相关文档

- [交接说明.md](交接说明.md)：部署、配置、运维与验收细节
- [docs/](docs/)：历次增量变更说明与资源调查报告接入方案
- `services/api/app/generation/*_requirements/README.md`：各报告需求与阶段说明
- [legal-library/README.md](legal-library/README.md)：法规库上传与版本管理

## 说明

- 生成结果为人工审核草稿（`can_finalize=false`），须经业务复核后使用。
- 仓库不包含 `.env`、企业资料数据、运行时缓存、日志及历史生成产物。
- 自动生成的图件与标注标记为 `needs_review`，须人工复核后使用。
