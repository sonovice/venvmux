from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestEnvDefaultsAndSerializer(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_default_timeout_applies(self) -> None:
        # Use a very small default timeout; calling sleep should raise TimeoutError when using default
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1, default_timeout=0.01)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")
        with self.assertRaises(Exception):
            # default timeout is very small; the call should time out
            pool.call("sleep", {"secs": 0.05}, env="env")
        pool.stop()

    def test_serializer_orjson_path(self) -> None:
        # With orjson unavailable, code falls back to json but path exercised
        pool = Pool(serializer="orjson")
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")
        self.assertEqual(pool.call("echo", {"a": 1}, env="env"), {"a": 1})
        pool.stop()


if __name__ == "__main__":
    unittest.main()
