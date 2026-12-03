"""运行期配置：只从环境变量读取。任何密钥缺失都在启动期抛错，不带病运行。"""

from __future__ import annotations

import os
from dataclasses import dataclass

ENV_PII_KEY = "SITE_PII_KEY"
ENV_DATABASE_URL = "DATABASE_URL"
ENV_VERIFY_TTL = "BOOKING_VERIFY_TTL_MINUTES"
DEFAULT_DATABASE_URL = "sqlite:///./var/site_visit.db"


class ConfigError(RuntimeError):
    """缺少或非法的配置项。"""


def _require(name: str) -> str:
    raw = os.environ.get(name, "").strip()
    if not raw:
        raise ConfigError(
            f"缺少必需的环境变量 {name}：请按 .env.example 注入后重启（密钥只从环境变量读取，不入库、不入仓）"
        )
    return raw


def _positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"环境变量 {name} 必须是正整数，实际为 {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"环境变量 {name} 必须是正整数，实际为 {value}")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    """进程级配置快照。"""

    database_url: str
    pii_key: str
    verify_ttl_minutes: int = 30
    capacity_default: int = 3

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.environ.get(ENV_DATABASE_URL, "").strip() or DEFAULT_DATABASE_URL,
            pii_key=_require(ENV_PII_KEY),
            verify_ttl_minutes=_positive_int(ENV_VERIFY_TTL, 30),
        )


def validate_runtime_env() -> Settings:
    """FastAPI 启动钩子调用。缺 SITE_PII_KEY 时直接抛 ConfigError，进程起不来。"""
    return Settings.from_env()
