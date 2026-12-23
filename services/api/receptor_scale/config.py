"""Standalone configuration for the receptor-scale module."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_env(start: Path | None = None) -> Path | None:
    """Load the nearest .env without overriding existing environment variables."""
    directory = (start or Path.cwd()).resolve()
    for candidate in (directory, *directory.parents):
        env = candidate / ".env"
        if not env.is_file():
            continue
        for line in env.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value
        return env
    return None


@dataclass(frozen=True)
class Settings:
    api_key: str = field(repr=False)
    base_url: str = "https://api.deepseek.com"
    chat_model: str = "deepseek-flash"
    cache_dir: Path = Path("cache")
    count: int = 8
    timeout: float = 90.0
    household_size: float = 3.2
    people_per_mu: float = 0.7
    occupancy_rate: float = 0.6
    allow_estimate: bool = True

    @classmethod
    def from_env(cls) -> "Settings":
        load_env(Path.cwd())
        load_env(Path(__file__).resolve().parent.parent)
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise ValueError("缺少 DEEPSEEK_API_KEY")
        base = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            raise ValueError("DEEPSEEK_BASE_URL 必须是 HTTP(S) 地址")
        cache = Path(os.getenv("RECEPTOR_SCALE_CACHE_DIR", "").strip() or "cache").expanduser()
        try:
            count = int(os.getenv("RECEPTOR_SCALE_COUNT", "8"))
            timeout = float(os.getenv("RECEPTOR_SCALE_TIMEOUT", "90"))
            household_size = float(os.getenv("RECEPTOR_HOUSEHOLD_SIZE", "3.2"))
            people_per_mu = float(os.getenv("RECEPTOR_PEOPLE_PER_MU", "0.7"))
            occupancy_rate = float(os.getenv("RECEPTOR_OCCUPANCY_RATE", "0.6"))
        except ValueError as exc:
            raise ValueError("RECEPTOR_SCALE_COUNT/TIMEOUT/HOUSEHOLD_SIZE/PEOPLE_PER_MU/OCCUPANCY_RATE 必须是数字") from exc
        if not 1 <= count <= 50:
            raise ValueError("RECEPTOR_SCALE_COUNT 必须在 1..50")
        if timeout <= 0:
            raise ValueError("RECEPTOR_SCALE_TIMEOUT 必须为正数")
        if household_size <= 0 or people_per_mu <= 0:
            raise ValueError("RECEPTOR_HOUSEHOLD_SIZE/PEOPLE_PER_MU 必须为正数")
        if not 0 < occupancy_rate <= 1:
            raise ValueError("RECEPTOR_OCCUPANCY_RATE 必须在 (0, 1]")
        allow_estimate = os.getenv("RECEPTOR_ALLOW_ESTIMATE", "1").strip().lower() in {"1", "true", "yes", "on"}
        return cls(api_key=key, base_url=base,
                   chat_model=os.getenv("CHAT_MODEL", "deepseek-flash").strip() or "deepseek-flash",
                   cache_dir=cache, count=count, timeout=timeout,
                   household_size=household_size, people_per_mu=people_per_mu,
                   occupancy_rate=occupancy_rate, allow_estimate=allow_estimate)
