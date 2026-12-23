# 应急预案、风险评估、编制说明与环境应急资源调查报告脚本交付包

交付日期：2026-12-04（香港时间）；2026-12-11 按最新源码重新打包（含法规库版本约束、第四章引用约束、第七章标准块、联络表复用与历史案例）；2026-12-18 补入环境应急预案编制说明（`document_type=compilation_notes`）；2026-12-22 补入环境应急资源调查报告（`document_type=resource_survey`）。本包供独立后端部署与二次开发。

## 交付内容

- `services/api/app/`：企业资料提取、风险计算、应急预案、风险评估、编制说明与环境应急资源调查报告生成、续跑、单章重写、AI 审核、图表复用、Word 导出等后端代码。
- `services/api/tests/`：当前离线回归测试。
- `services/api/app/generation/requirements/`：应急预案 13 阶段需求与目录。
- `services/api/app/generation/risk_assessment_requirements/`：风险评估 7 阶段需求与目录。
- `services/api/app/generation/compilation_notes_requirements/`：编制说明 6 节需求与目录。
- `services/api/app/generation/resource_survey_requirements/`：环境应急资源调查报告 7 阶段需求与目录。
- `templates/`：应急预案、风险评估、编制说明和环境应急资源调查报告四套独立 Word 模板。
- `run_extract.py`：资料提取脚本；`examples/`：四类生成请求示例。
- `requirements.in`、`requirements.lock`、`requirements-browser.txt`：依赖清单。
- `.env.example`、`Dockerfile`、`compose.yaml`：配置样例和独立后端部署入口。
- `MANIFEST.json`、`verification.json`、`test-results.txt`：文件哈希、验证范围和本次测试原始记录。

不含前端、真实 `.env`、密钥、企业原件、数据库、历史生成结果、地图缓存、MSDS 资料库和外部 WeKnora 服务。业务源码与模板直接复制自本次工作区；交付 README、交接说明、独立后端 Compose 和验证记录重新生成，`.env.example` 去掉前端配置段。

## 环境与配置

推荐 Python 3.12；Docker 使用项目已有的 Python 3.12 镜像定义。须另行准备 WeKnora、四个智能体（应急预案、风险评估、编制说明、环境应急资源调查报告）及知识库，知识库内容与智能体指令不在本包中。

复制 `.env.example` 为 `.env`，至少配置：

| 配置 | 用途 |
|---|---|
| `WEKNORA_BASE_URL`、`WEKNORA_API_KEY` | WeKnora 地址与凭证 |
| `WEKNORA_AGENT_ID` | 应急预案智能体 |
| `WEKNORA_RISK_ASSESSMENT_AGENT_ID` | 风险评估智能体，不能用预案智能体代替 |
| `WEKNORA_COMPILATION_NOTES_AGENT_ID` | 编制说明智能体，不能用预案或风险评估智能体代替 |
| `WEKNORA_RESOURCE_SURVEY_AGENT_ID` | 环境应急资源调查报告智能体，不能用预案、风险评估或编制说明智能体代替 |
| `WEKNORA_KB_IDS` | 案例知识库 ID，逗号分隔 |
| `WEKNORA_CHAPTER1_KB_IDS`、`LEGAL_KB_VERSION` | 法规库与版本标识；应急预案第 1 章、风险评估第 2 章、编制说明第 1/6 节、环境应急资源调查报告第 1 节共用。法规库换文档后必须提升版本号，否则旧编制依据/法规库全量目录仍会复用 |
| `V8_COMPILATION_NOTES_TEMPLATE_DOCX` | 编制说明 Word 样稿路径，默认 `templates/v8-compilation-notes-template.docx`，与预案、风险评估样稿分开 |
| `V8_RESOURCE_SURVEY_TEMPLATE_DOCX` | 环境应急资源调查报告 Word 样稿路径，默认 `templates/v8-resource-survey-template.docx`，与预案、风险评估、编制说明样稿分开 |
| `WEKNORA_LONG_QUERY_CHARS` | 长章节 query 超过该字符数时只走向量检索、跳过 BM25；默认 50000，0 关闭 |
| `DEEPSEEK_API_KEY`、`DEEPSEEK_BASE_URL`、`CHAT_MODEL` | 模型提取、补全与审核使用的兼容接口 |

