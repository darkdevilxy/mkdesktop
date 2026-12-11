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
from mkdesktop.webapp import (
    BrowserInfo,
    browser_from_desktop_file,
    browser_profile_args,
    detect_browser,
    parse_webapp_command,
    render_webapp_launcher,
    suggest_webapp_name,
    window_mode_description,
)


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

    def test_designated_port_is_used_reclaimed_and_freed_on_close(self) -> None:
        import socket
        import subprocess
        import sys

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()

            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            probe.close()

            server_script = root / "fake_port_server.py"
            server_script.write_text(
                "import argparse, socket, time\n"
                "ap = argparse.ArgumentParser()\n"
                "ap.add_argument('--port', type=int)\n"
                "ap.add_argument('subcommand', nargs='?')\n"
                "args = ap.parse_args()\n"
                "s = socket.socket()\n"
                "s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                "s.bind(('127.0.0.1', args.port))\n"
                "s.listen(5)\n"
                "print(f'Web UI ready at http://127.0.0.1:{args.port}/app', flush=True)\n"
                "time.sleep(60)\n",
                encoding="utf-8",
            )

            url_record = root / "opened_url.txt"
            fake_browser = root / "fake-chrome"
            fake_browser.write_text(
                f"#!{sys.executable}\n"
                "import socket, sys, time\n"
                "from urllib.parse import urlparse\n"
                f"open({str(url_record)!r}, 'w').write(' '.join(sys.argv[1:]))\n"
                "url = next(a[6:] for a in sys.argv[1:] if a.startswith('--app='))\n"
                "parsed = urlparse(url)\n"
                "conn = socket.create_connection((parsed.hostname, parsed.port), timeout=2)\n"
                "time.sleep(3)\n"
                "conn.close()\n",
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
                    "Port Test",
                    "--id",
                    "port-test",
                    "--root",
                    str(root),
                    "--browser",
                    str(fake_browser),
                    "--port",
                    str(port),
                    "--no-system-icons",
                    "--startup-timeout",
                    "10",
                ])
                self.assertEqual(rc, 0)

                launcher_file = xdg_home / "mkdesktop" / "launchers" / "port-test.py"
                content = launcher_file.read_text(encoding="utf-8")
                self.assertIn(f"DESIGNATED_PORT = {port}", content)
                self.assertIn("def _reclaim_port", content)
                self.assertIn("def _wait_for_port_free", content)

                env = os.environ.copy()
                env["XDG_STATE_HOME"] = str(xdg_state)
                res = subprocess.run([str(launcher_file)], env=env, timeout=25, check=False)
                self.assertEqual(res.returncode, 0)

                recorded = url_record.read_text(encoding="utf-8")
                self.assertIn(f":{port}/app", recorded)

                # The launcher must have stopped the server and released the port.
                with self.assertRaises(OSError):
                    socket.create_connection(("127.0.0.1", port), timeout=0.5)


