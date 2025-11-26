from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from venvmux.env import EnvManager, EnvSpec


class TestEnvInstallFlag(unittest.TestCase):
    def test_install_false_skips_installers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )

            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(project_root=root, workers=1, install=False)

            calls: list[list[str]] = []

            def fake_run(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls.append(list(cmd))
                return mock.Mock(returncode=0)

            with mock.patch("venvmux.env.subprocess.run", side_effect=fake_run):
                mgr._install_dependencies(
                    spec, root, {}, root / "venv" / "bin" / "python"
                )

            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
