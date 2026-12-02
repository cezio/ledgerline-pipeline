"""Logging for the pipeline: one event per step, as `event key=value ...` text or one JSON object per line.

Use `log_event(logger, "describe.done", lead_id=..., ...)`. The fields go into the text line and, for JSON
output, become top-level keys, so logs can be filtered by `lead_id`, `event`, `category` and so on.

Personal data (email addresses, message text) is deliberately not logged; lead IDs are enough to trace a lead.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

_RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


def _fmt(value: Any) -> str:
    if isinstance(value, float):
        return f"{value:.3g}" if abs(value) < 1 else f"{value:.1f}"
    if isinstance(value, (list, tuple, set)):
        return ",".join(map(str, value)) or "-"
    s = str(value)
    return f'"{s}"' if " " in s else s


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    if not logger.isEnabledFor(level):
        return
    fields = {k: v for k, v in fields.items() if v is not None}
    text = " ".join([event, *(f"{k}={_fmt(v)}" for k, v in fields.items())])
    logger.log(level, text, extra={"event": event, "fields": fields}, stacklevel=2)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
        }
        if event := getattr(record, "event", None):
            out["event"] = event
            out.update(getattr(record, "fields", {}))
        else:
            out["message"] = record.getMessage()
        for k, v in record.__dict__.items():  # anything passed through `extra=` by other code
            if k not in _RESERVED and k not in ("event", "fields") and k not in out:
                out[k] = v
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO", fmt: str = "text") -> None:
    """Set up the root logger once. Library noise (httpx request lines) stays at WARNING."""
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    handler = logging.StreamHandler()
    handler.setFormatter(
        JsonFormatter() if fmt == "json" else logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
    for noisy in ("httpx", "httpx2", "httpcore", "anthropic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
