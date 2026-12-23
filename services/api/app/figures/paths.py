"""Keep indexed figure artifacts within their run's figures directory."""
from pathlib import Path, PureWindowsPath


def artifact_path(base: Path, value: str | Path) -> Path:
    path = Path(value)
    windows = PureWindowsPath(str(value))
    if ".." in path.parts or ".." in windows.parts or windows.drive and not windows.is_absolute():
        raise ValueError("Unsafe figure artifact path")
    root = base.resolve()
    resolved = (path if path.is_absolute() else root / path).resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise ValueError("Figure artifact must remain inside figures_dir")
    return resolved
