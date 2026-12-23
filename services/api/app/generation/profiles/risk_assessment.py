"""Prompt and validation rules that belong to the risk-assessment report."""
from __future__ import annotations

from app.calculations.risk_grading import risk_conclusion, usable_calculations
from app.generation.risk_contract import (
    chapter3_risk_issue, chapter4_issue, chapter7_issue,
    required_derived_usage_issue)
from app.generation.table_carryforward import chapter5_issue, chapter6_issue

from .base import ReportProfile


RISK_EVALUATION_NOTE = (
    '【风险评估结论与缺项说明】本报告的评价结论及计算缺项须在对应正文位置说明，'
    '风险物质、参数及结论须保留来源依据与可读定位；这些要求优先于通用的'
    '“缺项只记机器块、正文省略、不说明资料出处”用语要求。'
    '第七章7.3有本次冻结台账可用等级时，按HJ 941-2018依据本次评价资料计算，'
    '写为本次评价结论，正文按【正式文稿用语】处理，不写审核或待核实类用语，'
    '也不得复述计算记录中的试算/待核实警告；正文等级及Q/M/E代码须与台账一致；'
    '仅有介质等级时说明为单介质或按现有介质评价。'
    '仅当没有冻结台账等级、只有源表Q<1结论时，7.3才须注明“按现有资料试算、待核实”。'
    '没有可用等级时，7.3须说明资料不足、风险等级待补充或无法判定，不得编造等级。'
    '同一提示只在本章结论处写一次，不得在每个小节重复。'
    '第四章计算缺参时说明无法量化的原因，允许有依据的定性分析；'
    '事故水源强小节仍须保留B-G3公式和变量定义，不得因缺参省略公式。'
    'derived_value的used_fact_ids填写该需求allowed_fact_ids中的真实计算ID，'
    '沿用其原始格式；不要求计算ID为32位十六进制。'
    '计算结果的审核状态不妨碍引用已执行的计算结果。'
)


def _grade_statement(conclusion):
    """One ledger-derived grade sentence shared by chapters three and seven."""
    computed = (conclusion or {}).get('computed') or {}
    grade = computed.get('grade')
    if not grade:
        return None
    text = f'企业突发环境事件风险等级为「{grade}」'
    expression = computed.get('expression')
    if expression:
        text += f'，表征为「{expression}」'
    if computed.get('scope') == 'medium':
        text += '（本次仅有介质等级，按现有介质评价）'
    return text


