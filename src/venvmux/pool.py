from __future__ import annotations

import contextlib
import json
import logging
import multiprocessing
import os
import queue
import subprocess
import threading
import time
import types
import uuid
import weakref
from collections import defaultdict, deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple

from .env import EnvManager, EnvSpec, ResolvedEnv
from .errors import (
    CallError,
    TimeoutError,
    WorkerCrashedError,
    WorkerStartError,
    ProtocolError,
    NotFoundError,
    InvalidJsonError,
    RemoteExceptionError,
)
from .logging import drain_stream_to_logger, get_logger
from .protocol import PROTOCOL_VERSION, RESULT_FILE_KEY


LOG = get_logger()


@dataclass(slots=True)
class _EnvAutoscaleConfig:
    """Typed configuration for per-environment autoscaling."""

    autogrow: bool
    min_workers: int
    max_workers: int
    scale_down_idle_s: float
    inflight: int
    saturation_window_len: int
    scale_up_cooldown_s: float


@dataclass(slots=True)
class _EnvDefaults:
    """Typed per-environment defaults for timeout and payload spill."""

    timeout: Optional[float]
    max_payload_bytes: Optional[int]


@dataclass(slots=True)
class _EnvConfig:
    """Complete typed configuration for a resolved environment."""

    module_name: str
    autoscale: _EnvAutoscaleConfig
    defaults: _EnvDefaults


@dataclass
class _Pending:
    q: "queue.Queue[Dict[str, Any]]"


