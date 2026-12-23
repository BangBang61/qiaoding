"""命令行入口：发现 WeKnora 资源、逐阶段生成、渲染 docx。

用法（在 ai-emergency-plan 目录，PYTHONPATH=services/api）：
  python -m app.generation.cli list-agents
  python -m app.generation.cli list-kbs
  python -m app.generation.cli generate --facts-task-id UUID --stage 1 --title 企业预案
  python -m app.generation.cli run --legacy --stage 12 --var 专项方向=大气污染 --title 企业预案 --facts 企业依据.md
  python -m app.generation.cli render <内容.md> [--out 输出.docx] [--template 样稿.docx]
"""
import argparse
import json
import os
import sys
from pathlib import Path

from app.config import load_dotenv
from app.document_types import DOCUMENT_TYPES, get_spec
from app.exports.cleanup import clean_docx
from app.generation.orchestrator import GenerationOptions, generate_stage
from app.generation.materials import chapter_context
from app.generation.stages import get_stage
from app.generation.weknora_client import WeKnoraClient, WeKnoraError
from app.table_refs import TableReferenceError

DEFAULT_BASE_URL = "http://localhost:8080/api/v1"
DEFAULT_AGENT_NAME = "我的RAG 问答"
DEFAULT_KB_NAME = "应急预案"


def _parse_kb_ids(raw: list[str] | None) -> list[str]:
    """合并 --kb-id（可重复）与逗号分隔值。"""
    ids: list[str] = []
    for item in raw or []:
        ids.extend(part for part in item.split(",") if part)
    return ids


def build_client(args) -> WeKnoraClient:
    base_url = args.base_url or os.getenv("WEKNORA_BASE_URL") or DEFAULT_BASE_URL
    api_key = args.api_key or os.getenv("WEKNORA_API_KEY", "")
    if not api_key:
        raise WeKnoraError("缺少 API Key：用 --api-key 或环境变量 WEKNORA_API_KEY 提供")
    return WeKnoraClient(base_url, api_key, timeout=args.timeout)


def resolve_agent(client: WeKnoraClient) -> dict:
    agents = client.list_agents()
    if not agents:
        raise WeKnoraError("未找到任何智能体，请先在 WeKnora 前端创建")
    custom = [a for a in agents if not a.get("is_builtin")]
    pool = custom or agents
    for agent in pool:
        if (agent.get("name") or "") == DEFAULT_AGENT_NAME:
            return agent
    raise WeKnoraError("未找到预案智能体，请显式配置 WEKNORA_AGENT_ID 或 --agent-id")


def resolve_kbs(client: WeKnoraClient) -> list[dict]:
    kbs = client.list_knowledge_bases()
    if not kbs:
        return []
    for kb in kbs:
        if (kb.get("name") or "") == DEFAULT_KB_NAME:
            return [kb]
    raise WeKnoraError("未找到应急预案知识库，请显式配置 WEKNORA_KB_IDS 或 --kb-id")


def resolve_ids(client: WeKnoraClient, args):
    """确定 agent_id 与 knowledge_base_ids；优先显式参数，其次 .env，最后自动发现。"""
    agent_id = args.agent_id or os.getenv("WEKNORA_AGENT_ID", "")
    if agent_id:
        agent_name = agent_id
    else:
        agent = resolve_agent(client)
        agent_id, agent_name = agent["id"], agent.get("name", agent["id"])

    kb_ids = _parse_kb_ids(args.kb_id)
    if not kb_ids:
        env_kb = os.getenv("WEKNORA_KB_IDS", "")
        kb_ids = [part for part in env_kb.split(",") if part]
    kb_names = []
    if not kb_ids:
        for kb in resolve_kbs(client):
            kb_ids.append(kb["id"])
            kb_names.append(kb.get("name", kb["id"]))
    return agent_id, agent_name, kb_ids, kb_names


def _stage_numbers(spec: str, document_type: str = 'emergency_plan') -> list[int]:
    spec = spec.strip().lower()
    stages = get_spec(document_type).stages
    if spec in ("all", "全部"):
        return [s.number for s in stages]
    if ".." in spec:
        start, _, end = spec.partition("..")
        numbers = list(range(int(start), int(end) + 1))
    else:
        numbers = [int(spec)]
    maximum = len(stages)
    if not numbers or any(n < 1 or n > maximum for n in numbers):
        raise ValueError(f"阶段范围必须为1..{maximum}且起点不大于终点")
    return numbers


