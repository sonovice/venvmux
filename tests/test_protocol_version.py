from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from venvmux import EnvSpec, Pool
from venvmux.errors import WorkerStartError
from venvmux.protocol import PROTOCOL_VERSION


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestProtocolVersion(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_protocol_version_mismatch_raises(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)

        def fake_ping(self, timeout=5.0):  # type: ignore[no-untyped-def]
            # Simulate a different worker protocol version
            self._last_ping_version = PROTOCOL_VERSION + 1
            return True

        with mock.patch("venvmux.pool.WorkerProcess._ping", new=fake_ping):
            with self.assertRaises(WorkerStartError) as ctx:
                pool.resolve_env("env", spec, worker_module="_workers.simple_entry")
            self.assertIn("Protocol mismatch", str(ctx.exception))
        pool.stop()


if __name__ == "__main__":
    unittest.main()
