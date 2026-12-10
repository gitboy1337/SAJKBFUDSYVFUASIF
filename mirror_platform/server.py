"""One FastAPI webhook server shared by the constructor and every mirror."""
from __future__ import annotations

import hashlib
import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from telegram import Update

from .builder import build_builder
from .registry import Registry
from .runtime import Runtime

logger = logging.getLogger("mirror.server")


def _builder_webhook_secret(encryption_key: str) -> str:
    """Derive a stable, non-token webhook secret for the constructor bot."""
    return hashlib.sha256(
        (encryption_key + ":builder-webhook").encode()
    ).hexdigest()[:32]


def create_app(config) -> FastAPI:
    """Build the single HTTP app used by the Bothost constructor slot."""
    registry = Registry(config.database_path)
    runtime = Runtime(config, registry)
    builder = build_builder(config, registry, runtime)
    builder_secret = _builder_webhook_secret(config.encryption_key)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # The original OOFFERS bot is intentionally NOT started in this slot.
        # It remains online independently in Bothost slot №1.
        builder_initialized = False
        builder_started = False
        builder_webhook_set = False

        try:
            await builder.initialize()
            builder_initialized = True

            builder_identity = await builder.bot.get_me()
            if (builder_identity.username or "").lower() == config.original_bot_username:
                raise RuntimeError(
                    "BUILDER_BOT_TOKEN points to the original OOFFERS bot; "
                    "create a separate constructor bot"
                )

            runtime.reserved_bot_ids.add(builder_identity.id)
            if builder_identity.username:
                runtime.reserved_bot_usernames.add(builder_identity.username.lower())

            await builder.start()
            builder_started = True

            # Register the constructor webhook on this slot's single HTTPS domain.
            await builder.bot.set_webhook(
                url=f"{config.webhook_base}/telegram/builder",
                secret_token=builder_secret,
                allowed_updates=["message", "callback_query"],
                drop_pending_updates=False,
            )
            builder_webhook_set = True

            # All user mirrors are restored into this same Python process.
            await runtime.restore_all()
            logger.info("Constructor started; restored mirrors=%s", len(runtime.apps))
            yield

        finally:
            await runtime.shutdown()

            if builder_webhook_set:
                try:
                    await builder.bot.delete_webhook(drop_pending_updates=False)
                except Exception:
                    logger.exception("Could not remove constructor webhook during shutdown")

            if builder_started:
                try:
                    await builder.stop()
                except Exception:
                    logger.exception("Could not stop constructor Application")

            if builder_initialized:
                try:
                    await builder.shutdown()
                except Exception:
                    logger.exception("Could not shut down constructor Bot API client")

            registry.close()

    app = FastAPI(title="OOFFERS Mirror Constructor", lifespan=lifespan)
    app.state.registry = registry
    app.state.runtime = runtime
    app.state.builder = builder

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "active_mirrors": len(runtime.apps),
        }

    @app.post("/telegram/builder")
    async def builder_webhook(request: Request) -> dict:
        # Only Telegram requests carrying the configured secret are accepted.
        received_secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )
        if not hmac.compare_digest(received_secret, builder_secret):
            raise HTTPException(status_code=403, detail="forbidden")

        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid json")

        update = Update.de_json(payload, builder.bot)
        await builder.process_update(update)
        return {"ok": True}

    @app.post("/telegram/{webhook_path}")
    async def mirror_webhook(webhook_path: str, request: Request) -> dict:
        # Random path lookup selects the tenant; its Telegram secret is checked too.
        mirror = registry.by_path(webhook_path)
        if mirror is None:
            raise HTTPException(status_code=404, detail="unknown bot")

        received_secret = request.headers.get(
            "X-Telegram-Bot-Api-Secret-Token", ""
        )
        if not hmac.compare_digest(received_secret, mirror["webhook_secret"]):
            raise HTTPException(status_code=403, detail="forbidden")

        if mirror["is_suspended"] or not mirror["is_active"]:
            return {"ok": True, "ignored": "mirror suspended"}

        try:
            payload = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="invalid json")

        try:
            await runtime.dispatch(mirror, payload)
        except Exception:
            logger.exception("Webhook update failed for mirror %s", mirror["id"])
            raise HTTPException(status_code=500, detail="processing failed")

        return {"ok": True}

    return app