法规库源文件和按章节拆分的上传包见 `legal-library/`。上传 `01～10`，不要上传 `99-已废止-禁止引用-不要上传.md`；上传后提升 `LEGAL_KB_VERSION` 并重启后端。

地图及周边受体功能按需配置 `TIANDITU_TK`、`FENGTU_AK`。离线属地联络清单放 `data/external-contacts/`；MSDS 自备资料放 `data/reference/msds/`。这两个目录随包提供说明文件，但不含资料正文。

位置类地图要让厂区自动叠加红框和企业名称，在该任务运行目录 `plans/<run_id>/` 放 `site-boundaries.geojson`（或 `map-polygons.json`），也可用 `MAP_FIGURE_POLYGONS` 指定文件；支持格式见 `services/api/app/figures/mapfig/boundaries.py`。

风险源分布图、应急物资分布图、雨污分流管网图、事故废水收集和导流图、应急疏散路线图、应急救援路线图由平面图落点模块（`services/api/app/figures/planpoint/`，从独立 PoC v0.3.0 移植）在厂区平面底图上自动叠加标记。底图按优先级查找：`PLANPOINT_BASE_IMAGE` → 运行目录 `plan-base.*`/`planpoint-base.*`/`平面底图.*`/`厂区平面图.*` → `figures/source-catalog.json` 或企业资料中语义为“厂区平面布置图”的来源图；找到后复制到 `figures/planpoint/base.<ext>`，流程为 RapidOCR 识读文字 → deepseek-flash 两遍开放发现 → 证据绑定/图例与文字避让/同类合并 → 渲染爆炸标或五角星；雨污分流管网图（图题含“雨污分流/雨污管网/雨污路线/雨污管线”）额外输出带流向箭头的管线（雨水蓝实线、污水红实线、事故废水橙虚线）和设施符号（切换阀、排口、雨水槽/沟、池体、检查井），并自动绘制名称标签与图例；应急疏散路线图（图题含“应急疏散/疏散路线/疏散图/逃生路线/避险路线”）输出带方向箭头的疏散路线（主路线绿实线、备用路线蓝虚线）和集合点、出口、警戒范围、风向标符号，底图未画疏散线时可按房间/门窗/通道/厂区大门推断并标 `rule` 依据，两遍方向不一致标待复核，同样需要人工复核；应急救援路线图（图题含“应急救援路线/救援路线/救援通道/进厂路线/应急车辆路线/消防车通道”）输出带方向箭头的进厂路线（主路线红实线、备用路线橙虚线）和厂区入口、引导点、救援集结点、应急指挥点、医疗救护点、警戒范围符号，方向由厂外/入口到厂内终点，厂外道路不在底图内时以入口为起点并在依据/路线名中注明外部来向；事故废水收集和导流图（图题含“事故废水收集/事故废水导流/事故水收集/收集和导流”等）输出橙色虚线带流向箭头的导流路径（由泄漏区/围堰内流向事故池）和事故池、围堰、导流沟、切断阀、排口符号，围堰用填斜线梯形表示。图件状态为 `needs_review`，所有自动落点均须人工复核；缺少底图、模型不可用、底图无管线证据时自动降级为占位并写出缺口，不阻断整篇规划。相关开关见 `.env.example` 的 `PLANPOINT_*`。

厂界文件也可由影像提取候选生成：`services/api/app/figures/mapfig/extraction.py` 提供“天地图影像 + 可插拔分割模型”的骨架，内置开源 `geobase/dinov3s-buildings` 预设（256 窗口滑窗、ImageNet 归一化、阈值 0.4371）。先运行 `python scripts/download_extract_model.py` 下载并校验模型（约 220 MB），再设置 `MAP_EXTRACT_ENABLED=1`、`MAP_EXTRACT_PROVIDER=dinov3-buildings` 和 `MAP_EXTRACT_MODEL`。规划位置图时用运行目录里的企业中心坐标自动提取建筑候选：只把**包含中心点**的那块写入 `site-boundaries.geojson` 作为临时厂界并带企业名；其余候选写入 `building-candidates.geojson` 作为橙色背景标注，名称优先取 `building-labels.json`，其次取 `receptor-lookup.json` 里的周边企业 POI。已有厂界文件不会被覆盖；临时厂界和候选都须人工审定后才能作为厂界使用。位置图默认按中心厂界自适应画布：厂界长边约占画面宽度的 1/6，`MAP_FIGURE_SIZE` 只作上限；`MAP_FIGURE_FIT_SITE=0` 可关闭，`MAP_FIGURE_SITE_MARGIN`、`MAP_FIGURE_SITE_MIN_PX` 调整取景。候选名称可人工补标：在运行目录放 `building-labels.json`（`{"datum": "wgs84", "points": [{"name": "××公司", "lng": ..., "lat": ...}]}`），点落在候选多边形内即采用该名称，否则取 50 m 内最近点。

