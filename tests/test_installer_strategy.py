from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import List, Tuple
from unittest import mock

from venvmux.env import EnvManager, EnvSpec


def _completed(cmd: List[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(cmd, 0, "", "")


class TestInstallerStrategy(unittest.TestCase):
    def test_uv_sync_with_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )
            (root / "uv.lock").write_text("# lock\n", encoding="utf-8")

            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(project_root=root, workers=1, uv_preferred=True)

            calls: list[Tuple[List[str], str | None]] = []

            def fake_run(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            with (
                mock.patch("venvmux.env._which_uv", return_value="uv"),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run),
            ):
                mgr._install_dependencies(spec, root, {}, Path("/fake/python"))

            self.assertEqual(calls[0][0][:3], ["uv", "sync", "--frozen"])
            self.assertIn("--python", calls[0][0])
            self.assertEqual(calls[0][1], str(root))

    def test_uv_editable_without_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )

            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(
                project_root=root, workers=1, uv_preferred=True, extras=["dev"]
            )

            calls: list[Tuple[List[str], str | None]] = []

            def fake_run(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            with (
                mock.patch("venvmux.env._which_uv", return_value="uv"),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run),
            ):
                mgr._install_dependencies(spec, root, {}, Path("/fake/python"))

            # Expect uv pip install -e .[dev]
            self.assertEqual(calls[0][0][:4], ["uv", "pip", "install", "-e"])
            self.assertTrue(any(part.startswith(".[") for part in calls[0][0]))

    def test_pip_editable_when_uv_absent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "pyproject.toml").write_text(
                "[project]\nname='demo'\n", encoding="utf-8"
            )

            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(
                project_root=root, workers=1, uv_preferred=True, extras=["opt"]
            )

            calls: list[Tuple[List[str], str | None]] = []

            def fake_run(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            with (
                mock.patch("venvmux.env._which_uv", return_value=None),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run),
            ):
                mgr._install_dependencies(spec, root, {}, Path(sys.executable))

            # Expect pip upgrade then pip install -e .[opt]
            self.assertIn(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "pip",
                    "setuptools",
                    "wheel",
                ],
                [c for c, _ in calls],
            )
            flat_cmds = [c for c, _ in calls]
            self.assertTrue(
                any(
                    cmd[:4] == [sys.executable, "-m", "pip", "install"]
                    and any(
                        part.startswith("-e") or part.startswith(".[")
                        for part in cmd[4:]
                    )
                    for cmd in flat_cmds
                )
            )

    def test_requirements_with_uv_and_pip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "requirements.txt").write_text("a==1\n", encoding="utf-8")
            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(project_root=root, workers=1, prefer_requirements=True)

            # UV case
            calls: list[Tuple[List[str], str | None]] = []

            def fake_run_uv(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            with (
                mock.patch("venvmux.env._which_uv", return_value="uv"),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run_uv),
            ):
                mgr._install_dependencies(spec, root, {}, Path("/fake/python"))
            self.assertEqual(calls[0][0][:4], ["uv", "pip", "install", "-r"])

            # pip case even if uv available (uv_preferred=False)
            calls2: list[Tuple[List[str], str | None]] = []

            def fake_run_pip(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls2.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            spec2 = EnvSpec(
                project_root=root,
                workers=1,
                prefer_requirements=True,
                uv_preferred=False,
            )
            with (
                mock.patch("venvmux.env._which_uv", return_value="uv"),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run_pip),
            ):
                mgr._install_dependencies(spec2, root, {}, Path(sys.executable))
            # Expect pip upgrade then pip install -r
            self.assertIn(
                [
                    sys.executable,
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "pip",
                    "setuptools",
                    "wheel",
                ],
                [c for c, _ in calls2],
            )
            self.assertTrue(
                any(
                    cmd[:4] == [sys.executable, "-m", "pip", "install"] and "-r" in cmd
                    for cmd in [c for c, _ in calls2]
                )
            )

    def test_inline_packages_uv_and_pip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            mgr = EnvManager(home=root / ".vmux")
            spec = EnvSpec(
                project_root=root,
                workers=1,
                mode="inline",
                packages=["pkgA==1.0", "pkgB>=2"],
            )

            # UV install
            calls: list[Tuple[List[str], str | None]] = []

            def fake_run_uv(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            with (
                mock.patch("venvmux.env._which_uv", return_value="uv"),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run_uv),
            ):
                mgr._install_dependencies(spec, root, {}, Path("/fake/python"))
            self.assertEqual(calls[0][0][:3], ["uv", "pip", "install"])
            self.assertIn("pkgA==1.0", calls[0][0])

            # pip install even if uv present
            calls2: list[Tuple[List[str], str | None]] = []

            def fake_run_pip(cmd, cwd=None, **kwargs):  # type: ignore[no-untyped-def]
                calls2.append((list(cmd), str(cwd) if cwd else None))
                return _completed(cmd)

            spec2 = EnvSpec(
                project_root=root,
                workers=1,
                mode="inline",
                packages=["pkgA==1.0"],
                uv_preferred=False,
            )
            with (
                mock.patch("venvmux.env._which_uv", return_value="uv"),
                mock.patch("venvmux.env.subprocess.run", side_effect=fake_run_pip),
            ):
                mgr._install_dependencies(spec2, root, {}, Path(sys.executable))
            self.assertTrue(
                any(
                    cmd[:4] == [sys.executable, "-m", "pip", "install"]
                    and "pkgA==1.0" in cmd
                    for cmd in [c for c, _ in calls2]
                )
            )


if __name__ == "__main__":
    unittest.main()
