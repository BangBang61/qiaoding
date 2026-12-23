"""Evidence-dependent risk classification and single-route engineering screening.

HJ 941-2018 tables 4, 5, 7 and section 8.2; SI Manning uniform flow.
No inference of missing surveys, operating conditions or field-test evidence.
"""
from __future__ import annotations

import math

from .validation import Missing, fields, number, text


STANDARD_URL = 'https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/other/qt/201802/W020180207362547489418.pdf'
MANNING_URL = 'https://www.hec.usace.army.mil/confluence/rasdocs/ras1dtechref/6.5/stable-channel-design-functions/uniform-flow-computations'
LEVELS = ('一般', '较大', '重大')
# Table 5: E1/E2/E3, Q1/Q2/Q3, M1/M2/M3/M4.
MATRIX = (
    ((1, 1, 2, 2), (1, 2, 2, 2), (2, 2, 2, 2)),
    ((0, 1, 1, 2), (1, 1, 2, 2), (1, 2, 2, 2)),
    ((0, 0, 1, 1), (0, 1, 1, 2), (1, 1, 2, 2)),
)
CHECK_CODES = ('outlet_isolation', 'backup_power', 'diversion_test', 'pump_test',
               'available_storage', 'wastewater_disposal', 'drill')


def boolean(p, key):
    if not isinstance(p[key], bool):
        raise ValueError(f'{key}: expected boolean')
    return p[key]


def integer(p, key):
    value = number(p, key)
    if value != int(value):
        raise ValueError(f'{key}: expected a whole number')
    return int(value)


def confirmation(p):
    boolean(p, 'confirmed_complete')
    text(p, 'basis')


def nonempty_rows(p, key):
    rows = p[key]
    if not isinstance(rows, list) or not rows:
        raise ValueError(f'{key}: expected nonempty list')
    return rows


def required_fields(kind, p):
    """Validate unknown fields and expose conditional missing fields uniformly."""
    required = EXTRA_OPERATIONS[kind][1]
    missing = fields(p, required)
    if kind == 'risk_grade':
        q = p.get('q')
        if isinstance(q, (float, int)) and not isinstance(q, bool) and 0 <= q < 1:
            missing = [k for k in missing if k not in ('m_score', 'e_grade')]
    return missing


def validated_child(kind, p, prefix):
    missing = required_fields(kind, p)
    if missing:
        raise Missing([f'{prefix}.{k}' for k in missing])
    return EXTRA_OPERATIONS[kind][0](p)[0]


def e_air(p):
    confirmation(p)
    nearby, total = integer(p, 'population_500m'), integer(p, 'population_5km')
    special = boolean(p, 'special_area_5km')
    if nearby > total:
        raise ValueError('population_500m exceeds population_5km')
    high = []
    if total >= 50000:
        high.append('table4:E1:population_5km>=50000')
    if nearby >= 1000:
        high.append('table4:E1:population_500m>=1000')
    if special:
        high.append('table4:E1:special_area_5km')
    moderate = []
    if total >= 10000:
        moderate.append('table4:E2:population_5km>=10000')
    if nearby >= 500:
        moderate.append('table4:E2:population_500m>=500')
    grade = 'E1' if high else 'E2' if moderate else 'E3'
    return dict(grade=grade, medium='air', matched_rules=high or moderate or ['table4:E3'],
                basis=p['basis']), 'HJ 941-2018 table 4; highest sensitivity first', [
        '人口须覆盖标准规定的全部外部受体；特殊区域包括军事禁区、军事管理区及国家相关保密区域。',
        '完整性确认由资料审核人提供，计算不验证调查日期、边界或现场现状。']


def e_water(p):
    confirmation(p)
    high = [k for k in ('drinking_water_10km', 'international_24h') if boolean(p, k)]
    moderate = [k for k in ('sensitive_area_10km', 'provincial_10km', 'vulnerable_location') if boolean(p, k)]
    return dict(grade='E1' if high else 'E2' if moderate else 'E3', medium='water',
                matched_rules=[f'table7:{k}' for k in high or moderate] or ['table7:E3'],
                basis=p['basis']), 'HJ 941-2018 table 7; highest sensitivity first', [
        '须覆盖雨水、清净废水和污水全部排口；10公里按实际流经范围至保护区域边界判断。',
        '跨国界24小时范围按受纳河流最大日均流速；敏感区及脆弱地貌须按表7完整调查。']


