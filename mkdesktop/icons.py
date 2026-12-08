"""Icon discovery (root folder crawl + system icon lookup) and runtime-name guessing."""

from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from .runtime import CandidateName

ICON_EXTENSIONS = {".svg", ".png", ".ico", ".xpm", ".webp"}

_SKIP_CRAWL_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".cargo",
    "deps",
    "incremental",
}

_ASSET_DIR_HINTS = {"icon", "icons", "asset", "assets", "resource", "resources", "res", "image", "images", "pixmaps", "data", "share"}


@dataclass(frozen=True)
class IconCandidate:
    """An icon discovered in the binary's root folder or system icon themes."""

    path: Path
    stem: str
    ext: str
    origin: str  # "root" or "system"
    theme: str | None = None
    dimensions: tuple[int, int] | None = None  # None for SVG or unknown


@dataclass(frozen=True)
class IconMatch:
    """A scored icon guess explaining why it matched."""

    icon: IconCandidate
    score: float
    matched_candidate: str
    matched_source: str
    reason: str


def read_png_dimensions(path: Path) -> tuple[int, int] | None:
    """Read (width, height) from a PNG IHDR chunk without external libraries."""
    try:
        with path.open("rb") as fh:
            header = fh.read(24)
        if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
            return None
        width, height = struct.unpack(">II", header[16:24])
        if width > 0 and height > 0:
            return (width, height)
    except OSError:
        pass
    return None


def _extract_size_from_path(path: Path) -> tuple[int, int] | None:
    for part in path.parts:
        m = re.fullmatch(r"(\d{2,4})x(\d{2,4})(?:@\d+)?", part)
        if m:
            return (int(m.group(1)), int(m.group(2)))
    return None


def crawl_root_icons(
    root_dir: Path | None,
    *,
    max_depth: int = 6,
    max_files: int = 8000,
) -> list[IconCandidate]:
    """Recursively crawl from the binary's root folder to find local icon files."""
    if not root_dir or not root_dir.is_dir():
        return []

    found: list[IconCandidate] = []
    visited_dirs = 0
    seen_files = 0
    root_depth = len(root_dir.parts)

    def _walk(current: Path) -> None:
        nonlocal visited_dirs, seen_files
        if seen_files >= max_files:
            return
        if len(current.parts) - root_depth > max_depth:
            return
        visited_dirs += 1
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            return

        subdirs: list[Path] = []
        for entry in entries:
            if seen_files >= max_files:
                break
            seen_files += 1
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in _SKIP_CRAWL_DIRS and not entry.name.startswith(".git"):
                        subdirs.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=True):
                    p = Path(entry.path)
                    ext = p.suffix.lower()
                    if ext in ICON_EXTENSIONS:
                        dims = read_png_dimensions(p) if ext == ".png" else _extract_size_from_path(p)
                        found.append(
                            IconCandidate(
                                path=p,
                                stem=p.stem,
                                ext=ext,
                                origin="root",
                                theme=None,
                                dimensions=dims,
                            )
                        )
            except OSError:
                continue

        # Visit asset-like subdirectories first so we find icons early
        subdirs.sort(key=lambda d: (0 if d.name.lower() in _ASSET_DIR_HINTS else 1, d.name.lower()))
        for sd in subdirs:
            if seen_files >= max_files:
                break
            _walk(sd)

    _walk(root_dir)
    return found


def system_icon_dirs(env: Mapping[str, str] | None = None) -> tuple[list[Path], list[Path]]:
    """Return (theme_base_dirs, pixmap_dirs) following XDG icon search paths."""
    env = env if env is not None else os.environ
    theme_bases: list[Path] = []
    pixmap_dirs: list[Path] = []

    xdg_data_home = env.get("XDG_DATA_HOME", "").strip()
    data_home = Path(xdg_data_home).expanduser() if xdg_data_home else Path.home() / ".local" / "share"

    xdg_data_dirs = env.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").strip()
    data_dirs = [Path(p) for p in xdg_data_dirs.split(":") if p.strip()]

    raw_icon_bases = [
        Path.home() / ".icons",
        data_home / "icons",
        *[d / "icons" for d in data_dirs],
    ]
    seen: set[Path] = set()
    for base in raw_icon_bases:
        if base not in seen and base.is_dir():
            seen.add(base)
            theme_bases.append(base)

    for d in (data_home / "pixmaps", *[dd / "pixmaps" for dd in data_dirs], Path("/usr/share/pixmaps")):
        if d not in seen and d.is_dir():
            seen.add(d)
            pixmap_dirs.append(d)

    return theme_bases, pixmap_dirs