class WorkerProcess:
    def __init__(
        self,
        resolved: ResolvedEnv,
        worker_module: str,
        inflight_limit: int = 4,
        start_timeout: float = 30.0,
        restart_backoff: tuple[float, ...] = (0.5, 1.0, 2.0),
        max_restarts: int = 1,
        worker_paths: Optional[List[Path]] = None,
        serializer: Optional[str] = None,
        on_restart: Optional[Callable[[], None]] = None,
    ) -> None:
        self.resolved = resolved
        self.worker_module = worker_module
        self.inflight = threading.Semaphore(inflight_limit)
        self._inflight_limit = inflight_limit
        self._proc: Optional[subprocess.Popen[str]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._stderr_thread: Optional[threading.Thread] = None
        self._pending: Dict[str, _Pending] = {}
        self._pending_lock = threading.Lock()
        self._rr_counter = 0
        self._start_timeout = start_timeout
        self._restart_backoff = restart_backoff
        self._max_restarts = max_restarts
        self._worker_paths = list(worker_paths or [])
        self._serializer = serializer or "json"
        self._on_restart = on_restart

    def start(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        env = os.environ.copy()
        env["VENV_MUX_WORKER_MODULE"] = self.worker_module
        env["VENV_MUX_IS_WORKER"] = "1"
        env["VENV_MUX_SERIALIZER"] = self._serializer
        # Optional max result bytes passed from pool via instance attribute
        max_result = getattr(self, "_max_result_bytes", None)
        if isinstance(max_result, int) and max_result > 0:
            env["VENV_MUX_MAX_RESULT_BYTES"] = str(max_result)
        # Inject additional worker paths into PYTHONPATH for import resolution
        if self._worker_paths:
            pp = env.get("PYTHONPATH", "")
            parts = [str(p) for p in self._worker_paths] + ([pp] if pp else [])
            env["PYTHONPATH"] = os.pathsep.join(parts)
        cmd = [str(self.resolved.python_path), "-m", "venvmux.worker_runtime"]
        LOG.info("Starting worker: %s", " ".join(cmd))
        creationflags = 0
        if os.name == "nt":
            # Avoid console window popups on Windows
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
            close_fds=(os.name != "nt"),
            start_new_session=(os.name != "nt"),
            creationflags=creationflags,
        )
        assert self._proc.stdin and self._proc.stdout and self._proc.stderr
        self._reader_thread = threading.Thread(
            target=self._reader_loop, name="venvmux-reader", daemon=True
        )
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(
            target=drain_stream_to_logger,
            args=(
                self._proc.stderr,
                LOG,
                logging.INFO,
                getattr(self.resolved, "name", None),
            ),
            name="venvmux-stderr",
            daemon=True,
        )
        self._stderr_thread.start()
        # Healthcheck
        ok = self._ping(timeout=self._start_timeout)
        if (not ok) or (getattr(self, "_last_ping_version", None) != PROTOCOL_VERSION):
            self.stop()
            if ok and getattr(self, "_last_ping_version", None) is not None:
                raise WorkerStartError(
                    f"Protocol mismatch (pool={PROTOCOL_VERSION}, worker={self._last_ping_version})"
                )
            raise WorkerStartError("Worker failed healthcheck")

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if not proc:
            return
        try:
            # Try graceful shutdown first
            try:
                self._send_recv("_shutdown", None, timeout=2.0)
            except Exception:
                pass
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except Exception:
                proc.kill()
            # Close pipes to prevent resource warnings
            with contextlib.suppress(Exception):
                if proc.stdin:
                    proc.stdin.close()
            with contextlib.suppress(Exception):
                if proc.stdout:
                    proc.stdout.close()
            with contextlib.suppress(Exception):
                if proc.stderr:
                    proc.stderr.close()
        finally:
            # fail all pending
            with self._pending_lock:
                for rid, pend in list(self._pending.items()):
                    pend.q.put(
                        {
                            "id": rid,
                            "ok": False,
                            "error": "worker-stopped",
                            "traceback": "",
                        }
                    )
                self._pending.clear()
            # Join threads to finish cleanly
            rt = self._reader_thread
            st = self._stderr_thread
            self._reader_thread = None
            self._stderr_thread = None
            if rt:
                with contextlib.suppress(Exception):
                    rt.join(timeout=1.0)
            if st:
                with contextlib.suppress(Exception):
                    st.join(timeout=1.0)

    def _reader_loop(self) -> None:
        assert self._proc and self._proc.stdout
        try:
            for line in iter(self._proc.stdout.readline, ""):
                text = line.strip()
                if not text:
                    continue
                try:
                    if self._serializer == "orjson":
                        try:
                            import orjson as _oj  # type: ignore

                            obj = _oj.loads(text)
                        except Exception:  # fallback
                            obj = json.loads(text)
                    else:
                        obj = json.loads(text)
                except Exception:
                    LOG.warning("Invalid JSON from worker: %s", text)
                    continue
                rid = obj.get("id")
                if not isinstance(rid, str):
                    LOG.warning("Missing id in worker response: %s", obj)
                    continue
                with self._pending_lock:
                    pend = self._pending.get(rid)
                if pend is None:
                    LOG.warning("Unknown response id: %s", rid)
                    continue
                pend.q.put(obj)
        except Exception as exc:
            # Stream closed or process ended; notify pending below
            LOG.debug("Reader loop ended: %s", exc)
        # EOF
        with self._pending_lock:
            for rid, pend in list(self._pending.items()):
                pend.q.put(
                    {"id": rid, "ok": False, "error": "worker-eof", "traceback": ""}
                )
            self._pending.clear()

    def _ping(self, timeout: float = 5.0) -> bool:
        try:
            resp = self._send_recv("_ping", None, timeout)
            try:
                self._last_ping_version = int(resp.get("protocol_version"))
            except Exception:
                self._last_ping_version = None
            return bool(resp.get("ok")) and resp.get("data") == "pong"
        except Exception:
            return False

    def _send_recv(self, fn: str, payload: Any, timeout: float) -> Dict[str, Any]:
        if not self._proc or not self._proc.stdin:
            raise WorkerCrashedError("worker not running")
        rid = str(uuid.uuid4())
        q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        with self._pending_lock:
            self._pending[rid] = _Pending(q)
        req = {"id": rid, "fn": fn, "payload": payload}
        try:
            if self._serializer == "orjson":
                try:
                    import orjson as _oj  # type: ignore

                    self._proc.stdin.write(_oj.dumps(req).decode("utf-8") + "\n")
                except Exception:
                    self._proc.stdin.write(json.dumps(req) + "\n")
            else:
                self._proc.stdin.write(json.dumps(req) + "\n")
            self._proc.stdin.flush()
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise WorkerCrashedError(f"failed to write to worker: {exc}") from exc
        try:
            resp = q.get(timeout=timeout)
        except queue.Empty:
            with self._pending_lock:
                self._pending.pop(rid, None)
            # Best-effort cleanup of spilled payload file if present
            try:
                if isinstance(payload, dict) and "__venvmux_payload_file__" in payload:
                    with contextlib.suppress(Exception):
                        os.remove(payload["__venvmux_payload_file__"])
            finally:
                pass
            raise TimeoutError(f"call timed out after {timeout}s")
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)
        # Validate response shape
        if not isinstance(resp, dict) or "ok" not in resp or "id" not in resp:
            raise ProtocolError("invalid response shape")
        return resp

    def call(self, fn: str, payload: dict, timeout: float) -> Any:
        with self.inflight:
            attempts = 0
            while True:
                try:
                    resp = self._send_recv(fn, payload, timeout)
                    break
                except WorkerCrashedError:
                    if attempts >= self._max_restarts:
                        raise
                    delay = self._restart_backoff[
                        min(attempts, len(self._restart_backoff) - 1)
                    ]
                    with contextlib.suppress(Exception):
                        self.stop()
                    import time as _t

                    _t.sleep(delay)
                    if callable(self._on_restart):
                        with contextlib.suppress(Exception):
                            self._on_restart()
                    self.start()
                    attempts += 1
        if not resp.get("ok"):
            code = resp.get("error_code")
            base_message = resp.get("error", "unknown-error")
            message = f"{self.resolved.name}.{fn}: {base_message}"
            tb = resp.get("traceback")
            if code == "not_found":
                raise NotFoundError(message, code=code, traceback=tb)
            if code == "invalid_json":
                raise InvalidJsonError(message, code=code, traceback=tb)
            if code == "exception":
                raise RemoteExceptionError(message, code=code, traceback=tb)
            raise CallError(message, code=code, traceback=tb)
        return resp.get("data")


