"""对企业资料目录跑一遍事实提取（DOCX、PDF）。

产物落在  data/enterprise-facts/<task_id>/ ：
  facts.json / facts.md / writing-materials.json / writing-materials.md /
  knowledge.json / source-manifest.json / parsed-reports.json /
  extraction-issues.json / unresolved-candidates.json / reuse-catalog.json

用法（在 emergency-plan-backend-20261113 目录下执行）:
    ..\\.venv\\Scripts\\python.exe run_extract.py [--ocr] [--model]

  --ocr     识别 DOCX 内嵌图片文字（明显变慢，需本地 OCR）
  --model   启用 DeepSeek 模型提取（事实 + 关系 + 复用判定），会产生模型费用
（venv 位于上一级目录 C:\\Users\\奕\\Desktop\\传\\应急预案项目\\.venv）
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND / "services" / "api"))
# OCR fallback spawns `python -m app.reference_library.ocr_worker`; child
# processes only see PYTHONPATH, not this process's sys.path.
_child_path = str(BACKEND / "services" / "api")
_existing_path = os.environ.get("PYTHONPATH")
os.environ["PYTHONPATH"] = _child_path + (os.pathsep + _existing_path if _existing_path else "")

from fastapi import HTTPException  # noqa: E402

from app.config import Settings, load_dotenv  # noqa: E402
from app.enterprise_facts.pipeline import MAX_INPUT_BYTES  # noqa: E402
from app.enterprise_facts.upload import process_uploads  # noqa: E402

DEFAULT_COMPANY = "山东省云隧新材料科技有限公司"


SUPPORTED_SUFFIXES = {".docx", ".pdf"}


def discover_documents(doc_dir: Path) -> list[tuple[str, Path]]:
    """收集目录内全部支持的资料（DOCX、PDF，跳过 Word 锁文件），不写死文件名。"""
    return [(path.name, path.resolve()) for path in sorted(doc_dir.iterdir())
            if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
            and not path.name.startswith("~$")]


def main() -> int:
    parser = argparse.ArgumentParser(description="跑一遍企业事实提取")
    parser.add_argument("--ocr", action="store_true", help="识别 DOCX 内嵌图片文字（明显变慢，需本地 OCR）")
    parser.add_argument("--model", action="store_true", help="启用 DeepSeek 模型提取（事实+关系+复用，会产生费用）")
    parser.add_argument("--max-fact-units", type=int, default=200, help="事实模型最多处理单元数，默认覆盖全部")
    parser.add_argument("--max-relation-units", type=int, default=60, help="关系模型最多处理单元数，1-100")
    parser.add_argument("--workers", type=int,
                        default=int(os.getenv("FACTS_WORKERS", "6")),
                        help="模型调用并发数（默认 6；DeepSeek 实测 8 路无 429）")
    parser.add_argument("--doc-dir", type=Path, default=None,
                        help="测试文档目录（默认 DOC_DIR 环境变量或当前目录下的「测试文档」）")
    parser.add_argument("--company", default=DEFAULT_COMPANY, help="企业名称")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    load_dotenv(BACKEND)
    settings = Settings.from_env()
    if args.max_fact_units > settings.extract_max_fact_units:
        parser.error(f"--max-fact-units 超过上限 {settings.extract_max_fact_units}"
                     f"（可用环境变量 EXTRACT_MAX_FACT_UNITS 调高）")
    data_dir = settings.data_dir
    if not data_dir.is_absolute():
        data_dir = (BACKEND / data_dir).resolve()

    doc_dir = (args.doc_dir or Path(os.getenv("DOC_DIR") or (Path.cwd() / "测试文档"))).resolve()
    files = discover_documents(doc_dir)
    if not files:
        print(f"[错误] 目录中没有可提取的 DOCX/PDF: {doc_dir}", file=sys.stderr)
        return 2
    limit_mib = MAX_INPUT_BYTES // (1024 * 1024)
    oversized = [(name, path) for name, path in files if path.stat().st_size > MAX_INPUT_BYTES]
    for name, _ in oversized:
        print(f"[跳过] {name} 超过单文件 {limit_mib} MiB 解析上限，请压缩或拆分后重试", file=sys.stderr)
    if oversized:
        files = [(name, path) for name, path in files if path.stat().st_size <= MAX_INPUT_BYTES]
    if not files:
        print(f"[错误] 目录中没有不超过 {limit_mib} MiB 的 DOCX/PDF: {doc_dir}", file=sys.stderr)
        return 2

    fact_model = relation_model = reuse_model = None
    if args.model:
        from app.model_config import create_extraction_model
        try:
            fact_model = create_extraction_model()
        except ValueError as exc:
            print(f"[错误] 模型配置无效: {exc}", file=sys.stderr)
            return 2
        relation_model = fact_model
        reuse_model = fact_model

    print(f"开始资料提取：共 {len(files)} 份文档，company_name={args.company}，"
          f"ocr={args.ocr}，model={args.model}，workers={args.workers}")
    try:
        result = process_uploads(
            files=files,
            data_dir=data_dir,
            company_name=args.company,
            fact_model=fact_model,
            max_fact_units=args.max_fact_units if fact_model is not None else None,
            max_fact_units_ceiling=settings.extract_max_fact_units,
            auto_fact_units=settings.extract_auto_fact_units,
            relation_model=relation_model,
            max_relation_units=args.max_relation_units,
            reuse_model=reuse_model,
            reuse_max_items=settings.reuse_max_items,
            docx_ocr=args.ocr,
            max_workers=args.workers,
        )
    except HTTPException as exc:
        print(f"[失败] HTTP {exc.status_code}: {exc.detail}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[失败] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    print()
    print("任务产物目录:", data_dir / "enterprise-facts" / result["task_id"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
