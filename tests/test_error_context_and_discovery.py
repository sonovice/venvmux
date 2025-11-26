from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool
from venvmux.errors import NotFoundError


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestErrorContextAndDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_error_message_includes_env_and_fn(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")
        with self.assertRaises(NotFoundError) as ctx:
            pool.call("no_such_fn", {}, env="env")
        self.assertIn("env.no_such_fn", str(ctx.exception))
        pool.stop()

    def test_list_envs_and_health_all(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env1", spec, worker_module="_workers.simple_entry")
        self.assertIn("env1", pool.list_envs())
        ha = pool.health_all()
        self.assertIn("env1", ha)
        self.assertIn("workers", ha["env1"])  # has health info
        pool.stop()


if __name__ == "__main__":
    unittest.main()
