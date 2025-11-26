from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestPoolLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_scaler_thread_stops_on_pool_stop(self) -> None:
        pool = Pool()
        spec = EnvSpec(python=sys.executable, workers=1)
        pool.resolve_env("env", spec, worker_module="_workers.simple_entry")
        # Let scaler loop tick at least once
        time.sleep(0.05)
        pool.stop()
        # Give thread a moment to join
        time.sleep(0.05)
        names = {t.name for t in threading.enumerate()}
        self.assertNotIn("venvmux-scaler", names)


if __name__ == "__main__":
    unittest.main()
