"""python -m app.enterprise_facts.cli build --task TASK.json --output NEW_DIR."""
from __future__ import annotations

import argparse
import logging
from pathlib import Path

from langchain_openai import ChatOpenAI

from app.model_config import ExtractionChatSettings

from .output import write_outputs
from .pipeline import build_facts, load_task

logger = logging.getLogger(__name__)


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="enterprise-facts")
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="从显式绑定的目标企业 DOC、DOCX、PDF、DWG 提取事实候选")
    build.add_argument("--task", required=True)
    build.add_argument("--output", required=True)
    build.add_argument("--with-model", action="store_true", help="使用已配置的 DeepSeek 提出额外候选，会产生模型费用")
    build.add_argument("--max-model-units", type=int)
    build.add_argument("--exclude-images", action="store_true")
    build.add_argument("--docx-ocr", action="store_true", help="识别 DOCX 内嵌图片文字，作为待核实候选来源；明显变慢")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    if args.max_model_units is not None and (not args.with_model or args.max_model_units < 1):
        logger.error("--max-model-units 必须为正整数且与 --with-model 一起使用")
        return 2
    output = Path(args.output)
    if output.exists() or not output.parent.is_dir():
        logger.error("输出目录已存在或父目录不存在")
        return 4
    try:
        task_path = Path(args.task).resolve(strict=True)
        task = load_task(task_path)
    except ValueError as exc:
        logger.error("任务格式无效：%s", type(exc).__name__)
        return 2
    except OSError as exc:
        logger.error("任务文件无法读取：%s", type(exc).__name__)
        return 4
    model, model_id = None, None
    if args.with_model:
        try:
            settings = ExtractionChatSettings.from_env()
            model_id = settings.chat_model
            model = ChatOpenAI(api_key=settings.api_key, base_url=settings.base_url, model=settings.chat_model,
                temperature=0.1, timeout=settings.timeout, max_retries=1, use_responses_api=False,
                extra_body={"thinking": {"type": "disabled"}, "max_tokens": 8000})
        except ValueError:
            logger.error("聊天模型配置缺失或无效")
            return 2
    try:
        facts, reports = build_facts(task, task_path.parent, model=model,
            max_model_units=args.max_model_units, exclude_images=args.exclude_images,
            docx_ocr=args.docx_ocr)
        facts.run["model_id"] = model_id
        write_outputs(facts, reports, output)
        logger.info("事实输出完成：候选 %s，未解决候选 %s，状态 %s", facts.run["candidate_count"], len(facts.unresolved_candidates), facts.run["status"])
        return 0 if facts.run["status"] == "complete" else 3
    except Exception as exc:
        logger.error("事实提取或输出失败：%s", type(exc).__name__)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
