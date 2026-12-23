"""Narrow explicit absence checks; uncertain and chapter-local statements are allowed."""
import re

TOPICS = (
    ('人员名单', r'人员名单|应急人员名单|人员台账', ('emergency_people.name',)),
    ('值守电话', r'值守电话|值班电话|应急电话', ('company.emergency_phone',)),
    ('应急物资', r'应急物资(?:清单|台账)?|应急资源(?:清单|台账)?', ('resources.name', 'resources.quantity')),
    ('历史风险等级', r'历史风险等级|历史风险结论|原报告风险等级', ('source_assertions.grade',)),
    ('物料单位', r'物料单位|物料用量单位', ('materials.annual_usage', 'materials.max_storage')),
)


def check_missing_claims(text, index):
    errors, warnings = [], []
    for sentence in re.split(r'[。！？\n，,；;]', text):
        for label, pattern, paths in TOPICS:
            if not re.search(pattern, sentence):
                continue
            if re.search(r'未确认|尚未确认|本章未展开|部分|个别|尚未提取|待核实', sentence):
                continue
            explicit = re.search(rf'(?:未提供|未上传|未记载|没有提供|缺少|未见)[^，,；;]{{0,8}}(?:{pattern})|(?:{pattern})[^，,；;]{{0,8}}(?:未提供|未上传|未记载|不存在|缺失)', sentence)
            present = any(index.get(path, {}).get('status') in {'present_pending', 'present_conflict'} for path in paths)
            if label == '物料单位':
                present = present and any(index.get(path, {}).get('unit_count', 0) for path in paths)
            if explicit and present:
                errors.append(label + '已有来源候选，须区分待审核与本章未展开')
            elif re.search(r'(?:办公电话|值班电话|应急电话).{0,12}(?:未写为|不得写为|不作为|不视为)', sentence):
                # 合规否定句，例如“办公电话未写为24小时应急电话”，不是缺项声明。
                continue
            elif re.search(r'缺|无|未', sentence):
                warnings.append(sentence.strip())
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))