def risk_grade(p):
    confirmation(p)
    if p['medium'] not in ('air', 'water'):
        raise ValueError('medium must be air or water')
    q = number(p, 'q')
    qi = 0 if q < 1 else 1 if q < 10 else 2 if q < 100 else 3
    name = '大气' if p['medium'] == 'air' else '水'
    if qi == 0:
        # Optional supplied values still must be valid, even though unused.
        if p.get('m_score') is not None:
            number(p, 'm_score', maximum=100)
        if p.get('e_grade') is not None and p['e_grade'] not in ('E1', 'E2', 'E3'):
            raise ValueError('e_grade must be E1, E2 or E3')
        values = dict(grade='一般', q_grade='Q0', m_grade=None, e_grade=None,
                      expression=f'一般-{name}（Q0）', medium=p['medium'], matched_rule='6.1/7.1:Q<1')
    else:
        score = number(p, 'm_score', maximum=100)
        mi = 0 if score < 25 else 1 if score < 45 else 2 if score < 65 else 3
        e = p['e_grade']
        if e not in ('E1', 'E2', 'E3'):
            raise ValueError('e_grade must be E1, E2 or E3')
        grade = LEVELS[MATRIX[int(e[1])-1][qi-1][mi]]
        combination = f'Q{qi}-M{mi+1}-{e}'
        values = dict(grade=grade, q_grade=f'Q{qi}', m_grade=f'M{mi+1}', e_grade=e,
                      expression=f'{grade}-{name}（{combination}）', medium=p['medium'],
                      matched_rule=f'table5:{combination}')
    values['basis'] = p['basis']
    return values, 'Q/M thresholds + HJ 941-2018 table 5', [
        '仅对输入Q、M数值及E类型查表；不从历史风险等级反推参数。企业处罚调整在enterprise_risk中执行。']


def enterprise_risk(p):
    confirmation(p)
    penalty = boolean(p, 'penalty_last_3y')
    rows = nonempty_rows(p, 'assessments')
    if len(rows) > 2:
        raise ValueError('one or two media assessments required')
    media = []
    seen = set()
    complete = p['confirmed_complete']
    for i, row in enumerate(rows):
        result = validated_child('risk_grade', row, f'assessments[{i}]')
        if result['medium'] in seen:
            raise ValueError('duplicate medium assessment')
        seen.add(result['medium'])
        complete = complete and row['confirmed_complete']
        media.append(result)
    base = max(LEVELS.index(r['grade']) for r in media)
    adjusted = min(2, base + int(penalty))
    grade = LEVELS[adjusted]
    expression = (grade + '[' + '+'.join(r['expression'] for r in media) + ']'
                  if len(media) == 2 else grade + media[0]['expression'][len(media[0]['grade']):])
    return dict(grade=grade, base_grade=LEVELS[base], penalty_adjustment_applied=penalty and base < 2,
                media=media, expression=expression, review_required=not complete), (
        'max(air,water); qualifying penalty within 3 years raises enterprise grade by one, capped at major'), [
        'penalty_last_3y仅指HJ 941-2018第8.2条规定的处罚；单介质输入须确认另一介质不适用。',
        '资料与完整性声明需人工核实，结果不构成备案或现场合规批准。']