def cmd_list_agents(args):
    client = build_client(args)
    for agent in client.list_agents():
        mark = "内置" if agent.get("is_builtin") else "自定义"
        print(f"{agent.get('id')}\t{mark}\t{agent.get('name')}")
    return 0


def cmd_list_kbs(args):
    client = build_client(args)
    for kb in client.list_knowledge_bases():
        print(f"{kb.get('id')}\t{kb.get('name')}\t知识数={kb.get('knowledge_count')}")
    return 0


def cmd_run(args):
    if not args.legacy:
        raise ValueError('旧文本 run 须显式 --legacy；正式生成请用 generate --facts-task-id TASK_ID')
    numbers = _stage_numbers(args.stage)
    variables = {}
    for item in args.var or []:
        key, separator, value = item.partition("=")
        if not separator or not key or not value:
            raise ValueError("--var 使用 key=value 格式且取值不能为空")
        variables[key] = value
    if 12 in numbers and not variables.get("专项方向"):
        raise ValueError("阶段12需要 --var 专项方向=具体方向；多个方向分别运行")
    client = build_client(args)
    agent_id, agent_name, kb_ids, kb_names = resolve_ids(client, args)
    chapter1_kb_ids = (_parse_kb_ids(args.chapter1_kb_id)
                       or _parse_kb_ids([os.getenv("WEKNORA_CHAPTER1_KB_IDS", "")]))
    print(f"智能体：{agent_name}（{agent_id}）")
    if kb_ids:
        labels = ", ".join(kb_names) if kb_names else ", ".join(kb_ids)
        print(f"知识库：{labels}")
    if chapter1_kb_ids:
        print(f"第一章知识库：{', '.join(chapter1_kb_ids)}")

    facts = Path(args.facts).read_text(encoding="utf-8") if args.facts else ""
    prior = Path(args.prior_context).read_text(encoding="utf-8") if args.prior_context else ""

    options = GenerationOptions(
        agent_id=agent_id,
        knowledge_base_ids=kb_ids,
        report_title=args.title,
        facts=facts,
        prior_context=prior,
    )
    failures: list[tuple[int, Exception]] = []
    for number in numbers:
        stage = get_stage(number)
        # 第一章：案例库与法律法规标准库并用；法规库单独检索、单独引用。
        legal_kb_ids = chapter1_kb_ids if number == 1 else []
        options.legal_knowledge_base_ids = list(legal_kb_ids)
        options.knowledge_base_ids = list(dict.fromkeys([*kb_ids, *legal_kb_ids]))
        print(f"\n===== 阶段 {stage.number:02d} {stage.name} =====")
        try:
            result = generate_stage(
                client, stage, options, output_dir=args.out_dir, variables=variables
            )
            print(f"已写入：{result.path}（{len(result.text)} 字符，引用 {len(result.references)} 条）")
            options.prior_context = chapter_context(options.prior_context + "\n" + result.text, budget=4000)
            if args.print:
                print(result.text)
        except (WeKnoraError, KeyError, ValueError, OSError) as error:
            failures.append((stage.number, error))
            print(f"阶段 {stage.number:02d} 失败：{error}", file=sys.stderr)
    if failures:
        print(f"\n共 {len(failures)} 个阶段失败：", file=sys.stderr)
        for number, error in failures:
            print(f"  阶段 {number:02d}：{error}", file=sys.stderr)
        return 1
    return 0


def cmd_generate(args):
    """Use the same validated task workflow as POST /plans/generate."""
    from dataclasses import replace
    from app.config import Settings
    from app.generation.contracts import PlanRequest
    from app.generation.service import PlanWriter
    settings = Settings.from_env()
    overrides = {'weknora_timeout': args.timeout}
    if args.data_dir:
        overrides['data_dir'] = Path(args.data_dir)
    if args.base_url:
        overrides['weknora_base_url'] = args.base_url
    if args.api_key:
        overrides['weknora_api_key'] = args.api_key
    settings = replace(settings, **overrides)
    if args.resume:
        from app.generation.resume import resume_plan
        result = resume_plan(settings, args.resume)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['status'] == 'draft' else 1
    if not args.facts_task_id or not args.title:
        raise ValueError('正式生成需要 --facts-task-id 与 --title，或用 --resume <RUN_ID> 续跑')
    request_overrides = {}
    if args.supplement_external_contacts is not None:
        request_overrides['supplement_external_contacts'] = args.supplement_external_contacts
    if getattr(args, 'supplement_historical_cases', None) is not None:
        request_overrides['supplement_historical_cases'] = args.supplement_historical_cases
    request = PlanRequest(title=args.title, facts_task_id=args.facts_task_id,
                          company_name=args.company_name, document_type=args.document_type,
                          facts_snapshot_run_id=args.facts_snapshot_run_id,
                          risk_assessment_run_id=getattr(args, 'risk_assessment_run_id', None),
                          stages=_stage_numbers(args.stage, args.document_type),
                          directions=args.direction or [], supplement_facts=not args.no_supplement,
                          **request_overrides)
    result = PlanWriter(settings).generate(request)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['status'] == 'draft' else 1


