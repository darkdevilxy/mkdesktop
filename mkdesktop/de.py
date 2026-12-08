"""Desktop environment detection and DE-specific integration helpers."""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class DesktopEnvironment:
    """Detected Linux desktop environment and available desktop tools."""

    family: str
    raw_current_desktop: str
    session_desktop: str
    desktop_session: str
    session_type: str
    icon_theme: str | None
    method_description: str
    tools: dict[str, str | None] = field(default_factory=dict)

    @property
    def is_wayland(self) -> bool:
        return self.session_type == "wayland"

    @property
    def is_x11(self) -> bool:
        return self.session_type == "x11"


_DE_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    ("kde", ("kde", "plasma", "kwin")),
    ("cinnamon", ("x-cinnamon", "cinnamon")),
    ("budgie", ("budgie",)),
    ("mate", ("mate",)),
    ("xfce", ("xfce",)),
    ("lxqt", ("lxqt",)),
    ("lxde", ("lxde",)),
    ("cosmic", ("cosmic",)),
    ("pantheon", ("pantheon",)),
    ("unity", ("unity",)),
    ("hyprland", ("hyprland",)),
    ("sway", ("sway",)),
    ("i3", ("i3",)),
    ("gnome", ("gnome",)),
]

_PROC_FALLBACKS: list[tuple[str, str]] = [
    ("gnome-shell", "gnome"),
    ("plasmashell", "kde"),
    ("xfce4-session", "xfce"),
    ("cinnamon", "cinnamon"),
    ("mate-session", "mate"),
    ("budgie-wm", "budgie"),
    ("lxqt-session", "lxqt"),
    ("lxsession", "lxde"),
    ("cosmic-comp", "cosmic"),
    ("Hyprland", "hyprland"),
    ("sway", "sway"),
    ("i3", "i3"),
]

_METHOD_DESCRIPTIONS: dict[str, str] = {
    "gnome": "XDG .desktop + StartupWMClass + update-desktop-database + gio metadata::trusted for desktop shortcuts",
    "kde": "XDG .desktop + StartupWMClass + update-desktop-database + kbuildsycoca cache rebuild",
    "xfce": "XDG .desktop + update-desktop-database + executable/gio-trusted desktop shortcuts + xfdesktop reload",
    "cinnamon": "XDG .desktop + update-desktop-database + gio metadata::trusted for desktop shortcuts",
    "mate": "XDG .desktop + update-desktop-database + executable desktop shortcuts",
    "budgie": "XDG .desktop + StartupWMClass + update-desktop-database",
    "lxqt": "XDG .desktop + update-desktop-database",
    "lxde": "XDG .desktop + update-desktop-database",
    "cosmic": "XDG .desktop + StartupWMClass (app_id) + update-desktop-database",
    "pantheon": "XDG .desktop + StartupWMClass + update-desktop-database",
    "unity": "XDG .desktop + StartupWMClass + update-desktop-database",
    "hyprland": "XDG .desktop + Wayland StartupWMClass (class) + update-desktop-database",
    "sway": "XDG .desktop + Wayland StartupWMClass (app_id) + update-desktop-database",
    "i3": "XDG .desktop + StartupWMClass + update-desktop-database",
    "unknown": "Standard freedesktop.org XDG .desktop entry + update-desktop-database",
}


def _match_de_token(text: str) -> str | None:
    if not text:
        return None
    tokens = [t.strip().lower() for t in re.split(r"[:;/,\s]+", text) if t.strip()]
    # Prefer specific DEs over generic fallbacks (e.g. "ubuntu:GNOME" -> gnome, "Budgie:GNOME" -> budgie)
    for family, keys in _DE_PATTERNS:
        for token in tokens:
            if any(k == token or k in token for k in keys):
                return family
    return None


def _detect_from_proc() -> str | None:
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return None
    running_comms: set[str] = set()
    try:
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            comm_file = entry / "comm"
            try:
                running_comms.add(comm_file.read_text(encoding="utf-8", errors="ignore").strip())
            except OSError:
                continue
    except OSError:
        return None

    for proc_name, family in _PROC_FALLBACKS:
        if proc_name in running_comms:
            return family
    return None


def _detect_session_type(env: Mapping[str, str]) -> str:
    st = env.get("XDG_SESSION_TYPE", "").strip().lower()
    if st in {"wayland", "x11", "tty"}:
        return st
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return "unknown"


