"""Bounded invocation of the optional, locally installed LibreDWG executable."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time


MAX_DWG_BYTES = 64 * 1024 * 1024
MAX_JSON_BYTES = 512 * 1024 * 1024
MAX_LOG_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 120
_SLOT = threading.BoundedSemaphore(1)
_VERSIONS = {b"AC1006", b"AC1009", b"AC1012", b"AC1014", b"AC1015", b"AC1018",
             b"AC1021", b"AC1024", b"AC1027", b"AC1032"}

MESSAGES = {
    "invalid_dwg": "文件不是受支持的 DWG 图纸，或已损坏。",
    "dwg_too_large": "DWG 文件为空或超过 64 MiB 限制。",
    "dwg_backend_unavailable": "未找到 LibreDWG dwgread；请安装并设置 DWGREAD_PATH 或加入 PATH。",
    "dwg_conversion_failed": "DWG 解析器无法读取此图纸；请检查图纸版本、损坏情况或专有对象。",
    "dwg_invalid_json": "DWG 解析器返回了无效或不完整的数据。",
    "dwg_timeout": "DWG 读取超时，请拆分图纸后重试。",
    "dwg_output_too_large": "DWG 展开内容超过读取限制，请拆分图纸后重试。",
    "dwg_busy": "已有图纸正在读取，请稍后重试。",
    "dwg_io_error": "图纸无法读取或临时目录不可写。",
    "oda_backend_unavailable": "未找到配置的 ODAFileConverter，请检查 ODA_FILE_CONVERTER 路径。",
}


class DrawingReadError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(MESSAGES[code])


def validate_content(content: bytes) -> None:
    if not content or len(content) > MAX_DWG_BYTES:
        raise DrawingReadError("dwg_too_large")
    if content[:6] not in _VERSIONS:
        raise DrawingReadError("invalid_dwg")


def executable() -> str:
    configured = os.environ.get("DWGREAD_PATH", "").strip()
    found = shutil.which(configured or "dwgread")
    if not found:
        raise DrawingReadError("dwg_backend_unavailable")
    return found


@contextmanager
def conversion_slot():
    if not _SLOT.acquire(blocking=False):
        raise DrawingReadError("dwg_busy")
    try:
        yield
    finally:
        _SLOT.release()


def run_bounded(command, *, output: Path, log: Path, cwd: Path, timeout: float, env=None) -> int:
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    startup = None
    if os.name == "nt":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
    with log.open("wb") as errors:
        process = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=errors, creationflags=flags,
            startupinfo=startup, env=env)
        deadline = time.monotonic() + timeout
        try:
            while process.poll() is None:
                _check_size(output, MAX_JSON_BYTES)
                _check_size(log, MAX_LOG_BYTES)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DrawingReadError("dwg_timeout")
                try:
                    process.wait(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    _check_size(output, MAX_JSON_BYTES)
    _check_size(log, MAX_LOG_BYTES)
    return process.returncode


def convert(content: bytes, *, timeout: float = DEFAULT_TIMEOUT) -> tuple[str, bool]:
    """Use ASCII temporary paths; never modify originals or invoke a shell."""
    command = executable()
    with conversion_slot():
      try:
        with tempfile.TemporaryDirectory(prefix="dwg-read-") as directory:
            root = Path(directory)
            source, output, log = root / "input.dwg", root / "output.json", root / "stderr.log"
            source.write_bytes(content)
            code = run_bounded([command, "-v0", "-O", "minJSON", "-o", str(output), str(source)],
                               output=output, log=log, cwd=root, timeout=timeout)
            # LibreDWG codes below 128 are recoverable warning bitmasks.
            if code < 0 or code >= 128 or not output.is_file():
                raise DrawingReadError("dwg_conversion_failed")
            diagnostic = log.read_bytes()
            warned = code != 0 or any(word in diagnostic.lower() for word in (b"warning", b"error"))
            try:
                return output.read_text(encoding="utf-8"), warned
            except UnicodeError as exc:
                raise DrawingReadError("dwg_invalid_json") from exc
      except DrawingReadError:
        raise
      except OSError as exc:
        raise DrawingReadError("dwg_io_error") from exc


def _check_size(path: Path, maximum: int) -> None:
    if path.exists() and path.stat().st_size > maximum:
        raise DrawingReadError("dwg_output_too_large")