def _ensure_figures(markdown: Path, output: Path, figures_dir=None,
                    document_type: str | None = None) -> None:
    """导出后自动补图：固定图直接用随包图片，其余缺索引先规划，再渲染并替换占位。

    失败只提示，不阻断 Word 导出；已有索引时只补渲染，不重复调用模型。
    """
    from app.config import Settings
    settings = Settings.from_env()
    directory = Path(figures_dir) if figures_dir else markdown.parent / 'figures'
    try:
        text = markdown.read_text(encoding='utf-8')
        from app.figures.contracts import has_figure_placeholder
        from app.figures.fixed import merge_fixed_records, prepare_fixed_figures
        plan_markdown, fixed_records = prepare_fixed_figures(
            text, document_type, directory)
        if not has_figure_placeholder(plan_markdown) and not fixed_records:
            return
        from app.figures.service import ensure_figures, insert_index, load_index
        index = load_index(directory)
        if (index is None and not settings.figures_enabled
                and has_figure_placeholder(plan_markdown)):
            print('图件：未开启 FIGURES_ENABLED 且没有图件索引，跳过（Word 保留占位）', file=sys.stderr)
            return
        if index is None and has_figure_placeholder(plan_markdown):
            from app.model_config import create_figure_model
            try:
                from app.figures.planpoint.integration import prepare_base_image
                prepare_base_image(directory)
            except Exception:
                pass
            model = create_figure_model()
            if model is None:
                print('图件：未配置 DEEPSEEK_API_KEY，使用模板默认文案（待人工审定）', file=sys.stderr)
            index = ensure_figures(
                plan_markdown, directory, model=model,
                max_calls=settings.figures_max_calls,
            )
        if fixed_records:
            from app.storage import atomic_json
            index = merge_fixed_records(index, fixed_records)
            atomic_json(directory / 'index.json', index)
        if index is None:
            return
        rendered = [item for item in index.get('figures', []) if item.get('status') == 'rendered']
        data = insert_index(output.read_bytes(), index, directory,
                            width_cm=settings.figures_width_cm,
                            max_height_cm=settings.figures_max_height_cm)
        # 未出图的占位段落不留“（占位）”字样：结构类连同图题删除，
        # 真实底图类保留图题供企业补图。
        from app.figures.insert import drop_unresolved_figures, verify_inserted_images
        data, unresolved = drop_unresolved_figures(data, index)
        output.write_bytes(data)
        from app.storage import atomic_json
        verification = verify_inserted_images(data, index)
        atomic_json(directory / 'verification.json', verification)
        if verification['missing']:
            print(f"图件字节校验未通过：{verification['missing']}", file=sys.stderr)
        print(f'已插入图件：{len(rendered)} 张；清除未出图占位 {len(unresolved["removed"])} 处')
    except Exception as exc:  # noqa: BLE001 - 图件失败不阻断 Word 导出
        print(f'图件自动生成/插入失败，保留原 Word 占位：{type(exc).__name__}', file=sys.stderr)


