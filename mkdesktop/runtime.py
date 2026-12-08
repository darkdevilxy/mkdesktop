"""Binary resolution, root folder detection, and runtime identity probing."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]


_PROJECT_MARKERS = (
    ".git",
    "Cargo.toml",
    "package.json",
    "pyproject.toml",
    "setup.py",
    "go.mod",
    "CMakeLists.txt",
    "meson.build",
    "Makefile",
    "AppDir",
)

_BUILD_DIR_NAMES = {
    "bin",
    "sbin",
    "build",
    "dist",
    "out",
    "target",
    "release",
    "debug",
    ".build",
    "x86_64-unknown-linux-gnu",
    "aarch64-unknown-linux-gnu",
}

_GENERIC_INTERPRETERS = {
    "env",
    "sh",
    "bash",
    "zsh",
    "fish",
    "dash",
    "python",
    "python2",
    "python3",
    "node",
    "nodejs",
    "ruby",
    "perl",
    "java",
    "dotnet",
    "deno",
    "bun",
}

_SYSTEM_BIN_DIRS = {
    Path("/bin"),
    Path("/sbin"),
    Path("/usr/bin"),
    Path("/usr/sbin"),
    Path("/usr/local/bin"),
    Path("/usr/local/sbin"),
}

_GUI_LIB_HINTS = (
    "libx11",
    "libxcb",
    "libwayland-client",
    "libgtk",
    "libqt5",
    "libqt6",
    "libsdl2",
    "libsdl3",
    "libglfw",
    "libvulkan",
    "libgl.so",
    "libegl",
    "libgdk",
    "libwebkit",
    "libelectron",
)


@dataclass(frozen=True)
class CandidateName:
    """A candidate application/icon name with its origin and priority weight."""

    value: str
    source: str
    weight: float


@dataclass
class BinaryInspection:
    """Collected static and runtime metadata for a user binary."""

    input_target: str
    exec_path: Path
    real_path: Path
    is_executable: bool
    root_dir: Path | None
    running_pids: list[int] = field(default_factory=list)
    runtime_comms: list[str] = field(default_factory=list)
    runtime_argv0s: list[str] = field(default_factory=list)
    wm_classes: list[str] = field(default_factory=list)
    app_ids: list[str] = field(default_factory=list)
    window_titles: list[str] = field(default_factory=list)
    project_names: list[str] = field(default_factory=list)
    cli_banner: str | None = None
    is_gui_likely: bool | None = None
    probed: bool = False
    probe_notes: list[str] = field(default_factory=list)

    def candidate_names(self) -> list[CandidateName]:
        """Return deduplicated candidate names ordered from highest runtime confidence to filename."""
        raw: list[CandidateName] = []
        binary_stem_lower = self.exec_path.stem.lower()

        def _is_generic_interpreter(val: str) -> bool:
            low = val.strip().lower()
            return low in _GENERIC_INTERPRETERS and low != binary_stem_lower

        for app_id in self.app_ids:
            raw.append(CandidateName(app_id, "runtime:app_id", 1.0))
        for wm_cls in self.wm_classes:
            raw.append(CandidateName(wm_cls, "runtime:wm_class", 0.98))
        for comm in self.runtime_comms:
            if not _is_generic_interpreter(comm):
                raw.append(CandidateName(comm, "runtime:comm", 0.94))
        for argv0 in self.runtime_argv0s:
            if not _is_generic_interpreter(argv0):
                raw.append(CandidateName(argv0, "runtime:argv0", 0.90))
        for title in self.window_titles:
            raw.append(CandidateName(title, "runtime:window_title", 0.80))
        for pname in self.project_names:
            raw.append(CandidateName(pname, "project:manifest", 0.78))

        raw.append(CandidateName(self.exec_path.stem, "binary:stem", 0.72))
        if self.real_path.stem != self.exec_path.stem:
            raw.append(CandidateName(self.real_path.stem, "binary:real_stem", 0.68))

        seen: dict[str, CandidateName] = {}
        for item in raw:
            cleaned = item.value.strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen or item.weight > seen[key].weight:
                seen[key] = CandidateName(cleaned, item.source, item.weight)

        return sorted(seen.values(), key=lambda c: c.weight, reverse=True)

    def suggested_display_name(self) -> str:
        """Suggest a human-friendly Name= for the .desktop file."""
        for src_list in (self.window_titles, self.project_names, self.runtime_comms):
            for val in src_list:
                cleaned = val.strip()
                if cleaned and len(cleaned) <= 64:
                    return _titleize_if_slug(cleaned)
        return _titleize_if_slug(self.exec_path.stem)

    def suggested_wm_class(self) -> str | None:
        """Return the best StartupWMClass value if detected at runtime."""
        for val in (*self.app_ids, *self.wm_classes):
            if val.strip():
                return val.strip()
        return None


def _titleize_if_slug(value: str) -> str:
    if any(ch.isupper() for ch in value) and " " in value:
        return value
    if "-" in value or "_" in value:
        parts = [p for p in re.split(r"[-_]+", value) if p]
        return " ".join(p.capitalize() if p.islower() else p for p in parts)
    if value.islower():
        return value.capitalize()
    return value


def resolve_binary(target: str) -> tuple[Path, Path]:
    """Resolve a user-provided binary path or command name to (exec_path, real_path)."""
    expanded = os.path.expanduser(target)
    candidate = Path(expanded)
    if os.sep not in expanded and not candidate.exists():
        found = shutil.which(expanded)
        if found:
            candidate = Path(found)

    if not candidate.exists():
        raise FileNotFoundError(f"Binary not found: {target}")
    if candidate.is_dir():
        raise IsADirectoryError(f"Expected a binary file, got directory: {candidate}")

    exec_path = Path(os.path.abspath(candidate))
    real_path = exec_path.resolve()
    return exec_path, real_path


def detect_binary_root(exec_path: Path, real_path: Path, override_root: Path | None = None) -> Path | None:
    """Determine a safe project/bundle root folder from which to crawl for icons."""
    if override_root is not None:
        root = override_root.expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"Specified root folder is not a directory: {root}")
        return root

    home = Path.home().resolve()
    forbidden_roots = {Path("/"), Path("/home"), Path("/usr"), Path("/usr/local"), Path("/opt"), home}

    for start in (exec_path.parent, real_path.parent):
        if start in _SYSTEM_BIN_DIRS:
            continue
        cur = start
        # Walk up at most 6 levels looking for a project marker
        for _ in range(6):
            if cur in forbidden_roots:
                break
            if any((cur / marker).exists() for marker in _PROJECT_MARKERS):
                return cur
            parent = cur.parent
            if parent == cur:
                break
            cur = parent

        # No marker found: step out of common build/bin subdirectories (without hitting forbidden roots)
        cur = start
        for _ in range(3):
            if cur in forbidden_roots:
                break
            if cur.name.lower() in _BUILD_DIR_NAMES and cur.parent not in forbidden_roots:
                cur = cur.parent
            else:
                break
        if cur not in forbidden_roots and cur not in _SYSTEM_BIN_DIRS:
            return cur

    return None


def _extract_project_names(root_dir: Path | None) -> list[str]:
    if not root_dir or not root_dir.is_dir():
        return []
    names: list[str] = []

    pkg_json = root_dir / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8", errors="ignore"))
            for key in ("productName", "displayName", "name"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    names.append(val.strip().lstrip("@").split("/")[-1])
        except (OSError, json.JSONDecodeError):
            pass

    cargo_toml = root_dir / "Cargo.toml"
    if cargo_toml.is_file() and tomllib is not None:
        try:
            data = tomllib.loads(cargo_toml.read_text(encoding="utf-8", errors="ignore"))
            pkg = data.get("package", {})
            if isinstance(pkg, dict) and isinstance(pkg.get("name"), str):
                names.append(pkg["name"].strip())
        except (OSError, ValueError):
            pass

    pyproject = root_dir / "pyproject.toml"
    if pyproject.is_file() and tomllib is not None:
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8", errors="ignore"))
            proj = data.get("project", {})
            if isinstance(proj, dict) and isinstance(proj.get("name"), str):
                names.append(proj["name"].strip())
        except (OSError, ValueError):
            pass

    return names


def find_running_pids(exec_path: Path, real_path: Path) -> list[int]:
    """Find running PIDs whose /proc/<pid>/exe matches the target binary."""
    proc_dir = Path("/proc")
    if not proc_dir.is_dir():
        return []
    targets = {str(exec_path), str(real_path)}
    pids: list[int] = []
    try:
        for entry in proc_dir.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                exe = os.readlink(entry / "exe")
            except OSError:
                continue
            # Linux appends " (deleted)" if binary was rebuilt while running
            clean_exe = exe.removesuffix(" (deleted)")
            if clean_exe in targets:
                pids.append(int(entry.name))
    except OSError:
        pass
    return sorted(pids)


def _read_proc_identity(pid: int) -> tuple[str | None, str | None]:
    """Read (comm, argv0_basename) from /proc/<pid>."""
    comm: str | None = None
    argv0: str | None = None
    proc_entry = Path(f"/proc/{pid}")
    try:
        raw_comm = (proc_entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
        if raw_comm:
            comm = raw_comm
    except OSError:
        pass
    try:
        raw_cmd = (proc_entry / "cmdline").read_bytes()
        if raw_cmd:
            first = raw_cmd.split(b"\x00", 1)[0].decode("utf-8", errors="ignore").strip()
            if first:
                argv0 = Path(first).name
    except OSError:
        pass
    return comm, argv0


def _query_x11_windows_for_pids(pids: set[int]) -> tuple[list[str], list[str]]:
    """Query X11 windows via xdotool/xprop for (wm_classes, titles)."""
    wm_classes: list[str] = []
    titles: list[str] = []
    if not os.environ.get("DISPLAY") or not pids:
        return wm_classes, titles

    xdotool = shutil.which("xdotool")
    xprop = shutil.which("xprop")
    win_ids: list[str] = []

    if xdotool:
        for pid in pids:
            try:
                res = subprocess.run(
                    [xdotool, "search", "--pid", str(pid)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if res.returncode == 0:
                    win_ids.extend(line.strip() for line in res.stdout.splitlines() if line.strip())
            except (OSError, subprocess.SubprocessError):
                pass

    if xprop and win_ids:
        for wid in win_ids[:5]:
            try:
                res = subprocess.run(
                    [xprop, "-id", wid, "WM_CLASS", "_NET_WM_NAME", "WM_NAME"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=1.5,
                    check=False,
                )
                if res.returncode != 0:
                    continue
                for line in res.stdout.splitlines():
                    if line.startswith("WM_CLASS"):
                        # WM_CLASS(STRING) = "instance", "Class"
                        vals = re.findall(r'"([^"]+)"', line)
                        # Prefer class (second) then instance
                        for val in reversed(vals):
                            if val and val not in wm_classes:
                                wm_classes.append(val)
                    elif "WM_NAME" in line and "=" in line:
                        m = re.search(r'=\s*"(.+)"$', line)
                        if m and m.group(1) not in titles:
                            titles.append(m.group(1))
            except (OSError, subprocess.SubprocessError):
                pass

    return wm_classes, titles


def _query_wayland_windows_for_pids(pids: set[int]) -> tuple[list[str], list[str]]:
    """Query Wayland compositor (Hyprland / Sway) for (app_ids, titles) matching PIDs."""
    app_ids: list[str] = []
    titles: list[str] = []
    if not pids:
        return app_ids, titles

    hyprctl = shutil.which("hyprctl")
    if hyprctl and os.environ.get("HYPRLAND_INSTANCE_SIGNATURE"):
        try:
            res = subprocess.run(
                [hyprctl, "clients", "-j"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                clients = json.loads(res.stdout)
                for client in clients:
                    if client.get("pid") in pids:
                        for key in ("class", "initialClass"):
                            val = client.get(key)
                            if isinstance(val, str) and val and val not in app_ids:
                                app_ids.append(val)
                        title = client.get("title")
                        if isinstance(title, str) and title and title not in titles:
                            titles.append(title)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass

    swaymsg = shutil.which("swaymsg")
    if swaymsg and os.environ.get("SWAYSOCK"):
        try:
            res = subprocess.run(
                [swaymsg, "-t", "get_tree"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                tree = json.loads(res.stdout)
                _walk_sway_tree(tree, pids, app_ids, titles)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            pass

    return app_ids, titles


def _walk_sway_tree(node: dict, pids: set[int], app_ids: list[str], titles: list[str]) -> None:
    if node.get("pid") in pids:
        app_id = node.get("app_id")
        if isinstance(app_id, str) and app_id and app_id not in app_ids:
            app_ids.append(app_id)
        win_props = node.get("window_properties") or {}
        if isinstance(win_props, dict):
            cls = win_props.get("class")
            if isinstance(cls, str) and cls and cls not in app_ids:
                app_ids.append(cls)
        name = node.get("name")
        if isinstance(name, str) and name and name not in titles:
            titles.append(name)
    for child in (*node.get("nodes", ()), *node.get("floating_nodes", ())):
        if isinstance(child, dict):
            _walk_sway_tree(child, pids, app_ids, titles)


def _detect_gui_via_ldd(real_path: Path) -> bool | None:
    ldd = shutil.which("ldd")
    if not ldd:
        return None
    try:
        res = subprocess.run(
            [ldd, str(real_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode != 0:
            return None
        lower = res.stdout.lower()
        return any(hint in lower for hint in _GUI_LIB_HINTS)
    except (OSError, subprocess.SubprocessError):
        return None


def _probe_cli_flag(exec_path: Path) -> str | None:
    for flag in ("--version", "-V"):
        try:
            res = subprocess.run(
                [str(exec_path), flag],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                text = (res.stdout or res.stderr).strip()
                if text:
                    return text.splitlines()[0].strip()[:120]
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def _run_live_probe(exec_path: Path, timeout: float = 2.0) -> tuple[list[str], list[str], list[str], list[str], list[str], str | None, list[str]]:
    """Briefly launch the binary in a new process group to observe its runtime identity."""
    comms: list[str] = []
    argv0s: list[str] = []
    wm_classes: list[str] = []
    app_ids: list[str] = []
    titles: list[str] = []
    notes: list[str] = []
    banner: str | None = None

    proc = subprocess.Popen(
        [str(exec_path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            comm, argv0 = _read_proc_identity(proc.pid)
            if comm and comm not in comms:
                comms.append(comm)
            if argv0 and argv0 not in argv0s:
                argv0s.append(argv0)

            pids = {proc.pid}
            x_cls, x_titles = _query_x11_windows_for_pids(pids)
            w_ids, w_titles = _query_wayland_windows_for_pids(pids)
            for item in x_cls:
                if item not in wm_classes:
                    wm_classes.append(item)
            for item in w_ids:
                if item not in app_ids:
                    app_ids.append(item)
            for item in (*x_titles, *w_titles):
                if item not in titles:
                    titles.append(item)

            if wm_classes or app_ids:
                break
            if proc.poll() is not None:
                break
            time.sleep(0.2)

        if proc.poll() is not None:
            out, err = proc.communicate(timeout=0.5)
            text = (out or err).decode("utf-8", errors="ignore").strip()
            if text:
                banner = text.splitlines()[0].strip()[:120]
            notes.append(f"Probe process exited quickly with code {proc.returncode}")
        else:
            notes.append(f"Terminated probe process (PID {proc.pid}) after {timeout:.1f}s")
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass

    return comms, argv0s, wm_classes, app_ids, titles, banner, notes


def inspect_binary(
    target: str,
    *,
    root_override: Path | None = None,
    probe: bool = False,
    probe_timeout: float = 2.0,
) -> BinaryInspection:
    """Inspect a user binary, its project root, running instances, and optional runtime probe."""
    exec_path, real_path = resolve_binary(target)
    is_exec = os.access(exec_path, os.X_OK)
    root_dir = detect_binary_root(exec_path, real_path, override_root=root_override)
    project_names = _extract_project_names(root_dir)
    is_gui_likely = _detect_gui_via_ldd(real_path)

    running_pids = find_running_pids(exec_path, real_path)
    comms: list[str] = []
    argv0s: list[str] = []
    wm_classes: list[str] = []
    app_ids: list[str] = []
    titles: list[str] = []
    notes: list[str] = []
    cli_banner: str | None = None
    probed = False

    if running_pids:
        for pid in running_pids:
            comm, argv0 = _read_proc_identity(pid)
            if comm and comm not in comms:
                comms.append(comm)
            if argv0 and argv0 not in argv0s:
                argv0s.append(argv0)
        pid_set = set(running_pids)
        wm_classes, x_titles = _query_x11_windows_for_pids(pid_set)
        app_ids, w_titles = _query_wayland_windows_for_pids(pid_set)
        for t in (*x_titles, *w_titles):
            if t not in titles:
                titles.append(t)
        notes.append(f"Observed running instance(s): PID {', '.join(map(str, running_pids))}")
    elif probe and is_exec:
        probed = True
        comms, argv0s, wm_classes, app_ids, titles, cli_banner, probe_notes = _run_live_probe(
            exec_path, timeout=probe_timeout
        )
        notes.extend(probe_notes)
        if not cli_banner and is_gui_likely is False:
            cli_banner = _probe_cli_flag(exec_path)
    elif probe and not is_exec:
        notes.append("Skipped runtime probe because binary is not marked executable (+x)")

    return BinaryInspection(
        input_target=target,
        exec_path=exec_path,
        real_path=real_path,
        is_executable=is_exec,
        root_dir=root_dir,
        running_pids=running_pids,
        runtime_comms=comms,
        runtime_argv0s=argv0s,
        wm_classes=wm_classes,
        app_ids=app_ids,
        window_titles=titles,
        project_names=project_names,
        cli_banner=cli_banner,
        is_gui_likely=is_gui_likely,
        probed=probed,
        probe_notes=notes,
    )
