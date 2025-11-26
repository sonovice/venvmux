from __future__ import annotations

import os
import time
from typing import Any, Dict


def echo(payload: Dict[str, Any]) -> Dict[str, Any]:
    return payload


def sleep(payload: Dict[str, Any]) -> str:
    secs = float(payload.get("secs", 0))
    time.sleep(secs)
    return "done"


def crash(_payload: Dict[str, Any]) -> None:
    os._exit(1)  # noqa: PLK09  (test-only hard crash)