def _run_quiet(cmd: list[str], timeout: float = 2.0) -> str | None:
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip().strip("'\"")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def detect_icon_theme(family: str, home: Path | None = None) -> str | None:
    """Detect the currently configured icon theme for the active desktop environment."""
    home = home or Path.home()

    if family in {"gnome", "budgie", "pantheon", "unity"} and shutil.which("gsettings"):
        val = _run_quiet(["gsettings", "get", "org.gnome.desktop.interface", "icon-theme"])
        if val:
            return val
    if family == "cinnamon" and shutil.which("gsettings"):
        val = _run_quiet(["gsettings", "get", "org.cinnamon.desktop.interface", "icon-theme"])
        if val:
            return val
    if family == "mate" and shutil.which("gsettings"):
        val = _run_quiet(["gsettings", "get", "org.mate.interface", "icon-theme"])
        if val:
            return val
    if family == "xfce" and shutil.which("xfconf-query"):
        val = _run_quiet(["xfconf-query", "-c", "xsettings", "-p", "/Net/IconThemeName"])
        if val:
            return val

    if family == "kde":
        kdeglobals = home / ".config" / "kdeglobals"
        if kdeglobals.is_file():
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(kdeglobals, encoding="utf-8")
                theme = cp.get("Icons", "Theme", fallback="").strip()
                if theme:
                    return theme
            except (OSError, configparser.Error):
                pass

    for gtk_ini in (
        home / ".config" / "gtk-4.0" / "settings.ini",
        home / ".config" / "gtk-3.0" / "settings.ini",
    ):
        if gtk_ini.is_file():
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(gtk_ini, encoding="utf-8")
                theme = cp.get("Settings", "gtk-icon-theme-name", fallback="").strip()
                if theme:
                    return theme
            except (OSError, configparser.Error):
                pass

    return None


def available_desktop_tools() -> dict[str, str | None]:
    """Discover desktop-entry-related CLI helpers installed on the system."""
    names = [
        "desktop-file-validate",
        "update-desktop-database",
        "xdg-desktop-menu",
        "xdg-icon-resource",
        "xdg-user-dir",
        "gtk-update-icon-cache",
        "gio",
        "kbuildsycoca6",
        "kbuildsycoca5",
        "xfdesktop",
        "xprop",
        "xdotool",
        "wmctrl",
        "hyprctl",
        "swaymsg",
    ]
    return {name: shutil.which(name) for name in names}


def detect_desktop_environment(
    env: Mapping[str, str] | None = None,
    *,
    allow_proc_fallback: bool = True,
) -> DesktopEnvironment:
    """Identify the active Linux desktop environment and available integration tools."""
    env = env if env is not None else os.environ
    raw_current = env.get("XDG_CURRENT_DESKTOP", "").strip()
    session_desktop = env.get("XDG_SESSION_DESKTOP", "").strip()
    desktop_session = env.get("DESKTOP_SESSION", "").strip()
    session_type = _detect_session_type(env)

    family = (
        _match_de_token(raw_current)
        or _match_de_token(session_desktop)
        or _match_de_token(desktop_session)
    )
    if not family and allow_proc_fallback:
        family = _detect_from_proc()
    family = family or "unknown"

    tools = available_desktop_tools()
    icon_theme = detect_icon_theme(family)

    return DesktopEnvironment(
        family=family,
        raw_current_desktop=raw_current,
        session_desktop=session_desktop,
        desktop_session=desktop_session,
        session_type=session_type,
        icon_theme=icon_theme,
        method_description=_METHOD_DESCRIPTIONS.get(family, _METHOD_DESCRIPTIONS["unknown"]),
        tools=tools,
    )


def applications_dir(scope: str = "user", env: Mapping[str, str] | None = None) -> Path:
    """Return the target applications directory for user or system installation."""
    env = env if env is not None else os.environ
    if scope == "system":
        local_apps = Path("/usr/local/share/applications")
        if local_apps.exists() or os.access("/usr/local/share", os.W_OK):
            return local_apps
        return Path("/usr/share/applications")

    xdg_data_home = env.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return base / "applications"


def user_icons_hicolor_dir(scope: str = "user", env: Mapping[str, str] | None = None) -> Path:
    """Return the hicolor icon theme directory for installing local icons."""
    env = env if env is not None else os.environ
    if scope == "system":
        return Path("/usr/local/share/icons/hicolor")
    xdg_data_home = env.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return base / "icons" / "hicolor"


