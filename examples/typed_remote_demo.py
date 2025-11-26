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

    # Use a separate worker module that can be imported by the subprocess
    with Pool.from_envs(
        {"env": (EnvSpec(python=sys.executable, workers=1), "workers.typed_entry")}
    ) as pool:
        env = pool.venv("env")
        # Call the typed function - kwargs are mapped to function parameters
        print(env.add(x=2, y=3))


if __name__ == "__main__":
    main()
