from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from .env import EnvSpec
from .pool import Pool
from .pool import VenvHandle

__all__ = [
    "EnvSpec",
    "Pool",
    "VenvHandle",
]

try:
    __version__ = version("venvmux")
except PackageNotFoundError:
    __version__ = "0.0.0"  # fallback for editable installs without metadata
