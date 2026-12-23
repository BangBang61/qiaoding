from app.table_refs import correct_table_references


def _supplies_chapter() -> str:
    return """## 5 现有环境风险防控和应急措施差距分析

### 5.3 环境应急资源〔节标题〕

表5.3-2整表承接表3.7-1，保留原名称、规格型号、数量、存放地点、责任人及联系电话。

表5.3-1 应急物资与消防器材差距分析表〔表题〕

| 序号 | 设施、器材名称 | 规格型号 | 数量 | 存放地点 | 责任人 | 联系电话 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 手提式干粉灭火器 | MF/ABC8 | 20 | 生产车间 | 张雷 | 13391796686 |

表5.3-2所列物资台账未记录生产日期、有效期与检查日期。

表5.3-2承接表3.7-2，保留应急救援人员分组、姓名与联系方式。

表5.3-3 应急救援人员能力差距分析表〔表题〕

| 序号 | 部门 | 姓名 | 电话 |
| --- | --- | --- | --- |
| 1 | 总指挥 | 张雷 | 13391796686 |
"""


def test_unique_table_in_section_is_corrected():
    text = """## 5 现有环境风险防控和应急措施差距分析

### 5.5 需要整改的项目〔节标题〕

整改项目清单见表5.5-2。

表5.5-1 环境风险防控与应急措施整改项目清单〔表题〕

| 编号 | 整改内容 |
| --- | --- |
| ZG-01 | 建设事故应急池 |
"""
    out, corrections, unresolved = correct_table_references(text, chapter=5)
    assert not unresolved
    assert "表5.5-1" in out and "表5.5-2" not in out
    assert corrections[0]["rule"] == "unique"


def test_keyword_and_distinctive_header_resolve_two_tables():
    out, corrections, unresolved = correct_table_references(_supplies_chapter(), chapter=5)
    assert not unresolved
    assert "表5.3-1整表承接表3.7-1" in out
    assert "表5.3-1所列物资台账" in out
    assert "表5.3-3承接表3.7-2" in out
    # captions themselves must not change
    assert "表5.3-1 应急物资与消防器材差距分析表" in out
    assert "表5.3-3 应急救援人员能力差距分析表" in out
    moved = {(item["from"], item["to"]) for item in corrections}
    assert ("表5.3-2", "表5.3-1") in moved
    assert ("表5.3-2", "表5.3-3") in moved


def test_neighbor_reference_uses_adjacent_table():
    text = """## 5 现有环境风险防控和应急措施差距分析

### 5.3 环境应急资源〔节标题〕

由表5.3-2、表5.3-3可见。

表5.3-1 物资表〔表题〕

| 序号 | 名称 |
| --- | --- |
| 1 | 物资 |

表5.3-3 人员表〔表题〕

| 序号 | 姓名 |
| --- | --- |
| 1 | 张雷 |
"""
    out, corrections, unresolved = correct_table_references(text, chapter=5)
    assert not unresolved
    assert "由表5.3-1、表5.3-3可见" in out
    assert corrections[0]["rule"] == "neighbor"


def test_ambiguous_reference_is_reported_not_guessed():
    text = """## 5 现有环境风险防控和应急措施差距分析

### 5.3 环境应急资源〔节标题〕

见表5.3-2。

表5.3-1 物资表〔表题〕

| 序号 | 名称 |
| --- | --- |
| 1 | 物资 |

表5.3-3 人员表〔表题〕

| 序号 | 姓名 |
| --- | --- |
| 1 | 张雷 |
"""
    out, corrections, unresolved = correct_table_references(text, chapter=5)
    assert not corrections
    assert len(unresolved) == 1
    assert unresolved[0]["reference"] == "表5.3-2"
    assert "表5.3-2" in out


def test_cross_chapter_reference_is_left_alone_in_chapter_mode():
    text = """## 5 现有环境风险防控和应急措施差距分析

### 5.1 环境风险管理制度〔节标题〕

见表6.1-2。

表5.1-1 制度表〔表题〕

| 序号 | 事项 |
| --- | --- |
| 1 | 制度 |
"""
    out, corrections, unresolved = correct_table_references(text, chapter=5)
    assert not corrections
    assert not unresolved
    assert "表6.1-2" in out


def test_export_normalizer_corrects_before_renumbering():
    from app.exports.v8 import normalize_table_captions

    out = normalize_table_captions(_supplies_chapter(), correct_refs=True)
    assert "表5.3-1整表承接表3.7-1" in out
    assert "表5.3-2 应急救援人员能力差距分析表" in out
    assert "表5.3-3 应急救援人员能力差距分析表" not in out


def test_export_normalizer_blocks_unresolved_reference():
    from app.exports.v8 import normalize_table_captions
    from app.table_refs import TableReferenceError

    text = """## 5 现有环境风险防控和应急措施差距分析

### 5.3 环境应急资源〔节标题〕

见表5.3-2。

表5.3-1 物资表〔表题〕

| 序号 | 名称 |
| --- | --- |
| 1 | 物资 |

表5.3-3 人员表〔表题〕

| 序号 | 姓名 |
| --- | --- |
| 1 | 张雷 |
"""
    try:
        normalize_table_captions(text, correct_refs=True)
    except TableReferenceError as error:
        assert "表5.3-2" in str(error)
    else:
        raise AssertionError("unresolved reference should block export")


def test_missing_subsection_table_is_not_mapped_to_another_section():
    text = """## 5 现有环境风险防控和应急措施差距分析

### 5.1 环境风险管理制度〔节标题〕

表5.1-1 制度表〔表题〕

| 序号 | 事项 |
| --- | --- |
| 1 | 制度 |

## 6 完善环境风险防控和应急措施的实施计划

### 6.2 整改实施计划〔节标题〕

历史经验教训（表5.4-1）。
"""
    _, corrections, unresolved = correct_table_references(text)
    assert not corrections
    assert len(unresolved) == 1
    assert unresolved[0]["reference"] == "表5.4-1"
