"""Lifecycle manager for all mirror bots inside the constructor process."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from telegram import Bot, Update
from telegram.error import TelegramError
from telegram.ext import Application

from config import Settings
from main import build_application, post_init, post_shutdown
from .registry import Registry

logger = logging.getLogger("mirror.runtime")


class Runtime:
    """Runs one PTB Application per mirror, without spawning extra processes."""

    def __init__(self, config: Any, registry: Registry) -> None:
        self.config = config
        self.registry = registry
        self.fernet = Fernet(config.encryption_key.encode())
        self.apps: dict[str, Application] = {}
        self.reserved_bot_ids: set[int] = set()
        # Reserve the original bot by public username; its token remains in slot №1.
        self.reserved_bot_usernames: set[str] = {config.original_bot_username.lower()}
        self.locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------
    # Token encryption
    # ------------------------------------------------------------------
    def encrypt(self, token: str) -> str:
        return self.fernet.encrypt(token.encode()).decode()

    def decrypt(self, encrypted_value: str) -> str:
        return self.fernet.decrypt(encrypted_value.encode()).decode()

    async def validate_token(self, token: str):
        """Validate a BotFather token through Telegram's official getMe method."""
        bot = Bot(token)
        await bot.initialize()
        try:
            # Bot.initialize() already called getMe and populated Bot.bot.
            return bot.bot
        finally:
            try:
                await bot.shutdown()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Per-mirror application lifecycle
    # ------------------------------------------------------------------
    async def _start_app(self, mirror_id: str, token: str) -> Application:
        """Create and start the mirror's isolated PTB Application instance."""
        if mirror_id in self.apps:
            return self.apps[mirror_id]

        mirror = self.registry.mirror(mirror_id)
        if mirror is None:
            raise RuntimeError("Mirror registration was not found")

        # Each mirror has its own persistent directory and independent databases.
        data_directory = self.config.data_dir / "mirrors" / mirror_id
        data_directory.mkdir(parents=True, exist_ok=True)
        settings = Settings(
            bot_token=token,
            data_dir=Path(data_directory),
            offer_hours=self.config.offer_hours,
        )

        # The mirror owner is the admin of THIS OOFFERS instance only.
        application = build_application(
            settings,
            admin_id=int(mirror["owner_telegram_id"]),
        )

        initialized = False
        started = False
        try:
            await application.initialize()
            initialized = True

            # The original project's startup hooks open tenant DBs, launch its
            # expiry worker and register this bot's command menu.
            await post_init(application)

            await application.start()
            started = True

            self.apps[mirror_id] = application
            self.locks[mirror_id] = asyncio.Lock()
            return application

        except Exception:
            # Roll back partially initialized resources without affecting peers.
            if started:
                try:
                    await application.stop()
                except Exception:
                    logger.exception("Could not stop partially started mirror %s", mirror_id)

            if initialized:
                try:
                    await post_shutdown(application)
                except Exception:
                    logger.exception("Could not close mirror storage %s", mirror_id)
                try:
                    await application.shutdown()
                except Exception:
                    logger.exception("Could not shut down mirror %s", mirror_id)
            raise

    async def activate(self, mirror) -> Application:
        """Start a mirror and register its protected webhook."""
        if (
            int(mirror["bot_id"]) in self.reserved_bot_ids
            or str(mirror["bot_username"]).lower() in self.reserved_bot_usernames
        ):
            raise RuntimeError("Mirror token collides with a reserved platform bot")

        token = self.decrypt(mirror["encrypted_token"])
        application = await self._start_app(mirror["id"], token)

        # Mark active before setWebhook, so a process crash in this small window
        # does not lose the intent to restore this mirror after restart.
        was_active = bool(mirror["is_active"])
        self.registry.update_status(mirror["id"], active=True, suspended=False)

        try:
            await application.bot.set_webhook(
                url=f"{self.config.webhook_base}/telegram/{mirror['webhook_path']}",
                secret_token=mirror["webhook_secret"],
                allowed_updates=[
                    "message",
                    "edited_message",
                    "callback_query",
                    "inline_query",
                    "chosen_inline_result",
                ],
                drop_pending_updates=False,
                max_connections=20,
            )
        except Exception:
            # New registrations remain inactive on failure. Existing active
            # registrations retain their desired state for retry after restart.
            self.registry.update_status(mirror["id"], active=was_active)
            raise

        return application

    async def stop(self, mirror_id: str, *, remove_webhook: bool = True) -> None:
        """Stop one mirror only; never interrupt other mirror applications."""
        application = self.apps.pop(mirror_id, None)
        mirror = self.registry.mirror(mirror_id)

        try:
            if application is not None:
                if remove_webhook:
                    try:
                        await application.bot.delete_webhook(drop_pending_updates=False)
                    except TelegramError:
                        logger.warning("Webhook removal failed for mirror %s", mirror_id)

                try:
                    await application.stop()
                finally:
                    try:
                        await post_shutdown(application)
                    finally:
                        await application.shutdown()

            elif mirror is not None and remove_webhook:
                # Clear a webhook left behind by an interrupted earlier shutdown.
                bot = Bot(self.decrypt(mirror["encrypted_token"]))
                try:
                    await bot.initialize()
                    await bot.delete_webhook(drop_pending_updates=False)
                except Exception:
                    logger.warning(
                        "Could not clear webhook for inactive mirror %s", mirror_id
                    )
                finally:
                    try:
                        await bot.shutdown()
                    except Exception:
                        pass
        finally:
            self.locks.pop(mirror_id, None)

    async def restore_all(self) -> None:
        """Restore previously active mirrors after a constructor restart."""
        mirrors = [
            row
            for row in self.registry.all_mirrors()
            if row["is_active"] and not row["is_suspended"]
        ]
        semaphore = asyncio.Semaphore(3)

        async def restore_one(mirror) -> None:
            async with semaphore:
                try:
                    await self.activate(mirror)
                except Exception:
                    logger.exception("Mirror recovery failed: %s", mirror["id"])
                    # Preserve is_active so a later restart can retry recovery.
                    try:
                        await self.stop(mirror["id"], remove_webhook=False)
                    except Exception:
                        logger.exception(
                            "Cleanup after failed recovery also failed: %s", mirror["id"]
                        )

        await asyncio.gather(*(restore_one(row) for row in mirrors))

    # ------------------------------------------------------------------
    # Webhook dispatch and update de-duplication
    # ------------------------------------------------------------------
    async def dispatch(self, mirror, payload: dict) -> bool:
        mirror_id = mirror["id"]
        application = self.apps.get(mirror_id)
        if (
            application is None
            or mirror["is_suspended"]
            or not mirror["is_active"]
        ):
            return False

        update_id = int(payload.get("update_id", 0))
        update = Update.de_json(payload, application.bot)

        # Telegram may retry webhooks. Serialize only within this mirror, then
        # check the durable de-duplication table before running its handlers.
        async with self.locks[mirror_id]:
            if self.registry.is_processed(mirror_id, update_id):
                return True

            await application.process_update(update)
            self.registry.mark_update(mirror_id, update_id)

        return True

    async def shutdown(self) -> None:
        """Gracefully close every mirror while keeping shutdown isolated."""
        for mirror_id in list(self.apps):
            try:
                await self.stop(mirror_id, remove_webhook=False)
            except Exception:
                logger.exception("Mirror shutdown failed: %s", mirror_id)
