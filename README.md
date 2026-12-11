# mkdesktop

A lightweight, zero-dependency Python CLI tool for creating Linux `.desktop` entries tailored to the active desktop environment, user-built binaries, runtime window/process names, and crawled/system icons.

## Features

1. **Desktop Environment Detection & Integration**
   - Detects GNOME, KDE Plasma, XFCE, Cinnamon, MATE, Budgie, LXQt, LXDE, COSMIC, Pantheon, Unity, Hyprland, Sway, and i3 (plus Wayland vs X11 session type and active icon theme).
   - Implements DE-appropriate post-install handling: `desktop-file-validate`, `update-desktop-database`, KDE `kbuildsycoca6`/`kbuildsycoca5`, `gtk-update-icon-cache`, and `gio set ... metadata::trusted true` + executable permissions for desktop shortcuts.
2. **User Binary & Project Root Support**
   - Resolves relative paths, symlinks, or `PATH` commands and locates the binary's project/bundle root (stepping out of `target/release`, `build/`, `dist/`, `bin/`, etc.).
   - Auto-detects `StartupWMClass` and whether a binary is GUI or terminal-based.
3. **Root-Crawl + System Icon Discovery & Runtime Name Guessing**
   - Recursively crawls from the binary's root folder for `.svg`, `.png`, `.ico`, `.xpm`, and `.webp` icons while scanning system XDG icon themes (`~/.local/share/icons`, `/usr/share/icons`, `/usr/share/pixmaps`).
   - Inspects running instances (`/proc/<pid>/comm`, X11 `WM_CLASS`, Wayland `app_id`) or safely runs a short-lived `--probe` to capture the name exposed by the binary as it runs, then scores and selects the best icon match.
4. **Dedicated WebApp Windows With Existing Browser Profiles**
   - Opens each URL/command webapp in its **own window**: Chromium-family browsers use `--app=URL` app windows, while Firefox/GNOME Web use `--new-window`.
   - Prefers the session's default browser so the webapp reuses the existing profile (cookies, sign-ins, extensions, passwords) instead of a throwaway one.
   - Detects native, Flatpak (Chrome, Chromium, Brave, Edge, Vivaldi, Opera, Ungoogled Chromium, Firefox), and Snap browsers, and can target a specific existing profile with `--browser-profile`.
5. **Predictable Local Server Lifecycle**
   - `--port` pins a command-launched webapp to a designated local port, passes it to the command (`--port`, `{port}`, or `PORT`), and reclaims that port from a stale instance before starting.
   - Closing the webapp window (or stopping the launcher with SIGTERM/SIGINT) terminates the whole server process group, freeing the port for the next launch.

## Installation

Install with one command (no `sudo`, creates an isolated virtual environment):

```bash
curl -fsSL https://raw.githubusercontent.com/darkdevilxy/mkdesktop/main/install.sh | sh
```

The installer places the package in `~/.local/share/mkdesktop` and links the
`mkdesktop` command into `~/.local/bin`. It uses Python 3.10+ and installs no
runtime dependencies.

Pin a specific branch, tag, or commit:

```bash
curl -fsSL https://raw.githubusercontent.com/darkdevilxy/mkdesktop/main/install.sh \
  | MKDESKTOP_REF=v0.1.0 sh
```

Supported installer variables:

| Variable            | Default                                  | Purpose                                      |
| ------------------- | ---------------------------------------- | -------------------------------------------- |
| `MKDESKTOP_REF`     | `main`                                   | Branch, tag, or commit to install            |
| `MKDESKTOP_REPO`    | `darkdevilxy/mkdesktop`                  | GitHub repository                            |
| `MKDESKTOP_PREFIX`  | `${XDG_DATA_HOME:-~/.local/share}/mkdesktop` | Installation directory                   |
| `MKDESKTOP_BIN_DIR` | `~/.local/bin`                           | Where to create the `mkdesktop` symlink      |
| `MKDESKTOP_PYTHON`  | `python3`                                | Python interpreter to use                    |
| `MKDESKTOP_SOURCE`  | unset                                    | Install from a local directory/tarball/URL   |

Uninstall:

