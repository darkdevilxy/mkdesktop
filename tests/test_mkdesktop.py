"""Unit and integration tests for mkdesktop."""

from __future__ import annotations

import json
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from mkdesktop.cli import main
from mkdesktop.de import detect_desktop_environment
from mkdesktop.entry import (
    DesktopEntrySpec,
    format_exec_line,
    install_desktop_entry,
    remove_desktop_entry,
    render_desktop_entry,
)
from mkdesktop.icons import (
    IconCandidate,
    crawl_root_icons,
    discover_system_icons,
    guess_icons,
    read_png_dimensions,
)
from mkdesktop.runtime import CandidateName, detect_binary_root, inspect_binary
from mkdesktop.webapp import BrowserInfo, parse_webapp_command, suggest_webapp_name


def _make_png(path: Path, width: int, height: int) -> None:
    """Write a minimal valid PNG header (IHDR) with given dimensions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"
    path.write_bytes(data)


def _make_svg(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"></svg>', encoding="utf-8")


class DesktopEnvironmentTests(unittest.TestCase):
    def test_detects_major_desktop_environments(self) -> None:
        cases = [
            ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME", "XDG_SESSION_TYPE": "wayland"}, "gnome", "wayland"),
            ({"XDG_CURRENT_DESKTOP": "KDE", "XDG_SESSION_TYPE": "wayland"}, "kde", "wayland"),
            ({"XDG_CURRENT_DESKTOP": "XFCE", "DISPLAY": ":0"}, "xfce", "x11"),
            ({"XDG_CURRENT_DESKTOP": "X-Cinnamon", "XDG_SESSION_TYPE": "x11"}, "cinnamon", "x11"),
            ({"XDG_CURRENT_DESKTOP": "Budgie:GNOME", "XDG_SESSION_TYPE": "x11"}, "budgie", "x11"),
            ({"XDG_CURRENT_DESKTOP": "Hyprland", "WAYLAND_DISPLAY": "wayland-1"}, "hyprland", "wayland"),
            ({"XDG_CURRENT_DESKTOP": "sway", "WAYLAND_DISPLAY": "wayland-1"}, "sway", "wayland"),
            ({}, "unknown", "unknown"),
        ]
        for env, expected_family, expected_session in cases:
            with mock.patch("mkdesktop.de.detect_icon_theme", return_value=None):
                de = detect_desktop_environment(env, allow_proc_fallback=False)
            self.assertEqual(de.family, expected_family)
            self.assertEqual(de.session_type, expected_session)


class BinaryRootAndRuntimeTests(unittest.TestCase):
    def test_detect_binary_root_with_manifest_and_build_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "my_rust_app"
            bin_path = proj / "target" / "release" / "my_rust_app"
            bin_path.parent.mkdir(parents=True)
            (proj / "Cargo.toml").write_text('[package]\nname = "aurora-editor"\n', encoding="utf-8")
            bin_path.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            bin_path.chmod(0o755)

            root = detect_binary_root(bin_path, bin_path.resolve())
            self.assertEqual(root, proj.resolve())

            insp = inspect_binary(str(bin_path))
            self.assertEqual(insp.root_dir, proj.resolve())
            self.assertIn("aurora-editor", insp.project_names)

    def test_system_bin_does_not_crawl_usr(self) -> None:
        root = detect_binary_root(Path("/usr/bin/ls"), Path("/usr/bin/ls"))
        self.assertIsNone(root)

    def test_runtime_probe_captures_live_comm_and_banner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "launcher_proj"
            proj.mkdir()
            script = proj / "rawbin"
            # Python script sets its process comm via ctypes prctl(PR_SET_NAME=15) if possible, or sleeps briefly
            script.write_text(
                "#!/usr/bin/env python3\n"
                "import ctypes, time\n"
                "try:\n"
                "    libc = ctypes.CDLL('libc.so.6')\n"
                "    libc.prctl(15, b'nebula-viewer', 0, 0, 0)\n"
                "except Exception:\n"
                "    pass\n"
                "time.sleep(0.8)\n",
                encoding="utf-8",
            )
            script.chmod(script.stat().st_mode | stat.S_IXUSR)

            insp = inspect_binary(str(script), probe=True, probe_timeout=1.5)
            self.assertTrue(insp.probed)
            self.assertTrue(insp.runtime_comms)
            # Runtime comm should appear before binary stem, and generic interpreters like env/python3 filtered out
            cands = [c.value for c in insp.candidate_names()]
            self.assertIn("rawbin", cands)
            self.assertNotIn("env", cands)
            self.assertNotIn("python3", cands)
            self.assertEqual(cands[0], insp.runtime_comms[0])


class IconCrawlAndGuessTests(unittest.TestCase):
    def test_png_dimensions_and_root_crawl_with_runtime_guess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "myproj"
            (root / ".git").mkdir(parents=True)
            (root / "node_modules" / "ignored").mkdir(parents=True)
            _make_png(root / "node_modules" / "ignored" / "nebula.png", 256, 256)
            _make_png(root / "assets" / "icons" / "nebula-viewer.png", 128, 128)
            _make_svg(root / "assets" / "icons" / "nebula-viewer.svg")
            _make_png(root / "assets" / "icons" / "nebula-viewer-symbolic.png", 16, 16)
            _make_png(root / "misc" / "rawbin.png", 32, 32)

            self.assertEqual(
                read_png_dimensions(root / "assets" / "icons" / "nebula-viewer.png"),
                (128, 128),
            )

            crawled = crawl_root_icons(root)
            crawled_paths = {c.path for c in crawled}
            self.assertIn(root / "assets" / "icons" / "nebula-viewer.svg", crawled_paths)
            self.assertNotIn(root / "node_modules" / "ignored" / "nebula.png", crawled_paths)

            # Runtime name 'nebula-viewer' (weight 0.94) should beat binary stem 'rawbin' (0.72),
            # and SVG should beat PNG/symbolic.
            candidates = [
                CandidateName("nebula-viewer", "runtime:comm", 0.94),
                CandidateName("rawbin", "binary:stem", 0.72),
            ]
            matches = guess_icons(candidates, crawled)
            self.assertTrue(matches)
            self.assertEqual(matches[0].icon.path, root / "assets" / "icons" / "nebula-viewer.svg")

    def test_system_icon_discovery_from_xdg_data_home(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xdg_home = Path(tmp) / "data"
            icon_path = xdg_home / "icons" / "hicolor" / "256x256" / "apps" / "starforge.png"
            _make_png(icon_path, 256, 256)

            env = {"XDG_DATA_HOME": str(xdg_home), "XDG_DATA_DIRS": str(xdg_home)}
            icons = discover_system_icons(active_theme="hicolor", env=env)
            matches = guess_icons(
                [CandidateName("org.example.StarForge", "runtime:app_id", 1.0)],
                icons,
                active_theme="hicolor",
            )
            self.assertTrue(matches)
            self.assertEqual(matches[0].icon.path, icon_path)


class EntryRenderAndCliTests(unittest.TestCase):
    def test_exec_quoting_and_render(self) -> None:
        exec_line = format_exec_line(Path("/opt/My App/run me"), ["--flag", "%F"])
        self.assertEqual(exec_line, '"/opt/My App/run me" --flag %F')

        spec = DesktopEntrySpec(
            name="Aurora Editor",
            exec_path=Path("/opt/My App/run me"),
            exec_args=["%F"],
            icon="aurora-editor",
            comment="Fast editor",
            startup_wm_class="AuroraEditor",
            categories=["Development", "TextEditor"],
        )
        rendered = render_desktop_entry(spec)
        self.assertIn("Type=Application\n", rendered)
        self.assertIn("StartupWMClass=AuroraEditor\n", rendered)
        self.assertIn("Categories=Development;TextEditor;\n", rendered)

    def test_cli_create_inspect_and_remove_in_isolated_xdg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            bin_dir = root / "build"
            bin_dir.mkdir(parents=True)
            binary = bin_dir / "demo-runner"
            binary.write_text(
                "#!/usr/bin/env python3\n"
                "import ctypes, time\n"
                "try:\n"
                "    ctypes.CDLL('libc.so.6').prctl(15, b'photon-app', 0, 0, 0)\n"
                "except Exception:\n"
                "    pass\n"
                "time.sleep(0.6)\n",
                encoding="utf-8",
            )
            binary.chmod(0o755)
            _make_svg(root / "icons" / "photon-app.svg")

            xdg_home = Path(tmp) / "xdg_data"
            with mock.patch.dict(
                os.environ,
                {
                    "XDG_DATA_HOME": str(xdg_home),
                    "XDG_CURRENT_DESKTOP": "GNOME",
                    "XDG_SESSION_TYPE": "wayland",
                },
            ):
                # Inspect JSON
                rc = main(["inspect", str(binary), "--probe", "--no-system-icons", "--json"])
                self.assertEqual(rc, 0)

                # Create entry
                rc = main([
                    "create",
                    str(binary),
                    "--probe",
                    "--no-system-icons",
                    "--categories",
                    "Utility",
                    "--overwrite",
                ])
                self.assertEqual(rc, 0)

                desktop_file = xdg_home / "applications" / "demo-runner.desktop"
                installed_icon = xdg_home / "icons" / "hicolor" / "scalable" / "apps" / "demo-runner.svg"
                self.assertTrue(desktop_file.is_file())
                self.assertTrue(installed_icon.is_file())
                content = desktop_file.read_text(encoding="utf-8")
                self.assertIn("Icon=demo-runner\n", content)
                self.assertIn(f"Exec={binary}\n", content)

                # Remove entry
                rc = main(["remove", "demo-runner"])
                self.assertEqual(rc, 0)
                self.assertFalse(desktop_file.exists())


class WebAppTests(unittest.TestCase):
    def test_parse_webapp_command_extracts_scoped_npm_identity(self) -> None:
        info = parse_webapp_command("npx @deepseek-ai/dsh web")
        self.assertEqual(info.launcher_bin, "npx")
        self.assertEqual(info.package_scope, "deepseek-ai")
        self.assertEqual(info.package_name, "dsh")
        self.assertEqual(info.subcommand, "web")
        self.assertEqual(suggest_webapp_name(cmd_info=info), "Deepseek Dsh")
        token_vals = [c.value for c in info.candidate_tokens]
        self.assertIn("dsh", token_vals)
        self.assertIn("deepseek", token_vals)

    def test_shorthand_command_string_routes_to_webapp_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            xdg_home = Path(tmp) / "xdg_data"
            with mock.patch.dict(
                os.environ,
                {"XDG_DATA_HOME": str(xdg_home), "XDG_CURRENT_DESKTOP": "GNOME"},
            ):
                rc = main(["npx @deepseek-ai/dsh web", "--no-system-icons", "--dry-run"])
                self.assertEqual(rc, 0)

    def test_url_webapp_uses_chromium_app_flag(self) -> None:
        fake_chrome = BrowserInfo(
            kind="chromium",
            executable="/usr/bin/google-chrome",
            base_args=[],
            supports_app_flag=True,
            display_name="Google Chrome",
        )
        with tempfile.TemporaryDirectory() as tmp:
            xdg_home = Path(tmp) / "xdg_data"
            with mock.patch("mkdesktop.cli.detect_browser", return_value=fake_chrome):
                with mock.patch.dict(
                    os.environ,
                    {
                        "XDG_DATA_HOME": str(xdg_home),
                        "XDG_CURRENT_DESKTOP": "GNOME",
                        "XDG_SESSION_TYPE": "x11",
                    },
                ):
                    rc = main([
                        "webapp",
                        "https://chat.deepseek.com",
                        "--name",
                        "DeepSeek",
                        "--no-system-icons",
                    ])
                    self.assertEqual(rc, 0)
                    desktop_file = xdg_home / "applications" / "deepseek.desktop"
                    self.assertTrue(desktop_file.is_file())
                    content = desktop_file.read_text(encoding="utf-8")
                    self.assertIn(
                        "Exec=/usr/bin/google-chrome --app=https://chat.deepseek.com --class=deepseek",
                        content,
                    )

    def test_command_webapp_launcher_detects_url_and_cleans_up_on_remove(self) -> None:
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            _make_svg(root / "icons" / "deepseek.svg")

            # Fake server script that binds an ephemeral TCP port, prints its URL, and waits
            server_script = root / "fake_dsh.py"
            server_script.write_text(
                "import socket, sys, time\n"
                "s = socket.socket()\n"
                "s.bind(('127.0.0.1', 0))\n"
                "s.listen(5)\n"
                "port = s.getsockname()[1]\n"
                "print(f'Web UI ready at http://127.0.0.1:{port}/app', flush=True)\n"
                "time.sleep(3)\n"
                "s.close()\n",
                encoding="utf-8",
            )

            # Fake browser binary that records the URL passed to it and exits immediately
            url_record = root / "opened_url.txt"
            fake_browser = root / "fake-chrome"
            fake_browser.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                f"open({str(url_record)!r}, 'w').write(' '.join(sys.argv[1:]))\n",
                encoding="utf-8",
            )
            fake_browser.chmod(0o755)

            xdg_home = Path(tmp) / "xdg_data"
            xdg_state = Path(tmp) / "xdg_state"
            cmd_str = f"{sys.executable} {server_script} web"

            with mock.patch.dict(
                os.environ,
                {
                    "XDG_DATA_HOME": str(xdg_home),
                    "XDG_STATE_HOME": str(xdg_state),
                    "XDG_CURRENT_DESKTOP": "GNOME",
                    "XDG_SESSION_TYPE": "wayland",
                },
            ):
                rc = main([
                    "webapp",
                    cmd_str,
                    "--name",
                    "DeepSeek Harness",
                    "--id",
                    "deepseek-dsh",
                    "--root",
                    str(root),
                    "--browser",
                    str(fake_browser),
                    "--no-system-icons",
                    "--startup-timeout",
                    "5",
                ])
                self.assertEqual(rc, 0)

                desktop_file = xdg_home / "applications" / "deepseek-dsh.desktop"
                launcher_file = xdg_home / "mkdesktop" / "launchers" / "deepseek-dsh.py"
                self.assertTrue(desktop_file.is_file())
                self.assertTrue(launcher_file.is_file())
                content = desktop_file.read_text(encoding="utf-8")
                self.assertIn(f"Exec={launcher_file}\n", content)
                self.assertIn("Icon=deepseek-dsh\n", content)

                # Execute the generated launcher and confirm it catches the server URL and launches browser
                env = os.environ.copy()
                env["XDG_STATE_HOME"] = str(xdg_state)
                res = subprocess.run([str(launcher_file)], env=env, timeout=10, check=False)
                self.assertEqual(res.returncode, 0)
                self.assertTrue(url_record.is_file())
                recorded = url_record.read_text(encoding="utf-8")
                self.assertIn("--app=http://127.0.0.1:", recorded)
                self.assertIn("/app", recorded)

                # Remove should clean up desktop entry AND generated launcher
                rc = main(["remove", "deepseek-dsh"])
                self.assertEqual(rc, 0)
                self.assertFalse(desktop_file.exists())
                self.assertFalse(launcher_file.exists())


if __name__ == "__main__":
    unittest.main()