class Pool:
    def __init__(
        self,
        home: Optional[Path | str] = None,
        max_payload_bytes: Optional[int] = None,
        max_result_bytes: Optional[int] = None,
        serializer: Optional[Literal["json", "orjson"]] = None,
    ) -> None:
        self.env_manager = EnvManager(home=home)
        self._env_workers: Dict[str, List[WorkerProcess]] = defaultdict(list)
        self._env_rr: Dict[str, int] = defaultdict(int)
        self._env_config: Dict[str, _EnvConfig] = {}
        self._lock = threading.Lock()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._max_payload_bytes = max_payload_bytes
        self._max_result_bytes = max_result_bytes
        # Accept only known serializers when provided; default to json behavior
        if isinstance(serializer, str) and serializer.lower() in ("json", "orjson"):
            self._serializer = serializer.lower()
        else:
            self._serializer = None
        self._env_last_used: Dict[str, float] = {}
        self._stop_event = threading.Event()
        self._stopped = False
        self._scaler_thread = threading.Thread(
            target=self._scaler_loop, name="venvmux-scaler", daemon=True
        )
        self._scaler_thread.start()
        # Track recent saturation signals for growth decision stability
        self._env_saturation: Dict[str, deque[bool]] = {}
        # Basic metrics
        self._env_metrics_total_calls: Dict[str, int] = defaultdict(int)
        self._env_metrics_restarts: Dict[str, int] = defaultdict(int)
        self._env_metrics_last_restart: Dict[str, float] = {}
        # Autoscale cooldown tracking
        self._env_last_grow_time: Dict[str, float] = {}
        # Ensure cleanup if user forgets to call stop()
        self._finalizer = weakref.finalize(
            self, Pool._cleanup, self._env_workers, self._stop_event, self._executor
        )

    def resolve_env(self, name: str, env: EnvSpec, worker_module: Any) -> None:
        module_name = (
            worker_module.__name__
            if isinstance(worker_module, types.ModuleType)
            else str(worker_module)
        )
        resolved = self.env_manager.resolve(name, env, module_name)
        # Determine worker sizing
        min_workers = env.min_workers if env.min_workers is not None else 1
        max_default = max(2, multiprocessing.cpu_count())
        max_workers = env.max_workers if env.max_workers is not None else max_default
        autogrow = env.autogrow if env.autogrow is not None else (env.workers == "auto")
        scale_down_idle_s = (
            env.scale_down_idle_s if env.scale_down_idle_s is not None else 120.0
        )
        saturation_window = env.saturation_window_len
        if not isinstance(saturation_window, int) or saturation_window <= 0:
            saturation_window = 5
        grow_cooldown = env.scale_up_cooldown_s
        if not isinstance(grow_cooldown, (int, float)) or grow_cooldown < 0:
            grow_cooldown = 2.0

        # Build typed config
        autoscale_config = _EnvAutoscaleConfig(
            autogrow=autogrow,
            min_workers=min_workers,
            max_workers=max_workers,
            scale_down_idle_s=scale_down_idle_s,
            inflight=env.inflight,
            saturation_window_len=saturation_window,
            scale_up_cooldown_s=float(grow_cooldown),
        )
        defaults_config = _EnvDefaults(
            timeout=env.default_timeout,
            max_payload_bytes=env.default_max_payload_bytes,
        )
        env_config = _EnvConfig(
            module_name=module_name,
            autoscale=autoscale_config,
            defaults=defaults_config,
        )

        # Start initial workers
        initial = min_workers if env.workers == "auto" else int(env.workers)
        workers: List[WorkerProcess] = []
        for _ in range(initial):
            start_timeout = (
                env.worker_start_timeout
                if env.worker_start_timeout is not None
                else 30.0
            )

            # capture env name in callback for metrics
            def _on_restart(env_name: str = name) -> None:
                now_ts = time.monotonic()
                with self._lock:
                    self._env_metrics_restarts[env_name] += 1
                    self._env_metrics_last_restart[env_name] = now_ts

            wp = WorkerProcess(
                resolved,
                module_name,
                inflight_limit=env.inflight,
                start_timeout=start_timeout,
                restart_backoff=(
                    env.restart_backoff
                    if env.restart_backoff is not None
                    else (0.5, 1.0, 2.0)
                ),
                max_restarts=(env.max_restarts if env.max_restarts is not None else 1),
                worker_paths=(env.worker_paths or []),
                serializer=(
                    self._serializer if isinstance(self._serializer, str) else None
                ),
                on_restart=_on_restart,
            )
            # propagate result spill threshold to worker
            if isinstance(self._max_result_bytes, int) and self._max_result_bytes > 0:
                wp._max_result_bytes = self._max_result_bytes
            wp.start()
            workers.append(wp)
        with self._lock:
            # stop old workers if re-resolving
            for old in self._env_workers.get(name, []):
                with contextlib.suppress(Exception):
                    old.stop()
            self._env_workers[name] = workers
            self._env_rr[name] = 0
            self._env_config[name] = env_config
            self._env_last_used[name] = time.monotonic()
            # initialize metrics
            self._env_metrics_total_calls[name] = 0
            self._env_metrics_restarts[name] = 0
            self._env_last_grow_time[name] = 0.0
            # initialize saturation window per env
            self._env_saturation[name] = deque(maxlen=saturation_window)

    def _choose_worker(self, name: str) -> WorkerProcess:
        with self._lock:
            workers = self._env_workers.get(name)
            if not workers:
                raise WorkerStartError(f"environment not resolved: {name}")
            idx = self._env_rr[name] % len(workers)
            self._env_rr[name] += 1
            return workers[idx]

    def call(self, fn: str, payload: dict, env: str, timeout: float = 60.0) -> Any:
        # Opportunistic autogrow before choosing worker
        self._maybe_grow(env)
        worker = self._choose_worker(env)
        # Apply per-env payload spill default if available
        config = self._env_config.get(env)
        default_timeout = config.defaults.timeout if config else None
        default_spill = config.defaults.max_payload_bytes if config else None
        # Temporarily override spill threshold if provided per env
        original = self._max_payload_bytes
        if default_spill is not None and original is None:
            self._max_payload_bytes = default_spill
        try:
            payload_to_send = self._maybe_spill_payload(payload)
        finally:
            self._max_payload_bytes = original
        # update last used
        with self._lock:
            self._env_last_used[env] = time.monotonic()
        # Use per-env default timeout if caller didn't override
        effective_timeout = timeout
        if effective_timeout == 60.0 and default_timeout is not None:
            effective_timeout = default_timeout
        # Delegate bounded restart behavior to the worker process call logic
        try:
            result = worker.call(fn, payload_to_send, effective_timeout)
            # Post-process spilled results manifest
            if isinstance(result, dict) and RESULT_FILE_KEY in result:
                path = result.get(RESULT_FILE_KEY)
                try:
                    with open(str(path), "r", encoding="utf-8") as f:
                        result = json.load(f)
                finally:
                    with contextlib.suppress(Exception):
                        os.remove(str(path))
        finally:
            with self._lock:
                self._env_metrics_total_calls[env] += 1
        return result

    def call_async(
        self, fn: str, payload: dict, env: str, timeout: float = 60.0
    ) -> Future:
        if self._executor is None:
            self._executor = ThreadPoolExecutor()
        return self._executor.submit(self.call, fn, payload, env, timeout)

    def call_many(
        self,
        calls: Sequence[Tuple[str, dict]],
        env: str,
        timeout: float = 60.0,
        max_workers: Optional[int] = None,
    ) -> List[Any]:
        def _one(args: Tuple[str, dict]) -> Any:
            fn, pl = args
            return self.call(fn, pl, env=env, timeout=timeout)

        if max_workers is None:
            if self._executor is None:
                self._executor = ThreadPoolExecutor()
            futures = [self._executor.submit(_one, c) for c in calls]
            results: List[Any] = []
            for fut in futures:
                results.append(fut.result())
            return results
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as exe:
                futures = [exe.submit(_one, c) for c in calls]
                results: List[Any] = []
                for fut in futures:
                    results.append(fut.result())
                return results

    def stop(self, name: Optional[str] = None) -> None:
        """Stop either a specific environment or the entire pool.

        When a name is provided, only that environment's workers are stopped and
        the pool's background executor and scaler remain active. When no name is
        provided, all environments are stopped and the pool is fully torn down.
        """
        if name is not None:
            # Stop only a single environment
            self.stop_env(name)
            return
        # Full shutdown path
        if self._stopped:
            return
        self._stopped = True
        # Detach finalizer since we're doing explicit cleanup
        self._finalizer.detach()
        with self._lock:
            names = list(self._env_workers.keys())
        for n in names:
            self.stop_env(n)
        exe = self._executor
        self._executor = None
        if exe is not None:
            with contextlib.suppress(Exception):
                exe.shutdown(wait=True, cancel_futures=True)
        self._stop_event.set()
        st = self._scaler_thread
        self._scaler_thread = None
        if st is not None:
            with contextlib.suppress(Exception):
                st.join(timeout=2.0)

    def stop_env(self, name: str) -> None:
        """Stop all workers for a single environment without tearing down the pool."""
        with self._lock:
            workers = self._env_workers.pop(name, [])
            self._env_rr.pop(name, None)
            self._env_config.pop(name, None)
            self._env_last_used.pop(name, None)
        for w in workers:
            with contextlib.suppress(Exception):
                w.stop()

    # Alias for intuitive shutdown
    def close(self) -> None:
        self.stop()

    def reload_env(self, name: str) -> None:
        """Gracefully restart all workers for an environment and re-import module.

        Keeps sizing and config the same.
        """
        with self._lock:
            workers = list(self._env_workers.get(name, []))
            config = self._env_config.get(name)
        if not workers:
            raise WorkerStartError(f"environment not resolved: {name}")
        # capture config
        inflight = config.autoscale.inflight if config else 4
        module_name = config.module_name if config else None
        resolved = workers[0].resolved
        # stop existing workers
        for w in workers:
            with contextlib.suppress(Exception):
                w.stop()
        # start same count of workers
        new_workers: List[WorkerProcess] = []
        for _ in range(len(workers)):
            wp = WorkerProcess(resolved, module_name or "", inflight_limit=inflight)
            wp.start()
            new_workers.append(wp)
        with self._lock:
            self._env_workers[name] = new_workers

    def __enter__(self) -> "Pool":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        self.stop()

    @staticmethod
    def _cleanup(
        env_workers: Dict[str, List[WorkerProcess]],
        stop_event: threading.Event,
        executor: Optional[ThreadPoolExecutor],
    ) -> None:
        """Static cleanup method for weakref.finalize to ensure resources are released."""
        stop_event.set()
        for workers in env_workers.values():
            for w in workers:
                with contextlib.suppress(Exception):
                    w.stop()
        env_workers.clear()
        if executor is not None:
            with contextlib.suppress(Exception):
                executor.shutdown(wait=False, cancel_futures=True)

    def _maybe_spill_payload(self, payload: dict) -> dict:
        threshold = self._max_payload_bytes
        if threshold is None:
            return payload
        try:
            data = json.dumps(payload)
        except Exception:
            return payload
        if len(data.encode("utf-8")) <= threshold:
            return payload
        import tempfile

        fd, path = tempfile.mkstemp(prefix="venvmux_payload_", suffix=".json")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as f:
            f.write(data)
        return {"__venvmux_payload_file__": path}

    def _maybe_grow(self, env: str) -> None:
        config = self._env_config.get(env)
        if not config or not config.autoscale.autogrow:
            return
        autoscale = config.autoscale
        with self._lock:
            workers = self._env_workers.get(env, [])
            if len(workers) >= autoscale.max_workers:
                return
            now = time.monotonic()
            last_grow = self._env_last_grow_time.get(env, 0.0)
            if now - last_grow < autoscale.scale_up_cooldown_s:
                return
            all_full = True
            for w in workers:
                acquired = w.inflight.acquire(blocking=False)
                if acquired:
                    w.inflight.release()
                    all_full = False
                    break
            # Track saturation observations
            if env not in self._env_saturation:
                self._env_saturation[env] = deque(maxlen=autoscale.saturation_window_len)
            self._env_saturation[env].append(all_full)
            # Require majority of recent observations to be saturated to grow
            recent = self._env_saturation[env]
            saturated_majority = (
                recent and sum(1 for s in recent if s) > len(recent) // 2
            )
            if saturated_majority and workers:
                first = workers[0]
                wp = WorkerProcess(
                    first.resolved,
                    first.worker_module,
                    inflight_limit=autoscale.inflight,
                )
                with contextlib.suppress(Exception):
                    wp.start()
                    self._env_workers[env].append(wp)
                    self._env_last_grow_time[env] = now

    def _scaler_loop(self) -> None:
        while not self._stop_event.wait(1.0):
            now = time.monotonic()
            with self._lock:
                for env, last in list(self._env_last_used.items()):
                    config = self._env_config.get(env)
                    if not config or not config.autoscale.autogrow:
                        continue
                    autoscale = config.autoscale
                    if autoscale.scale_down_idle_s <= 0:
                        continue
                    if now - last < autoscale.scale_down_idle_s:
                        continue
                    workers = self._env_workers.get(env, [])
                    # Stop oldest worker first (FIFO) to preserve caches in newer ones
                    while len(workers) > autoscale.min_workers:
                        w = workers.pop(0) if workers else None
                        if w is None:
                            break
                        with contextlib.suppress(Exception):
                            w.stop()

    # ----- Health API -----
    def health(self, env: str) -> Dict[str, Any]:
        with self._lock:
            workers = list(self._env_workers.get(env, []))
            last_used = self._env_last_used.get(env)
            total_calls = self._env_metrics_total_calls.get(env)
            restarts = self._env_metrics_restarts.get(env)
            last_restart = self._env_metrics_last_restart.get(env)
        info = {
            "workers": len(workers),
            "inflight_limits": [getattr(w, "_inflight_limit", None) for w in workers],
            "last_used": last_used,
            "total_calls": total_calls,
            "restarts": restarts,
            "last_restart": last_restart,
        }
        return info

    def list_envs(self) -> List[str]:
        with self._lock:
            return list(self._env_workers.keys())

    def health_all(self) -> Dict[str, Dict[str, Any]]:
        with self._lock:
            names = list(self._env_workers.keys())
        return {n: self.health(n) for n in names}

    @classmethod
    def from_envs(
        cls,
        envs: Dict[str, tuple[EnvSpec, str]],
        home: Optional[Path | str] = None,
    ) -> "Pool":
        pool = cls(home=home)
        for name, (spec, worker_module) in envs.items():
            pool.resolve_env(name, spec, worker_module)
        return pool


