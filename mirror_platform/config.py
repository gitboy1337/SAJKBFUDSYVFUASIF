"""Environment configuration for the constructor Bothost slot."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class PlatformConfig:
    # Telegram identity of the constructor bot and its platform administrator.
    builder_token: str
    admin_id: int
    original_bot_username: str

    # Public HTTPS URL published by Bothost for this constructor slot.
    webhook_base: str

    # Fernet key used to encrypt user-provided mirror bot tokens at rest.
    encryption_key: str

    # Persistent data paths. DATA_DIR must survive application restarts.
    database_path: Path
    data_dir: Path

    # HTTP server settings supplied by Bothost.
    host: str = "0.0.0.0"
    port: int = 8000

    # Resource protection limits (not additional hosting slots).
    max_mirrors_per_user: int = 5
    max_total_mirrors: int = 100

    # Shared OOFFERS settings and support text.
    offer_hours: int = 6
    support_text: str = "Обратитесь к владельцу конструктора."


def load_config() -> PlatformConfig:
    """Load and validate the constructor's environment variables."""
    from dotenv import load_dotenv

    load_dotenv()

    data_directory = Path(os.getenv("DATA_DIR", "/app/data"))
    data_directory.mkdir(parents=True, exist_ok=True)

    builder_token = (os.getenv("BUILDER_BOT_TOKEN") or os.getenv("BOT_TOKEN", "")).strip()
    admin_id = int(os.environ["ADMIN_ID"])
    original_bot_username = os.environ["ORIGINAL_BOT_USERNAME"].strip().lstrip("@").lower()
    webhook_base = os.environ["WEBHOOK_BASE_URL"].strip().rstrip("/")
    encryption_key = os.environ["TOKEN_ENCRYPTION_KEY"].strip()

    if not webhook_base.startswith("https://"):
        raise RuntimeError("WEBHOOK_BASE_URL должен начинаться с https://")
    if not builder_token or ":" not in builder_token:
        raise RuntimeError("BUILDER_BOT_TOKEN не похож на токен Telegram Bot API")
    if admin_id <= 0:
        raise RuntimeError("ADMIN_ID должен быть положительным числовым Telegram ID")
    if not original_bot_username or not original_bot_username.endswith("bot"):
        raise RuntimeError("ORIGINAL_BOT_USERNAME укажите без @; username должен оканчиваться на bot")

    max_per_user = int(os.getenv("MAX_MIRRORS_PER_USER", "5"))
    max_total = int(os.getenv("MAX_TOTAL_MIRRORS", "100"))
    if not 1 <= max_per_user <= max_total:
        raise RuntimeError("Проверьте MAX_MIRRORS_PER_USER и MAX_TOTAL_MIRRORS")

    offer_hours = int(os.getenv("OFFER_LIFETIME_HOURS", "6"))
    if not 1 <= offer_hours <= 72:
        raise RuntimeError("OFFER_LIFETIME_HOURS должен быть от 1 до 72")

    # Validate the Fernet key at startup, before any mirror token is accepted.
    from cryptography.fernet import Fernet

    Fernet(encryption_key.encode())

    return PlatformConfig(
        builder_token=builder_token,
        admin_id=admin_id,
        original_bot_username=original_bot_username,
        webhook_base=webhook_base,
        encryption_key=encryption_key,
        database_path=Path(
            os.getenv("PLATFORM_DB", str(data_directory / "platform.sqlite3"))
        ),
        data_dir=data_directory,
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        max_mirrors_per_user=max_per_user,
        max_total_mirrors=max_total,
        offer_hours=offer_hours,
        support_text=os.getenv(
            "SUPPORT_TEXT", "Обратитесь к владельцу конструктора."
        ),
    )