def accident_water_scenarios(p):
    confirmation(p)
    text(p, 'collection_system_id')
    rows = nonempty_rows(p, 'scenarios')
    results, seen, common = [], set(), None
    from .engine import OPERATIONS, accident_water
    for i, row in enumerate(rows):
        missing = fields(row, ('id', 'parameters'))
        if missing:
            raise Missing([f'scenarios[{i}].{k}' for k in missing])
        name = text(row, 'id')
        if name in seen:
            raise ValueError('duplicate scenario id')
        seen.add(name)
        params = row['parameters']
        missing = fields(params, OPERATIONS['accident_water'][1])
        if missing:
            raise Missing([f'scenarios[{i}].parameters.{k}' for k in missing])
        values = accident_water(params)[0]
        capacity = tuple(params[k] for k in ('pool_total_m3', 'pool_occupied_m3', 'pool_reserved_m3'))
        if common is not None and capacity != common:
            raise ValueError('scenarios must use identical available storage for one collection system')
        common = capacity
        results.append(dict(id=name, **values))
    required = max(r['required_m3'] for r in results)
    available = results[0]['available_m3']
    return dict(collection_system_id=p['collection_system_id'], scenarios=results, required_m3=required,
                available_m3=available, margin_m3=available-required, shortfall_m3=max(0, required-available),
                capacity_sufficient=available >= required,
                controlling_scenario_ids=[r['id'] for r in results if r['required_m3'] == required]), (
        'compute each complete scenario independently; select max(required_m3)'), [
        '仅比较同一收集系统、相同可用容量的独立情景；并发事故须另建完整组合情景。',
        '不验证转移设施或消防、雨量设计取值的可靠性；未完成情景不参与伪完整汇总。']


def flow_result(capacity, peak, **extra):
    return dict(capacity_m3_h=capacity, peak_inflow_m3_h=peak, margin_m3_h=capacity-peak,
                shortfall_m3_h=max(0, peak-capacity), capacity_sufficient=capacity >= peak, **extra)


FLOW_WARNINGS = [
    'SI曼宁公式恒定均匀重力流筛算；水深、能坡与糙率须经设计核定。未模拟回水、入口局部损失、堵塞或非恒定流。',
    '给定水深下的通水能力不等于工程设计合规；峰值来水须独立核定，不能用总水量除以事故总时长替代。']


def manning(p, area, perimeter):
    slope = number(p, 'slope', positive=True)
    roughness = number(p, 'manning_n', positive=True)
    peak = number(p, 'peak_inflow_m3_h')
    radius = area/perimeter
    velocity = radius**(2/3)*math.sqrt(slope)/roughness
    return flow_result(area*velocity*3600, peak, area_m2=area, wetted_perimeter_m=perimeter,
                       hydraulic_radius_m=radius, velocity_m_s=velocity)


def channel_capacity(p):
    confirmation(p)
    width, depth = number(p, 'width_m', positive=True), number(p, 'depth_m', positive=True)
    values = manning(p, width*depth, width+2*depth)
    return values, 'Q_m3_h=3600*A*(A/P)^(2/3)*sqrt(S)/n; A=b*y; P=b+2*y', FLOW_WARNINGS


def pipe_capacity(p):
    confirmation(p)
    diameter = number(p, 'diameter_m', positive=True)
    ratio = number(p, 'fill_ratio', positive=True, maximum=1)
    theta = 2*math.acos(1-2*ratio)
    # Stable small-angle evaluation for very shallow flow.
    segment = (theta**3/6-theta**5/120+theta**7/5040) if theta < .01 else theta-math.sin(theta)
    area = diameter**2*segment/8
    perimeter = diameter*theta/2
    if area <= 0 or perimeter <= 0:
        raise ValueError('flow section below numeric resolution')
    values = manning(p, area, perimeter)
    return values, 'theta=2*acos(1-2*y/D); A=D²*(theta-sin(theta))/8; P=D*theta/2; SI Manning', [
        *FLOW_WARNINGS, '满流比1仅表示重力管满断面均匀流筛算，不适用于承压、淹没出口或回水工况；不是最大过流能力优化。']


def pump_capacity(p):
    confirmation(p)
    flow, count = number(p, 'duty_flow_m3_h'), integer(p, 'operating_pumps')
    peak = number(p, 'peak_inflow_m3_h')
    return flow_result(flow*count, peak), 'capacity=duty_flow_at_system_head*operating_pumps', [
        '单泵流量须来自并联运行下实际系统扬程工况或测试；备用泵、停电失效泵不计入运行台数。',
        '不求解泵曲线或并联工作点，不验证电源、控制和吸水条件。']


