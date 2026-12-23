# 标准块注册表（第七章 + 第四章事故水公式）

按稳定 ID 提供 HJ 941-2018 标准展示表、Q 公式与分档规则，以及第四章事故水公式块（B-G3）。标准文字、报告位置和企业事实分别管理。

## 使用

```text
7.1.2 工艺过程与环境风险控制水平 M
表X-Y 企业生产工艺过程评估〔表题〕
【标准表：B-T1】（占位）
```

```text
4.2.3 事故废水源强分析
【标准表：B-G3】（占位）
```

共用块只放一个主块，其他位置写 `【标准表引用：B-T1】`。表格引用解析为实际表号；公式/分档引用指向首次出现的小节与名称，不占表号。企业 Q 计算表仍由报告正文提供。

- `registry.load_registry()`：读取并校验十个标准块，返回 ID 映射；每次返回独立对象。
- `registry.load_manifest()`：读取并校验第七章结构。
- `parser.find_standard_placeholders()`：独立识别标准 token，不混入企业复用表候选。
- `parser.validate_writing(markdown, q_by_medium=..., require_complete=True)`：用调用方提供的台账 Q 检查适用块与分支，不从正文猜 Q。
- `parser.prepare_standard_export()`：检查主块、引用、槽位、位置和介质，展开公式/规则，分配表号并替换引用。纯解析不填企业事实。
- `insert.insert_standard_tables()`：按注册表调用现有 `reuse.insert.table_xml`，支持多行重复表头。

基础和 V8 导出器均已接入；API 和 CLI 保存 `standard-blocks-report.json`。未知 ID、无主块引用、重复主块、跨介质插表、未解析 token 会阻止导出。没有新 token 时，旧正文保持原路径。

第七章的 `7.x` 小节和第四章的 `4.2.3` 小节可使用普通数字标题；其他章节边界须用 Markdown 标题或 `〔章标题〕` 等既有标签。裸整数行会按普通列表处理，不能用作跨章边界。

## 企业列与当前边界

导出时从运行目录的冻结计算视图（`preparation/07.json`，回退 `frozen-facts.json`）读取可用的 M 台账，把表2/表6 的逐项 `name/score/basis` 填入“企业情况/企业得分”；表1 用台账的工艺分合计填合并组首行。填充由 `fill.build_fill()` 完成，`insert_standard_tables(..., fill=..., expected_m=...)` 应用并记录 `filled/blocked`。

任一适用评分项缺失、台账不可用或两种介质的工艺分冲突时，该块保持“未评价”并记 `blocked`；此时导出仍拦截确定的 M 数值。只有全部可填块均有完整来源时才允许数值 M，且 M 必须与台账一致。公式/判据块不能代替企业 M/E 证据。

完整分支、企业等级、M 与计算台账的一致性由生成阶段 `risk_contract.chapter7_issue` 校验；第四章事故水公式由 `risk_contract.chapter4_issue` 校验。新风险评估运行强制要求标准表 token（`require_standard_blocks`）；旧章节重导出仍走既有 Markdown 路径。Q0 夹具可走完整导出路径；Q≥1 夹具用合成台账验证完整合同、编号和填充导出；缺 fill 夹具验证安全待补导出。

不自动选择、补占位或去重；作者必须显式提供适用块。新 token 是启用边界，不另设 feature flag；解析与合同适配必须一并部署。

## 验证与预览

在项目根目录的 PowerShell 中运行：

```powershell
$env:PYTHONPATH='services/api'
$env:TOC_UPDATE_VIA_WORD='0'
python -m unittest discover -s services/api/tests -p 'test_standard*.py'
python -m app.standard_blocks.preview --out docs/standard-blocks
```

预览包含完整七张表、Q 公式与分档。空模板版留空企业列；合成示例版每个指标只示意一项候选，数值不代表企业事实。样式沿用现有导出表格。

来源、页码、哈希、公式记号规范化及五列展示适配见 `standard-blocks-v1.json` 与 `corrections-v1.json`；表文以生态环境部官方发布稿为依据。B-G3 的来源为内部校核（`完成4—标黄内容`），`standard_ref` 不标注为 HJ 941 或 GB/T 50483 原文；修改公式文本时须同步更新 `source.sha256` 的 content 哈希。
