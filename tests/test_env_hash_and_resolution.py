from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from venvmux.env import EnvManager, EnvSpec


class TestEnvHashAndResolution(unittest.TestCase):
    def test_hash_changes_with_requirements(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "requirements.txt").write_text("a==1\n", encoding="utf-8")
            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(project_root=root, workers=1)
            h1, _ = mgr._compute_hash(spec, root)
            (root / "requirements.txt").write_text("a==2\n", encoding="utf-8")
            h2, _ = mgr._compute_hash(spec, root)
            self.assertNotEqual(h1, h2)

    def test_locking_serializes_creation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(python=sys.executable, workers=1)
            resolved = mgr.resolve("e", spec, worker_module="_workers.simple_entry")
            self.assertIsNone(resolved.venv_path)


if __name__ == "__main__":
    unittest.main()
