"""Explicit-unit calculations; no implicit inventory or engineering assumptions."""
from __future__ import annotations

import math
import re
from .hj941 import scoring as hj941_scoring
from .validation import Missing, fields, number, text


STANDARD = 'HJ 941-2018'
STANDARD_URL = 'https://www.mee.gov.cn/ywgz/fgbz/bz/bzwb/other/qt/201802/W020180207362547489418.pdf'


def medium(p):
    if p['medium'] not in ('air', 'water'):
        raise ValueError('medium must be air or water')
    if not isinstance(p['confirmed_complete'], bool):
        raise ValueError('confirmed_complete must be boolean')


def rows_missing(rows, keys, prefix):
    missing = []
    for index, row in enumerate(rows):
        missing.extend(f'{prefix}[{index}].{key}' for key in fields(row, keys))
    if missing:
        raise Missing(missing)


def q_value(p):
    medium(p)
    rows = p['substances']
    if not isinstance(rows, list) or not rows:
        raise ValueError('substances must be a nonempty list; empty inventory is not Q0')
    rows_missing(rows, ('name', 'mass_t', 'threshold_t', 'basis'), 'substances')
    contributions = []
    for row in rows:
        name, basis = text(row, 'name'), text(row, 'basis')
        mass, threshold = number(row, 'mass_t'), number(row, 'threshold_t', positive=True)
        contributions.append(dict(name=name, mass_t=mass, threshold_t=threshold,
                                  contribution=mass / threshold, basis=basis))
    q = math.fsum(row['contribution'] for row in contributions)
    warnings = ['最大存在量、涉气/涉水清单、纯物质折算及临界量依据须人工核定；不自动识别混合物。']
    if re.search(r'HJ\s*169|建设项目环境风险评价技术导则',
                 " ".join(str(row['basis']) for row in contributions), re.I):
        warnings.append(
            '来源表临界量注明HJ 169-2018口径；不得直接作为HJ 941-2018分档依据，'
            '须按HJ 941-2018附录A复核物质归类和临界量。')
    return dict(q=q, grade='Q0' if q < 1 else 'Q1' if q < 10 else 'Q2' if q < 100 else 'Q3',
                medium=p['medium'], contributions=contributions), 'Q = sum(mass_t / threshold_t)', warnings


def m_value(p):
    medium(p)
    process = number(p, 'process_score', maximum=30)
    rows = p['indicators']
    if not isinstance(rows, list) or not rows:
        raise ValueError('indicators must include every applicable control indicator, including zero scores')
    rows_missing(rows, ('name', 'score', 'basis'), 'indicators')
    names = set()
    for row in rows:
        name = text(row, 'name')
        text(row, 'basis')
        number(row, 'score', maximum=70)
        if name in names:
            raise ValueError('duplicate indicator name')
        names.add(name)
    missing = hj941_scoring.missing_m_indicators(p['medium'], names)
    if missing:
        # M 是表2/表6全部适用项的合计；残表求和会低估 M 并直接影响风险等级。
        raise Missing([f'indicators.{key}' for key, _ in missing])
    control = math.fsum(row['score'] for row in rows)
    if control > 70:
        raise ValueError('control scores exceed 70; apply standard scoring rules before input')
    score = process + control
    return dict(score=score, grade='M1' if score < 25 else 'M2' if score < 45 else 'M3' if score < 65 else 'M4',
                medium=p['medium'], process_score=process, indicators=rows), 'M = process_score + sum(indicator.score)', [
        '仅汇总人工核定分值；不自动判定条款适用性、E等级或最终环境风险等级。']