class BrowserWindowAndProfileTests(unittest.TestCase):
    def test_chromium_family_opens_dedicated_app_window(self) -> None:
        chrome = BrowserInfo("chromium", "/usr/bin/google-chrome", [], True, "Google Chrome")
        self.assertEqual(
            chrome.launch_command("https://chat.deepseek.com", wm_class="deepseek"),
            ["/usr/bin/google-chrome", "--app=https://chat.deepseek.com", "--class=deepseek"],
        )

        flatpak = BrowserInfo(
            "flatpak-chromium",
            "/usr/bin/flatpak",
            ["run", "io.github.ungoogled_software.ungoogled_chromium"],
            True,
            "Ungoogled Chromium (Flatpak)",
        )
        self.assertEqual(
            flatpak.launch_command("https://example.com"),
            [
                "/usr/bin/flatpak",
                "run",
                "io.github.ungoogled_software.ungoogled_chromium",
                "--app=https://example.com",
            ],
        )
        self.assertEqual(window_mode_description(flatpak), "dedicated app window")

    def test_firefox_opens_dedicated_window_without_isolation(self) -> None:
        firefox = BrowserInfo("firefox", "/usr/bin/firefox", [], False, "Firefox")
        command = firefox.launch_command("https://example.com")
        self.assertEqual(command, ["/usr/bin/firefox", "--new-window", "https://example.com"])
        self.assertEqual(window_mode_description(firefox), "dedicated browser window")
        self.assertNotIn("--private-window", command)
        self.assertNotIn("--user-data-dir", command)

    def test_browser_desktop_entry_parsing_handles_env_wrappers_and_flatpak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            native = Path(tmp) / "firefox.desktop"
            native.write_text(
                "[Desktop Entry]\n"
                "Name=Firefox\n"
                "Exec=env BAMF_DESKTOP_FILE_HINT=/x.firefox.desktop /usr/bin/firefox %u\n"
                "Type=Application\n",
                encoding="utf-8",
            )
            firefox = browser_from_desktop_file(native)
            self.assertIsNotNone(firefox)
            assert firefox is not None
            self.assertEqual(firefox.kind, "firefox")
            self.assertEqual(firefox.executable, "/usr/bin/firefox")
            self.assertEqual(firefox.window_flag, "--new-window")

            sandboxed = Path(tmp) / "ungoogled.desktop"
            sandboxed.write_text(
                "[Desktop Entry]\n"
                "Name=Ungoogled Chromium\n"
                "Exec=/usr/bin/flatpak run --branch=stable --arch=x86_64 --command=/app/bin/chromium "
                "--file-forwarding io.github.ungoogled_software.ungoogled_chromium @@u %U @@\n"
                "Type=Application\n",
                encoding="utf-8",
            )
            chromium = browser_from_desktop_file(sandboxed)
            self.assertIsNotNone(chromium)
            assert chromium is not None
            self.assertEqual(chromium.kind, "flatpak-chromium")
            self.assertTrue(chromium.supports_app_flag)
            self.assertEqual(
                chromium.launch_command("https://example.com"),
                [
                    "/usr/bin/flatpak",
                    "run",
                    "--branch=stable",
                    "--arch=x86_64",
                    "--command=/app/bin/chromium",
                    "--file-forwarding",
                    "io.github.ungoogled_software.ungoogled_chromium",
                    "--app=https://example.com",
                ],
            )

    def test_default_browser_wins_in_auto_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apps = Path(tmp) / "applications"
            apps.mkdir(parents=True)
            (apps / "org.mozilla.firefox.desktop").write_text(
                "[Desktop Entry]\nName=Firefox\nExec=firefox %u\nType=Application\n",
                encoding="utf-8",
            )
            env = {
                "XDG_DATA_HOME": str(Path(tmp) / "data"),
                "XDG_DATA_DIRS": tmp,
            }
            with mock.patch(
                "mkdesktop.webapp.xdg_default_browser_ids",
                return_value=["org.mozilla.firefox.desktop"],
            ), mock.patch(
                "mkdesktop.webapp.shutil.which",
                side_effect=lambda name: "/usr/bin/firefox" if name == "firefox" else None,
            ):
                info = detect_browser("auto", env=env)
        self.assertEqual(info.kind, "firefox")
        self.assertEqual(
            info.launch_command("https://example.com"),
            ["/usr/bin/firefox", "--new-window", "https://example.com"],
        )

    def test_flatpak_browser_alias_uses_existing_sandbox_profile(self) -> None:
        with mock.patch(
            "mkdesktop.webapp._installed_flatpaks",
            return_value={"io.github.ungoogled_software.ungoogled_chromium"},
        ), mock.patch(
            "mkdesktop.webapp._find_browser_binary",
            return_value=None,
        ), mock.patch(
            "mkdesktop.webapp.shutil.which",
            side_effect=lambda name: "/usr/bin/flatpak" if name == "flatpak" else None,
        ):
            info = detect_browser(
                "ungoogled",
                env={"XDG_DATA_HOME": "/nonexistent", "XDG_DATA_DIRS": "/nonexistent"},
            )
        self.assertEqual(info.kind, "flatpak-chromium")
        self.assertTrue(info.supports_app_flag)
        self.assertIn("io.github.ungoogled_software.ungoogled_chromium", info.base_args)

    def test_profile_selection_uses_existing_browser_profiles(self) -> None:
        firefox = BrowserInfo("firefox", "/usr/bin/firefox", [], False, "Firefox")
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "my-profile"
            profile_dir.mkdir()
            self.assertEqual(
                browser_profile_args(firefox, str(profile_dir)),
                ["--profile", str(profile_dir.resolve())],
            )

        with mock.patch("mkdesktop.webapp.discover_firefox_profiles", return_value={"work": Path("/x")}):
            self.assertEqual(browser_profile_args(firefox, "work"), ["-P", "work"])
            with self.assertRaises(FileNotFoundError):
                browser_profile_args(firefox, "missing")

        chrome = BrowserInfo("chromium", "/usr/bin/chromium", [], True, "Chromium")
        with mock.patch("mkdesktop.webapp.discover_chromium_profiles", return_value={"Default": Path("/x")}):
            self.assertEqual(browser_profile_args(chrome, "Default"), ["--profile-directory=Default"])
            with self.assertRaises(FileNotFoundError):
                browser_profile_args(chrome, "Profile 9")
        self.assertEqual(browser_profile_args(chrome, None), [])

    def test_launcher_embeds_dedicated_window_and_existing_profile(self) -> None:
        firefox = BrowserInfo("firefox", "/usr/bin/firefox", [], False, "Firefox", ["-P", "work"])
        script = render_webapp_launcher(
            entry_id="demo",
            cmd_argv=["/usr/bin/python3", "-c", "print('http://127.0.0.1:1234/')"],
            mode="app",
            browser=firefox,
        )
        self.assertIn("BROWSER_PREFIX = ['/usr/bin/firefox', '-P', 'work']", script)
        self.assertIn("BROWSER_WINDOW_FLAG = '--new-window'", script)
        self.assertIn("cmd.extend([BROWSER_WINDOW_FLAG, url])", script)
        self.assertNotIn("--user-data-dir", script)
        self.assertNotIn("--private-window", script)

    def test_webapp_cli_forwards_existing_browser_profile(self) -> None:
        firefox = BrowserInfo("firefox", "/usr/bin/firefox", [], False, "Firefox", ["-P", "work"])
        with tempfile.TemporaryDirectory() as tmp:
            xdg_home = Path(tmp) / "xdg_data"
            with mock.patch("mkdesktop.cli.detect_browser", return_value=firefox) as detect:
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
                        "--browser-profile",
                        "work",
                    ])
            self.assertEqual(rc, 0)
            self.assertEqual(detect.call_args.kwargs.get("profile"), "work")
            content = (xdg_home / "applications" / "deepseek.desktop").read_text(encoding="utf-8")
            self.assertIn(
                "Exec=/usr/bin/firefox -P work --new-window https://chat.deepseek.com",
                content,
            )


if __name__ == "__main__":
    unittest.main()