```bash
rm -rf ~/.local/share/mkdesktop ~/.local/bin/mkdesktop
```

You can also install from a checkout:

```bash
pip install --user -e .
```

Or run directly without installing:

```bash
python3 -m mkdesktop.cli --help
```


## Quick Usage

```bash
# Detect current DE and available integration tools
mkdesktop env

# Inspect a user binary, probe its runtime identity, and rank matching icons
mkdesktop inspect ./target/release/my-app --probe

# Create a .desktop entry automatically (with runtime probing)
mkdesktop create ./target/release/my-app --probe

# Shorthand (defaults to `create`), dry-run preview
mkdesktop ./dist/my-app --dry-run

# Interactive mode with desktop shortcut
mkdesktop create ./build/my-app --interactive --desktop-shortcut

# Create a .desktop entry for a command-launched webapp (e.g. DeepSeek Harness)
mkdesktop webapp "npx @deepseek-ai/dsh web" --name "DeepSeek Harness"

# Or shorthand directly without typing `webapp`
mkdesktop "npx @deepseek-ai/dsh web" --dry-run

# Create a .desktop entry for a URL webapp (its own app window with Chromium, or a new window otherwise)
mkdesktop webapp https://chat.deepseek.com --name "DeepSeek" --fetch-icon

# Open the webapp window with an existing browser profile (keeps cookies/sign-ins)
mkdesktop webapp "npx @deepseek-ai/dsh web" --browser firefox --browser-profile default-release

# Pin the local webapp server to a designated port (reclaimed on start, freed on exit)
mkdesktop webapp "npx @deepseek-ai/dsh web" --name "DeepSeek Harness" --port 4317

# Run a command-launched webapp inside a terminal window instead
mkdesktop webapp "npx @deepseek-ai/dsh web" --mode terminal

# Remove a created entry (and any generated webapp launcher)
mkdesktop remove my-app
```

## WebApp Windows & Browser Profiles

`mkdesktop webapp` always tries to give each webapp its **own window** while reusing the
browser configuration that already exists on the system:

- **Chromium-family browsers** (Chrome, Chromium, Brave, Edge, Vivaldi, Opera, Ungoogled
  Chromium; native, Flatpak, or Snap) use `--app=URL`, producing a dedicated app window.
- **Firefox and GNOME Web** use `--new-window URL`, producing a dedicated browser window.
- The session's **default browser is preferred** so existing cookies, logins, extensions, and
  passwords are available. No temporary, private, or isolated profile is created.
- Use `--browser chrome|chromium|brave|edge|firefox|ungoogled|<flatpak-app-id>|<path>` to
  force a specific browser, and `--browser-profile <name-or-dir>` to pick one of its existing
  profiles (for example a Firefox profile name or a Chromium profile directory). Omitting it
  uses the default profile.

If only `xdg-open` is available, the page opens in the existing browser window/tab; install a
Chromium-family browser or Firefox to get dedicated webapp windows.

For command-launched webapps, the launcher discovers the URL from the command's output and
opens it itself. Disable the app's own browser auto-open (for example `dsh web --no-open`)
so it cannot add an extra tab to an existing window.

## WebApp Server Lifecycle & Designated Ports

Command-launched webapps run through a small generated launcher that owns the server process
group. This keeps the local server and its port in sync with the visible webapp window:

- **Designated port:** pass `--port 4317` to start the command on that fixed port. The launcher
  sets `PORT=4317`, replaces an existing `--port`/`--port=...` argument (or a `{port}` token),
  and otherwise appends `--port 4317`. If the command ignores the flag and prints a different
  URL, mkdesktop logs a warning but still tracks the port the server actually chose.
- **Clean startup:** before launching, the launcher stops any previous instance of the same
  webapp and waits for the designated port to become free. A stale listener that clearly belongs
  to this webapp is terminated; if an unrelated process still holds the port, startup is refused
  instead of silently sharing it.
- **Clean exit:** closing the webapp window (including browsers that hand the URL off to an
  already-running browser process) stops the entire server process group with SIGTERM, escalating
  to SIGKILL if needed. SIGTERM/SIGINT sent to the launcher does the same. The port is therefore
  free for the next launch.