def _apply_reuse_tables(markdown: Path, output: Path) -> None:
    """Insert frozen source tables after figures; a missing catalog is a no-op."""
    try:
        from app.reuse.service import insert_tables, load_run_catalog
        from app.storage import atomic_json
        catalog = load_run_catalog(markdown.parent)
        if not catalog:
            return
        data, report = insert_tables(output.read_bytes(), catalog)
        output.write_bytes(data)
        atomic_json(markdown.parent / 'reuse-report.json', report)
        print(f"已插入复用表格：{len(report['inserted'])} 张", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - reuse must not block Word export
        print(f'复用表格插入失败，保留原 Word 占位：{type(exc).__name__}', file=sys.stderr)


def _finish_document(markdown: Path, output: Path, data: bytes, onsite: dict, figures_dir=None,
                     *, standard_report: dict | None = None, include_toc: bool = True,
                     document_type: str | None = None):
    """Publish only after mandatory onsite insertion succeeds."""
    import tempfile
    from app.exports.onsite import insert_onsite_tables, OnsiteExportError
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.onsite-export-', dir=output.parent) as tmp:
        temporary = Path(tmp) / output.name
        temporary.write_bytes(data)
        _ensure_figures(markdown, temporary, figures_dir, document_type=document_type)
        _apply_reuse_tables(markdown, temporary)
        from app.fixed_tables import FixedTableError, insert_fixed_tables
        try:
            fixed_data, _fixed_report = insert_fixed_tables(
                temporary.read_bytes(), document_type)
            temporary.write_bytes(fixed_data)
        except FixedTableError as exc:
            raise WeKnoraError(str(exc)) from None
        try: data, _ = insert_onsite_tables(temporary.read_bytes(), onsite)
        except OnsiteExportError as exc: raise WeKnoraError(str(exc)) from None
        cleaned = clean_docx(data)
        from app.exports.normalize import normalize_word2007
        if include_toc:
            from app.exports.toc import mark_update_fields, update_toc
            updated = update_toc(cleaned)
            cleaned = updated if updated is not None else mark_update_fields(cleaned)
        temporary.write_bytes(normalize_word2007(cleaned))
        if standard_report and (standard_report.get('numbers') or standard_report.get('expanded')):
            from app.storage import atomic_json
            atomic_json(markdown.parent / 'standard-blocks-report.json', standard_report)
        os.replace(temporary, output)


def cmd_render(args):
    from app.exports.v8 import (chinese_month, normalize_heading_tags,
                                normalize_table_captions, render_bytes,
                                render_profile_for, title_without_company,
                                validate_template_outputs)
    from app.exports.onsite import load_onsite_bundle, prepare_onsite_export, OnsiteExportError
    from app.exports.docx import export_plan
    from app.standard_blocks.parser import StandardBlockError
    spec = get_spec(getattr(args, 'document_type', 'emergency_plan'))
    template = args.template or os.getenv(spec.template_env, spec.template_default)
    out = args.out or str(Path(args.md).with_name(Path(args.md).stem + "_渲染.docx"))
    if template: validate_template_outputs(Path(template), Path(out))
    markdown_path = Path(args.md)
    markdown = markdown_path.read_text(encoding='utf-8')
    bundle_path = Path(args.onsite_data) if getattr(args, 'onsite_data', None) else Path(args.md).with_suffix('.onsite.json')
    fill, expected_m = ({}, {})
    if spec.key == 'risk_assessment':
        from app.standard_blocks.fill import load_markdown_fill
        fill, expected_m = load_markdown_fill(markdown_path)
    standard_report = {}
    try:
        copy, onsite = prepare_onsite_export(markdown, load_onsite_bundle(bundle_path))
        # 绑定哈希用原始 markdown 校验；重复章号只在渲染副本上收敛。
        from app.generation.references import collapse_repeated_chapter_references
        copy = collapse_repeated_chapter_references(copy)
        from app.exports.cleanup import renumber_flat_tables, strip_empty_tables
        copy = strip_empty_tables(copy)
        if spec.table_numbering == 'flat':
            copy = renumber_flat_tables(copy)
        if template:
            if spec.normalize_export_headings:
                copy = normalize_heading_tags(copy)
            if spec.normalize_table_captions:
                copy = normalize_table_captions(copy, correct_refs=True)
            data = render_bytes(
                copy, Path(template),
                title=(title_without_company(args.title, args.company_name)
                       if spec.title_without_company else args.title),
                company_name=args.company_name, plan_version=args.plan_version,
                compilation_date=(args.compilation_date
                                  or (chinese_month() if spec.fill_compilation_date else None)),
                profile=render_profile_for(spec.render_profile),
                standard_report=standard_report, fill=fill, expected_m=expected_m)
        else:
            data = export_plan(args.title or '突发环境事件应急预案', copy,
                               standard_report=standard_report,
                               fill=fill, expected_m=expected_m)
    except (OnsiteExportError, StandardBlockError, TableReferenceError) as exc:
        raise WeKnoraError(str(exc)) from None
    _finish_document(Path(args.md), Path(out), data, onsite, args.figures_dir,
                     standard_report=standard_report, include_toc=spec.include_toc,
                     document_type=spec.key)
    print(f"已渲染：{out}")
    return 0


def cmd_assemble(args):
    from app.exports.v8 import render_bytes, validate_template_outputs
    from app.generation.orchestrator import assemble_stages, discover_stage_files
    from app.generation.onsite_artifacts import assemble_onsite_bundle
    from app.exports.onsite import prepare_onsite_export
    from app.storage import atomic_json
    from app.standard_blocks.parser import StandardBlockError, prepare_standard_export

    out_dir = Path(args.out_dir)
    files = discover_stage_files(out_dir)
    if not files:
        raise WeKnoraError(f"{out_dir} 下没有「阶段*.md」文件")
    print("待组装文件（按顺序）：")
    for f in files:
        print(f"  {f.name}")

    content = assemble_stages(files)
    from app.generation.references import collapse_repeated_chapter_references
    content = collapse_repeated_chapter_references(content)
    try:
        bundle = assemble_onsite_bundle(files, content)
        copy, onsite = prepare_onsite_export(content, bundle)
        prepare_standard_export(copy)
    except ValueError as exc: raise WeKnoraError(str(exc)) from None
    assembled = Path(args.out)
    from app.standard_blocks.fill import load_markdown_fill
    fill, expected_m = load_markdown_fill(assembled)
    template = args.template or os.getenv("V8_TEMPLATE_DOCX", "")
    out_docx = Path(args.out_docx) if args.out_docx else assembled.with_suffix(".docx")
    if template:
        validate_template_outputs(Path(template), assembled, out_docx)
    assembled.parent.mkdir(parents=True, exist_ok=True)
    assembled.write_text(content, encoding="utf-8")
    if bundle is not None: atomic_json(assembled.with_suffix('.onsite.json'), bundle)
    else: assembled.with_suffix('.onsite.json').unlink(missing_ok=True)
    print(f"已组装：{assembled}（{len(files)} 个阶段，{len(content)} 字符）")

    standard_report = {}
    try:
        if template:
            data = render_bytes(copy, Path(template), title=args.title, company_name=args.company_name,
                   plan_version=args.plan_version, compilation_date=args.compilation_date,
                   standard_report=standard_report, fill=fill, expected_m=expected_m)
            _finish_document(assembled, out_docx, data, onsite, args.figures_dir,
                             standard_report=standard_report)
            print(f"已按V8样稿渲染：{out_docx}")
        elif args.out_docx:
            from app.exports.docx import export_plan
            out_docx = Path(args.out_docx)
            data = export_plan(args.title, copy, standard_report=standard_report,
                               fill=fill, expected_m=expected_m)
            _finish_document(assembled, out_docx, data, onsite, args.figures_dir,
                             standard_report=standard_report)
            print(f"已导出：{out_docx}")
    except StandardBlockError as exc:
        raise WeKnoraError(str(exc)) from None
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="app.generation.cli", description="多阶段预案生成 CLI")
    parser.add_argument("--base-url", help="WeKnora API 根地址（默认 http://localhost:8080/api/v1）")
    parser.add_argument("--api-key", help="WeKnora X-API-Key（或环境变量 WEKNORA_API_KEY）")
    parser.add_argument("--timeout", type=float, default=float(os.getenv("WEKNORA_TIMEOUT", "300")))
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list-agents", help="列出智能体").set_defaults(func=cmd_list_agents)
    sub.add_parser("list-kbs", help="列出知识库").set_defaults(func=cmd_list_kbs)

    official = sub.add_parser('generate', help='正式生成：读取已上传的企业任务，准备需求、生成章节及保存报告')
    official.add_argument('--document-type', choices=list(DOCUMENT_TYPES), default='emergency_plan')
    official.add_argument('--facts-snapshot-run-id')
    official.add_argument('--risk-assessment-run-id',
                          help='编制说明专用：关联已完成的风险评估报告运行，以其风险等级结论作为唯一来源')
    official.add_argument('--facts-task-id')
    official.add_argument('--title')
    official.add_argument('--company-name')
    official.add_argument('--stage', default='all')
    official.add_argument('--direction', action='append', help='专项方向，可重复；阶段12必填')
    official.add_argument('--data-dir', help='企业任务所在数据目录；默认 DATA_DIR')
    official.add_argument('--resume', metavar='RUN_ID',
                          help='续跑 partial run：复用已完成章节与准备数据，只重跑失败章节')
    official.add_argument('--no-supplement', action='store_true', help='仅匹配已有事实，仍执行需求准备')
    official.add_argument('--supplement-external-contacts', action=argparse.BooleanOptionalAction,
                          default=None,
                          help='联网补查8.1节外部联络缺项，需求模式下默认开启；用 --no-supplement-external-contacts 关闭')
    official.add_argument('--supplement-historical-cases', action=argparse.BooleanOptionalAction,
                          default=None,
                          help='风险评估第4章联网检索同类企业历史事件，默认开启；用 --no-supplement-historical-cases 关闭')
    official.set_defaults(func=cmd_generate)

    run = sub.add_parser("run", help="旧文本编排（须显式 --legacy）")
    run.add_argument('--legacy', action='store_true', help='显式使用不绑定任务的旧编排')
    run.add_argument("--stage", required=True, help="阶段号，如 1、1..13、all")
    run.add_argument("--agent-id", help="智能体 ID（优先环境变量，其次查找「我的RAG 问答」）")
    run.add_argument("--kb-id", action="append", help="知识库 ID，可重复（优先环境变量，其次查找「应急预案」）")
    run.add_argument("--chapter1-kb-id", action="append",
                     help="第一章法律法规标准库 ID，可重复（优先本参数，其次 WEKNORA_CHAPTER1_KB_IDS）")
    run.add_argument("--title", required=True, help="本企业的预案标题")
    run.add_argument("--var", action="append", help="模板变量 key=value（如 --var 专项方向=大气污染）")
    run.add_argument("--facts", required=True, help="本企业的编写依据文件路径")
    run.add_argument("--prior-context", help="前序章节草稿文件路径")
    run.add_argument("--out-dir", default="output/current/stages")
    run.add_argument("--print", action="store_true", help="在终端打印生成正文")
    run.set_defaults(func=cmd_run)

    render = sub.add_parser("render", help="把带〔层级〕标签的 .md 渲染成 docx")
    render.add_argument("md", help="内容 .md 路径")
    render.add_argument("--out", help="输出 docx（默认同名 _渲染.docx）")
    render.add_argument("--template", help="V8 样稿 docx 路径（默认环境变量 V8_TEMPLATE_DOCX）")
    render.add_argument('--document-type', choices=list(DOCUMENT_TYPES),
                        default='emergency_plan', help='风险评估使用独立样稿和标题归一化')
    render.add_argument('--onsite-data', help='与Markdown版本匹配的现场处置方案数据包')
    render.add_argument('--title', help='当前预案完整标题，用于通用 V8 模板封面')
    render.add_argument('--figures-dir', help='图件索引目录（默认 Markdown 同级 figures/）')
    render.set_defaults(func=cmd_render)

    assemble = sub.add_parser("assemble", help="把各阶段 .md 拼成一份整篇，并可选渲染 docx")
    assemble.add_argument("--out-dir", default="output/current/stages", help="阶段 .md 所在目录")
    assemble.add_argument("--out", default="output/current/应急预案_完整.md", help="组装后内容 .md 路径")
    assemble.add_argument("--template", help="V8 样稿 docx 路径（默认环境变量 V8_TEMPLATE_DOCX；给出则按样稿渲染）")
    assemble.add_argument("--out-docx", help="输出 docx（默认=组装 md 同名 .docx）")
    assemble.add_argument("--title", default="突发环境事件应急预案", help="当前预案完整标题，用于 V8 封面及基础 Word 导出")
    assemble.add_argument('--figures-dir', help='图件索引目录（默认组装 Markdown 同级 figures/）')
    assemble.set_defaults(func=cmd_assemble)

    for command in (render, assemble):
        command.add_argument('--company-name', help='封面企业名称；省略时仅从标准预案标题推导')
        command.add_argument('--plan-version', help='封面预案版本号；省略时显示待填写')
        command.add_argument('--compilation-date', help='封面编制日期；省略时显示待填写')

    return parser


def main(argv: list[str] | None = None) -> int:
    import logging
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    # 阶段开始时刻靠 INFO 日志记录（record_stage_times.py 读取）。
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except (WeKnoraError, KeyError, ValueError, OSError) as error:
        print(f"错误：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
