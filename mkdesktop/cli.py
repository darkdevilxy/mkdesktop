"""Command-line interface for mkdesktop."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .de import (
    DesktopEnvironment,
    applications_dir,
    detect_desktop_environment,
    user_desktop_dir,
)
from .entry import (
    DesktopEntrySpec,
    install_desktop_entry,
    remove_desktop_entry,
    slugify_desktop_id,
)
from .icons import (
    IconCandidate,
    IconMatch,
    crawl_root_icons,
    discover_system_icons,
    guess_icons,
    read_png_dimensions,
)
from .runtime import BinaryInspection, inspect_binary

_KNOWN_SUBCOMMANDS = {"create", "inspect", "env", "remove"}


def _split_list_arg(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.replace(",", ";").split(";") if part.strip()]


def _collect_icons(
    inspection: BinaryInspection,
    de: DesktopEnvironment,
    *,
    crawl_root: bool = True,
    scan_system: bool = True,
) -> tuple[list[IconCandidate], list[IconMatch]]:
    icons: list[IconCandidate] = []
    if crawl_root and inspection.root_dir:
        icons.extend(crawl_root_icons(inspection.root_dir))
    if scan_system:
        icons.extend(discover_system_icons(active_theme=de.icon_theme))
    matches = guess_icons(
        inspection.candidate_names(),
        icons,
        active_theme=de.icon_theme,
        limit=10,
    )
    return icons, matches


def _print_inspection(inspection: BinaryInspection, de: DesktopEnvironment, matches: list[IconMatch]) -> None:
    print(f"Desktop Environment : {de.family} ({de.session_type})")
    if de.icon_theme:
        print(f"Active Icon Theme   : {de.icon_theme}")
    print(f"Entry Method        : {de.method_description}")
    print(f"Binary              : {inspection.exec_path}")
    if inspection.real_path != inspection.exec_path:
        print(f"Resolved Target     : {inspection.real_path}")
    print(f"Executable          : {'yes' if inspection.is_executable else 'no'}")
    print(f"Crawl Root          : {inspection.root_dir or '(none — system binary path)'}")
    if inspection.wm_classes or inspection.app_ids:
        print(f"Runtime WM/App IDs  : {', '.join([*inspection.app_ids, *inspection.wm_classes])}")
    if inspection.runtime_comms:
        print(f"Runtime Process Name: {', '.join(inspection.runtime_comms)}")
    if inspection.window_titles:
        print(f"Window Title(s)     : {', '.join(inspection.window_titles)}")
    if inspection.cli_banner:
        print(f"CLI Output          : {inspection.cli_banner}")
    for note in inspection.probe_notes:
        print(f"Note                : {note}")

    print("\nCandidate Names (priority order):")
    for cand in inspection.candidate_names():
        print(f"  - {cand.value} [{cand.source}, weight={cand.weight:.2f}]")

    print("\nTop Icon Matches:")
    if not matches:
        print("  (no matching icons found)")
    else:
        for idx, m in enumerate(matches, start=1):
            dims = f" {m.icon.dimensions[0]}x{m.icon.dimensions[1]}" if m.icon.dimensions else ""
            origin_tag = "root" if m.icon.origin == "root" else f"system:{m.icon.theme or 'default'}"
            print(f"  {idx}. [{m.score:6.2f}] {m.icon.path} ({origin_tag}{dims}) — {m.reason}")


def _prompt_choice(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        return default
    return answer if answer else default


def _handle_env(args: argparse.Namespace) -> int:
    de = detect_desktop_environment()
    payload = {
        "family": de.family,
        "session_type": de.session_type,
        "raw_current_desktop": de.raw_current_desktop,
        "session_desktop": de.session_desktop,
        "desktop_session": de.desktop_session,
        "icon_theme": de.icon_theme,
        "method": de.method_description,
        "user_applications_dir": str(applications_dir("user")),
        "system_applications_dir": str(applications_dir("system")),
        "desktop_dir": str(user_desktop_dir()),
        "tools": {k: v for k, v in de.tools.items() if v is not None},
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    print(f"Desktop Environment : {de.family} ({de.session_type})")
    print(f"XDG_CURRENT_DESKTOP : {de.raw_current_desktop or '(unset)'}")
    print(f"Active Icon Theme   : {de.icon_theme or '(unknown)'}")
    print(f"Integration Method  : {de.method_description}")
    print(f"User Entries Dir    : {payload['user_applications_dir']}")
    print(f"Desktop Shortcut Dir: {payload['desktop_dir']}")
    tools = ", ".join(sorted(payload["tools"].keys())) or "(none)"
    print(f"Detected DE Tools   : {tools}")
    return 0


def _handle_inspect(args: argparse.Namespace) -> int:
    de = detect_desktop_environment()
    root_override = Path(args.root) if args.root else None
    inspection = inspect_binary(
        args.binary,
        root_override=root_override,
        probe=args.probe,
        probe_timeout=args.probe_timeout,
    )
    _, matches = _collect_icons(
        inspection,
        de,
        crawl_root=not args.no_root_crawl,
        scan_system=not args.no_system_icons,
    )

    if args.json:
        payload = {
            "desktop_environment": {
                "family": de.family,
                "session_type": de.session_type,
                "icon_theme": de.icon_theme,
                "method": de.method_description,
            },
            "binary": {
                "exec_path": str(inspection.exec_path),
                "real_path": str(inspection.real_path),
                "is_executable": inspection.is_executable,
                "root_dir": str(inspection.root_dir) if inspection.root_dir else None,
                "running_pids": inspection.running_pids,
                "runtime_comms": inspection.runtime_comms,
                "wm_classes": inspection.wm_classes,
                "app_ids": inspection.app_ids,
                "window_titles": inspection.window_titles,
                "is_gui_likely": inspection.is_gui_likely,
                "candidates": [vars(c) for c in inspection.candidate_names()],
            },
            "icon_matches": [
                {
                    "path": str(m.icon.path),
                    "origin": m.icon.origin,
                    "theme": m.icon.theme,
                    "dimensions": m.icon.dimensions,
                    "score": m.score,
                    "reason": m.reason,
                }
                for m in matches
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    _print_inspection(inspection, de, matches)
    return 0


def _handle_create(args: argparse.Namespace) -> int:
    de = detect_desktop_environment()
    root_override = Path(args.root) if args.root else None

    do_probe = args.probe
    if args.interactive and not do_probe:
        ans = _prompt_choice("Probe binary briefly at runtime to detect its live name/WMClass? (y/N)", "n")
        do_probe = ans.lower() in {"y", "yes"}

    inspection = inspect_binary(
        args.binary,
        root_override=root_override,
        probe=do_probe,
        probe_timeout=args.probe_timeout,
    )

    if not inspection.is_executable:
        print(
            f"Warning: '{inspection.exec_path}' is not marked executable (+x).",
            file=sys.stderr,
        )

    matches: list[IconMatch] = []
    if not args.icon:
        _, matches = _collect_icons(
            inspection,
            de,
            crawl_root=not args.no_root_crawl,
            scan_system=not args.no_system_icons,
        )

    name = args.name or inspection.suggested_display_name()
    if args.interactive and not args.name:
        name = _prompt_choice("Application Name", name)

    chosen_icon_value: str | None = args.icon
    source_icon_path: Path | None = None
    source_icon_dims: tuple[int, int] | None = None

    if chosen_icon_value:
        p = Path(chosen_icon_value).expanduser()
        if p.is_file():
            source_icon_path = p.resolve()
            chosen_icon_value = str(source_icon_path)
            if source_icon_path.suffix.lower() == ".png":
                source_icon_dims = read_png_dimensions(source_icon_path)
    elif matches:
        selected_match = matches[0]
        if args.interactive:
            print("\nDiscovered Icon Candidates:")
            for idx, m in enumerate(matches[:5], start=1):
                print(f"  {idx}. {m.icon.path} [score={m.score:.1f}, {m.reason}]")
            raw_pick = _prompt_choice("Pick icon number, enter path/name, or 'none'", "1")
            if raw_pick.lower() == "none":
                selected_match = None  # type: ignore[assignment]
            elif raw_pick.isdigit() and 1 <= int(raw_pick) <= min(5, len(matches)):
                selected_match = matches[int(raw_pick) - 1]
            elif raw_pick != "1":
                selected_match = None  # type: ignore[assignment]
                p = Path(raw_pick).expanduser()
                if p.is_file():
                    source_icon_path = p.resolve()
                    chosen_icon_value = str(source_icon_path)
                else:
                    chosen_icon_value = raw_pick

        if selected_match is not None and chosen_icon_value is None:
            if selected_match.icon.origin == "root":
                source_icon_path = selected_match.icon.path
                source_icon_dims = selected_match.icon.dimensions
                chosen_icon_value = str(source_icon_path)
            else:
                # For system-theme icons in standard themes, theme icon stem works cleanly;
                # if outside standard theme dirs or custom path, use stem if in hicolor/active theme.
                if selected_match.icon.theme and selected_match.icon.theme not in {"pixmaps"}:
                    chosen_icon_value = selected_match.icon.stem
                else:
                    chosen_icon_value = str(selected_match.icon.path)

    if args.terminal is not None:
        terminal = args.terminal
    elif inspection.wm_classes or inspection.app_ids:
        terminal = False
    elif inspection.is_gui_likely is False:
        terminal = True
    else:
        terminal = False

    if args.interactive and args.terminal is None:
        t_ans = _prompt_choice("Run in Terminal? (y/N)" if not terminal else "Run in Terminal? (Y/n)", "y" if terminal else "n")
        terminal = t_ans.lower() in {"y", "yes"}

    comment = args.comment
    if not comment and inspection.cli_banner:
        comment = inspection.cli_banner

    categories = _split_list_arg(args.categories) or ["Utility"]
    keywords = _split_list_arg(args.keywords)
    mime_types = _split_list_arg(args.mime_types)
    exec_args = args.exec_args.split() if args.exec_args else []
    working_dir = Path(args.working_dir).expanduser().resolve() if args.working_dir else None
    wm_class = args.wm_class or inspection.suggested_wm_class()

    spec = DesktopEntrySpec(
        name=name,
        exec_path=inspection.exec_path,
        exec_args=exec_args,
        icon=chosen_icon_value,
        comment=comment,
        generic_name=args.generic_name,
        working_dir=working_dir,
        terminal=terminal,
        categories=categories,
        keywords=keywords,
        mime_types=mime_types,
        startup_notify=not terminal,
        startup_wm_class=wm_class,
        only_show_in=_split_list_arg(args.only_show_in),
        not_show_in=_split_list_arg(args.not_show_in),
        no_display=args.no_display,
    )

    install_to_theme = (not args.no_icon_install) and (source_icon_path is not None)
    result = install_desktop_entry(
        spec,
        de,
        desktop_id=args.id or slugify_desktop_id(inspection.exec_path.stem),
        scope=args.scope,
        overwrite=args.overwrite,
        dry_run=args.dry_run,
        create_desktop_shortcut=args.desktop_shortcut,
        use_xdg_desktop_menu=args.xdg_menu,
        source_icon_path=source_icon_path,
        source_icon_dimensions=source_icon_dims,
        install_icon_to_theme=install_to_theme,
    )

    print(f"Detected DE      : {de.family} ({de.session_type})")
    print(f"Desktop Entry    : {result.desktop_file}")
    if result.installed_icon_path:
        print(f"Installed Icon   : {result.installed_icon_path}")
    elif chosen_icon_value:
        print(f"Icon             : {chosen_icon_value}")
    else:
        print("Icon             : (none matched)")
    if result.desktop_shortcut_path:
        print(f"Desktop Shortcut : {result.desktop_shortcut_path}")
    print(f"Validation       : {'passed' if result.valid else 'FAILED'}")
    for msg in result.validation_messages:
        print(f"  {msg}")
    for act in result.post_install_actions:
        print(f"Action           : {act}")

    if args.dry_run or args.verbose:
        print("\n--- Generated .desktop ---")
        print(result.content, end="")

    return 0 if result.valid else 1


def _handle_remove(args: argparse.Namespace) -> int:
    removed = remove_desktop_entry(args.desktop_id, scope=args.scope)
    if not removed:
        print(f"No matching desktop entry found for '{args.desktop_id}' in {args.scope} scope.")
        return 1
    for path in removed:
        print(f"Removed: {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mkdesktop",
        description="Create Linux XDG .desktop entries with DE detection, runtime probing, and icon lookup.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # create
    p_create = sub.add_parser("create", help="Create and install a .desktop entry for a binary")
    p_create.add_argument("binary", help="Path to user binary or executable name in PATH")
    p_create.add_argument("--name", help="Display Name= in the desktop entry")
    p_create.add_argument("--id", help="Desktop file ID/basename (without .desktop)")
    p_create.add_argument("--comment", help="Short Comment= description")
    p_create.add_argument("--generic-name", help="GenericName= (e.g. 'Text Editor')")
    p_create.add_argument("--icon", help="Explicit icon name or path (skips auto-guessing)")
    p_create.add_argument("--root", help="Override root folder from which to crawl for icons")
    p_create.add_argument("--no-root-crawl", action="store_true", help="Disable crawling binary root folder for icons")
    p_create.add_argument("--no-system-icons", action="store_true", help="Disable scanning system XDG icon themes")
    p_create.add_argument("--no-icon-install", action="store_true", help="Reference local icon by absolute path instead of installing into hicolor")
    p_create.add_argument("--probe", action="store_true", help="Briefly run binary to detect runtime process name / WM_CLASS / app_id")
    p_create.add_argument("--probe-timeout", type=float, default=2.0, help="Timeout in seconds for --probe (default: 2.0)")
    term_group = p_create.add_mutually_exclusive_group()
    term_group.add_argument("--terminal", dest="terminal", action="store_true", default=None, help="Set Terminal=true")
    term_group.add_argument("--no-terminal", dest="terminal", action="store_false", help="Set Terminal=false")
    p_create.add_argument("--exec-args", help="Extra arguments for Exec= (e.g. '%%F')")
    p_create.add_argument("--working-dir", help="Set Path= working directory")
    p_create.add_argument("--categories", default="Utility", help="Semicolon/comma-separated XDG Categories (default: Utility)")
    p_create.add_argument("--keywords", help="Semicolon/comma-separated Keywords")
    p_create.add_argument("--mime-types", help="Semicolon/comma-separated MimeTypes")
    p_create.add_argument("--wm-class", help="Explicit StartupWMClass value")
    p_create.add_argument("--only-show-in", help="Semicolon/comma-separated OnlyShowIn DEs")
    p_create.add_argument("--not-show-in", help="Semicolon/comma-separated NotShowIn DEs")
    p_create.add_argument("--no-display", action="store_true", help="Set NoDisplay=true")
    p_create.add_argument("--scope", choices=("user", "system"), default="user", help="Install for current user or system-wide (default: user)")
    p_create.add_argument("--desktop-shortcut", action="store_true", help="Also create a trusted launcher on ~/Desktop")
    p_create.add_argument("--xdg-menu", action="store_true", help="Also register via xdg-desktop-menu install --novendor")
    p_create.add_argument("-i", "--interactive", action="store_true", help="Interactively review/pick icon and fields")
    p_create.add_argument("-f", "--overwrite", action="store_true", help="Overwrite an existing .desktop file")
    p_create.add_argument("--dry-run", action="store_true", help="Print generated .desktop entry without writing files")
    p_create.add_argument("-v", "--verbose", action="store_true", help="Print full generated .desktop content")
    p_create.set_defaults(func=_handle_create)

    # inspect
    p_inspect = sub.add_parser("inspect", help="Inspect binary, runtime identity, and top icon guesses")
    p_inspect.add_argument("binary", help="Path to user binary or executable name in PATH")
    p_inspect.add_argument("--root", help="Override root folder for icon crawling")
    p_inspect.add_argument("--no-root-crawl", action="store_true", help="Disable crawling binary root folder")
    p_inspect.add_argument("--no-system-icons", action="store_true", help="Disable scanning system icon themes")
    p_inspect.add_argument("--probe", action="store_true", help="Briefly run binary to inspect runtime identity")
    p_inspect.add_argument("--probe-timeout", type=float, default=2.0, help="Timeout in seconds for --probe (default: 2.0)")
    p_inspect.add_argument("--json", action="store_true", help="Output inspection result as JSON")
    p_inspect.set_defaults(func=_handle_inspect)

    # env
    p_env = sub.add_parser("env", help="Show detected desktop environment and integration strategy")
    p_env.add_argument("--json", action="store_true", help="Output environment info as JSON")
    p_env.set_defaults(func=_handle_env)

    # remove
    p_remove = sub.add_parser("remove", help="Remove an installed .desktop entry")
    p_remove.add_argument("desktop_id", help="Desktop entry ID or name")
    p_remove.add_argument("--scope", choices=("user", "system"), default="user", help="Scope to remove from (default: user)")
    p_remove.set_defaults(func=_handle_remove)

    return parser


def _normalize_argv(argv: Sequence[str]) -> list[str]:
    args = list(argv)
    if args and not args[0].startswith("-") and args[0] not in _KNOWN_SUBCOMMANDS:
        return ["create", *args]
    return args


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    norm = _normalize_argv(sys.argv[1:] if argv is None else argv)
    parsed = parser.parse_args(norm)
    try:
        return parsed.func(parsed)
    except (FileNotFoundError, FileExistsError, IsADirectoryError, NotADirectoryError, PermissionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
