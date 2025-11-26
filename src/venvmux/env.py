from __future__ import annotations

import contextlib
import dataclasses
import functools
import hashlib
import importlib
import importlib.util
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from .errors import (
    DependencyResolutionError,
    EnvLockError,
    InstallerError,
    VenvBuildError,
)
from .logging import get_logger


LOG = get_logger()


DEFAULT_REQUIREMENTS_ORDER = (
    "requirements.lock",
    "requirements.txt",
    os.path.join("requirements", "prod.txt"),
    os.path.join("requirements", "base.txt"),
)


def _read_file_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _normalize_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def _sha256_of_text(text: str) -> str:
    h = hashlib.sha256()
    h.update(text.encode("utf-8"))
    return h.hexdigest()


def _expand_home(path: Path) -> Path:
    return Path(os.path.expanduser(str(path))).resolve()


@functools.lru_cache(maxsize=1)
def _which_uv() -> Optional[str]:
    return shutil.which("uv")


@dataclass(slots=True)
class EnvSpec:
    project_root: Optional[Path | str] = None
    pyproject_root: Optional[Path | str] = None
    requirements_path: Optional[Path | str] = None
    packages: Optional[List[str]] = None
    extras: Optional[List[str]] = None
    python: Optional[Path | str] = None
    uv_preferred: bool = True
    prefer_requirements: bool = False
    mode: Literal["auto", "pyproject", "requirements", "inline"] = "auto"
    workers: int | str = "auto"
    inflight: int = 4
    # Autoscaling (applies when workers == "auto" unless explicitly set)
    min_workers: Optional[int] = None
    max_workers: Optional[int] = None
    autogrow: Optional[bool] = None
    scale_down_idle_s: Optional[float] = None
    # Autoscale tuning
    saturation_window_len: Optional[int] = None
    scale_up_cooldown_s: Optional[float] = None
    worker_start_timeout: Optional[float] = None
    # Optional advanced knobs
    max_restarts: Optional[int] = None
    restart_backoff: Optional[tuple[float, ...]] = None
    install: bool = True
    # Worker import path injection
    worker_paths: Optional[List[Path | str]] = None
    # Per-env defaults
    default_timeout: Optional[float] = None
    default_max_payload_bytes: Optional[int] = None

    def normalized(self) -> "EnvSpec":
        spec = dataclasses.replace(self)
        if isinstance(spec.project_root, str):
            spec.project_root = Path(spec.project_root)
        if isinstance(spec.pyproject_root, str):
            spec.pyproject_root = Path(spec.pyproject_root)
        if isinstance(spec.requirements_path, str):
            spec.requirements_path = Path(spec.requirements_path)
        if isinstance(spec.python, str):
            spec.python = Path(spec.python)
        # Normalize worker_paths
        if spec.worker_paths:
            paths: List[Path] = []
            seen: set[str] = set()
            for p in spec.worker_paths:
                pp = Path(p) if isinstance(p, str) else p
                try:
                    rp = pp.expanduser().resolve()
                except Exception:
                    rp = pp
                key = str(rp)
                if key not in seen:
                    seen.add(key)
                    paths.append(rp)
            spec.worker_paths = paths
        spec.packages = list(spec.packages or [])
        spec.extras = list(spec.extras or [])
        return spec


@dataclass(slots=True)
class ResolvedEnv:
    name: str
    python_path: Path
    venv_path: Optional[Path]
    hash: str
    project_root: Optional[Path]