def user_desktop_dir(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the user's Desktop folder using xdg-user-dir or user-dirs.dirs."""
    env = env if env is not None else os.environ
    if shutil.which("xdg-user-dir"):
        out = _run_quiet(["xdg-user-dir", "DESKTOP"])
        if out:
            return Path(out).expanduser()

    xdg_config_home = env.get("XDG_CONFIG_HOME", "").strip()
    cfg_dir = Path(xdg_config_home).expanduser() if xdg_config_home else Path.home() / ".config"
    user_dirs = cfg_dir / "user-dirs.dirs"
    if user_dirs.is_file():
        try:
            for line in user_dirs.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith("XDG_DESKTOP_DIR="):
                    val = line.split("=", 1)[1].strip().strip('"')
                    val = val.replace("$HOME", str(Path.home()))
                    return Path(val).expanduser()
        except OSError:
            pass
    return Path.home() / "Desktop"


def validate_desktop_file(path: Path) -> tuple[bool, list[str]]:
    """Validate a .desktop file using desktop-file-validate if installed."""
    validator = shutil.which("desktop-file-validate")
    if not validator:
        return True, ["desktop-file-validate not found; skipped external validation"]

    try:
        res = subprocess.run(
            [validator, str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5.0,
            check=False,
        )
        lines = [
            line.strip()
            for line in (res.stdout + "\n" + res.stderr).splitlines()
            if line.strip()
        ]
        return res.returncode == 0, lines
    except (OSError, subprocess.SubprocessError) as exc:
        return False, [f"desktop-file-validate failed: {exc}"]


def apply_de_post_install(
    de: DesktopEnvironment,
    desktop_file: Path,
    apps_dir: Path,
    *,
    hicolor_dir: Path | None = None,
    desktop_shortcut: Path | None = None,
    use_xdg_desktop_menu: bool = False,
) -> list[str]:
    """Run DE-appropriate cache updates, registration, and shortcut trust commands."""
    actions: list[str] = []

    if use_xdg_desktop_menu and de.tools.get("xdg-desktop-menu"):
        try:
            res = subprocess.run(
                [de.tools["xdg-desktop-menu"], "install", "--novendor", str(desktop_file)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10.0,
                check=False,
            )
            if res.returncode == 0:
                actions.append(f"Registered via xdg-desktop-menu ({desktop_file.name})")
            else:
                actions.append(
                    f"xdg-desktop-menu returned {res.returncode}: {res.stderr.strip()}"
                )
        except (OSError, subprocess.SubprocessError) as exc:
            actions.append(f"xdg-desktop-menu error: {exc}")

    if de.tools.get("update-desktop-database"):
        try:
            res = subprocess.run(
                [de.tools["update-desktop-database"], str(apps_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10.0,
                check=False,
            )
            if res.returncode == 0:
                actions.append(f"Updated desktop database in {apps_dir}")
        except (OSError, subprocess.SubprocessError) as exc:
            actions.append(f"update-desktop-database skipped: {exc}")

    if hicolor_dir and hicolor_dir.exists() and de.tools.get("gtk-update-icon-cache"):
        try:
            res = subprocess.run(
                [de.tools["gtk-update-icon-cache"], "-f", "-t", str(hicolor_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=10.0,
                check=False,
            )
            if res.returncode == 0:
                actions.append(f"Updated icon cache in {hicolor_dir}")
        except (OSError, subprocess.SubprocessError) as exc:
            actions.append(f"gtk-update-icon-cache skipped: {exc}")

    if de.family == "kde":
        kbuild = de.tools.get("kbuildsycoca6") or de.tools.get("kbuildsycoca5")
        if kbuild:
            try:
                res = subprocess.run(
                    [kbuild, "--noincremental"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=10.0,
                    check=False,
                )
                if res.returncode == 0:
                    actions.append(f"Rebuilt KDE sycoca cache via {Path(kbuild).name}")
            except (OSError, subprocess.SubprocessError) as exc:
                actions.append(f"KDE sycoca rebuild skipped: {exc}")

    if desktop_shortcut and desktop_shortcut.exists():
        try:
            desktop_shortcut.chmod(0o755)
            actions.append(f"Marked desktop shortcut executable: {desktop_shortcut}")
        except OSError as exc:
            actions.append(f"Could not chmod desktop shortcut: {exc}")

        if de.family in {"gnome", "cinnamon", "xfce", "mate", "budgie"} and de.tools.get("gio"):
            try:
                res = subprocess.run(
                    [de.tools["gio"], "set", str(desktop_shortcut), "metadata::trusted", "true"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
                if res.returncode == 0:
                    actions.append(f"Marked desktop shortcut trusted via gio ({de.family})")
            except (OSError, subprocess.SubprocessError) as exc:
                actions.append(f"gio metadata::trusted skipped: {exc}")

        if de.family == "xfce" and de.tools.get("xfdesktop"):
            try:
                subprocess.run(
                    [de.tools["xfdesktop"], "--reload"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5.0,
                    check=False,
                )
                actions.append("Reloaded xfdesktop")
            except (OSError, subprocess.SubprocessError):
                pass

    return actions
