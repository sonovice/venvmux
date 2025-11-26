from __future__ import annotations

import contextlib
import importlib
import inspect
import json
import os
import sys
import traceback
from dataclasses import dataclass
from dataclasses import is_dataclass, asdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID
from enum import Enum
import base64
from typing import Any, Dict, TextIO

from .logging import get_logger
from .protocol import PROTOCOL_VERSION, RESULT_FILE_KEY


LOG = get_logger()

# Version is defined centrally in venvmux.protocol
_WORKER_MODULE: Any | None = None


@dataclass
class Request:
    id: str
    fn: str
    payload: Any


def _write_jsonl(stream: TextIO, obj: Dict[str, Any]) -> None:
    obj.setdefault("protocol_version", PROTOCOL_VERSION)
    serializer = os.getenv("VENV_MUX_SERIALIZER", "json").lower()
    if serializer == "orjson":
        try:
            import orjson as _oj  # type: ignore

            stream.write(_oj.dumps(obj).decode("utf-8") + "\n")
            stream.flush()
            return
        except Exception:
            # Fallback to stdlib json
            pass
    stream.write(json.dumps(obj, separators=(",", ":")) + "\n")
    stream.flush()


def _call_undecorated(fn: Any, payload: Any) -> Any:
    """Invoke an undecorated callable using venvmux payload mapping rules.

    - If the target expects a single dict-like payload (legacy), pass through.
    - Otherwise, map dict payload to args/kwargs using "__args__" convention.
    - None maps to a no-arg call.
    - Any other payload maps to a single positional argument.
    """
    try:
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
        legacy_single = (
            len(params) == 1
            and params[0].kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
            and (params[0].name == "payload" or params[0].annotation in (dict, Dict))
        )
    except Exception:
        legacy_single = False

    if legacy_single:
        return fn(payload)

    if isinstance(payload, dict):
        args = list(payload.get("__args__", []))
        kwargs = {k: v for k, v in payload.items() if k != "__args__"}
        return fn(*args, **kwargs)
    if payload is None:
        return fn()
    return fn(payload)


def _to_jsonable(obj: Any) -> Any:
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, (list, tuple, set)):
        return [_to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(_to_jsonable(k)): _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, Enum):
        try:
            return _to_jsonable(obj.value)
        except Exception:
            return obj.name
    if is_dataclass(obj):
        try:
            return {k: _to_jsonable(v) for k, v in asdict(obj).items()}
        except Exception:
            pass
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if isinstance(obj, (Decimal, UUID, Path)):
        return str(obj)
    if isinstance(obj, bytes):
        return {"__bytes__": True, "b64": base64.b64encode(obj).decode("ascii")}
    # duck-typed dumps
    for method in ("model_dump", "dict", "__json__"):
        m = getattr(obj, method, None)
        if callable(m):
            try:
                return _to_jsonable(m())
            except Exception:
                pass
    # optional: numpy / pandas if installed
    try:
        import numpy as _np  # type: ignore

        if isinstance(obj, _np.ndarray):
            return obj.tolist()
    except Exception:
        pass
    try:
        import pandas as _pd  # type: ignore

        if isinstance(obj, _pd.DataFrame):
            return obj.to_dict(orient="records")
        if isinstance(obj, _pd.Series):
            return obj.to_dict()
    except Exception:
        pass
    return repr(obj)


def _maybe_spill_result(obj: Any) -> Any:
    try:
        thresh_raw = os.getenv("VENV_MUX_MAX_RESULT_BYTES")
        if not thresh_raw:
            return obj
        threshold = int(thresh_raw)
        if threshold <= 0:
            return obj
    except Exception:
        return obj
    try:
        data = json.dumps(obj, separators=(",", ":"))
    except Exception:
        return obj
    size = len(data.encode("utf-8"))
    if size <= threshold:
        return obj
    import tempfile

    fd, path = tempfile.mkstemp(prefix="venvmux_result_", suffix=".json")
    os.close(fd)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    return {RESULT_FILE_KEY: path}


def _handle_request(req: Request) -> Dict[str, Any]:
    if req.fn == "_ping":
        return {
            "id": req.id,
            "ok": True,
            "data": "pong",
            "protocol_version": PROTOCOL_VERSION,
        }
    if req.fn == "_shutdown":
        return {"id": req.id, "ok": True, "data": "bye"}
    # Resolve a callable directly from the loaded worker module
    try:
        mod = _WORKER_MODULE
        target = getattr(mod, req.fn, None) if mod is not None else None
        if callable(target) and not req.fn.startswith("_"):
            payload = req.payload
            if isinstance(payload, dict) and "__venvmux_payload_file__" in payload:
                path = payload["__venvmux_payload_file__"]
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        payload = json.load(f)
                finally:
                    with contextlib.suppress(Exception):
                        os.remove(path)
            result = _call_undecorated(target, payload)
            encoded = _to_jsonable(result)
            final = _maybe_spill_result(encoded)
            return {"id": req.id, "ok": True, "data": final}
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        return {
            "id": req.id,
            "ok": False,
            "error": str(exc),
            "error_code": "exception",
            "traceback": tb,
        }

    return {
        "id": req.id,
        "ok": False,
        "error": f"Function not found: {req.fn}",
        "error_code": "not_found",
        "traceback": "",
    }


def _load_worker_module() -> None:
    module_name = os.getenv("VENV_MUX_WORKER_MODULE")
    if not module_name:
        raise RuntimeError("VENV_MUX_WORKER_MODULE is not set")
    LOG.info("Loading worker module %s", module_name)
    importlib.invalidate_caches()
    try:
        # Keep a reference for undecorated fallback dispatch
        global _WORKER_MODULE
        _WORKER_MODULE = importlib.import_module(module_name)
    except Exception:
        # surface exception after logging for stdout consumers
        LOG.exception("Failed to import worker module %s", module_name)
        raise


def main() -> int:
    try:
        _load_worker_module()
    except Exception:
        LOG.exception("Failed to load worker module")
        return 2

    stdin = sys.stdin
    stdout = sys.stdout

    for line in iter(stdin.readline, ""):
        text = line.strip()
        if not text:
            continue
        try:
            serializer = os.getenv("VENV_MUX_SERIALIZER", "json").lower()
            if serializer == "orjson":
                try:
                    import orjson as _oj  # type: ignore

                    obj = _oj.loads(text)
                except Exception:
                    obj = json.loads(text)
            else:
                obj = json.loads(text)
            req = Request(id=obj["id"], fn=obj["fn"], payload=obj.get("payload"))
        except Exception as exc:  # noqa: BLE001
            LOG.warning("Invalid request JSON: %s", exc)
            try:
                rid = obj.get("id") if isinstance(obj, dict) else None
            except Exception:  # pragma: no cover
                rid = None
            _write_jsonl(
                stdout,
                {
                    "id": rid,
                    "ok": False,
                    "error": "invalid-json",
                    "error_code": "invalid_json",
                    "traceback": "",
                },
            )
            continue

        resp = _handle_request(req)
        _write_jsonl(stdout, resp)
        if req.fn == "_shutdown":
            LOG.info("Shutdown requested; exiting worker loop")
            break

    LOG.info("stdin closed; exiting")
    return 0


if __name__ == "__main__":  # pragma: no cover - module CLI
    raise SystemExit(main())
