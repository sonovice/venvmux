"""Exception hierarchy for venvmux.

Stdlib-only exceptions to keep the core lightweight.
"""

from __future__ import annotations


class VenvmuxError(Exception):
    """Base class for all venvmux-specific errors."""


class DependencyResolutionError(VenvmuxError):
    """Raised when dependency resolution logic cannot determine an install plan."""


class EnvLockError(VenvmuxError):
    """Raised when an environment lock cannot be acquired or released."""


class VenvBuildError(VenvmuxError):
    """Raised when creating the venv or installing dependencies fails."""


class InstallerError(VenvBuildError):
    """Raised when an installer command (uv/pip) fails."""


class WorkerStartError(VenvmuxError):
    """Raised when the worker process cannot be started or health-checked."""


class WorkerCrashedError(VenvmuxError):
    """Raised when the worker process exits unexpectedly or its pipes close."""


class ProtocolError(VenvmuxError):
    """Raised when the worker or caller violates the JSONL protocol."""


class TimeoutError(VenvmuxError):
    """Raised when a call or operation exceeds its allowed time budget."""


class CallError(VenvmuxError):
    """Raised when a remote function returns an error response.

    Attributes:
        code: Optional structured error code from the worker (e.g., "not_found", "invalid_json", "exception").
        traceback: Optional traceback string provided by the worker.
    """

    def __init__(
        self, message: str, code: str | None = None, traceback: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.traceback = traceback


class NotFoundError(CallError):
    """Raised when a remote function is not found on the worker."""


class InvalidJsonError(CallError):
    """Raised when the worker received invalid JSON input."""


class RemoteExceptionError(CallError):
    """Raised when the remote function raised an exception; includes traceback."""
