# 增量说明（2026-12-23b：阶段07附件制度去除知识库照抄并纳入本企业制度条文）

基线：`backend-generation-delivery-20261218-编制说明交付包`（已应用 2026-12-20 增量、2026-12-21 后端增量、2026-12-22 交付包与 2026-12-23 增量后的状态）。
用法：将本增量包解压覆盖到基线包根目录（保留顶层文件夹结构），重启后端服务（uvicorn，8001）；阶段07已有草稿需重新生成才应用新规则。

本包包含：
- 修改文件 12 个、新增文件 1 个，另附更新后的 `MANIFEST.json`
- 需手工删除的基线旧文件：无

主要内容：
- 阶段 07「附件 应急物资维护更新管理制度」去除知识库照抄：`retrieval_prompt` 与 `ResourceSurveyProfile.enrich_prompt` 明确知识库仅作结构/方法参考，不得照抄或改写其他企业制度原文与通用制度模板；`GenerationOptions` 新增 `retrieval_audit`，`validate_chapter` 对正文逐句与本章 KB 命中做 4-gram 包含度与最长公共子串比对（本企业事实/来源资料已记载的句子豁免），并拦截资料未记载的“使用后补充”“损坏或过期报废”“建立物资台账”“按产品要求维护保养”等通用制度条文。
- 阶段 07 新增「制度条文（必须纳入）」：本企业现行制度条文（目的、范围、职责、检查与维护管理、维护管理）须按原文逐条写入，不遗漏、不改写；`STAGE7_REQUIRED_CLAUSES` 与 `_stage7_required_clause_issue` 校验齐全性，必须纳入条文与知识库同文时不作照抄拦截、也不按通用条文拦截。
- 阶段 07 需求文档、catalog、需求 README、方案文档与交接说明同步更新。
完整文件清单与改动说明见 `docs/CHANGES-20261223b-阶段07附件制度去除知识库照抄.md`；各文件哈希见更新后的 `MANIFEST.json`。

本增量包文件清单：
- `_INCREMENTAL_README.md`
- `MANIFEST.json`
- `交接说明.md`
- `test-results.txt`
- `docs/CHANGES-20261223b-阶段07附件制度去除知识库照抄.md`（新增）
- `docs/方案-环境应急资源调查报告生成接入.md`
- `services/api/app/generation/orchestrator.py`
- `services/api/app/generation/profiles/resource_survey.py`
- `services/api/app/generation/retrieval.py`
- `services/api/app/generation/resource_survey_requirements/README.md`
- `services/api/app/generation/resource_survey_requirements/catalog-v1.json`
- `services/api/app/generation/resource_survey_requirements/阶段04_公司内部救援资源_需求文档.md`
- `services/api/app/generation/resource_survey_requirements/阶段07_应急物资维护更新管理制度_需求文档.md`
- `services/api/tests/test_report_profiles.py`

需配置的新环境变量：无（上一轮 `EXTERNAL_CONTACT_ALLOW_FAKE_IP` 为可选沿用项，见 2026-12-23 增量说明）。

验收：
- 离线全量回归：`PYTHONPATH=services/api python -m unittest discover -s services/api/tests`，860 项全部通过（见 `test-results.txt`）。

不包含（运行时产物/敏感配置）：
- `.env`
- `cache/`、`data/`、`*.log`、`__pycache__/`
