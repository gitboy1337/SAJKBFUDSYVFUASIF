"""Production entry point for the constructor Bothost slot."""
from __future__ import annotations

import logging
import re
import traceback

from dotenv import load_dotenv

# main.py reads a fallback ADMIN_ID at import time; load the slot environment first.
load_dotenv()

from mirror_platform.config import load_config  # noqa: E402
from mirror_platform.server import create_app  # noqa: E402


class SecretFilter(logging.Filter):
    """Remove Bot API tokens from formatted log messages before they are emitted."""

    token_pattern = re.compile(r"\b[0-9]{5,15}:[A-Za-z0-9_-]{20,}\b")

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered_message = record.getMessage()
            record.msg = self.token_pattern.sub(
                "[REDACTED_BOT_TOKEN]", rendered_message
            )
            record.args = ()
            if record.exc_info:
                exception_text = "".join(traceback.format_exception(*record.exc_info))
                record.exc_text = self.token_pattern.sub(
                    "[REDACTED_BOT_TOKEN]", exception_text
                )
                record.exc_info = None
        except Exception:
            record.msg = "[LOG MESSAGE REDACTED: formatting failed]"
            record.args = ()
        return True


def configure_logging() -> None:
    """Configure safe application logging; disable HTTP access logs with tokens."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )
    for handler in logging.getLogger().handlers:
        handler.addFilter(SecretFilter())

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def main() -> None:
    configure_logging()
    config = load_config()

    import uvicorn

    application = create_app(config)
    uvicorn.run(
        application,
        host=config.host,
        port=config.port,
        access_log=False,
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
