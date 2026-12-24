from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


class Settings:
    """Global application settings loaded from environment variables."""

    APP_NAME: str = os.getenv("APP_NAME", "Carrier Monitor")
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8080"))

    DATA_DIR: Path = Path(os.getenv("DATA_DIR", "data"))
    DB_PATH: Path = DATA_DIR / "carrier_monitor.db"
    SECRET_KEY_PATH: Path = DATA_DIR / ".secret.key"

    # Optional explicit encryption key for persisted cookies/tokens
    SESSION_SECRET: str = os.getenv("SESSION_SECRET", "")

    # Optional API key to protect API endpoints when exposed beyond localhost
    API_KEY: str = os.getenv("API_KEY", "")

    # Default polling & keep-alive intervals (minutes)
    DEFAULT_POLL_INTERVAL_MINUTES: int = int(os.getenv("DEFAULT_POLL_INTERVAL_MINUTES", "30"))
    DEFAULT_KEEP_ALIVE_INTERVAL_MINUTES: int = int(os.getenv("DEFAULT_KEEP_ALIVE_INTERVAL_MINUTES", "180"))
    SCHEDULER_TICK_SECONDS: int = int(os.getenv("SCHEDULER_TICK_SECONDS", "60"))

    # HTTP client timeout (seconds)
    HTTP_TIMEOUT_SECONDS: float = float(os.getenv("HTTP_TIMEOUT_SECONDS", "15"))

    # Seed mock demo accounts on first boot if database is empty
    SEED_DEMO_ACCOUNTS: bool = os.getenv("SEED_DEMO_ACCOUNTS", "true").lower() in {"1", "true", "yes"}

    # Notification cooldown (minutes) to prevent alert spam
    NOTIFY_COOLDOWN_MINUTES: int = int(os.getenv("NOTIFY_COOLDOWN_MINUTES", "360"))


settings = Settings()
