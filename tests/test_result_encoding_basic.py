from __future__ import annotations

import os
import sys
import tempfile
import textwrap
import unittest
from dataclasses import dataclass
from datetime import datetime, date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

from venvmux import EnvSpec, Pool


class TestResultEncodingBasic(unittest.TestCase):
    def setUp(self) -> None:
        # Ensure src and tests are importable in worker
        root = Path(__file__).resolve().parents[1]
        src = root / "src"
        tests = root / "tests"
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(src), str(tests)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_encode_common_types(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mod = Path(td) / "m.py"
            mod.write_text(
                textwrap.dedent(
                    """
                    from __future__ import annotations
                    from dataclasses import dataclass
                    from datetime import datetime, date
                    from decimal import Decimal
                    from pathlib import Path
                    from uuid import UUID
                    from enum import Enum

                    @dataclass
                    class D:
                        x: int
                        y: str

                    class E(Enum):
                        A = "a"

                    def make():
                        return {
                            "dc": D(1, "a"),
                            "enum": E.A,
                            "dt": datetime(2020,1,2,3,4,5),
                            "d": date(2020,1,2),
                            "dec": Decimal("1.23"),
                            "uuid": UUID(int=1),
                            "p": Path("/tmp"),
                            "bs": b"abc",
                            "set": {1,2},
                            "tuple": (1,2),
                        }
                    """
                ).strip(),
                encoding="utf-8",
            )
            pool = Pool()
            spec = EnvSpec(python=sys.executable, workers=1, worker_paths=[td])
            pool.resolve_env("env", spec, worker_module="m")
            env = pool.venv("env")
            res = env.make()
            self.assertIsInstance(res["dc"], dict)
            self.assertEqual(res["enum"], "a")
            self.assertTrue(
                isinstance(res["dt"], str) and res["dt"].startswith("2020-01-02")
            )
            self.assertTrue(
                isinstance(res["d"], str) and res["d"].startswith("2020-01-02")
            )
            self.assertEqual(res["dec"], "1.23")
            self.assertEqual(res["uuid"], str(UUID(int=1)))
            self.assertEqual(res["p"], str(Path("/tmp")))
            self.assertIn("__bytes__", res["bs"])  # base64 wrapper
            self.assertIsInstance(res["set"], list)
            self.assertIsInstance(res["tuple"], list)
            pool.stop()


if __name__ == "__main__":
    unittest.main()
