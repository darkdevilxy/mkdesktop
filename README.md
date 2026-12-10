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

## Installation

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

# Create a .desktop entry for a URL webapp (opens in Chrome/Chromium --app mode or default browser)
mkdesktop webapp https://chat.deepseek.com --name "DeepSeek" --fetch-icon

# Run a command-launched webapp inside a terminal window instead
mkdesktop webapp "npx @deepseek-ai/dsh web" --mode terminal

# Remove a created entry (and any generated webapp launcher)
mkdesktop remove my-app
```
