# HJ 941-2018 计算包

依据《企业突发环境事件风险分级方法》（HJ 941-2018，2018-03-01 实施）整理。数据来源为生态环境部发布的发布稿 PDF，条款编号与标准正文一致。

## 文件

| 文件 | 用途 |
|---|---|
| `appendix_a.json` | 附录A 392 项风险物质：序号、部分、名称、CAS、临界量、`*`/`**` 依据标记 |
| `appendix_a.py` | 附录A 加载、名称/CAS/别名检索、涉气/涉水适用范围判定 |
| `scoring.py` | 表1、表2、表6 评分表与 M 分档 |
| `../hj941_ops.py` | 注册到计算引擎的显式操作 |

## 介质范围

- **涉气（6.1）**：第一、二、三、四、六部分全部；第五、七部分不计；第八部分仅计气态和可挥发物质，并明确排除 NH3-N≥2000mg/L 废液、CODCr≥10000mg/L 有机废液。
- **涉水（7.1）**：第三、四、五、六、七、八部分全部；第一、二部分仅标准列明的 25 项溶于水或遇水反应物质。

`applicability(row, medium)` 返回 `yes` / `no` / `conditional`。第八部分的 `conditional` 必须在调用 `q_hj941` 时用 `volatile` 明确是否为气态或可挥发物质。

## 计算操作

### `substance_lookup`
参数：`query`（名称、别名或 CAS）、`confirmed_complete`、`basis`。
返回匹配条目及每条的 `air`/`water` 适用性。部分名称可能命中多条，须人工选择。

### `q_hj941`
参数：`medium`、`substances`、`confirmed_complete`、`basis`。
每个物质：`name` 或 `cas`、`mass_t`、可选 `purity`（0～1，缺省按纯物质并告警）、第八部分可选 `volatile`、`basis`。

- Q = Σ（最大存在量 × 纯度 ÷ 附录A临界量）。
- 存在量取厂界内年度最大存在量；混合物按组分比例折算。
- 不适用物质进入 `excluded`，不计入 Q。
- 同 CAS 多条目同临界量时取序号最小并告警；不同临界量时报错，要求以 CAS 或完整名称明确。
- 空清单不等同于 Q0，直接报错。

### `m_air`
参数：
- `listed_count`：18 类重点监管危险工艺套数，10 分/套；
- `high_temp_pressure_count`：其他高温（≥300℃）或高压（≥10.0MPa）、易燃易爆工艺套数，5 分/套；
- `obsolete_count`：国家限期淘汰工艺/设备套数，5 分/套；
- `gas_monitoring`：`not_involved` / `has_system` / `none`；
- `protection_distance_compliant`：布尔；
- `accident_history`：`none` / `general` / `larger` / `major_or_above`。

工艺分累加后封顶 30 分，加表2防控分（≤70）。

### `m_water`
工艺参数同上，另加：
- `interception_compliant`、`accident_water_collection_compliant`、`clean_wastewater_compliant`、`rainwater_system_compliant`、`production_wastewater_treatment_compliant`：布尔，各 8 分；
- `wastewater_destination`：`none` / `treated_or_permitted` / `direct_or_unpermitted`；
- `hazardous_waste_management_compliant`：布尔，10 分；
- `accident_history`：`none` / `general` / `larger` / `major_or_above`，4/6/8 分。

防控分合计 ≤70。任一风险单元不符合某项要求时，该项按不符合计。

### `grade_check`
参数：`medium`、`q`、`m_score`、`e_grade`、`declared_grade`、`declared_expression`、`confirmed_complete`、`basis`。
Q≥1 时 `m_score`、`e_grade` 必填；Q＜1 时不需要。返回按表5重算的等级与表征，并列出申报值不一致项。

## 口径提醒

- Q＜1 直接按 Q0 判一般，不评 M、E。
- 企业等级取大气、水高者；8.2 处罚调整须有近3年证据，最高为重大。
- 表征格式：`一般-大气（Q0）`、`较大-水（Q1-M2-E2）`。
- 本包只做确定性查表和评分，不识别清单、不推断条款适用性、不验证现场状态，也不做事故后果模拟。

## 测试

`services/api/tests/test_hj941.py` 覆盖附录A计数、检索、介质范围、Q 边界、M 封顶与不符合项、等级复核和空清单。
