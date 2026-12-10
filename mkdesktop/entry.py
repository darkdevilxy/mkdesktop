"""Freedesktop.org .desktop entry formatting, escaping, and installation."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .de import (
    DesktopEnvironment,
    applications_dir,
    apply_de_post_install,
    user_desktop_dir,
    user_icons_hicolor_dir,
    validate_desktop_file,
)


@dataclass
class DesktopEntrySpec:
    """Fields for generating an XDG Application .desktop file."""

    name: str
    exec_path: Path
    exec_args: list[str] = field(default_factory=list)
    icon: str | None = None
    comment: str | None = None
    generic_name: str | None = None
    working_dir: Path | None = None
    terminal: bool = False
    categories: list[str] = field(default_factory=lambda: ["Utility"])
    keywords: list[str] = field(default_factory=list)
    mime_types: list[str] = field(default_factory=list)
    startup_notify: bool = True
    startup_wm_class: str | None = None
    only_show_in: list[str] = field(default_factory=list)
    not_show_in: list[str] = field(default_factory=list)
    no_display: bool = False


def escape_desktop_string(value: str) -> str:
    """Escape a string value per the freedesktop.org Desktop Entry Specification."""
    out = (
        value.replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return out


def quote_exec_arg(arg: str) -> str:
    """Quote an Exec argument according to the Desktop Entry Specification."""
    needs_quote = any(ch in arg for ch in (' ', '\t', '\n', '"', "'", '\\', '>', '<', '~', '|', '&', ';', '$', '*', '?', '#', '(', ')', '`'))
    if not needs_quote and arg:
        return arg
    escaped = arg
    for ch in ('\\', '"', '`', '$'):
        escaped = escaped.replace(ch, '\\' + ch)
    return f'"{escaped}"'


def format_exec_line(exec_path: Path, exec_args: Iterable[str] = ()) -> str:
    """Format the Exec= line with proper desktop-entry quoting."""
    parts = [quote_exec_arg(str(exec_path))]
    for arg in exec_args:
        # Preserve desktop field codes like %f, %F, %u, %U unquoted if standalone
        if arg in {"%f", "%F", "%u", "%U", "%i", "%c", "%k"}:
            parts.append(arg)
        else:
            parts.append(quote_exec_arg(arg))
    return " ".join(parts)


def slugify_desktop_id(name: str) -> str:
    """Convert an app name or binary stem into a clean .desktop file stem."""
    slug = name.strip().lower()
    slug = re.sub(r"[^a-z0-9._-]+", "-", slug)
    slug = slug.strip("-.")
    return slug or "application"


def render_desktop_entry(spec: DesktopEntrySpec) -> str:
    """Render a valid freedesktop.org .desktop file string."""
    lines: list[str] = [
        "[Desktop Entry]",
        "Version=1.0",
        "Type=Application",
        f"Name={escape_desktop_string(spec.name)}",
    ]

    if spec.generic_name:
        lines.append(f"GenericName={escape_desktop_string(spec.generic_name)}")
    if spec.comment:
        lines.append(f"Comment={escape_desktop_string(spec.comment)}")

    lines.append(f"Exec={format_exec_line(spec.exec_path, spec.exec_args)}")

    if spec.working_dir:
        lines.append(f"Path={escape_desktop_string(str(spec.working_dir))}")
    if spec.icon:
        lines.append(f"Icon={escape_desktop_string(spec.icon)}")

    lines.append(f"Terminal={'true' if spec.terminal else 'false'}")

    if spec.categories:
        cats = ";".join(c.strip(";") for c in spec.categories if c.strip(";"))
        if cats:
            lines.append(f"Categories={cats};")

    if spec.keywords:
        kws = ";".join(escape_desktop_string(k.strip(";")) for k in spec.keywords if k.strip(";"))
        if kws:
            lines.append(f"Keywords={kws};")

    if spec.mime_types:
        mimes = ";".join(m.strip(";") for m in spec.mime_types if m.strip(";"))
        if mimes:
            lines.append(f"MimeType={mimes};")

    if not spec.terminal:
        lines.append(f"StartupNotify={'true' if spec.startup_notify else 'false'}")
    if spec.startup_wm_class:
        lines.append(f"StartupWMClass={escape_desktop_string(spec.startup_wm_class)}")
    if spec.only_show_in:
        lines.append(f"OnlyShowIn={';'.join(spec.only_show_in)};")
    if spec.not_show_in:
        lines.append(f"NotShowIn={';'.join(spec.not_show_in)};")
    if spec.no_display:
        lines.append("NoDisplay=true")

    lines.append("X-Created-By=mkdesktop")
    return "\n".join(lines) + "\n"


@dataclass
class InstallResult:
    """Result of validating and installing a desktop entry."""

    desktop_file: Path
    content: str
    valid: bool
    validation_messages: list[str]
    installed_icon_path: Path | None = None
    desktop_shortcut_path: Path | None = None
    post_install_actions: list[str] = field(default_factory=list)


def install_local_icon(
    icon_file: Path,
    icon_name: str,
    *,
    scope: str = "user",
    dimensions: tuple[int, int] | None = None,
) -> tuple[str, Path]:
    """Install a project-local icon into the XDG hicolor icon theme and return (theme_icon_name, dest_path)."""
    hicolor = user_icons_hicolor_dir(scope=scope)
    ext = icon_file.suffix.lower()
    if ext == ".svg":
        size_dir = "scalable"
    elif dimensions and dimensions[0] > 0 and dimensions[1] > 0:
        size = max(dimensions)
        # Snap to standard hicolor bucket if close, otherwise exact NxN
        buckets = [16, 22, 24, 32, 36, 48, 64, 72, 96, 128, 192, 256, 512]
        chosen = min(buckets, key=lambda b: abs(b - size)) if abs(min(buckets, key=lambda b: abs(b - size)) - size) <= 8 else size
        size_dir = f"{chosen}x{chosen}"
    else:
        size_dir = "256x256"

    target_dir = hicolor / size_dir / "apps"
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = slugify_desktop_id(icon_name)
    dest = target_dir / f"{safe_name}{ext}"
    shutil.copy2(icon_file, dest)
    return safe_name, dest


def install_desktop_entry(
    spec: DesktopEntrySpec,
    de: DesktopEnvironment,
    *,
    desktop_id: str | None = None,
    scope: str = "user",
    overwrite: bool = False,
    dry_run: bool = False,
    create_desktop_shortcut: bool = False,
    use_xdg_desktop_menu: bool = False,
    source_icon_path: Path | None = None,
    source_icon_dimensions: tuple[int, int] | None = None,
    install_icon_to_theme: bool = True,
) -> InstallResult:
    """Validate and install a .desktop entry for the detected desktop environment."""
    apps_dir = applications_dir(scope=scope)
    entry_id = slugify_desktop_id(desktop_id or spec.name or spec.exec_path.stem)
    if entry_id.endswith(".desktop"):
        entry_id = entry_id[:-8]
    target_file = apps_dir / f"{entry_id}.desktop"

    installed_icon_path: Path | None = None
    effective_spec = DesktopEntrySpec(**vars(spec))

    if source_icon_path and source_icon_path.is_file() and install_icon_to_theme and not dry_run:
        icon_theme_name, installed_icon_path = install_local_icon(
            source_icon_path,
            entry_id,
            scope=scope,
            dimensions=source_icon_dimensions,
        )
        effective_spec.icon = icon_theme_name
    elif source_icon_path and source_icon_path.is_file() and install_icon_to_theme and dry_run:
        effective_spec.icon = entry_id

    content = render_desktop_entry(effective_spec)

    if dry_run:
        with tempfile.NamedTemporaryFile("w", suffix=".desktop", delete=False, encoding="utf-8") as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        try:
            valid, val_msgs = validate_desktop_file(tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        return InstallResult(
            desktop_file=target_file,
            content=content,
            valid=valid,
            validation_messages=val_msgs,
            installed_icon_path=(
                user_icons_hicolor_dir(scope=scope) / "scalable" / "apps" / f"{entry_id}{source_icon_path.suffix.lower()}"
                if (source_icon_path and install_icon_to_theme)
                else None
            ),
            desktop_shortcut_path=(user_desktop_dir() / f"{entry_id}.desktop" if create_desktop_shortcut else None),
            post_install_actions=["Dry run: no files written"],
        )

    if target_file.exists() and not overwrite:
        raise FileExistsError(f"Desktop entry already exists: {target_file} (use --overwrite to replace)")

    apps_dir.mkdir(parents=True, exist_ok=True)
    target_file.write_text(content, encoding="utf-8")
    target_file.chmod(0o644)

    valid, val_msgs = validate_desktop_file(target_file)

    shortcut_path: Path | None = None
    if create_desktop_shortcut:
        d_dir = user_desktop_dir()
        d_dir.mkdir(parents=True, exist_ok=True)
        shortcut_path = d_dir / f"{entry_id}.desktop"
        if shortcut_path.exists() and not overwrite:
            raise FileExistsError(f"Desktop shortcut already exists: {shortcut_path} (use --overwrite to replace)")
        shortcut_path.write_text(content, encoding="utf-8")

    hicolor_dir = user_icons_hicolor_dir(scope=scope) if installed_icon_path else None
    post_actions = apply_de_post_install(
        de,
        target_file,
        apps_dir,
        hicolor_dir=hicolor_dir,
        desktop_shortcut=shortcut_path,
        use_xdg_desktop_menu=use_xdg_desktop_menu,
    )

    return InstallResult(
        desktop_file=target_file,
        content=content,
        valid=valid,
        validation_messages=val_msgs,
        installed_icon_path=installed_icon_path,
        desktop_shortcut_path=shortcut_path,
        post_install_actions=post_actions,
    )


def remove_desktop_entry(desktop_id: str, *, scope: str = "user") -> list[Path]:
    """Remove an installed desktop entry, desktop shortcut, and any webapp launcher."""
    entry_id = slugify_desktop_id(desktop_id)
    if entry_id.endswith(".desktop"):
        entry_id = entry_id[:-8]
    xdg_data_home = os.environ.get("XDG_DATA_HOME", "").strip()
    data_base = (
        Path("/usr/local/share")
        if scope == "system"
        else (Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share")
    )
    removed: list[Path] = []
    for candidate in (
        applications_dir(scope=scope) / f"{entry_id}.desktop",
        user_desktop_dir() / f"{entry_id}.desktop",
        data_base / "mkdesktop" / "launchers" / f"{entry_id}.py",
    ):
        if candidate.exists() or candidate.is_symlink():
            candidate.unlink()
            removed.append(candidate)
    return removed
