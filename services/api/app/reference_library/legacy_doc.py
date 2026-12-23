"""Convert legacy Word files in an isolated, disposable LibreOffice profile."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile

OLE_MAGIC = bytes.fromhex("d0cf11e0a1b11ae1")
MAX_DOC_BYTES = 50 * 1024 * 1024


def _run_conversion(args, *, timeout, **kwargs):
    """Wait for conversion and terminate descendants when the deadline expires."""
    kwargs.pop("check", None)
    if os.name != "nt":
        kwargs["start_new_session"] = True
    with subprocess.Popen(args, **kwargs) as process:
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                # /T includes soffice.bin; /F closes handles before temp cleanup.
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=False)
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                process.kill()
            process.wait()
            raise
        return subprocess.CompletedProcess(args, process.returncode)


class LegacyDocError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


def validate_doc(content: bytes) -> None:
    if len(content) > MAX_DOC_BYTES:
        raise LegacyDocError("doc_too_large", "DOC 文件超过 50 MiB 限制。")
    if not content.startswith(OLE_MAGIC):
        raise LegacyDocError("invalid_doc", "不是有效的旧版 DOC 文件，请用 Word/WPS 另存为 .docx。")


def convert_doc(content: bytes) -> bytes:
    validate_doc(content)
    executable = os.environ.get("LIBREOFFICE_PATH") or shutil.which("soffice") or shutil.which("libreoffice")
    if not executable and os.name == "nt":
        for variable in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(variable)
            candidate = Path(base) / "LibreOffice/program/soffice.exe" if base else None
            if candidate and candidate.is_file():
                executable = str(candidate)
                break
    if not executable:
        raise LegacyDocError("doc_converter_unavailable", "未找到 LibreOffice；请安装并配置 LIBREOFFICE_PATH，或用 Word/WPS 另存为 .docx。")
    with tempfile.TemporaryDirectory(prefix="legacy-doc-") as directory:
        root = Path(directory)
        source = root / "source.doc"
        source.write_bytes(content)
        output = root / "output"
        output.mkdir()
        try:
            result = _run_conversion(
                [executable, f"-env:UserInstallation={(root / 'profile').as_uri()}",
                 "--headless", "--convert-to", "docx:Office Open XML Text", "--outdir", str(output), str(source)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=60, check=False,
                **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}),
            )
        except subprocess.TimeoutExpired as exc:
            raise LegacyDocError("doc_conversion_timeout", "DOC 转换超时，请用 Word/WPS 另存为 .docx。") from exc
        except OSError as exc:
            raise LegacyDocError("doc_converter_unavailable", "无法启动 LibreOffice，请检查安装及 LIBREOFFICE_PATH，或另存为 .docx。") from exc
        target = output / "source.docx"
        if result.returncode or not target.is_file():
            raise LegacyDocError("doc_conversion_failed", "DOC 转换失败，文件可能损坏或加密；请用 Word/WPS 另存为 .docx。")
        if target.stat().st_size > MAX_DOC_BYTES:
            raise LegacyDocError("doc_too_large", "转换后的 DOCX 超过 50 MiB 限制。")
        return target.read_bytes()