class FileLock:
    """Cross-platform advisory file lock based on stdlib only.

    On POSIX, uses fcntl.flock; on Windows, msvcrt.locking. The lock file persists
    under VENV_MUX_HOME/locks/{hash}.lock.
    """

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fh: Optional[io.TextIOWrapper] = None

    def acquire(self, timeout: float = 300.0, poll: float = 0.2) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        start = time.monotonic()
        self._fh = open(self.lock_path, "a+")
        while True:
            try:
                self._lock()
                return
            except EnvLockError:
                if time.monotonic() - start > timeout:
                    raise
                time.sleep(poll)

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            self._unlock()
        finally:
            try:
                self._fh.close()
            finally:
                self._fh = None

    def _lock(self) -> None:
        if self._fh is None:
            raise EnvLockError("lock file not open")
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception as exc:  # noqa: BLE001
            raise EnvLockError(str(exc)) from exc

    def _unlock(self) -> None:
        if self._fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except Exception as exc:  # noqa: BLE001
            raise EnvLockError(str(exc)) from exc

    def __enter__(self) -> "FileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # type: ignore[override]
        self.release()


class EnvManager:
    def __init__(
        self, home: Optional[Path | str] = None, dry_run: bool = False
    ) -> None:
        if home is None:
            home = os.getenv("VENV_MUX_HOME", os.path.join(Path.home(), ".venvmux"))
        self.home = _expand_home(Path(home))
        self.envs_dir = self.home / "envs"
        self.locks_dir = self.home / "locks"
        self.dry_run = dry_run

    # ---------- public API ----------
    def resolve(self, name: str, env: EnvSpec, worker_module: str) -> ResolvedEnv:
        spec = env.normalized()
        project_root = self._auto_detect_project_root(spec, worker_module)
        hash_value, chosen = self._compute_hash(spec, project_root)

        # If spec.python override is provided, skip venv creation and use it
        if spec.python:
            python_path = Path(spec.python).resolve()
            return ResolvedEnv(
                name=name,
                python_path=python_path,
                venv_path=None,
                hash=hash_value,
                project_root=project_root,
            )

        venv_path = self.envs_dir / hash_value
        python_path = (
            venv_path
            / ("Scripts" if os.name == "nt" else "bin")
            / ("python.exe" if os.name == "nt" else "python")
        )
        lock = FileLock(self.locks_dir / f"{hash_value}.lock")

        with lock:
            if not python_path.exists():
                self._create_venv(venv_path)
                try:
                    self._install_dependencies(spec, project_root, chosen, python_path)
                except Exception:
                    # Cleanup broken venv for retry next time
                    with contextlib.suppress(Exception):
                        shutil.rmtree(venv_path)
                    raise

        return ResolvedEnv(
            name=name,
            python_path=python_path,
            venv_path=venv_path,
            hash=hash_value,
            project_root=project_root,
        )

    # ---------- detection & hashing ----------
    def _auto_detect_project_root(
        self, spec: EnvSpec, worker_module: str
    ) -> Optional[Path]:
        # Explicit override wins
        if spec.pyproject_root:
            return Path(spec.pyproject_root).resolve()
        if spec.project_root:
            return Path(spec.project_root).resolve()
        # Locate module file without importing it to avoid side effects
        module_file: Optional[Path] = None
        # Extend search paths with worker_paths and current PYTHONPATH
        extra_paths: List[str] = []
        if spec.worker_paths:
            extra_paths.extend(str(p) for p in spec.worker_paths)
        py_path = os.environ.get("PYTHONPATH", "")
        if py_path:
            extra_paths.extend([p for p in py_path.split(os.pathsep) if p])
        # Try default sys.path first
        try:
            spec_obj = importlib.util.find_spec(worker_module)
        except Exception:
            spec_obj = None
        if spec_obj and getattr(spec_obj, "origin", None):
            module_file = Path(spec_obj.origin)  # type: ignore[arg-type]
        else:
            # Try with augmented search path by probing expected file locations
            mod_rel = Path(*worker_module.split(".")).with_suffix(".py")
            for base in extra_paths:
                candidate = Path(base) / mod_rel
                if candidate.exists():
                    module_file = candidate
                    break
        if module_file is None:
            return None
        start = Path(module_file).resolve().parent
        # Walk up until a pyproject.toml is found
        for parent in [start, *start.parents]:
            cand = parent / "pyproject.toml"
            if cand.exists():
                return parent
        return None

    def _compute_hash(
        self, spec: EnvSpec, project_root: Optional[Path]
    ) -> Tuple[str, Dict[str, Any]]:
        chosen: Dict[str, Any] = {
            "python": str(spec.python) if spec.python else None,
            "mode": spec.mode,
            "uv_preferred": spec.uv_preferred,
            "prefer_requirements": spec.prefer_requirements,
            "extras": list(spec.extras or []),
            "packages": list(spec.packages or []),
            "platform": sys.platform,
            "machine": platform.machine(),
            "impl": platform.python_implementation(),
            "interpreter": sys.executable,
            "version": list(sys.version_info[:3]),
        }

        # include project_root path
        chosen["project_root"] = str(project_root) if project_root else None

        # gather files contents
        files_content: Dict[str, str] = {}
        if project_root:
            pyproject = project_root / "pyproject.toml"
            uv_lock = project_root / "uv.lock"
            if pyproject.exists():
                files_content[str(pyproject)] = _read_file_text(pyproject)
            if uv_lock.exists():
                files_content[str(uv_lock)] = _read_file_text(uv_lock)

            req_path = self._select_requirements_file(spec, project_root)
            if req_path:
                files_content[str(req_path)] = _read_file_text(req_path)
                chosen["requirements_path"] = str(req_path)
        else:
            chosen["requirements_path"] = None

        chosen["files"] = {
            k: _sha256_of_text(v) for k, v in sorted(files_content.items())
        }
        chosen["inline_packages"] = list(spec.packages or [])

        # Hash influencing installer-related environment variables
        for key in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "UV_INDEX"):
            val = os.environ.get(key)
            if val is not None:
                chosen[f"env:{key}"] = val

        digest = _sha256_of_text(_normalize_json(chosen))
        return digest, chosen

    # ---------- installers & venv ----------
    def _create_venv(self, venv_path: Path) -> None:
        LOG.info("Creating venv at %s", venv_path)
        venv_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = [sys.executable, "-m", "venv", str(venv_path)]
        self._run(cmd, cwd=None)

    def _select_requirements_file(
        self, spec: EnvSpec, project_root: Path
    ) -> Optional[Path]:
        if spec.requirements_path:
            candidate = Path(spec.requirements_path)
            return candidate if candidate.exists() else None
        for rel in DEFAULT_REQUIREMENTS_ORDER:
            p = project_root / rel
            if p.exists():
                return p
        return None

    def _install_dependencies(
        self,
        spec: EnvSpec,
        project_root: Optional[Path],
        chosen: Dict[str, Any],
        python_path: Path,
    ) -> None:
        # Allow skipping install entirely
        if not spec.install:
            LOG.info("Install disabled via EnvSpec; skipping dependency installation")
            return
        uv = _which_uv() if spec.uv_preferred else None

        # Strategy selection according to priority
        if (
            spec.mode in ("auto", "pyproject")
            and project_root
            and not spec.prefer_requirements
        ):
            pyproject = project_root / "pyproject.toml"
            if pyproject.exists():
                uv_lock = project_root / "uv.lock"
                if uv and uv_lock.exists():
                    # uv sync --frozen into our venv
                    cmd = [uv, "sync", "--frozen", "--python", str(python_path)]
                    self._run(cmd, cwd=project_root)
                    return
                # else: editable install of project
                extras_suffix = f"[{','.join(spec.extras)}]" if spec.extras else ""
                if uv:
                    cmd = [
                        uv,
                        "pip",
                        "install",
                        "-e",
                        f".{extras_suffix}",
                        "--python",
                        str(python_path),
                    ]
                    self._run(cmd, cwd=project_root)
                else:
                    # upgrade tooling then install
                    self._run(
                        [
                            str(python_path),
                            "-m",
                            "pip",
                            "install",
                            "--upgrade",
                            "pip",
                            "setuptools",
                            "wheel",
                        ],
                        cwd=project_root,
                    )
                    self._run(
                        [
                            str(python_path),
                            "-m",
                            "pip",
                            "install",
                            "-e",
                            f".{extras_suffix}",
                            "--no-input",
                        ],
                        cwd=project_root,
                    )
                return

        # Requirements path
        req_path = None
        if project_root:
            req_path = self._select_requirements_file(spec, project_root)
        if spec.mode in ("requirements", "auto") and (
            spec.prefer_requirements or req_path is not None
        ):
            if req_path is None:
                raise DependencyResolutionError("No requirements file found")
            if uv:
                cmd = [
                    uv,
                    "pip",
                    "install",
                    "-r",
                    str(req_path),
                    "--python",
                    str(python_path),
                ]
                self._run(cmd, cwd=project_root)
            else:
                self._run(
                    [
                        str(python_path),
                        "-m",
                        "pip",
                        "install",
                        "--upgrade",
                        "pip",
                        "setuptools",
                        "wheel",
                    ],
                    cwd=project_root,
                )
                self._run(
                    [str(python_path), "-m", "pip", "install", "-r", str(req_path)],
                    cwd=project_root,
                )
            # Also install inline packages if provided
            if spec.packages:
                self._install_inline_packages(
                    spec.packages, python_path, uv, cwd=project_root
                )
            return

        # Inline packages as last resort
        if spec.mode in ("inline", "auto") and spec.packages:
            self._install_inline_packages(
                spec.packages, python_path, uv, cwd=project_root
            )
            return

        # As a final fallback, try parsing PEP 621 dependencies
        if spec.mode in ("auto", "pyproject") and project_root:
            deps = self._parse_pep621_dependencies(project_root)
            if deps:
                self._install_inline_packages(deps, python_path, uv, cwd=project_root)
                return

        # If we reach here, nothing to install (empty env) is acceptable
        LOG.info("No dependencies to install for env")

    def _install_inline_packages(
        self,
        packages: List[str],
        python_path: Path,
        uv: Optional[str],
        cwd: Optional[Path],
    ) -> None:
        if uv:
            cmd = [uv, "pip", "install", *packages, "--python", str(python_path)]
            self._run(cmd, cwd=cwd)
        else:
            self._run(
                [
                    str(python_path),
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "pip",
                    "setuptools",
                    "wheel",
                ],
                cwd=cwd,
            )
            self._run(
                [
                    str(python_path),
                    "-m",
                    "pip",
                    "install",
                    "--no-input",
                    *packages,
                ],
                cwd=cwd,
            )

    def _parse_pep621_dependencies(self, project_root: Path) -> List[str]:
        try:
            import tomllib  # Python 3.11+
        except Exception:
            LOG.info("tomllib not available; skipping PEP 621 parse")
            return []
        pyproject = project_root / "pyproject.toml"
        if not pyproject.exists():
            return []
        data = tomllib.loads(_read_file_text(pyproject))
        deps = data.get("project", {}).get("dependencies", [])
        pkg_list = [str(d) for d in deps]
        return pkg_list

    def _run(self, cmd: List[str], cwd: Optional[Path]) -> None:
        env = os.environ.copy()
        LOG.info("Running: %s", " ".join(shlex_quote(part) for part in cmd))
        if getattr(self, "dry_run", False):
            return
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(cwd) if cwd else None,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=False,
            )
        except Exception as exc:  # noqa: BLE001
            raise InstallerError(f"Failed to execute command: {cmd}: {exc}") from exc
        if proc.returncode != 0:
            msg = textwrap.dedent(
                f"""
                Command failed (exit {proc.returncode}): {" ".join(cmd)}
                --- stdout ---
                {proc.stdout}
                --- stderr ---
                {proc.stderr}
                """
            ).strip()
            raise VenvBuildError(msg)


def shlex_quote(s: str) -> str:
    # Lightweight quote to avoid importing shlex to keep dependencies minimal
    if not s:
        return "''"
    if any(c in s for c in " \t\n\r'\""):
        return "'" + s.replace("'", "'\\''") + "'"
    return s
