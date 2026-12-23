#!/usr/bin/env python
"""下载开源的建筑提取模型（geobase/dinov3s-buildings）。

只下载推理用的 ``onnx/model.onnx``（约 220 MB），不做自动加载。
下载完成后校验文件大小和 SHA-256，再在 ``.env`` 里配置：

    MAP_EXTRACT_ENABLED=1
    MAP_EXTRACT_PROVIDER=dinov3-buildings
    MAP_EXTRACT_MODEL=<本脚本输出的路径>

国内网络可先设置镜像：

    $env:HF_ENDPOINT = "https://hf-mirror.com"
    python scripts/download_extract_model.py
"""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
from pathlib import Path

REPO = "geobase/dinov3s-buildings"
FILE_PATH = "onnx/model.onnx"
EXPECTED_SIZE = 219_574_600
EXPECTED_SHA256 = "9a28e28403accc06c70a3104aedb31eca50401ed23c8ba4314b26357c25e9043"
CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size != EXPECTED_SIZE:
        return False
    return sha256_file(path) == EXPECTED_SHA256


def model_url(endpoint: str) -> str:
    return f"{endpoint.rstrip('/')}/{REPO}/resolve/main/{FILE_PATH}"


def _format_mb(size: int) -> str:
    return f"{size / 1048576:.1f}"


def _progress(done: int, total: int) -> None:
    if total <= 0:
        print(f"\r已下载 {_format_mb(done)} MB", end="", flush=True)
        return
    percent = min(100, done * 100 // total)
    print(f"\r下载中 {_format_mb(done)}/{_format_mb(total)} MB（{percent}%）",
          end="", flush=True)


def download(dest_dir: Path, *, endpoint: str | None = None,
             force: bool = False) -> Path:
    """下载并校验模型；已存在且校验通过时直接返回。

    ``dest_dir`` 是保存目录，模型固定落在 ``dest_dir/model.onnx``。
    """
    dest_dir = Path(dest_dir)
    dest = dest_dir / "model.onnx"
    if dest.is_file() and not force and verify(dest):
        print(f"模型已存在且校验通过：{dest}")
        return dest

    endpoint = (endpoint or os.getenv("HF_ENDPOINT", "").strip()
                or "https://huggingface.co")
    url = model_url(endpoint)
    dest_dir.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    if force and part.exists():
        part.unlink()

    start = part.stat().st_size if part.is_file() else 0
    if start > EXPECTED_SIZE:
        part.unlink()
        start = 0
    headers = {"Range": f"bytes={start}-"} if start else {}

    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - 依赖缺失
        raise RuntimeError("缺少 httpx，请先安装项目依赖") from exc

    print(f"下载地址：{url}")
    if start:
        print(f"发现未完成文件，从 {_format_mb(start)} MB 处续传")
    timeout = httpx.Timeout(60.0, read=120.0)
    with httpx.Client(follow_redirects=True, timeout=timeout) as client:
        with client.stream("GET", url, headers=headers) as response:
            if response.status_code == 200 and start:
                # 服务器不支持 Range，只能从头下载。
                start = 0
            elif response.status_code not in (200, 206):
                raise RuntimeError(f"下载失败：HTTP {response.status_code}")
            mode = "ab" if start and response.status_code == 206 else "wb"
            length = int(response.headers.get("content-length") or 0)
            total = start + length if length else 0
            done = start if mode == "ab" else 0
            with part.open(mode) as handle:
                for chunk in response.iter_bytes(CHUNK_SIZE):
                    handle.write(chunk)
                    done += len(chunk)
                    _progress(done, total)
    print()

    if not part.is_file():
        raise RuntimeError("下载未产生文件")
    if part.stat().st_size != EXPECTED_SIZE:
        raise RuntimeError(
            f"文件大小不符：{part.stat().st_size} != {EXPECTED_SIZE}，"
            "已保留 .part，可重试续传")
    if sha256_file(part) != EXPECTED_SHA256:
        part.unlink()
        raise RuntimeError("SHA-256 校验失败，文件已删除，请重新下载")
    os.replace(part, dest)
    print(f"校验通过：{dest}")
    return dest


def main(argv: list[str] | None = None) -> int:
    default_dir = Path(os.getenv("MAP_MODEL_DIR", "").strip()
                       or Path.home() / ".cache" / "map-extract-models")
    parser = argparse.ArgumentParser(
        description="下载 geobase/dinov3s-buildings 的 ONNX 推理模型")
    parser.add_argument("--dest", type=Path, default=default_dir / "dinov3-buildings",
                        help="保存目录（模型写入该目录下的 model.onnx），"
                             "默认 ~/.cache/map-extract-models/dinov3-buildings")
    parser.add_argument("--endpoint", default=None,
                        help="Hugging Face 端点，默认读 HF_ENDPOINT 或官方地址")
    parser.add_argument("--force", action="store_true", help="强制重新下载")
    args = parser.parse_args(argv)

    try:
        path = download(args.dest, endpoint=args.endpoint, force=args.force)
    except Exception as exc:  # noqa: BLE001 - 命令行统一报错
        print(f"下载失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print("\n在 .env 中配置：")
    print("MAP_EXTRACT_ENABLED=1")
    print("MAP_EXTRACT_PROVIDER=dinov3-buildings")
    print(f"MAP_EXTRACT_MODEL={path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
