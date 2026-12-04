import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

SENSITIVE_KEYS = {
    "cf-access-jwt-assertion",
    "authorization",
    "cookie",
    "set-cookie",
    "secret_key",
    "telegram_bot_token",
    "password",
    "token",
}

_BOT_TOKEN_PATTERN = re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}")


def sanitize_text(text: str) -> str:
    return _BOT_TOKEN_PATTERN.sub("bot***:***", text)


def sanitize_dict(data: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}
    for k, v in data.items():
        if k.lower() in SENSITIVE_KEYS:
            cleaned[k] = "***REDACTED***"
        elif isinstance(v, dict):
            cleaned[k] = sanitize_dict(v)
        elif isinstance(v, str):
            cleaned[k] = sanitize_text(v)
        else:
            cleaned[k] = v
    return cleaned


class StructuredJsonFormatter(logging.Formatter):
    """Formatter JSON strutturato privo di dati sensibili."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": sanitize_text(record.getMessage()),
        }
        if hasattr(record, "extra_data") and isinstance(record.extra_data, dict):
            payload["data"] = sanitize_dict(record.extra_data)
        if record.exc_info:
            payload["exception"] = sanitize_text(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger("scu_logbook")
    if root.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(StructuredJsonFormatter())
    root.addHandler(handler)
    root.setLevel(level)
    root.propagate = False


def get_logger(name: str) -> logging.Logger:
    configure_logging()
    return logging.getLogger(f"scu_logbook.{name}")