## Docker 启动

在解压后的包根目录执行：

```powershell
Copy-Item .env.example .env
# 编辑 .env；容器访问宿主 WeKnora 可用 http://host.docker.internal:8080/api/v1
docker compose up -d --build
```

建筑提取模型通过只读卷挂载进容器：在 `.env` 设置宿主机目录 `MAP_MODEL_HOST_DIR=D:/work/model`，容器内固定为 `/models/dinov3-buildings/model.onnx`（可用 `MAP_EXTRACT_MODEL_DOCKER` 覆盖）。模型不打包进镜像。

接口文档：`http://127.0.0.1:8001/docs`；健康检查：`http://127.0.0.1:8001/health`。可通过 `API_PORT` 改宿主端口。此 Compose 仅构建后端，不依赖前端目录。首次构建需要联网下载基础镜像、系统软件及 Python 依赖。

生成数据保存至命名卷 `plan-data`。`docker compose down` 保留数据，`docker compose down -v` 删除数据卷。备份时保留完整数据目录、代码、模板和配置；SQLite 应停服备份或使用数据库备份接口。

## Windows 本地启动

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
Copy-Item .env.example .env
# 编辑 .env
$env:PYTHONPATH = "$PWD/services/api"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

DOC 转换需 LibreOffice；扫描 PDF OCR 需 Tesseract 和 chi_sim、eng 语言包；DOCX 图片 OCR 用 RapidOCR。图件需要中文字体。Dockerfile 已声明这些常用系统依赖。DWG 按实际需要另配转换工具。可选浏览器检索需安装 `requirements-browser.txt` 和 Playwright Chromium，或指定本机浏览器。

Word 自动更新目录需要 Windows、Microsoft Word 与可用 COM。Linux Docker 会跳过 Word COM 更新，此时导出文档会写入 `w:updateFields`，接收方用 Word 打开时自动刷新目录和页码（风险评估、编制说明、环境应急资源调查报告样稿缓存的旧目录不会再被当作成品页码）；交付前仍应复核目录。MSDS 原表转换的部分流程同样需要 Word COM。

## 资料提取及生成

先上传资料获取真实 `task_id`：

```powershell
curl.exe -X POST http://127.0.0.1:8001/enterprise-facts/extract -F "company_name=示例企业" -F "files=@C:/资料/企业资料.docx"
```

也可直接运行提取脚本（明确传入企业名称与资料目录；其源码仍保留原开发环境的默认企业名）：

```powershell
.\.venv\Scripts\python.exe run_extract.py --doc-dir "C:/资料" --company "示例企业" --model
```

`--model` 会调用已配置的模型服务。提取完成后，将示例 JSON 的 `facts_task_id` 替换为返回的 `task_id`，并填写实际企业名称、标题。四类报告可使用同一个企业任务。

```powershell
curl.exe --max-time 7200 -X POST http://127.0.0.1:8001/plans/generate -H "Content-Type: application/json" --data-binary "@examples/generate-request.json" -o emergency-result.json
curl.exe --max-time 7200 -X POST http://127.0.0.1:8001/plans/generate -H "Content-Type: application/json" --data-binary "@examples/risk-assessment-request.json" -o risk-result.json
curl.exe --max-time 7200 -X POST http://127.0.0.1:8001/plans/generate -H "Content-Type: application/json" --data-binary "@examples/compilation-notes-request.json" -o compilation-notes-result.json
curl.exe --max-time 7200 -X POST http://127.0.0.1:8001/plans/generate -H "Content-Type: application/json" --data-binary "@examples/resource-survey-request.json" -o resource-survey-result.json
```

