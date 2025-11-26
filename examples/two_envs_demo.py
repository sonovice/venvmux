from __future__ import annotations

import os
import sys
from pathlib import Path

from venvmux import EnvSpec, Pool


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    src = root / "src"
    examples_dir = Path(__file__).resolve().parent
    os.environ["PYTHONPATH"] = os.pathsep.join([str(src), str(examples_dir)])

    # Two isolated envs pointing to the same interpreter (for demo without net)
    pool = Pool.from_envs(
        {
            "v1": (
                EnvSpec(python=sys.executable, workers=1),
                "workers.v1.entry",
            ),
            "v2": (
                EnvSpec(python=sys.executable, workers=1),
                "workers.v2.entry",
            ),
        }
    )

    print(pool.call("compute", {"n": 1}, env="v1"))
    print(pool.call("compute", {"n": 2}, env="v2"))

    pool.stop()


if __name__ == "__main__":
    main()
