from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool
from venvmux.errors import NotFoundError, RemoteExceptionError


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestSpillAndErrors(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure worker subprocess can import venvmux and test modules
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_spilled_payload_file_removed(self) -> None:
        pool = Pool(max_payload_bytes=32)
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")

        # Prepare payload that exceeds 32 bytes once serialized
        large_text = "x" * 100
        before = {p for p in Path(tempfile.gettempdir()).glob("venvmux_payload_*.json")}
        out = pool.call("echo", {"text": large_text}, env="env", timeout=5.0)
        self.assertEqual(out["text"], large_text)
        # Give worker a moment to delete the file
        time.sleep(0.05)
        after = {p for p in Path(tempfile.gettempdir()).glob("venvmux_payload_*.json")}
        # No leaked files should remain (no increase)
        self.assertLessEqual(len(after), len(before))
        pool.stop()

    def test_not_found_error_mapping(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")
        with self.assertRaises(NotFoundError):
            pool.call("no_such_function", {}, env="env", timeout=2.0)
        pool.stop()

    def test_remote_exception_error_mapping(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.raise_entry")
        with self.assertRaises(RemoteExceptionError) as ctx:
            pool.call("fail", {"msg": "boom"}, env="env", timeout=5.0)
        # Ensure traceback is attached for debugging
        self.assertTrue(getattr(ctx.exception, "traceback", ""))
        pool.stop()


if __name__ == "__main__":
    unittest.main()