生成是同步长请求，请为部署代理配置足够超时。应急预案默认 13 阶段；风险评估请求须带 `document_type=risk_assessment`，共 7 阶段；编制说明请求须带 `document_type=compilation_notes`，共 6 阶段（表号按需求固定为表 1～表 6，不按章节重排）；环境应急资源调查报告请求须带 `document_type=resource_survey`，共 7 阶段（阶段 01～06 为第 1～6 节，阶段 07 为无编号附件「附件 应急物资维护更新管理制度」；表号按小节重排为表 4.3-1、表 4.4-1、表 4.4-2、表 5.1-1、表 5.2-1；表 5.2-1 复用与预案表 8.1-2、风险评估联络表同一张生成的联络表，默认开启外部联络联网补查）。CLI 同样支持四种类型：

```powershell
$env:PYTHONPATH = "$PWD/services/api"
.\.venv\Scripts\python.exe -m app.generation.cli generate --document-type emergency_plan --facts-task-id TASK_ID --company-name "示例企业" --stage all
.\.venv\Scripts\python.exe -m app.generation.cli generate --document-type risk_assessment --facts-task-id TASK_ID --company-name "示例企业" --stage all
.\.venv\Scripts\python.exe -m app.generation.cli generate --document-type compilation_notes --facts-task-id TASK_ID --company-name "示例企业" --stage all
.\.venv\Scripts\python.exe -m app.generation.cli generate --document-type resource_survey --facts-task-id TASK_ID --company-name "示例企业" --stage all
```

阶段列表可分别通过 `GET /plans/stages?document_type=risk_assessment`、`GET /plans/stages?document_type=compilation_notes`、`GET /plans/stages?document_type=resource_survey` 查询。

用实际任务 ID 替换 `TASK_ID`。详细参数见 `python -m app.generation.cli --help` 和各子命令 `--help`。

从生成响应取 `run_id`，通过 `GET /plans/{run_id}` 查看记录，`GET /plans/{run_id}/quality-report`、`/material-gaps`、`/requirement-matrix` 查看核查结果，`GET /plans/{run_id}/document` 下载 Word。保存 HTTP 响应文件；API 不自动落盘最终 docx。`partial` 状态导出须 `allow_partial=true`，全失败不能导出。生成产物是人工审核草稿，`can_finalize=false`。

续跑使用 CLI `generate --resume RUN_ID`；单章重写接口为 `POST /plans/{run_id}/chapters/{chapter_index}/regenerate`。完整字段以服务 `/docs` 为准。

## 接收验证与限制

1. 核对外层 ZIP 的 SHA-256；包内 `MANIFEST.json` 列出除自身外全部交付文件的大小与 SHA-256。
2. 安装依赖、填配置，检查 `/health` 与 `/docs`；健康状态不等于外部模型和 WeKnora 已连通。
3. 用同一企业任务分别生成四类报告，核对基本情况、编制依据、风险物质 Q 值与分级、图表落点以及 Word 目录页码；编制说明另核对表 1～表 6、图 1 编制程序图及企业资料记载的编制过程记录；环境应急资源调查报告另核对 7 个阶段标题、图 4.2-1 应急指挥体系图、表 4.3-1/4.4-1/4.4-2/5.1-1/5.2-1、附件标题无编号，以及与同任务预案/风险评估的物资、指挥部成员和联络表一致。
4. 在包根目录设置 `PYTHONPATH=services/api` 后执行 `python -m unittest discover -s services/api/tests`。

本次实际验证结果与边界见 `verification.json` 和 `test-results.txt`。未执行新机器依赖安装、Docker 镜像构建、真实外部服务端到端生成或真实 Word COM 排版验收。锁文件按原项目交付，不能据本次离线回归视为全新环境安装验证。

后端接口沿用项目现有机制，仅绑定本机端口；远程部署由接收方配置访问控制。

## 2026-12-08 通用化改造

本次在保持现有应急预案/风险评估行为不变的前提下，把“报告类型差异”收进配置和独立模块：

- `services/api/app/document_types.py`：文档类型注册表。阶段表、需求目录、catalog、智能体、Word 模板、材料集合、复用表归属、请求校验开关都在这里声明。
- `services/api/app/generation/profiles/`：报告专属提示词、章节校验和落盘逻辑；`orchestrator.py` 不再按 `document_type` 分支。
- `services/api/app/generation/shared_artifacts.py`：编制依据、企业基本情况表按任务级共用产物处理，谁先跑谁生产、后跑复用，不再按报告类型和先后手分支。
- 新增回归：`tests/test_document_types.py`（含假类型 `demo_report` 全流程干跑）、`tests/test_report_profiles.py`、`tests/test_shared_artifacts.py`。
- 新增第三种同构报告时，只需：注册表加一条 + 需求目录/catalog + Word 模板 + `.env` 智能体 + 可选 profile + 前端选项。