class VenvHandle:
    """Ergonomic handle for interacting with a resolved environment.

    Provides a dynamic attribute proxy that allows calling remote functions as
    methods: e.g., ``pool.venv("env").compute(x=1)`` which will pack kwargs
    into the payload dict automatically.
    """

    def __init__(self, pool: "Pool", name: str) -> None:
        self._pool = pool
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    def call(self, fn: str, payload: dict, timeout: Optional[float] = None) -> Any:
        to = timeout
        if to is None:
            # fallback to pool-level default (60s)
            to = 60.0
        return self._pool.call(fn, payload, env=self._name, timeout=to)

    def __getattr__(self, fn: str):  # noqa: D401
        """Return a callable that invokes the named remote function.

        Usage:
            env.compute(n=2)        # packs kwargs to payload
            env.compute({"n": 2})   # single dict positional payload
        """

        def _caller(*args: Any, **kwargs: Any) -> Any:
            if args and not kwargs and len(args) == 1 and isinstance(args[0], dict):
                payload = args[0]
            elif kwargs:
                payload = kwargs
            elif not args and not kwargs:
                payload = {}
            else:
                # Fallback: attempt to pack positional args under "args"
                payload = {"__args__": list(args)}
            return self.call(fn, payload)

        return _caller

    def __enter__(self) -> "VenvHandle":  # type: ignore[override]
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        # Do not stop the whole pool; caller can manage lifecycle at pool level
        return None

    def map(
        self,
        fn: str,
        items: Sequence[dict],
        timeout: Optional[float] = None,
        max_workers: Optional[int] = None,
    ) -> List[Any]:
        to = timeout if timeout is not None else 60.0
        calls: List[Tuple[str, dict]] = [(fn, it) for it in items]
        return self._pool.call_many(
            calls, env=self._name, timeout=to, max_workers=max_workers
        )

    def imap(
        self,
        fn: str,
        items: Sequence[dict],
        timeout: Optional[float] = None,
        max_workers: Optional[int] = None,
    ):
        # Simple generator over map for now
        for result in self.map(fn, items, timeout=timeout, max_workers=max_workers):
            yield result

    def __repr__(self) -> str:  # pragma: no cover - trivial
        return f"VenvHandle(name={self._name!r})"


def _ensure_env(pool: Pool, name: str) -> None:
    """Validate that an env is resolved by attempting a worker selection."""
    try:
        pool._choose_worker(name)
    except Exception as exc:  # noqa: BLE001
        raise WorkerStartError(f"environment not resolved: {name}") from exc


def _venv(self: Pool, name: str) -> VenvHandle:
    _ensure_env(self, name)
    return VenvHandle(self, name)


# Bind as a method to avoid breaking existing imports at top-level
setattr(Pool, "venv", _venv)
