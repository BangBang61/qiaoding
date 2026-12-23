"""Human-readable readiness, gaps and review work from the frozen matrix."""
from app.storage import atomic_json


def write_demand_reports(prepared, root):
    requirements = {r['id']: r for r in prepared['requirements']}
    matches = {m['requirement_id']: m for m in prepared['matches']}
    gaps = []
    review = []
    exclusions = []
    for rid, req in requirements.items():
        match = matches[rid]
        item = {'requirement_id': rid, 'stage_keys': req['stage_keys'], 'kind': req['kind'],
                'object': req['object_selector'], 'property_key': req['property_key'],
                'applicability': req['applicability'], **match}
        if req['applicability'] == 'not_applicable':
            exclusions.append({'requirement_id': rid, 'stage_keys': req['stage_keys'],
                'reason': req.get('applicability_reason'), 'source_ids': req.get('applicability_source_ids', [])})
        elif req['kind'] == 'enterprise_fact' and (match['status'] != 'matched' or req['applicability'] == 'unknown'):
            gaps.append(item)
        if match['review_status'] != 'approved' and match['fact_ids']:
            review.append(item)
    result = {'frozen_version': prepared['frozen_version'], 'readiness': prepared['summary']['readiness'],
              'gaps': gaps, 'human_review': review, 'exclusions': exclusions,
              'stage_issues': {key: s['issues'] for key, s in prepared['stages'].items()},
              'note': '未找到只描述已选块的搜索结果，不证明企业未提供；匹配不等于人工审核。'}
    atomic_json(root / 'material-gaps.json', result)
    lines = ['# 企业事实待补与待核实', '', result['note'], '',
             '| 需求 | 章节 | 状态 | 回查覆盖 | 原因 |', '| --- | --- | --- | --- | --- |']
    for row in gaps:
        lines.append(f"| {row['requirement_id']} | {','.join(row['stage_keys'])} | {row['status']} | "
                     f"{row['search_coverage']['status']} | {','.join(row['reasons'])} |")
    lines += ['', '## 人工审核待办', '', *[f"- {row['requirement_id']}：核实事实及证据 {','.join(row['evidence_ids'])}" for row in review]]
    lines += ['', '## 有依据的排除项', '', *[f"- {row['requirement_id']}：{row['reason']}；来源 {','.join(row['source_ids'])}" for row in exclusions]]
    (root / 'material-gaps.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    report = ['# 需求满足报告', '', 'can_finalize=false；正文仍需人工审核。', '',
              f"冻结版本：{prepared['frozen_version']}", '',
              '全篇分母仅计适用的企业事实唯一需求；其他类型与未知适用性单列。', '',
              f"唯一企业事实需求：{prepared['summary']['unique_requirements']}",
              f"状态统计：{prepared['summary']['counts']}",
              f"人工通过：{prepared['summary']['approved']}", '',
              '| 章节 | readiness | 完整证据匹配 | 部分 | 冲突 | 未找到 | 无法核验 | 未解决 | 适用性待定 |',
              '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']
    for key, stage in prepared['stages'].items():
        enterprise = {r['id'] for r in stage['requirements'] if r['kind'] == 'enterprise_fact' and r['applicability'] == 'applicable'}
        counts = {s: sum(m['status'] == s and m['requirement_id'] in enterprise for m in stage['matches'])
                  for s in ('matched', 'partial', 'conflict', 'not_found', 'unverifiable', 'unresolved')}
        unknown = sum(r['applicability'] == 'unknown' for r in stage['requirements'])
        report.append(f"| {key} | {stage['readiness']} | " + ' | '.join(str(n) for n in counts.values()) + f' | {unknown} |')
    report += ['', '逐章统计存在共享需求，不能直接相加。语义支持、现状时效与人工审核须独立核对。', '',
               '详见 material-gaps.md 与 material-gaps.json 的来源覆盖限制和审核待办。']
    (root / 'demand-report.md').write_text('\n'.join(report) + '\n', encoding='utf-8')
    return {'material_gaps': 'material-gaps.json', 'material_gaps_markdown': 'material-gaps.md',
            'report': 'demand-report.md'}
