from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool
from venvmux.errors import TimeoutError


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestWorkerProcessPool(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure worker subprocess can import venvmux and test modules
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_echo_round_trip(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env1", spec, worker_module="_workers.simple_entry")
        out = pool.call("echo", {"a": 1}, env="env1", timeout=5.0)
        self.assertEqual(out, {"a": 1})
        pool.stop()

    def test_timeout(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env1", spec, worker_module="_workers.simple_entry")
        with self.assertRaises(TimeoutError):
            pool.call("sleep", {"secs": 1.0}, env="env1", timeout=0.1)
        pool.stop()

    def test_restart_after_crash(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env1", spec, worker_module="_workers.simple_entry")
        # Kill the worker process directly to simulate crash before call
        # practical approach: use the protected attribute (test-only)
        worker_obj = pool._env_workers["env1"][0]
        proc = worker_obj._proc
        assert proc is not None
        proc.kill()
        proc.wait(timeout=5.0)
        # Now a call should auto-restart and succeed
        out = pool.call("echo", {"x": 2}, env="env1", timeout=5.0)
        self.assertEqual(out, {"x": 2})
        pool.stop()

    def test_from_envs_factory(self) -> None:
        pool = Pool.from_envs(
            {
                "env1": (
                    EnvSpec(python=sys.executable, workers=1),
                    "_workers.simple_entry",
                ),
            }
        )
        out = pool.call("echo", {"y": 3}, env="env1", timeout=5.0)
        self.assertEqual(out, {"y": 3})
        pool.stop()

    def test_async_and_batch(self) -> None:
        with Pool.from_envs(
            {
                "env": (
                    EnvSpec(python=sys.executable, workers=2),
                    "_workers.simple_entry",
                )
            }
        ) as pool:
            fut1 = pool.call_async("sleep", {"secs": 0.05}, env="env", timeout=1.0)
            fut2 = pool.call_async("echo", {"a": 1}, env="env", timeout=1.0)
            self.assertEqual(fut2.result(), {"a": 1})
            self.assertEqual(fut1.result(), "done")

            results = pool.call_many(
                [
                    ("echo", {"i": 1}),
                    ("echo", {"i": 2}),
                    ("echo", {"i": 3}),
                ],
                env="env",
                timeout=1.0,
                max_workers=2,
            )
            self.assertEqual(results, [{"i": 1}, {"i": 2}, {"i": 3}])


if __name__ == "__main__":
    unittest.main()