def discover_system_icons(
    *,
    active_theme: str | None = None,
    env: Mapping[str, str] | None = None,
    max_icons: int = 25000,
) -> list[IconCandidate]:
    """Scan XDG icon themes (prioritizing active theme & hicolor apps) and pixmaps."""
    theme_bases, pixmap_dirs = system_icon_dirs(env=env)
    found: list[IconCandidate] = []
    seen_paths: set[Path] = set()

    def _add_file(p: Path, theme: str | None) -> None:
        if len(found) >= max_icons:
            return
        ext = p.suffix.lower()
        if ext not in ICON_EXTENSIONS or p in seen_paths:
            return
        seen_paths.add(p)
        dims = _extract_size_from_path(p)
        if dims is None and ext == ".png":
            dims = read_png_dimensions(p)
        found.append(
            IconCandidate(
                path=p,
                stem=p.stem,
                ext=ext,
                origin="system",
                theme=theme,
                dimensions=dims,
            )
        )

    def _scan_theme_dir(theme_dir: Path, theme_name: str) -> None:
        # Walk <theme>/<size>/<context>/ or <theme>/<context>/<size>/ focusing on apps/scalable
        try:
            with os.scandir(theme_dir) as level1:
                for e1 in level1:
                    if len(found) >= max_icons:
                        return
                    if not e1.is_dir(follow_symlinks=True):
                        continue
                    p1 = Path(e1.path)
                    try:
                        with os.scandir(p1) as level2:
                            for e2 in level2:
                                if len(found) >= max_icons:
                                    return
                                if e2.is_file(follow_symlinks=True):
                                    _add_file(Path(e2.path), theme_name)
                                elif e2.is_dir(follow_symlinks=True):
                                    # Prioritize apps/ or size dirs under apps/
                                    if e2.name in {"apps", "scalable", "categories"} or e1.name in {"apps", "scalable"}:
                                        try:
                                            with os.scandir(e2.path) as level3:
                                                for e3 in level3:
                                                    if e3.is_file(follow_symlinks=True):
                                                        _add_file(Path(e3.path), theme_name)
                                        except OSError:
                                            pass
                    except OSError:
                        continue
        except OSError:
            pass

    # Build ordered list of (theme_dir, theme_name) so active_theme and hicolor come first
    theme_dirs: list[tuple[int, str, Path]] = []
    for base in theme_bases:
        try:
            with os.scandir(base) as it:
                for entry in it:
                    if not entry.is_dir(follow_symlinks=True):
                        continue
                    tname = entry.name
                    if active_theme and tname.lower() == active_theme.lower():
                        prio = 0
                    elif tname == "hicolor":
                        prio = 1
                    else:
                        prio = 2
                    theme_dirs.append((prio, tname, Path(entry.path)))
        except OSError:
            continue

    theme_dirs.sort(key=lambda item: (item[0], item[1].lower()))
    for _, tname, tpath in theme_dirs:
        if len(found) >= max_icons:
            break
        _scan_theme_dir(tpath, tname)

    for pdir in pixmap_dirs:
        if len(found) >= max_icons:
            break
        try:
            with os.scandir(pdir) as it:
                for entry in it:
                    if entry.is_file(follow_symlinks=True):
                        _add_file(Path(entry.path), "pixmaps")
        except OSError:
            continue

    return found


