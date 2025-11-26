from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from venvmux.env import EnvManager, EnvSpec


class TestEnvDetection(unittest.TestCase):
    def test_auto_detect_pyproject_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "pkg"
            sub = pkg / "sub"
            sub.mkdir(parents=True, exist_ok=True)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )
            # Create a worker module under sub
            (sub / "entry.py").write_text(
                "def echo(p):\n    return p\n",
                encoding="utf-8",
            )
            # Make it a package
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            (sub / "__init__.py").write_text("", encoding="utf-8")

            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(python=sys.executable, workers=1)

            # Ensure import path allows importing the worker module
            pp = os.environ.get("PYTHONPATH", "")
            os.environ["PYTHONPATH"] = (
                os.pathsep.join([pp, str(root)]) if pp else str(root)
            )

            resolved = mgr.resolve("e", spec, worker_module="pkg.sub.entry")
            # Compare resolved paths to handle macOS /private symlink prefixes
            self.assertEqual(resolved.project_root.resolve(), root.resolve())

    def test_pyproject_root_override(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            other = root / "other"
            other.mkdir(parents=True, exist_ok=True)
            (other / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )
            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(pyproject_root=other, python=sys.executable, workers=1)

            # Worker module path doesn't matter for override
            (root / "w.py").write_text(
                "def f(p):\n    return p\n",
                encoding="utf-8",
            )
            pp = os.environ.get("PYTHONPATH", "")
            os.environ["PYTHONPATH"] = (
                os.pathsep.join([pp, str(root)]) if pp else str(root)
            )

            resolved = mgr.resolve("e", spec, worker_module="w")
            self.assertEqual(resolved.project_root.resolve(), other.resolve())


if __name__ == "__main__":
    unittest.main()