def accident_water(p):
    v = {key: number(p, key, maximum=1 if key == 'runoff_coefficient' else None) for key in p}
    fire = 3.6 * v['fire_flow_l_s'] * v['fire_duration_h']
    rain = v['rain_mm'] * v['catchment_m2'] * v['runoff_coefficient'] / 1000
    other = v['other_flow_m3_h'] * v['other_duration_h']
    gross = v['leak_m3'] + fire + rain + other
    available = v['pool_total_m3'] - v['pool_occupied_m3'] - v['pool_reserved_m3']
    if available < 0 or v['transferable_m3'] > gross:
        raise ValueError('occupied/reserved capacity or transferable volume exceeds physical total')
    required = gross - v['transferable_m3']
    return dict(fire_m3=fire, rain_m3=rain, other_m3=other, required_m3=required,
                available_m3=available, margin_m3=available-required,
                shortfall_m3=max(0, required-available), capacity_sufficient=available >= required), (
        'fire=3.6*flow_l_s*hours; rain=mm*m2*coefficient/1000; '
        'required=leak+fire+rain+other-transfer; available=total-occupied-reserved'), [
        '单一情景水量平衡；消防水按全部进入系统计。各情景分别计算，不跨情景拼接最大值。',
        '雨量、汇水范围、可靠转移能力及预留容积由设计依据确定；capacity_sufficient仅表示本情景算术比较。']


def bund(p):
    area = number(p, 'area_m2', positive=True)
    height = number(p, 'height_m', positive=True)
    warning_h, control_h = height/2, height*2/3
    displacement_w = number(p, 'displacement_warning_m3')
    displacement_c = number(p, 'displacement_control_m3')
    if displacement_w > area*warning_h or displacement_c > area*control_h or displacement_c < displacement_w:
        raise ValueError('displacement volumes inconsistent with area and liquid heights')
    if displacement_c-displacement_w > area*(control_h-warning_h):
        raise ValueError('incremental displacement exceeds volume between warning and control heights')
    return dict(warning_height_m=warning_h, control_height_m=control_h,
                warning_volume_m3=area*warning_h-displacement_w,
                control_volume_m3=area*control_h-displacement_c), 'V(h)=area_m2*h-displacement_at_h; warning=H/2; control=2H/3', [
        '仅适用于平底、规则截面围堰；1/2、2/3来自本项目预案操作要求，并非通用设计阈值。',
        '输出为对应液位总容积，未扣围堰已有积液；不构成防火堤设计合规结论。']


def leak(p):
    rate, duration = number(p, 'rate_kg_s'), number(p, 'duration_s')
    inventory = number(p, 'available_mass_kg')
    density = number(p, 'density_kg_m3', positive=True)
    released = min(rate*duration, inventory)
    return dict(released_kg=released, released_m3=released/density,
                inventory_limited=rate*duration > inventory), 'released_kg=min(rate_kg_s*duration_s,available_mass_kg); V=mass/density', [
        '速率须由适用释放模型或实测确认；仅按恒定速率积分。体积为输入密度条件下液体等效体积，不是气云扩散体积。']


def treatment(p):
    v = {key: number(p, key) for key in p}
    ca, cn, fn, limit = (v[k] for k in ('accident_mg_l', 'normal_mg_l', 'normal_flow_m3_h', 'max_mixed_mg_l'))
    if cn > limit:
        raise ValueError('normal concentration already exceeds limit; dilution remediation is outside this model')
    concentration_flow = fn*(limit-cn)/(ca-limit) if ca > limit else None
    load_flow = v['spare_load_kg_h']*1000/ca if ca > 0 else None
    bounds = [v['hydraulic_spare_m3_h']] + [x for x in (concentration_flow, load_flow) if x is not None]
    allowed = min(bounds)
    duration = v['accident_volume_m3']/allowed if allowed > 0 else (0 if v['accident_volume_m3'] == 0 else None)
    mixed = (ca*allowed+cn*fn)/(allowed+fn) if allowed+fn > 0 else None
    return dict(concentration_limit_flow_m3_h=concentration_flow, load_limit_flow_m3_h=load_flow,
                allowed_flow_m3_h=allowed, mixed_mg_l=mixed, duration_h=duration,
                added_load_kg_h=ca*allowed/1000), (
        'Fconc=Fn*(Climit-Cn)/(Ca-Climit) if Ca>Climit; Fload=1000*spare_load/Ca; '
        'F=min(Fconc,Fload,hydraulic_spare); hours=volume/F'), [
        '单一污染因子、充分混合、不发生反应的筛算；剩余负荷须已扣正常负荷。',
        '实际加入量还受其他污染因子、毒性、pH、生化及预处理条件限制，须另行核定。']


