from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestVenvHandle(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure worker subprocess can import venvmux and test modules
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_handle_attribute_proxy_and_call(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env1", spec, worker_module="_workers.simple_entry")

        env = pool.venv("env1")
        # Attribute proxy packs kwargs
        self.assertEqual(env.echo(a=1), {"a": 1})
        # Explicit call path
        self.assertEqual(env.call("echo", {"b": 2}), {"b": 2})

        pool.stop()


if __name__ == "__main__":
    unittest.main()
