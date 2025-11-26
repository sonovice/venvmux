from __future__ import annotations


def fail(payload: dict) -> str:  # type: ignore[unused-ignore]
    msg = payload.get("msg", "error")
    raise RuntimeError(f"failure: {msg}")
