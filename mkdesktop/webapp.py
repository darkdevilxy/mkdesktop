"""WebApp desktop entry support for URLs and command-launched local webapps."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

from .entry import slugify_desktop_id
from .icons import IconCandidate, read_png_dimensions
from .runtime import CandidateName

_CHROMIUM_BROWSERS: list[tuple[str, str]] = [
    ("google-chrome", "Google Chrome"),
    ("google-chrome-stable", "Google Chrome"),
    ("chromium", "Chromium"),
    ("chromium-browser", "Chromium"),
    ("brave-browser", "Brave"),
    ("microsoft-edge", "Microsoft Edge"),
    ("vivaldi-stable", "Vivaldi"),
    ("opera", "Opera"),
]

_FLATPAK_CHROMIUM_APPS: list[tuple[str, str]] = [
    ("com.google.Chrome", "Google Chrome (Flatpak)"),
    ("org.chromium.Chromium", "Chromium (Flatpak)"),
    ("com.brave.Browser", "Brave (Flatpak)"),
    ("com.microsoft.Edge", "Microsoft Edge (Flatpak)"),
]

_COMMAND_RUNNERS = {
    "npx",
    "pnpx",
    "bunx",
    "uvx",
    "pipx",
    "yarn",
    "npm",
    "pnpm",
    "bun",
    "deno",
    "node",
    "python",
    "python3",
    "docker",
    "podman",
}

_RUNNER_FLAGS_WITH_VALUE = {
    "-p",
    "--package",
    "-c",
    "--call",
    "--userconfig",
    "--cache",
    "--prefix",
    "-m",
}

_SUBCOMMAND_NOISE = {
    "run",
    "dlx",
    "exec",
    "web",
    "ui",
    "serve",
    "server",
    "start",
    "dev",
    "app",
    "gui",
    "dashboard",
}


@dataclass(frozen=True)
class BrowserInfo:
    """Detected browser command and app-mode capabilities."""

    kind: str  # "chromium", "flatpak-chromium", "firefox", "xdg-open", "custom"
    executable: str
    base_args: list[str]
    supports_app_flag: bool
    display_name: str

    def launch_command(self, url: str, *, wm_class: str | None = None) -> list[str]:
        cmd = [self.executable, *self.base_args]
        if self.supports_app_flag:
            cmd.append(f"--app={url}")
            if wm_class:
                cmd.append(f"--class={wm_class}")
        elif self.kind == "firefox":
            cmd.extend(["--new-window", url])
        else:
            cmd.append(url)
        return cmd


@dataclass
class WebAppCommandInfo:
    """Parsed command-launched webapp metadata and candidate names."""

    raw_command: str
    argv: list[str]
    launcher_bin: str
    resolved_bin: Path | None
    extra_path_dirs: list[str] = field(default_factory=list)
    package_name: str | None = None
    package_scope: str | None = None
    subcommand: str | None = None
    package_dir: Path | None = None
    package_description: str | None = None
    candidate_tokens: list[CandidateName] = field(default_factory=list)


def is_url(value: str) -> bool:
    """Return True if value looks like an HTTP(S) URL."""
    parsed = urlparse(value.strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _extra_toolchain_bins(home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    candidates: list[Path] = []
    static_dirs = [
        home / ".local" / "bin",
        home / ".volta" / "bin",
        home / ".npm-global" / "bin",
        home / ".local" / "share" / "mise" / "shims",
        home / ".asdf" / "shims",
        home / ".bun" / "bin",
        home / ".cargo" / "bin",
        home / ".fnm" / "aliases" / "default" / "bin",
        Path("/usr/local/bin"),
    ]
    candidates.extend(d for d in static_dirs if d.is_dir())

    nvm_versions = home / ".nvm" / "versions" / "node"
    if nvm_versions.is_dir():
        try:
            versions = sorted(
                (p / "bin" for p in nvm_versions.iterdir() if (p / "bin").is_dir()),
                reverse=True,
            )
            candidates.extend(versions)
        except OSError:
            pass

    return candidates


def resolve_command_executable(exe: str, env: Mapping[str, str] | None = None) -> tuple[Path | None, list[str]]:
    """Resolve an executable from PATH or common user toolchain directories."""
    env = env if env is not None else os.environ
    expanded = os.path.expanduser(exe)
    if os.sep in expanded:
        p = Path(expanded)
        if p.is_file():
            return p.resolve(), [str(p.resolve().parent)]
        return None, []

    found = shutil.which(exe, path=env.get("PATH"))
    if found:
        rp = Path(found).resolve()
        return rp, [str(Path(found).parent), str(rp.parent)]

    extra_dirs = _extra_toolchain_bins()
    search_path = os.pathsep.join(str(d) for d in extra_dirs)
    found_extra = shutil.which(exe, path=search_path)
    if found_extra:
        rp = Path(found_extra).resolve()
        return rp, [str(Path(found_extra).parent), str(rp.parent)]

    return None, [str(d) for d in extra_dirs]


def _installed_flatpaks() -> set[str]:
    if not shutil.which("flatpak"):
        return set()
    try:
        res = subprocess.run(
            ["flatpak", "list", "--app", "--columns=application"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2.0,
            check=False,
        )
        if res.returncode == 0:
            return {line.strip() for line in res.stdout.splitlines() if line.strip()}
    except (OSError, subprocess.SubprocessError):
        pass
    return set()


def detect_browser(preferred: str = "auto") -> BrowserInfo:
    """Detect the best installed browser for launching webapps."""
    pref = preferred.strip()
    pref_lower = pref.lower()

    if pref_lower not in {"auto", ""}:
        if pref_lower == "xdg-open":
            xdg = shutil.which("xdg-open") or "xdg-open"
            return BrowserInfo("xdg-open", xdg, [], False, "System Default (xdg-open)")
        if pref_lower == "firefox":
            ff = shutil.which("firefox")
            if not ff:
                raise FileNotFoundError("Firefox was requested but 'firefox' was not found in PATH")
            return BrowserInfo("firefox", ff, [], False, "Firefox")

        # Named chromium alias or explicit binary
        for bin_name, label in _CHROMIUM_BROWSERS:
            if pref_lower in {bin_name, label.lower(), "chrome" if "chrome" in bin_name else ""}:
                found = shutil.which(bin_name)
                if found:
                    return BrowserInfo("chromium", found, [], True, label)

        explicit = shutil.which(pref) or (pref if Path(os.path.expanduser(pref)).is_file() else None)
        if explicit:
            low = Path(explicit).name.lower()
            is_chrom = any(tok in low for tok in ("chrome", "chromium", "brave", "edge", "vivaldi", "opera"))
            return BrowserInfo(
                "chromium" if is_chrom else "custom",
                explicit,
                [],
                is_chrom,
                Path(explicit).name,
            )
        raise FileNotFoundError(f"Requested browser not found: {preferred}")

    for bin_name, label in _CHROMIUM_BROWSERS:
        found = shutil.which(bin_name)
        if found:
            return BrowserInfo("chromium", found, [], True, label)

    flatpaks = _installed_flatpaks()
    if flatpaks:
        flatpak_bin = shutil.which("flatpak") or "flatpak"
        for app_id, label in _FLATPAK_CHROMIUM_APPS:
            if app_id in flatpaks:
                return BrowserInfo("flatpak-chromium", flatpak_bin, ["run", app_id], True, label)

    ff = shutil.which("firefox")
    if ff:
        return BrowserInfo("firefox", ff, [], False, "Firefox")

    xdg = shutil.which("xdg-open") or "xdg-open"
    return BrowserInfo("xdg-open", xdg, [], False, "System Default (xdg-open)")


def _strip_npm_version(pkg_spec: str) -> str:
    # Handle scoped packages like @deepseek-ai/dsh@latest -> @deepseek-ai/dsh
    if pkg_spec.startswith("@"):
        idx = pkg_spec.find("@", 1)
        return pkg_spec[:idx] if idx != -1 else pkg_spec
    if "@" in pkg_spec:
        return pkg_spec.split("@", 1)[0]
    return pkg_spec


def _find_cached_npm_package(pkg_name: str, working_dir: Path | None = None) -> tuple[Path | None, str | None]:
    """Look for package.json of a locally installed or npx-cached npm package."""
    candidates: list[Path] = []
    if working_dir:
        candidates.append(working_dir / "node_modules" / pkg_name / "package.json")
    candidates.append(Path.cwd() / "node_modules" / pkg_name / "package.json")

    npx_cache = Path.home() / ".npm" / "_npx"
    if npx_cache.is_dir():
        try:
            for sub in npx_cache.iterdir():
                pj = sub / "node_modules" / pkg_name / "package.json"
                if pj.is_file():
                    candidates.append(pj)
        except OSError:
            pass

    for pj in candidates:
        if pj.is_file():
            try:
                data = json.loads(pj.read_text(encoding="utf-8", errors="ignore"))
                desc = data.get("description")
                return pj.parent, (desc.strip() if isinstance(desc, str) and desc.strip() else None)
            except (OSError, json.JSONDecodeError):
                return pj.parent, None
    return None, None


def parse_webapp_command(
    command: str,
    *,
    working_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> WebAppCommandInfo:
    """Parse a command string (e.g. 'npx @deepseek-ai/dsh web') and extract app identity."""
    argv = shlex.split(command.strip())
    if not argv:
        raise ValueError("Webapp command cannot be empty")

    launcher_bin = Path(argv[0]).name
    resolved_bin, extra_dirs = resolve_command_executable(argv[0], env=env)

    # Preserve full resolved path in argv[0] if found, while keeping original if needed
    effective_argv = list(argv)
    if resolved_bin is not None:
        effective_argv[0] = str(resolved_bin)

    pkg_raw: str | None = None
    subcmd: str | None = None
    runner_lower = launcher_bin.lower()

    if runner_lower in _COMMAND_RUNNERS and len(argv) > 1:
        i = 1
        while i < len(argv):
            tok = argv[i]
            if tok in _RUNNER_FLAGS_WITH_VALUE:
                if tok in {"-p", "--package", "-m"} and i + 1 < len(argv) and pkg_raw is None:
                    pkg_raw = argv[i + 1]
                i += 2
                continue
            if tok.startswith("-"):
                i += 1
                continue
            if tok in {"run", "dlx", "exec"} and pkg_raw is None and i + 1 < len(argv):
                i += 1
                continue
            if pkg_raw is None:
                pkg_raw = tok
            elif subcmd is None:
                subcmd = tok
            i += 1
    else:
        pkg_raw = launcher_bin
        if len(argv) > 1 and not argv[1].startswith("-"):
            subcmd = argv[1]

    pkg_clean = _strip_npm_version(pkg_raw) if pkg_raw else None
    scope: str | None = None
    pkg_name: str | None = pkg_clean
    pkg_dir: Path | None = None
    pkg_desc: str | None = None

    if pkg_clean and "/" in pkg_clean and pkg_clean.startswith("@"):
        left, right = pkg_clean.split("/", 1)
        scope = left.lstrip("@")
        pkg_name = right
    elif pkg_clean and ("/" in pkg_clean or pkg_clean.endswith((".py", ".js", ".ts", ".mjs", ".cjs", ".sh"))):
        script_p = Path(os.path.expanduser(pkg_clean))
        pkg_name = script_p.stem
        if script_p.exists():
            pkg_dir = script_p.resolve().parent
    elif pkg_clean:
        pkg_name = pkg_clean.lstrip("@")

    if pkg_clean and runner_lower in {"npx", "pnpx", "bunx", "npm", "pnpm", "yarn", "node"}:
        found_dir, pkg_desc = _find_cached_npm_package(pkg_clean, working_dir=working_dir)
        if found_dir is not None:
            pkg_dir = found_dir

    candidates: list[CandidateName] = []
    if pkg_name:
        candidates.append(CandidateName(pkg_name, "command:package", 0.96))
    if scope:
        candidates.append(CandidateName(scope, "command:scope", 0.93))
        # e.g. deepseek-ai -> deepseek
        stripped_scope = re.sub(r"-(ai|org|dev|io|labs|team)$", "", scope, flags=re.IGNORECASE)
        if stripped_scope and stripped_scope != scope:
            candidates.append(CandidateName(stripped_scope, "command:scope_brand", 0.94))
    if scope and pkg_name:
        candidates.append(CandidateName(f"{scope}-{pkg_name}", "command:full_package", 0.92))
    if subcmd and subcmd.lower() not in _SUBCOMMAND_NOISE:
        candidates.append(CandidateName(subcmd, "command:subcommand", 0.75))
    if runner_lower not in _COMMAND_RUNNERS:
        candidates.append(CandidateName(launcher_bin, "command:binary", 0.70))

    # Deduplicate keeping highest weight
    dedup: dict[str, CandidateName] = {}
    for c in candidates:
        key = c.value.lower()
        if key not in dedup or c.weight > dedup[key].weight:
            dedup[key] = c

    return WebAppCommandInfo(
        raw_command=command,
        argv=effective_argv,
        launcher_bin=launcher_bin,
        resolved_bin=resolved_bin,
        extra_path_dirs=extra_dirs,
        package_name=pkg_name,
        package_scope=scope,
        subcommand=subcmd,
        package_dir=pkg_dir,
        package_description=pkg_desc,
        candidate_tokens=sorted(dedup.values(), key=lambda c: c.weight, reverse=True),
    )


def suggest_webapp_name(
    *,
    url: str | None = None,
    cmd_info: WebAppCommandInfo | None = None,
) -> str:
    """Suggest a human-readable Name= for a webapp desktop entry."""
    if cmd_info:
        parts: list[str] = []
        if cmd_info.package_scope:
            brand = re.sub(r"-(ai|org|dev|io|labs|team)$", "", cmd_info.package_scope, flags=re.IGNORECASE)
            parts.extend(p for p in re.split(r"[-_]+", brand) if p)
        if cmd_info.package_name:
            pkg_parts = [p for p in re.split(r"[-_]+", cmd_info.package_name) if p]
            for p in pkg_parts:
                if p.lower() not in {x.lower() for x in parts}:
                    parts.append(p)
        if parts:
            return " ".join(p.capitalize() if p.islower() else p for p in parts)
        return cmd_info.launcher_bin.capitalize()

    if url:
        host = urlparse(url).hostname or "webapp"
        host = re.sub(r"^www\.", "", host)
        base = host.split(".")[0] if "." in host else host
        return base.capitalize()

    return "WebApp"


def url_candidate_names(url: str) -> list[CandidateName]:
    """Generate icon/name candidates from a URL."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    host_no_www = re.sub(r"^www\.", "", host)
    parts = [p for p in host_no_www.split(".") if p and p not in {"com", "org", "net", "io", "ai", "dev", "app", "co"}]
    cands: list[CandidateName] = []
    if host_no_www:
        cands.append(CandidateName(host_no_www, "url:host", 0.92))
    if parts:
        cands.append(CandidateName(parts[-1], "url:domain", 0.95))
        if len(parts) > 1:
            cands.append(CandidateName("-".join(parts), "url:subdomain", 0.90))
    cands.append(CandidateName("applications-internet", "fallback:web", 0.30))
    cands.append(CandidateName("web-browser", "fallback:web", 0.25))
    return cands