## 2026-12-08 与本地能力的合并

本次工作区已把上面的通用化改造与本地保留能力合并：

- 保留 Word 公式（LaTeX→OMML）导出：`exports/omml.py` 及 `docx.py`、`v8.py` 的公式处理。
- 保留 HJ 941 表2/表6 评分项完整性校验与"评分表自称完整但缺项"拦截：`calculations/hj941/scoring.py`、`engine.py`、`risk_grading.py`、`generation/risk_contract.py`。
- 保留风险章计算台账在预算不足时的压缩/省略降级：`generation/materials.py`。
- 保留按章预算隔离（单章超限只阻塞该章）与 WeKnora 客户端的代理隔离和退避重试。
- 新增回归采用重构后的预期：`test_map_figure` 使用 `model` 参数，`test_risk_grade_fallback`、`test_risk_receptor_e` 使用完整评分项夹具。

合并后全量 634 个测试全部通过（`PYTHONPATH=services/api python -m unittest discover -s services/api/tests`）。详见 `test-results.txt`。

## 2026-12-08 联络表复用与历史案例

本次把交付包中「联络表复用-含110-119-120」与「历史案例」两项增量并入本工作区：

- `services/api/app/generation/contact_table.py`：属地应急联络清单冻结为程序生成的复用表，应急预案 8.1 与风险评估 3.7 共用；上传资料已有 verbatim 联络表时优先复用；生成表固定补齐 110/119/120 并按号码去重。
- `services/api/app/generation/historical_cases.py`：风险评估第 4 章用 DeepSeek 联网检索同类企业历史事件，默认 1-2 条、近 10 年；案例来源必须匹配本次搜索 citations；任务级缓存；无结果时继续生成且正文不写“资料不足”。
- `document_types.py` 注册表新增 `contact_roster_stages` / `web_case_stages`；请求新增 `supplement_historical_cases`（风险评估含第 4 章时默认开启）。CLI 增加 `--supplement-historical-cases/--no-supplement-historical-cases`。
- 新增回归：`services/api/tests/test_contact_table.py`、`services/api/tests/test_historical_cases.py`。

## 2026-12-08 第七章通用标准表引用

新增 `services/api/app/standard_blocks/`：十个标准块（HJ 941 第七章九块 + 第四章事故水公式 B-G3）、章节 manifest、校对记录、独立 ID token 解析与插表。基础/V8 导出、API/CLI 与风险合同已接入；企业 Q 内容表与标准表共用编号，公式/分档不占表号。矩阵支持两行重复表头。详见该目录 README 和 `docs/chapter7-execution.md`。

本批次企业列仅定义 `fill_map` 和缺项策略，未实际填充时显示“未评价/blocked”，M 只能待补充；完整 Q≥1 企业结果的事实填充仍待接入。Q0、Q≥1、缺 fill 三套夹具覆盖合同、编号及安全待补导出。两版预览在 `docs/standard-blocks/`。当前保存的真实任务均全章节失败，尚未完成在线真实任务烟测。

## 2026-12-09 正文法律法规版本约束

- `services/api/app/generation/legal_catalog.py`：通过 WeKnora 法规库的 `GET /knowledge-bases/:id/knowledge` 与 `GET /chunks/:knowledge_id` 读取全部文档与分块，解析名称/编号/年份并缓存到 `data/legal-catalog/<key>.json`；缓存 key 含法规库 ID 与 `LEGAL_KB_VERSION`。
- 正文白名单改为法规库**全量目录**，按企业省份过滤；1.2/2.2 编制依据清单仍按原逻辑生成，只是展示子集。
- 旧标准编号（如 `GB 3095-2012`）按目录自动对齐为 `GB 3095—2026`；目录外名称在 `resolve_citations` 中退回重写；二次仍不合格按草稿保留，并在质量报告 `legal_catalog_issues` 中列明。
- 全篇组装和 Word 导出前各再对齐一次，覆盖续跑、单章重写和旧运行重新导出；对齐记录写入 `legal-version-report.json` / `legal-version-export-report.json` 及质量报告 `legal_version_fixes`。
- 法规命中上限 30000 字符（案例仍 3500 字符）。
- 法规库源文件与拆分上传包见 `legal-library/`：`legal-library-2026-12.md` 为主文件，`split-20261209/` 为上传包；上传 `01～10`（07～10 按需），`11-行业适用提示.md` 可不上传，`99-已废止-禁止引用-不要上传.md` 绝对不要上传。上传后提升 `LEGAL_KB_VERSION` 并重启后端。
- 新增回归：`services/api/tests/test_legal_catalog.py`、`services/api/tests/test_legal_versions.py`；更新 `test_legal_basis.py`、`test_retrieval_legal.py`。