def travel(p):
    distance = number(p, 'distance_m')
    velocity = number(p, 'velocity_m_s', positive=True)
    seconds = distance/velocity
    return dict(time_seconds=seconds, time_minutes=seconds/60, time_hours=seconds/3600), 'time_seconds=distance_m/velocity_m_s', [
        '沿实际水流路径、恒定平均流速的平流时间估算；不是污染前锋或峰值到达时间，不预测浓度或疏散范围。']


OPERATIONS = {
    'q': (q_value, ('medium', 'confirmed_complete', 'substances')),
    'm': (m_value, ('medium', 'confirmed_complete', 'process_score', 'indicators')),
    'accident_water': (accident_water, ('leak_m3', 'fire_flow_l_s', 'fire_duration_h', 'rain_mm',
        'catchment_m2', 'runoff_coefficient', 'other_flow_m3_h', 'other_duration_h',
        'transferable_m3', 'pool_total_m3', 'pool_occupied_m3', 'pool_reserved_m3')),
    'bund': (bund, ('area_m2', 'height_m', 'displacement_warning_m3', 'displacement_control_m3')),
    'leak': (leak, ('rate_kg_s', 'duration_s', 'available_mass_kg', 'density_kg_m3')),
    'treatment': (treatment, ('accident_mg_l', 'normal_mg_l', 'normal_flow_m3_h',
        'max_mixed_mg_l', 'hydraulic_spare_m3_h', 'spare_load_kg_h', 'accident_volume_m3')),
    'travel': (travel, ('distance_m', 'velocity_m_s')),
}


def finite_tree(value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError('numeric overflow; input magnitude outside supported range')
    if isinstance(value, dict):
        for v in value.values():
            finite_tree(v)
    elif isinstance(value, list):
        for v in value:
            finite_tree(v)


def calculate(job):
    """Return one result, including errors; no exception for malformed user input."""
    result = dict(id=job.get('id') if isinstance(job, dict) else None, status='invalid')
    try:
        missing = fields(job, ('id', 'kind', 'parameters'))
        if missing:
            raise Missing(missing)
        text(job, 'id')
        kind = text(job, 'kind')
        result['kind'] = kind
        if kind not in OPERATIONS:
            raise ValueError('unknown calculation kind')
        operation, required = OPERATIONS[kind]
        p = job['parameters']
        if kind in HJ941_OPERATIONS:
            missing = hj941_required_fields(kind, p)
        elif kind in EXTRA_OPERATIONS:
            missing = required_fields(kind, p)
        else:
            missing = fields(p, required)
        if missing:
            raise Missing(missing)
        values, formula, warnings = operation(p)
        finite_tree(values)
        review = (
            ((kind in ('q', 'm') or kind in EXTRA_OPERATIONS or kind in HJ941_OPERATIONS)
             and not p['confirmed_complete'])
            or (kind == 'treatment' and values['duration_h'] is None)
            or values.get('review_required', False)
        )
        result.update(status='needs_review' if review else 'computed', values=values,
                      formula=formula, substituted_parameters=p, warnings=warnings,
                      calculation_version='1.1', scope='screening_only')
        if kind in ('q', 'm') or kind in HJ941_OPERATIONS:
            result['basis'] = dict(standard=STANDARD, url=STANDARD_URL)
        elif kind in ('e_air', 'e_water', 'risk_grade', 'enterprise_risk'):
            result['basis'] = dict(standard=STANDARD, url=STANDARD_URL)
        elif kind in ('channel_capacity', 'pipe_capacity'):
            result['basis'] = dict(method='SI Manning uniform flow', url=MANNING_URL)
    except Missing as exc:
        result.update(status='missing_parameters', missing_parameters=exc.names)
    except (ValueError, TypeError, OverflowError, ZeroDivisionError) as exc:
        result.update(status='invalid', error=str(exc))
    return result


# Keep registration additive for the CLI and document service.
from .assessments import EXTRA_OPERATIONS, MANNING_URL, required_fields
OPERATIONS.update(EXTRA_OPERATIONS)
from .hj941_ops import OPERATIONS as HJ941_OPERATIONS
from .hj941_ops import required_fields as hj941_required_fields
OPERATIONS.update(HJ941_OPERATIONS)