def launchers_dir(scope: str = "user", env: Mapping[str, str] | None = None) -> Path:
    """Return directory where mkdesktop stores generated webapp launcher scripts."""
    env = env if env is not None else os.environ
    if scope == "system":
        return Path("/usr/local/share/mkdesktop/launchers")
    xdg_data_home = env.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"
    return base / "mkdesktop" / "launchers"


def fetch_url_favicon(url: str, dest_dir: Path, entry_id: str, timeout: float = 5.0) -> tuple[Path, tuple[int, int] | None] | None:
    """Opt-in fetch of a site's favicon/apple-touch-icon for URL webapps."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    candidates = [
        f"{origin}/apple-touch-icon.png",
        f"{origin}/favicon.svg",
        f"{origin}/favicon.png",
        f"{origin}/favicon.ico",
    ]
    dest_dir.mkdir(parents=True, exist_ok=True)
    for icon_url in candidates:
        try:
            req = urllib.request.Request(icon_url, headers={"User-Agent": "mkdesktop/0.1"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status != 200:
                    continue
                data = resp.read(2 * 1024 * 1024)
                if not data:
                    continue
                ext = Path(urlparse(icon_url).path).suffix.lower() or ".png"
                out = dest_dir / f"{slugify_desktop_id(entry_id)}{ext}"
                out.write_bytes(data)
                dims = read_png_dimensions(out) if ext == ".png" else None
                return out, dims
        except (OSError, urllib.error.URLError, ValueError):
            continue
    return None


def render_webapp_launcher(
    *,
    entry_id: str,
    cmd_argv: list[str],
    mode: str,
    browser: BrowserInfo | None,
    explicit_url: str | None = None,
    working_dir: Path | None = None,
    extra_path_dirs: list[str] | None = None,
    wm_class: str | None = None,
    startup_timeout: float = 25.0,
) -> str:
    """Generate a self-contained Python launcher script for a command-backed webapp."""
    path_prefix = os.pathsep.join(extra_path_dirs or [])
    browser_cmd_prefix = (
        [browser.executable, *browser.base_args] if browser else ["xdg-open"]
    )
    browser_kind = browser.kind if browser else "xdg-open"
    supports_app_flag = bool(browser and browser.supports_app_flag)

    script = f'''#!/usr/bin/env python3
"""Auto-generated mkdesktop webapp launcher for {entry_id}."""

import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

ENTRY_ID = {entry_id!r}
MODE = {mode!r}
CMD_ARGV = {cmd_argv!r}
EXPLICIT_URL = {explicit_url!r}
WORKING_DIR = {str(working_dir) if working_dir else None!r}
EXTRA_PATH = {path_prefix!r}
BROWSER_PREFIX = {browser_cmd_prefix!r}
BROWSER_KIND = {browser_kind!r}
SUPPORTS_APP_FLAG = {supports_app_flag!r}
WM_CLASS = {wm_class!r}
STARTUP_TIMEOUT = {startup_timeout!r}

URL_RE = re.compile(r"https?://(?:localhost|127\\.0\\.0\\.1|0\\.0\\.0\\.0|\\[::1\\]|\\[::\\]):(\\d+)(?:/[^\\s\\\"'<>\\)\\]]*)?")


def _prepare_env() -> dict[str, str]:
    env = os.environ.copy()
    parts = [p for p in EXTRA_PATH.split(os.pathsep) if p]
    existing = env.get("PATH", "")
    merged = os.pathsep.join(dict.fromkeys([*parts, *(existing.split(os.pathsep) if existing else [])]))
    env["PATH"] = merged
    return env


def _normalize_url(raw: str) -> str:
    raw = raw.replace("0.0.0.0", "127.0.0.1").replace("[::]", "127.0.0.1")
    return raw.rstrip(".,;:")


def _port_open(url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    if host in {{"0.0.0.0", "::"}}:
        host = "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _browser_cmd(url: str) -> list[str]:
    cmd = list(BROWSER_PREFIX)
    if SUPPORTS_APP_FLAG:
        cmd.append(f"--app={{url}}")
        if WM_CLASS:
            cmd.append(f"--class={{WM_CLASS}}")
    elif BROWSER_KIND == "firefox":
        cmd.extend(["--new-window", url])
    else:
        cmd.append(url)
    return cmd


def _terminate_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=2.0)
    except Exception:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass


def main() -> int:
    env = _prepare_env()
    argv = list(CMD_ARGV)
    if not os.path.isabs(argv[0]):
        found = shutil.which(argv[0], path=env.get("PATH"))
        if found:
            argv[0] = found

    if MODE == "terminal":
        if WORKING_DIR:
            os.chdir(WORKING_DIR)
        os.execvpe(argv[0], argv, env)
        return 1

    state_home = Path(env.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "mkdesktop"
    state_home.mkdir(parents=True, exist_ok=True)
    log_path = state_home / f"{{ENTRY_ID}}.log"

    detected_url = EXPLICIT_URL
    url_event = threading.Event()
    if detected_url:
        url_event.set()

    log_file = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        argv,
        cwd=WORKING_DIR,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )

    def _pump_output() -> None:
        nonlocal detected_url
        assert proc.stdout is not None
        for line in proc.stdout:
            log_file.write(line)
            log_file.flush()
            if not url_event.is_set():
                m = URL_RE.search(line)
                if m:
                    detected_url = _normalize_url(m.group(0))
                    url_event.set()

    reader = threading.Thread(target=_pump_output, daemon=True)
    reader.start()

    def _on_signal(_signum: int, _frame) -> None:
        _terminate_tree(proc)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    browser_proc = None
    browser_started_at = 0.0
    deadline = time.monotonic() + STARTUP_TIMEOUT

    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if url_event.is_set() and detected_url and _port_open(detected_url):
            browser_cmd = _browser_cmd(detected_url)
            browser_started_at = time.monotonic()
            browser_proc = subprocess.Popen(browser_cmd, env=env, start_new_session=True)
            break
        time.sleep(0.25)

    try:
        if browser_proc is not None:
            b_rc = browser_proc.wait()
            elapsed = time.monotonic() - browser_started_at
            # If the browser window stayed open (>2s) and user closed it, shut down the local webapp server.
            # If it exited immediately (<2s), it likely handed off to an existing browser session; keep server alive.
            if elapsed >= 2.0 and b_rc == 0:
                _terminate_tree(proc)
                return 0
        return proc.wait()
    finally:
        reader.join(timeout=0.5)
        log_file.close()


if __name__ == "__main__":
    raise SystemExit(main())
'''
    return script


def write_webapp_launcher(
    *,
    entry_id: str,
    cmd_argv: list[str],
    mode: str,
    browser: BrowserInfo | None,
    scope: str = "user",
    explicit_url: str | None = None,
    working_dir: Path | None = None,
    extra_path_dirs: list[str] | None = None,
    wm_class: str | None = None,
    startup_timeout: float = 25.0,
) -> Path:
    """Write and chmod +x the generated webapp launcher script."""
    l_dir = launchers_dir(scope=scope)
    l_dir.mkdir(parents=True, exist_ok=True)
    script_path = l_dir / f"{slugify_desktop_id(entry_id)}.py"
    content = render_webapp_launcher(
        entry_id=entry_id,
        cmd_argv=cmd_argv,
        mode=mode,
        browser=browser,
        explicit_url=explicit_url,
        working_dir=working_dir,
        extra_path_dirs=extra_path_dirs,
        wm_class=wm_class,
        startup_timeout=startup_timeout,
    )
    script_path.write_text(content, encoding="utf-8")
    script_path.chmod(0o755)
    return script_path
