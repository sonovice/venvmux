from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from venvmux import EnvSpec, Pool


class TestResultSpill(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(__file__).resolve().parents[1]
        src = root / "src"
        tests = root / "tests"
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(src), str(tests)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_spill_large_result(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod = Path(td) / "m.py"
            mod.write_text(
                textwrap.dedent(
                    """
                    def make_big(n: int):
                        return {"data": "x" * n}
                    """
                ).strip(),
                encoding="utf-8",
            )
            pool = Pool(max_result_bytes=512)
            spec = EnvSpec(python=sys.executable, workers=1, worker_paths=[td])
            pool.resolve_env("env", spec, worker_module="m")
            env = pool.venv("env")
            # Big result should trigger spill then auto-load
            res = env.make_big(2000)
            self.assertEqual(len(res["data"]), 2000)
            pool.stop()


if __name__ == "__main__":
    unittest.main()