def drainage_route(p):
    confirmation(p)
    peak = number(p, 'peak_inflow_m3_h')
    rows = nonempty_rows(p, 'segments')
    seen, capacities = set(), []
    for i, row in enumerate(rows):
        missing = fields(row, ('id', 'capacity_m3_h', 'basis'))
        if missing:
            raise Missing([f'segments[{i}].{k}' for k in missing])
        name = text(row, 'id')
        text(row, 'basis')
        if name in seen:
            raise ValueError('duplicate route segment id')
        seen.add(name)
        capacities.append(number(row, 'capacity_m3_h'))
    capacity = min(capacities)
    return flow_result(capacity, peak,
                       bottleneck_ids=[r['id'] for r, q in zip(rows, capacities) if q == capacity]), (
        'serial route capacity=min(segment capacities); compare to peak inflow'), [
        '仅适用于同一路径串联设施的初筛；输入各段容量须针对相容工况核定。',
        '不适用于分支汇流、并行路径相加、动态调蓄或管网水力耦合，需另行建模。']


def verification(p):
    confirmation(p)
    rows = nonempty_rows(p, 'checks')
    seen, failed, no_evidence, untested = set(), [], [], []
    for i, row in enumerate(rows):
        # passed/evidence may explicitly be null to record untested cases.
        missing = fields(row, ('code', 'applicable', 'passed', 'evidence', 'basis'))
        missing = [k for k in missing if k not in ('passed', 'evidence') or k not in row]
        if missing:
            raise Missing([f'checks[{i}].{k}' for k in missing])
        code = text(row, 'code')
        if code not in CHECK_CODES or code in seen:
            raise ValueError('unknown or duplicate verification code')
        seen.add(code)
        text(row, 'basis')
        applicable = boolean(row, 'applicable')
        passed, evidence = row['passed'], row['evidence']
        if passed is not None and not isinstance(passed, bool):
            raise ValueError('passed must be boolean or null')
        if evidence is not None and not isinstance(evidence, str):
            raise ValueError('evidence must be text or null')
        if not applicable:
            continue
        if passed is False:
            failed.append(code)
        elif passed is None:
            untested.append(code)
        if not evidence or not evidence.strip():
            no_evidence.append(code)
    missing_checks = sorted(set(CHECK_CODES)-seen)
    complete = not (failed or untested or no_evidence or missing_checks) and p['confirmed_complete']
    return dict(evidence_complete=complete, review_required=not complete, failed_checks=failed,
                untested_checks=untested, missing_evidence=no_evidence, missing_checks=missing_checks,
                checks=rows), 'check required evidence records, applicability and reported test results', [
        '只检查录入记录的完整性与报告结果，不验证证据真伪、时效或设施现场可靠性。',
        '不适用项须在basis说明原因；evidence_complete不是工程验收或合规批准。']


CONFIRM = ('confirmed_complete', 'basis')
EXTRA_OPERATIONS = {
    'e_air': (e_air, ('population_500m', 'population_5km', 'special_area_5km', *CONFIRM)),
    'e_water': (e_water, ('drinking_water_10km', 'international_24h', 'sensitive_area_10km',
                        'provincial_10km', 'vulnerable_location', *CONFIRM)),
    'risk_grade': (risk_grade, ('medium', 'q', 'm_score', 'e_grade', *CONFIRM)),
    'enterprise_risk': (enterprise_risk, ('assessments', 'penalty_last_3y', *CONFIRM)),
    'accident_water_scenarios': (accident_water_scenarios, ('collection_system_id', 'scenarios', *CONFIRM)),
    'channel_capacity': (channel_capacity, ('width_m', 'depth_m', 'slope', 'manning_n', 'peak_inflow_m3_h', *CONFIRM)),
    'pipe_capacity': (pipe_capacity, ('diameter_m', 'fill_ratio', 'slope', 'manning_n', 'peak_inflow_m3_h', *CONFIRM)),
    'pump_capacity': (pump_capacity, ('duty_flow_m3_h', 'operating_pumps', 'peak_inflow_m3_h', *CONFIRM)),
    'drainage_route': (drainage_route, ('segments', 'peak_inflow_m3_h', *CONFIRM)),
    'verification': (verification, ('checks', *CONFIRM)),
}
