#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""打包四类报告生成脚本的交付 ZIP（应急预案 / 风险评估 / 编制说明 / 环境应急资源调查报告）。

默认排除企业数据、运行时缓存、日志和真实配置：
  - data/（仅保留 external-contacts/README.md 与 reference/msds/README.md 两个占位说明）
  - cache/、logs/、services/api/data/（地图瓦片缓存）
  - .env、*.log、*.pid、__pycache__/、*.pyc 等

打包前会重新生成包内 MANIFEST.json（除自身外全部文件的字节数与 SHA-256）。

用法（在包根目录或任意目录）：
    python scripts/package_delivery.py
    python scripts/package_delivery.py --output-dir D:/交付
    python scripts/package_delivery.py --name backend-generation-delivery-20261223-四类报告交付包
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

DEFAULT_NAME_PREFIX = "backend-generation-delivery"

# 顶层目录整目录排除
EXCLUDED_TOP_DIRS = {
    "data",
    "cache",
    "logs",
    "dist",
    ".git",
    ".svn",
    ".hg",
    ".venv",
    "venv",
    "env",
    "node_modules",
    ".idea",
    ".vscode",
    ".claude",
}

# 任意层级排除的目录名
EXCLUDED_DIR_NAMES = {
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    ".ipynb_checkpoints",
    ".tox",
    ".eggs",
    "htmlcov",
    "build",
    "*.egg-info",
}

# 任意层级排除的文件名/后缀
EXCLUDED_FILE_NAMES = {
    ".env",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
}
EXCLUDED_FILE_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.log",
    "*.pid",
    "*.tmp",
    "*.swp",
    "*.swo",
    "*.bak",
    "*.orig",
)

# 相对项目根目录的路径前缀排除（如地图瓦片缓存）
EXCLUDED_PATH_PREFIXES = (
    "services/api/data",
    "services/api/tmp",
    "services/api/logs",
)

# data/ 下需要保留的占位说明文件
DATA_PLACEHOLDERS = (
    "data/external-contacts/README.md",
    "data/reference/msds/README.md",
)


def project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def is_excluded_dir(rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if len(parts) == 1 and parts[0] in EXCLUDED_TOP_DIRS:
        return True
    name = parts[-1]
    if any(fnmatch.fnmatch(name, pat) for pat in EXCLUDED_DIR_NAMES if "*" in pat):
        return True
    return name in EXCLUDED_DIR_NAMES


def is_excluded_file(rel: Path) -> bool:
    name = rel.name
    rel_posix = rel.as_posix()
    if rel_posix in DATA_PLACEHOLDERS:
        return False
    if name in EXCLUDED_FILE_NAMES:
        return True
    if name.startswith(".env") and name != ".env.example":
        return True
    if any(fnmatch.fnmatch(name, pat) for pat in EXCLUDED_FILE_PATTERNS):
        return True
    if name.endswith(".egg-info") or name.endswith(".pyc"):
        return True
    for prefix in EXCLUDED_PATH_PREFIXES:
        if rel_posix == prefix or rel_posix.startswith(prefix + "/"):
            return True
    return False


def collect_files(root: Path) -> tuple[list[Path], list[Path]]:
    """返回 (待打包文件相对路径列表, 被排除的顶层/缓存目录示例)。"""
    files: list[Path] = []
    skipped: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        rel_dir = current.relative_to(root)
        if rel_dir == Path("."):
            rel_dir = Path()

        kept_dirs = []
        for d in sorted(dirnames):
            rel = rel_dir / d
            if is_excluded_dir(rel):
                skipped.append(rel)
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for f in sorted(filenames):
            rel = rel_dir / f
            if rel.as_posix() == "MANIFEST.json":
                # MANIFEST 由打包时重新生成
                continue
            if is_excluded_file(rel):
                continue
            files.append(rel)

    # data/ 整目录跳过，但保留两个占位说明文件
    for rel_str in DATA_PLACEHOLDERS:
        rel = Path(rel_str)
        if (root / rel).is_file() and rel not in files:
            files.append(rel)

    return sorted(set(files), key=lambda p: p.as_posix()), sorted(skipped)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_manifest(root: Path, files: list[Path], package_name: str) -> dict:
    entries = []
    for rel in files:
        p = root / rel
        entries.append(
            {
                "path": rel.as_posix(),
                "bytes": p.stat().st_size,
                "sha256": sha256_file(p),
            }
        )
    return {
        "package": package_name,
        "created": datetime.now().isoformat(timespec="seconds"),
        "file_count": len(entries),
        "excluded": [
            "data/（仅保留 external-contacts/README.md 与 reference/msds/README.md）",
            "cache/",
            "logs/",
            "services/api/data/",
            ".env",
            "__pycache__/、*.pyc、*.log、*.pid",
        ],
        "files": entries,
    }


def copy_files(root: Path, staging: Path, files: list[Path]) -> None:
    for rel in files:
        dst = staging / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, dst)
    # 即使 data 占位文件不存在，也创建占位目录结构
    for rel_str in DATA_PLACEHOLDERS:
        rel = Path(rel_str)
        if not (staging / rel).exists():
            (staging / rel.parent).mkdir(parents=True, exist_ok=True)


def zip_directory(staging: Path, zip_path: Path, top_name: str) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = zip_path.with_suffix(zip_path.suffix + ".tmp")
    if tmp_zip.exists():
        tmp_zip.unlink()
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(staging.rglob("*")):
            rel = path.relative_to(staging)
            arcname = (Path(top_name) / rel).as_posix()
            if path.is_dir():
                if not any(path.iterdir()):
                    zf.writestr(arcname + "/", b"")
            else:
                zf.write(path, arcname)
    if zip_path.exists():
        zip_path.unlink()
    tmp_zip.replace(zip_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="打包四类报告生成脚本交付 ZIP（排除企业数据与缓存）")
    parser.add_argument("--root", default=None, help="项目根目录，默认取脚本上级目录")
    parser.add_argument("--output-dir", default=None, help="ZIP 输出目录，默认 <root>/dist")
    parser.add_argument("--name", default=None, help="ZIP 名称（不含 .zip）及包内顶层目录名")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve() if args.root else project_root()
    if not (root / "services" / "api" / "app").is_dir():
        print(f"错误：{root} 不是预期的项目根目录（缺少 services/api/app）", file=sys.stderr)
        return 1

    date_str = datetime.now().strftime("%Y%m%d")
    name = args.name or f"{DEFAULT_NAME_PREFIX}-{date_str}-四类报告交付包"
    output_dir = Path(args.output_dir).resolve() if args.output_dir else root / "dist"
    zip_path = output_dir / f"{name}.zip"

    files, skipped = collect_files(root)
    manifest = build_manifest(root, files, name)

    with tempfile.TemporaryDirectory(prefix="delivery-stage-") as tmp:
        staging = Path(tmp)
        copy_files(root, staging, files)
        (staging / "MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        zip_directory(staging, zip_path, name)

    print(f"交付 ZIP：{zip_path}")
    print(f"包含文件：{len(files)} 个（另含重新生成的 MANIFEST.json），压缩包 {zip_path.stat().st_size / 1024 / 1024:.2f} MB")
    print("已排除：")
    for s in skipped:
        print(f"  - {s.as_posix()}/")
    print("  - .env、logs 文件、__pycache__、*.pyc、*.log、*.pid、services/api/data/ 等")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