## 2026-12-09 第四章引用约束

- 风险评估第 4 章正文只能引用本章检索结果中的 `KB04-*`；第三章及前序章节的工艺、物料、受体等事实使用 `[EF-...]` 或直接叙述，不得写入 `KB03-*` 等跨章编号。
- 规则写入 `risk_assessment_requirements/阶段04_第四章突发环境事件及其后果分析_需求文档.md` 的「引用规则」，并在 `profiles/risk_assessment.py` 的通用报告规则中注入提示。
- `resolve_citations` 仍作硬性兜底：正文出现无法对应当前章节检索结果的 KB 编号时直接报错。
- `orchestrator.py` 的瞬态错误列表增加 `unexpected EOF` / `unexpected end of stream`，agent 流中断时最多重试 3 次。
- 新增回归：`services/api/tests/test_risk_chapter4_guard.py`。

## 2026-12-14 长查询保护

- `services/api/app/generation/weknora_client.py`：`agent-chat` 请求体改由 `_agent_chat_body()` 构造；query 超过 `WEKNORA_LONG_QUERY_CHARS`（默认 50000 字符）时加 `disable_keywords_match: true`，WeKnora 只走向量检索、跳过 BM25 中文关键词匹配，完整提示词仍交给模型；设为 0 关闭保护。
- 背景：第 11–13 章提示词约 26 万字符，BM25 检索耗时 6 分钟以上，触发后端 300 秒超时。
- 新增回归：`services/api/tests/test_weknora_query_guard.py`（4 项）。
- 注意：仅缓解 BM25 检索耗时；若向量嵌入仍慢，需要拆分检索 query 与写作提示词。

## 2026-12-15 导出空表清洗与表号同步

- `services/api/app/exports/cleanup.py`：新增空表清洗。识别仅有表头、数据行全空或全为占位符（`— - /` 等，以及审核痕迹清洗后只剩 `—`）的表格，连同紧邻上方的表题一并删除；Markdown（`strip_empty_tables`）与 Word（`clean_docx`）两层均生效。
- 正文引用同步：被删空表的表号引用改写为“相关资料”；受影响编号域内的剩余表按出现顺序重排，表题与正文引用同步更新；其他编号域保持原样。
- 接入位置：`generation/api.py`（`render_document`）、`generation/cli.py`（`cmd_render`）、`exports/v8.py`（`render_bytes`）、`exports/docx.py`（`export_plan`），均在表题编号/渲染前执行 Markdown 预清洗；Word 层在 `clean_docx` 删除空表后同步执行表号重排。
- 新增回归：`services/api/tests/test_export_cleanup.py`。全量离线回归 648 项通过。

## 2026-12-16 平面图落点接入图件规划

- 新增 `services/api/app/figures/planpoint/`：移植平面图落点 PoC v0.3.0 的 OCR、匹配、开放发现、证据校验、彩色线段吸附与标记渲染，移除独立 `.env` 查找与 CLI，改为复用后端环境变量和 `artifact_path` 范围校验。
- `contracts.py`：新增 `planpoint` 图型，图题含“风险源分布/风险源图”归为 `risk`，含“应急物资分布/应急物资图”归为 `materials`，优先于 `real` 判断；其余平面布置/管网/疏散路线仍归 `real`。
- `planner.py`：新增 `_plan_planpoint`，底图存在时生成 `specs/<figure_id>.json`（kind=planpoint），记录状态 `needs_review`；底图缺失、模型不可用、证据不足均降级为占位并写明原因，异常只记录类型名。
- `render.py`：`render()` 按 `kind == "planpoint"` 分派到叠加渲染器；`source_catalog.py` 不再把已自动出图的平面图落点记录标为缺少来源图；来源图存在显式绑定或唯一语义匹配时仍优先采用企业原始附图。
- 底图来源：`PLANPOINT_BASE_IMAGE`、运行目录 `plan-base.*` 等、或企业资料中语义为“厂区平面布置图”的来源图；`generation/figure_workflow.py`、`generation/service.py`、导出兜底路径在规划前暂存底图到 `figures/planpoint/`。
- 新增环境变量：`PLANPOINT_ENABLED`（默认 1）、`PLANPOINT_BASE_IMAGE`、`PLANPOINT_MODEL`（默认 `CHAT_MODEL`）、`PLANPOINT_PASSES`（默认 2）、`PLANPOINT_MAX_EDGE`、`PLANPOINT_TIMEOUT`。
- 新增回归：`services/api/tests/test_planpoint_figure.py`（10 项：图型分类、底图发现与暂存、离线分析/渲染、流水线出图、缺底图/模型失败降级、开关回退）；更新 `test_map_figure.py` 分类断言。全量离线回归 676 项通过。

