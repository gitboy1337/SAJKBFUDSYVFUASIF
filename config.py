from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent


@dataclass(frozen=True)
class Settings:
    bot_token: str
    data_dir: Path
    offer_hours: int


def load_settings() -> Settings:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / '.env')
    except ImportError:
        pass
    token = os.getenv('BOT_TOKEN', '').strip()
    if not token:
        raise RuntimeError('BOT_TOKEN is missing. Set BOT_TOKEN in BotHost environment.')
    data_dir = Path(os.getenv('DATA_DIR', str(ROOT / 'data')))
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    hours = int(os.getenv('OFFER_LIFETIME_HOURS', '6'))
    if not 1 <= hours <= 72:
        raise RuntimeError('OFFER_LIFETIME_HOURS must be between 1 and 72.')
    return Settings(bot_token=token, data_dir=data_dir, offer_hours=hours)
