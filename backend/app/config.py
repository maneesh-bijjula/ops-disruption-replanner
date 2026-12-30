from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(key: str, default: bool) -> bool:
    raw = os.getenv(key, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes"}


def _int(key: str, default: int) -> int:
    raw = os.getenv(key, "").strip()
    try:
        v = int(raw)
        return v if v > 0 else default
    except ValueError:
        return default


def _csv(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


@dataclass(frozen=True)
class Settings:
    port: int = field(default_factory=lambda: _int("PORT", 8000))
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/replanner.db").strip()
    )
    seed_on_startup: bool = field(default_factory=lambda: _bool("SEED_ON_STARTUP", True))
    llm_base_url: str = field(
        default_factory=lambda: os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    )
    llm_api_key: str = field(default_factory=lambda: os.getenv("LLM_API_KEY", "").strip())
    llm_model: str = field(default_factory=lambda: os.getenv("LLM_MODEL", "gpt-4o-mini").strip())
    admin_api_key: str = field(default_factory=lambda: os.getenv("ADMIN_API_KEY", "").strip())
    allowed_origins: list[str] = field(default_factory=lambda: _csv(os.getenv("ALLOWED_ORIGINS", "")))
    dispatch_webhook_url: str = field(default_factory=lambda: os.getenv("DISPATCH_WEBHOOK_URL", "").strip())
    webhook_signing_secret: str = field(default_factory=lambda: os.getenv("WEBHOOK_SIGNING_SECRET", "").strip())


settings = Settings()