## 2026-12-18 编制说明接入

- 新增第三种文档类型 `compilation_notes`（`app/document_types.py`）：六节「环境应急预案编制过程概述」「环境应急预案编制重点内容说明」「征求意见及采纳情况说明」「预案内部审核发现的问题及整改」「演练暴露问题及解决措施」「环境应急预案评审情况说明」；需求与 catalog 位于 `services/api/app/generation/compilation_notes_requirements/`，使用独立 Word 样稿 `templates/v8-compilation-notes-template.docx` 和独立智能体环境变量 `WEKNORA_COMPILATION_NOTES_AGENT_ID`。
- 表号按需求文档固定为表 1～表 6（`table_numbering='flat'`），生成时不做章节重排；不支持专项方向、外部联络补查和 legacy 模式，章节须按顺序生成。
- 新增来源主题 `编制过程`、`问卷调查`、`内部审核`、`评审`，仅编制说明对应阶段选取，不影响预案/风险评估原有取材与排序。
- 第 2 节风险等级：提示词与确定性校验（`profiles/compilation_notes.py`）要求等级与冻结计算台账一致或引用来源报告结论并写明报告名称；只写等级和表征，不展开 Q/M/E 计算过程。编制说明请求可通过 `risk_assessment_run_id`（UUID，仅 `document_type=compilation_notes`；CLI 对应 `--risk-assessment-run-id`）关联一次已完成的风险评估报告运行，从该运行 `preparation/07.json`（缺省回退 `03.json`）的冻结台账提取最终风险等级与表征，作为表2序号2备注的唯一来源；提取结果留档为运行目录下的 `risk-assessment-conclusion.json`，单章重写与续跑自动复用。未提供时保持原行为。
- 法规库适配：第 1 节「编制依据与程序」和第 6 节「评审依据」使用案例库 + 法律法规标准库（`kb_stage_alias={6: 1}`），法规名称须取自法规库片段并原位标注 `[KB编号]`；检索提示与校验提示按报告类型和节号区分，不再套用预案「第一章 / 1.2 编制依据」表述。
- Word 导出使用 `v8-compilation-notes` 渲染配置；请求示例见 `examples/compilation-notes-request.json`，用法见 `services/api/app/generation/compilation_notes_requirements/README.md`。
- 新增/更新回归：`test_compilation_notes_export.py`、`test_document_types.py`、`test_report_profiles.py`、`test_source_material_topics.py`、`test_retrieval_legal.py`、`test_agent_routing.py`。全量离线回归 791 项通过。

## 2026-12-20 生成监视与用量统计

- `weknora_client.py` 保留 `agent-chat` complete 事件回传的 token `usage`、`total_duration_ms` 与 `model_id`；`generate_stage` 按尝试累加 usage 与耗时，写入 `StageResult`。
- 运行目录新增 `stage-times.jsonl`：逐行记录 `run_start` / `stage_start` / `stage_finish` / `run_end`，包含每阶段开始/结束时间、耗时、状态、WeKnora token 用量与错误信息；新增 `usage-summary.json`：汇总 WeKnora 写作调用与运行目录 `model-calls.jsonl`（动态需求/定向补提等 DeepSeek 调用）的 token 用量，只统计 token 与耗时，不配置单价时不折算金额。`manifest.json` 同步增加 `stage_times`、`usage_summary`、`usage_totals` 及每阶段 `duration_s`/`usage`。
- 新增根目录 `record_stage_times.py`：与生成并行的实时监视器，自动定位最新进行中的运行或 `--run-id`，流式输出阶段开始/完成、耗时与 token，结束时打印阶段汇总表和用量统计。
- 单章重写（`regenerate.py`）与续跑（`resume.py`）的额外调用同样写入 `stage-times.jsonl` 并刷新 `usage-summary.json`。