def _normalize_token_string(value: str) -> str:
    s = value.strip().lower()
    # Strip trailing version tags like -1.0, _v2, .app
    s = re.sub(r"[-_.]v?\d+(?:\.\d+)*$", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def _tokenize(value: str) -> list[str]:
    # Split camelCase, dots, hyphens, underscores, spaces
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
    parts = [p.lower() for p in re.split(r"[^a-zA-Z0-9]+", spaced) if p]
    return parts


def _candidate_variants(name: str) -> list[str]:
    variants = [name]
    if "." in name:
        # Reverse-DNS e.g. org.example.MyApp -> MyApp
        leaf = name.rsplit(".", 1)[-1]
        if leaf and leaf not in variants:
            variants.append(leaf)
    return variants


def _score_pair(
    icon: IconCandidate,
    candidate: CandidateName,
    *,
    active_theme: str | None = None,
) -> tuple[float, str] | None:
    icon_stem_lower = icon.stem.lower()
    icon_norm = _normalize_token_string(icon.stem)
    icon_tokens = set(_tokenize(icon.stem))

    best_base = 0.0
    reason = ""

    for variant in _candidate_variants(candidate.value):
        cand_lower = variant.lower()
        cand_norm = _normalize_token_string(variant)
        cand_tokens = set(_tokenize(variant))

        if not cand_norm or not icon_norm:
            continue

        if icon_stem_lower == cand_lower:
            score, why = 100.0, f"exact match '{variant}'"
        elif icon_norm == cand_norm:
            score, why = 90.0, f"normalized match '{variant}'"
        elif icon_stem_lower.startswith(cand_lower) and len(cand_lower) >= 3:
            score, why = 74.0, f"prefix match '{variant}'"
        elif cand_norm in icon_norm and len(cand_norm) >= 4:
            score, why = 62.0, f"substring match '{variant}'"
        elif icon_norm in cand_norm and len(icon_norm) >= 4:
            score, why = 56.0, f"stem contained in '{variant}'"
        elif cand_tokens and icon_tokens:
            overlap = cand_tokens & icon_tokens
            if overlap:
                jaccard = len(overlap) / len(cand_tokens | icon_tokens)
                score = 35.0 + 45.0 * jaccard
                why = f"token overlap ({', '.join(sorted(overlap))})"
            else:
                continue
        else:
            continue

        if score > best_base:
            best_base = score
            reason = why

    if best_base <= 0.0:
        return None

    # Apply candidate origin weight (runtime identity > static stem)
    weighted = best_base * candidate.weight

    # Origin & placement bonuses
    if icon.origin == "root":
        weighted += 8.0
        parts_lower = {p.lower() for p in icon.path.parts}
        if parts_lower & _ASSET_DIR_HINTS:
            weighted += 6.0
    elif icon.origin == "system":
        if active_theme and icon.theme and icon.theme.lower() == active_theme.lower():
            weighted += 7.0
        elif icon.theme == "hicolor":
            weighted += 5.0
        if "apps" in {p.lower() for p in icon.path.parts}:
            weighted += 4.0

    # Format & resolution bonuses
    if icon.ext == ".svg":
        weighted += 9.0
    elif icon.ext == ".png":
        if icon.dimensions:
            max_dim = max(icon.dimensions)
            if max_dim >= 128:
                weighted += 8.0
            elif max_dim >= 48:
                weighted += 5.0
            elif max_dim < 24:
                weighted -= 6.0
        else:
            weighted += 3.0
    elif icon.ext in {".ico", ".xpm"}:
        weighted += 1.0

    if "-symbolic" in icon_stem_lower:
        weighted -= 15.0

    return round(weighted, 2), reason


def guess_icons(
    candidates: Iterable[CandidateName],
    icons: Iterable[IconCandidate],
    *,
    active_theme: str | None = None,
    limit: int = 10,
) -> list[IconMatch]:
    """Rank discovered icons against candidate names and return top matches."""
    candidate_list = list(candidates)
    best_by_path: dict[Path, IconMatch] = {}

    for icon in icons:
        for cand in candidate_list:
            scored = _score_pair(icon, cand, active_theme=active_theme)
            if not scored:
                continue
            score, reason = scored
            existing = best_by_path.get(icon.path)
            if existing is None or score > existing.score:
                best_by_path[icon.path] = IconMatch(
                    icon=icon,
                    score=score,
                    matched_candidate=cand.value,
                    matched_source=cand.source,
                    reason=f"{reason} (via {cand.source})",
                )

    ranked = sorted(
        best_by_path.values(),
        key=lambda m: (m.score, 1 if m.icon.origin == "root" else 0, 1 if m.icon.ext == ".svg" else 0),
        reverse=True,
    )
    return ranked[:limit]