class RiskAssessmentProfile(ReportProfile):
    def enrich_prompt(self, parts, stage, options, phase):
        if phase == 'before_reuse':
            self._add_report_rules(parts, stage, options)
        elif phase == 'final':
            parts += ['', RISK_EVALUATION_NOTE]

    def _add_report_rules(self, parts, stage, options):
        parts += ['', '【风险评估报告规则】调查事实、计算结论和拟整改措施分别表述。'
                  '评价范围、厂区、时点和介质一致；不把缺参记为零，不用历史等级反推参数。'
                  'Q/M/E等计算仅使用冻结计算台账；依据不足说明影响，不自行补算或编造等级。'
                  '第七章展开适用公式、参数、单位、分项和汇总，正文以可读来源定位表述；'
                  '内部保留EF证据及计算ID用于校验，公开导出清理内部标记。'
                  '前序章节仅供衔接，不能替代冻结事实或作为新增企业事实。'
                  'KB引用只能使用当前章节检索结果中的编号；前序章节的工艺、物料、受体等事实使用'
                  '[EF-...]引用或直接叙述，不得把KB03-*等前序章节编号写入本章。']
        if stage.number == 1:
            parts += ['', '【第一章写作边界】本章只写环境风险防控背景和本次评估的目的、意义。'
                      '企业名称最多出现一次，可直接用报告标题中的企业名称；不写企业地址、项目名称、'
                      '原辅料、生产工艺、设施、受体、风险物质、风险等级等企业专属信息，'
                      '这些内容统一在第三章交代。不预设企业已开展自查自纠、已组织人员或已完成编制，'
                      '不承诺大幅降低突发环境事件发生率。']
        elif stage.number == 3:
            parts += ['', '【第三章写作边界】本章只做企业基础信息、受体、风险物质识别、工艺、'
                      '管理、防控与资源调查；风险物质识别表按评价口径列名称、最大存在量和来源依据。'
                      'Q合计、M评分、E分档的计算过程和明细留到第七章；本章风险等级小节只写等级词、'
                      '表征和依据，不展开计算台账、公式、分档代码或明细表。']
        elif stage.number == 4:
            parts += ['', '【第四章写作边界】4.2源强和4.3事故废水收集能力：本章计算台账有可用结果时，'
                      '必须列方法、公式、参数、单位、来源和结果，并在机器块引用对应计算ID；'
                      '台账缺参时说明无法量化的原因和结论边界，不编造泄漏孔径、时间、风速或源强。'
                      '4.2.3事故废水源强必须写【标准表：B-G3】（占位），由标准块展开事故水公式组'
                      '及V1—V5、Q消、t消定义，正文不重复写公式；台账没有事故水计算时，'
                      '公式和变量定义仍保留，正文说明缺参不代入计算，不得省略公式或手写替代。'
                      '4.3的“情景—污染物—途径—受体—防控措施—资源”对应表必须使用本章resources事实，'
                      '区分现有可用资源与外部待核实资源。']
        elif stage.number == 5:
            parts += ['', '【第五章情景引用边界】表5.2-1“对应情景”只能引用第四章表4.3-1已定义的S编号，'
                      '每个S编号对应的介质、污染物和事故类型以表4.3-1为准；'
                      '事故废水、排水和危废类条款不得引用大气情景S3/S4。']
        elif stage.number == 6:
            parts += ['', '【第六章承接边界】6.2整改实施计划表的项目编号、问题摘要和分期必须与'
                      '第五章表5.5-1逐项一致：第五章有几项就输出几行，不得遗漏、合并、改号或新增；'
                      '确需新增第五章未列的项目时，应在正文说明应先将该项目纳入第五章整改清单。']
        elif stage.number == 7:
            parts += ['', '【第七章表题格式】本章所有表题（Q计算表与标准表）一律逐字写'
                      '“表X-Y 标题〔表题〕”，X-Y保留字母占位，不得写表X-1、表X-10、'
                      '表7.1-1等具体编号；【标准表引用：ID】处不得另写表题；'
                      '内容表正文写“见下表”，不写表号。',
                      '【第七章Q表与台账口径】7.x.1的Q计算表只列该介质计算台账'
                      'contributions中已计入的物质，行名、最大存在量、临界量和分项比值按台账列示，'
                      '合计与台账q一致；台账excluded或未计入的物质只能在本节正文说明未计入原因，'
                      '不得写入Q表或参与合计。不同介质的物质清单不得合并；显示精度可按正文保留，'
                      '但不得另行补算或改写台账数值。Q计算表表题同样写“表X-Y …〔表题〕”。',
                      '【第七章标准表主块】Q≥1时，每个适用的标准表都要有且只有一个主块：'
                      '先写表题「表X-Y <表名>〔表题〕」，紧接下一行独占写【标准表：ID】（占位），不得空行；'
                      '同一块后出现处写【标准表引用：ID】。涉及大气环境时——'
                      '7.1.1写【标准表：B-G1】（占位）、【标准表：B-G2】（占位）；'
                      '7.1.2依次插主块B-T1（表题：企业生产工艺过程评估）、'
                      'B-T2（表题：企业大气环境风险防控措施与突发大气环境事件发生情况评估）、'
                      'B-T3（表题：企业生产工艺过程与环境风险控制水平类型划分）；'
                      '7.1.3插主块B-T4（表题：大气环境风险受体敏感程度类型划分）；'
                      '7.1.4插主块B-T5（表题：企业突发环境事件风险分级矩阵表）；'
                      '7.2.1只写【标准表引用：B-G1】、【标准表引用：B-G2】；'
                      '7.2.2只写【标准表引用：B-T1】、【标准表引用：B-T3】，'
                      '并插主块B-T6（表题：企业水环境风险防控措施及突发水环境事件发生情况评估）；'
                      '7.2.3插主块B-T7（表题：水环境风险受体敏感程度类型划分）；'
                      '7.2.4与7.3只写【标准表引用：B-T5】。'
                      '仅涉及水环境时，各主块改在7.2.x首次插表；Q<1(Q0)时不写B-T1~T7。'
                      '不得用【标准表引用】代替主块，也不得在两个小节重复插同一主块。',
                      '【第七章处罚调整口径】7.3.2只有在台账已有近三年处罚事实时才写具体适用情形；'
                      '台账未提供处罚情况、按默认不调整试算的，只写“本次按不调整处理”，'
                      '不得写“未发现”“无处罚”或“不存在调整情形”。']
        if stage.number in (3, 7) and options.fact_view is not None:
            conclusion = risk_conclusion(options.fact_view)
            statement = _grade_statement(conclusion)
            if statement:
                if stage.number == 3:
                    parts += [
                        '',
                        '【第三章风险等级结论】本次冻结台账已形成：' + statement + '。',
                        '3.1企业基本信息中的“风险等级”小节（按本章实际子节编号，通常为3.1.3或3.1.4）'
                        '直接写该等级，注明按《企业突发环境事件风险分级方法》（HJ 941-2018）依据本次资料评价；'
                        '只写等级词、表征和依据，不展开Q/M/E分档、公式、明细表或计算ID；'
                        '不得写“尚未形成”“待补充”，也不得把等级结论指向后续章节。'
                        '本章与第七章同源于同一份冻结台账、等级必然相同，直接写该等级，'
                        '不要写“与第七章一致”之类的跨章一致性说明。',
                    ]
                else:
                    parts += [
                        '',
                        '【第七章风险等级结论】本次冻结台账已形成：' + statement + '。',
                        '7.3.1风险等级确定和7.3.3风险等级表征直接写为该等级和表征，'
                        '7.1、7.2的Q/M/E计算、分档和依据按同一份台账展开，不得另定等级；'
                        '两章同源于同一份冻结台账、必然一致，不要写“与第三章一致”等跨章一致性说明。',
                    ]
            elif (conclusion or {}).get('q_blocked'):
                if stage.number == 3:
                    parts += [
                        '',
                        '【第三章风险等级结论】本次冻结台账未能形成风险等级：Q值因风险物质最大存在量'
                        '或临界量不完整而无法形成。',
                        '3.1企业基本信息中的“风险等级”小节须写“企业突发环境事件风险等级待补充/暂无法判定”，'
                        '并说明首要待补项为风险物质最大存在量与临界量；不得写一般/较大/重大或Q0。'
                        '此处“待补充”是等级结论本身，不受“正式文稿用语”中省略审核用语的约束。',
                    ]
                else:
                    parts += [
                        '',
                        '【第七章风险等级结论】本次冻结台账未能形成风险等级：Q值因风险物质最大存在量'
                        '或临界量不完整而无法形成。',
                        '7.1、7.2须写Q值因缺最大存在量/临界量无法形成、不给出Q数值或Q0判级；'
                        '7.3.1和7.3.3必须写“企业突发环境事件风险等级待补充/无法确定”，'
                        '不得写一般/较大/重大或Q0。此处“待补充”是等级结论本身，'
                        '不受“正式文稿用语”中省略审核用语的约束。',
                    ]

    def demand_prompt_note(self, stage):
        return RISK_EVALUATION_NOTE

    def validate_chapter(self, text, stage, options, prepared, checked):
        if stage.number == 7:
            entries = (usable_calculations(options.fact_view)
                       if options.fact_view is not None else {})
            conclusion = (risk_conclusion(options.fact_view)
                          if options.fact_view is not None else None)
            return chapter7_issue(
                text, conclusion, entries,
                require_standard=bool(getattr(options, 'require_standard_blocks', False)))
        if stage.number == 3 and options.fact_view is not None:
            return chapter3_risk_issue(text, risk_conclusion(options.fact_view))
        if stage.number == 6 and options.required_tables:
            return chapter6_issue(text, options.required_tables)
        if stage.number == 5 and options.required_tables:
            return chapter5_issue(text, options.required_tables)
        if stage.number == 4:
            issue = (required_derived_usage_issue(
                stage.number, checked.get('requirement_results'), prepared)
                if checked is not None else None)
            if issue:
                return issue
            return chapter4_issue(
                text,
                require_standard=bool(getattr(options, 'require_standard_blocks', False)))
        return None