## 2026-12-22 环境应急资源调查报告接入

- 新增第四种文档类型 `resource_survey`（`app/document_types.py`）：7 个阶段，阶段 01～06 导出标题为“1 环境应急资源调查工作的目的”～“6 应急资源调查结论”（`display_number=1..6`），阶段 07 为无编号附件「附件 应急物资维护更新管理制度」（`Stage.appendix=True`，`orchestrator.normalize_chapter_heading` 不加节号/章号）。需求与 catalog 位于 `services/api/app/generation/resource_survey_requirements/`。
- 独立 Word 样稿 `templates/v8-resource-survey-template.docx`（封面占位、TOC 目录域、章/节/小节样式 2/3/4、正文样式 1、正文页码从 1 起编）；导出渲染配置 `v8-resource-survey`（`exports/v8.py` 的 `RESOURCE_SURVEY_PROFILE`）；独立智能体环境变量 `WEKNORA_RESOURCE_SURVEY_AGENT_ID` 与样稿配置 `V8_RESOURCE_SURVEY_TEMPLATE_DOCX`（`config.py`）。
- 阶段 01「调查依据」使用案例库 + 法律法规标准库（默认 `kb_stage_for=1`），`profiles/resource_survey.py` 的 `legal_prompt_lines` 与提示要求法律、法规、规章和标准名称逐条取自检索片段并原位标注 `[KB编号]`，无命中时改用泛称且不得出现具体法规名称。
- 报告专属校验 `ResourceSurveyProfile`（`profiles/resource_survey.py`）：禁用“待核实/待补充”等审核用语；第 3 节禁用矿山等参考稿行业特征词且不得与已配备物资/已开展演练事实矛盾；第 4 节核对表 4.3-1 指挥部成员姓名电话须见于 `emergency_people`/`company` 事实、称谓不残留“组长/副组长”，表 4.4-1 物资行名称/数量须见于 `resources` 事实，表 4.4-2 匹配结论四选一、资源品种数等于表 4.4-1 物资行数、外部支持单位家数与支持单位块一致、调查时间/负责人/联系人须有事实或来源资料依据；第 5 节表 5.2-1 须为预案原表题“当地突发环境事件应急救援力量联系方式一览表”加复用表占位、不得手写表体、不得改成参考稿表题，表 5.1-1 邻厂器材行须有资料依据；第 6 节匹配结论须与表 4.4-2 一致；第 7 节标题固定为无编号附件标题。
- 表 4.4-1 为三段式复合表（企事业单位基本信息、环境应急资源信息、环境应急支持单位信息），`exports/cleanup.py` 与 `exports/v8.py` 支持分块加粗小标题（如“**（一）企事业单位基本信息**”）：跳过小标题识别表题与空表、保留“无/暂无”明确结论表、去掉分块小标题星号，表 4.4-1/4.4-2 表号与正文引用不被误重排。
- 复用联络表：`document_types` 注册 `owner_stages=(5,)`、`contact_roster_stages=(5,)`、`contact_catalog=True`、`allow_external_contacts=True`；`generation/service.py` 将生成联络表的归属阶段固定为文档类型 `contact_roster_stages[0]`，避免被预案目录解析归到预案第 8 章；`contracts.py` 的 `supplement_external_receptors` 默认值按文档类型 `allow_external_receptors` 取值，调查报告设为 False，不触发丰图受体查询。
- 来源主题沿用既有主题，首版不新增“资源调查”主题、不新增事实集合；图 4.2-1 应急指挥体系图走自动组织图流程（`org-chart-v1`，与预案第四章同源）；表 5.1-1 仅资料有邻厂器材记录时生成。
- 请求示例 `examples/resource-survey-request.json`；用法与阶段说明见 `services/api/app/generation/resource_survey_requirements/README.md`。
- 新增/更新回归：`test_resource_survey_export.py`、`test_document_types.py`、`test_report_profiles.py`、`test_agent_routing.py`、`test_contact_table.py`、`test_figure_source_binding.py`、`test_export_cleanup.py`（复用）。全量离线回归 847 项通过。
