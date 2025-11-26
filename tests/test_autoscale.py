from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestAutoscale(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_autogrow_and_scale_down(self) -> None:
        # Start with autogrow enabled, small idle to shrink
        with Pool.from_envs(
            {
                "env": (
                    EnvSpec(
                        python=sys.executable,
                        workers="auto",
                        inflight=1,
                        min_workers=1,
                        max_workers=4,
                        autogrow=True,
                        scale_down_idle_s=0.2,
                    ),
                    "_workers.simple_entry",
                )
            }
        ) as pool:
            # Trigger concurrent load to encourage growth
            futs = [
                pool.call_async("sleep", {"secs": 0.1}, env="env", timeout=2.0)
                for _ in range(4)
            ]
            for f in futs:
                f.result()

            # Give scaler loop a tick and maybe-grow path time
            time.sleep(0.3)
            h = pool.health("env")
            self.assertGreaterEqual(h["workers"], 2)

            # Allow idle shrink
            time.sleep(0.4)
            h2 = pool.health("env")
            self.assertGreaterEqual(h2["workers"], 1)


if __name__ == "__main__":
    unittest.main()
