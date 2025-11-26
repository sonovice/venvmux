from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestTypedRemoteAndWorkerPaths(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure both src and repo root are importable in-process
        for p in (str(SRC), str(ROOT)):
            if p not in sys.path:
                sys.path.insert(0, p)

    def test_typed_remote_signature(self) -> None:
        # Create a temporary module with typed @remote
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "m.py").write_text(
                textwrap.dedent(
                    """
                    def add(x: int, y: int) -> int:
                        return x + y
                    """
                ).strip(),
                encoding="utf-8",
            )
            # Make it importable in worker via worker_paths
            pool = Pool()
            spec = EnvSpec(python=sys.executable, workers=1, worker_paths=[root])
            pool.resolve_env("env", spec, worker_module="m")
            env = pool.venv("env")
            self.assertEqual(env.add(2, 3), 5)
            pool.stop()

    def test_module_object_support(self) -> None:
        import tests._workers.simple_entry as simple_entry  # uses existing tests module

        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        # Ensure worker can import test module via PYTHONPATH set in setUp
        pool.resolve_env("env", spec, worker_module=simple_entry)
        env = pool.venv("env")
        self.assertEqual(env.echo(a=1), {"a": 1})
        pool.stop()


if __name__ == "__main__":
    unittest.main()
