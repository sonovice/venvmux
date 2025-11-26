from __future__ import annotations

import logging
import os
import sys
from typing import Optional, TextIO


LOGGER_NAME = "venvmux"


def get_logger(name: str = LOGGER_NAME) -> logging.Logger:
    logger = logging.getLogger(name)

    # Always attach a NullHandler to avoid "No handler" warnings in host apps
    if not any(isinstance(h, logging.NullHandler) for h in logger.handlers):
        logger.addHandler(logging.NullHandler())

    # Configure a stderr handler when none exists yet; allow env overrides
    if not any(isinstance(h, logging.StreamHandler) for h in logger.handlers):
        # Worker-specific override when running inside the worker process
        level_env = (
            os.getenv("VENV_MUX_WORKER_LOG")
            if os.getenv("VENV_MUX_IS_WORKER")
            else None
        )
        level_name = (level_env or os.getenv("VENV_MUX_LOG", "INFO")).upper()
        try:
            level = getattr(logging, level_name)
        except AttributeError:
            level = logging.INFO
        logger.setLevel(level)

        handler = logging.StreamHandler(stream=sys.stderr)
        if os.getenv("VENV_MUX_LOG_JSON"):

            class _JsonFormatter(logging.Formatter):
                def format(self, record: logging.LogRecord) -> str:  # type: ignore[override]
                    payload = {
                        "time": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
                        "level": record.levelname,
                        "logger": record.name,
                        "message": record.getMessage(),
                    }
                    try:
                        import json as _json

                        return _json.dumps(payload)
                    except Exception:
                        return f"{payload}"

            handler.setFormatter(_JsonFormatter())
        else:
            fmt = os.getenv(
                "VENV_MUX_LOG_FORMAT",
                "%(asctime)s %(levelname)s [%(name)s] %(message)s",
            )
            handler.setFormatter(logging.Formatter(fmt))
        logger.addHandler(handler)
        # Avoid double-logging when host app has root handlers
        logger.propagate = False
    return logger


def drain_stream_to_logger(
    stream: TextIO,
    logger: Optional[logging.Logger] = None,
    level: int = logging.INFO,
    env_name: Optional[str] = None,
) -> None:
    """Drain a text stream line-by-line into logger to avoid pipe blocking.

    Meant for worker stderr.
    """
    log = logger or get_logger()
    prefix = f"[env={env_name}] " if env_name else ""
    for line in iter(stream.readline, ""):
        text = line.rstrip("\n")
        if text:
            log.log(level, prefix + text)


def set_log_level(level: int | str) -> None:
    """Set the venvmux logger level programmatically.

    Accepts either an int or a logging level name (e.g., "INFO").
    """
    logger = logging.getLogger(LOGGER_NAME)
    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(level)
