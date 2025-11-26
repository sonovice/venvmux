from __future__ import annotations

import os
import sys
import time
import unittest
from concurrent.futures import as_completed
from pathlib import Path

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestAutogrowLocking(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_autogrow_under_load_no_race(self) -> None:
        with Pool.from_envs(
            {
                "env": (
                    EnvSpec(
                        python=sys.executable,
                        workers="auto",
                        inflight=1,
                        min_workers=1,
                        max_workers=3,
                        autogrow=True,
                        scale_down_idle_s=0.2,
                    ),
                    "_workers.simple_entry",
                )
            }
        ) as pool:
            # Submit a burst of concurrent calls to trigger growth
            futs = [
                pool.call_async("sleep", {"secs": 0.05}, env="env", timeout=2.0)
                for _ in range(6)
            ]
            for f in as_completed(futs):
                self.assertEqual(f.result(), "done")
            time.sleep(0.2)
            h = pool.health("env")
            self.assertGreaterEqual(h["workers"], 2)


if __name__ == "__main__":
    unittest.main()
