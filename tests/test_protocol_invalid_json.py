from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestProtocolInvalidJson(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_invalid_json_path(self) -> None:
        # We cannot directly inject malformed JSON through Pool.call since it serializes correctly.
        # Instead, simulate by sending a request with an invalid JSON string through the worker stdin.
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")

        # Access the worker to send invalid raw JSON
        worker = pool._env_workers["env"][0]
        proc = worker._proc
        assert proc is not None and proc.stdin is not None
        # Write malformed JSON (missing closing brace)
        proc.stdin.write('{"id":"1","fn":"echo","payload":{\n')
        proc.stdin.flush()

        # Now make a normal call which should still work and not deadlock
        out = pool.call("echo", {"a": 1}, env="env", timeout=2.0)
        self.assertEqual(out, {"a": 1})
        pool.stop()


if __name__ == "__main__":
    unittest.main()
