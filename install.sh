#!/bin/sh
# Install mkdesktop from GitHub (or from MKDESKTOP_SOURCE) without sudo.
#
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/darkdevilxy/mkdesktop/main/install.sh | sh
#
# Optional environment variables:
#   MKDESKTOP_REPO       GitHub repository (default: darkdevilxy/mkdesktop)
#   MKDESKTOP_REF        Branch, tag, or commit to install (default: main)
#   MKDESKTOP_PREFIX     Installation directory (default: ${XDG_DATA_HOME:-~/.local/share}/mkdesktop)
#   MKDESKTOP_BIN_DIR    Directory for the mkdesktop symlink (default: ~/.local/bin)
#   MKDESKTOP_PYTHON     Python interpreter to use (default: python3)
#   MKDESKTOP_SOURCE     Local source directory or tarball/URL to install instead of GitHub

set -eu

log() {
    printf '==> %s\n' "$*"
}

die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

need() {
    command -v "$1" >/dev/null 2>&1 || die "required command not found: $1"
}

[ "$(uname -s)" = "Linux" ] || die "mkdesktop only supports Linux"

: "${MKDESKTOP_REPO:=darkdevilxy/mkdesktop}"
: "${MKDESKTOP_REF:=main}"
: "${MKDESKTOP_PREFIX:=${XDG_DATA_HOME:-$HOME/.local/share}/mkdesktop}"
: "${MKDESKTOP_BIN_DIR:=$HOME/.local/bin}"
: "${MKDESKTOP_PYTHON:=python3}"

need "$MKDESKTOP_PYTHON"
need tar

"$MKDESKTOP_PYTHON" - <<'PY' || die "mkdesktop requires Python 3.10 or newer"
import sys

if sys.version_info < (3, 10):
    sys.stderr.write("found Python %s\n" % sys.version.split()[0])
    raise SystemExit(1)
PY

workdir=$(mktemp -d "${TMPDIR:-/tmp}/mkdesktop-install.XXXXXX") || die "could not create a temporary directory"
trap 'rm -rf "$workdir"' EXIT HUP INT TERM

download() {
    url=$1
    dest=$2
    if command -v curl >/dev/null 2>&1; then
        curl -fL --retry 3 --connect-timeout 20 -o "$dest" "$url"
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$dest" "$url"
    else
        die "curl or wget is required to download mkdesktop"
    fi
}

extract_source() {
    archive=$1
    mkdir -p "$workdir/src"
    tar -xzf "$archive" --strip-components=1 -C "$workdir/src" || die "could not extract $archive"
    printf '%s\n' "$workdir/src"
}

if [ -n "${MKDESKTOP_SOURCE:-}" ]; then
    if [ -d "$MKDESKTOP_SOURCE" ]; then
        log "Using local source directory: $MKDESKTOP_SOURCE"
        source_dir=$MKDESKTOP_SOURCE
    elif [ -f "$MKDESKTOP_SOURCE" ]; then
        log "Using local source archive: $MKDESKTOP_SOURCE"
        source_dir=$(extract_source "$MKDESKTOP_SOURCE")
    else
        log "Downloading source: $MKDESKTOP_SOURCE"
        download "$MKDESKTOP_SOURCE" "$workdir/source.tar.gz"
        source_dir=$(extract_source "$workdir/source.tar.gz")
    fi
else
    source_url="https://github.com/$MKDESKTOP_REPO/archive/$MKDESKTOP_REF.tar.gz"
    log "Downloading mkdesktop $MKDESKTOP_REF from $MKDESKTOP_REPO"
    download "$source_url" "$workdir/source.tar.gz"
    source_dir=$(extract_source "$workdir/source.tar.gz")
fi

[ -f "$source_dir/pyproject.toml" ] || die "downloaded source does not contain pyproject.toml"

venv="$MKDESKTOP_PREFIX/venv"
mkdir -p "$MKDESKTOP_PREFIX" "$MKDESKTOP_BIN_DIR"

if [ -e "$venv" ] && [ ! -x "$venv/bin/python" ]; then
    log "Replacing invalid virtual environment at $venv"
    rm -rf "$venv"
fi

if [ ! -x "$venv/bin/python" ]; then
    log "Creating virtual environment in $venv"
    "$MKDESKTOP_PYTHON" -m venv "$venv" || die "could not create a virtual environment (install python3-venv)"
fi

log "Installing mkdesktop into $venv"
"$venv/bin/python" -m pip install \
    --disable-pip-version-check \
    --no-input \
    --upgrade \
    --force-reinstall \
    "$source_dir"

ln -sfn "$venv/bin/mkdesktop" "$MKDESKTOP_BIN_DIR/mkdesktop"

log "Installed: $("$MKDESKTOP_BIN_DIR/mkdesktop" --version)"

case ":$PATH:" in
    *":$MKDESKTOP_BIN_DIR:"*) ;;
    *)
        printf '\nAdd %s to your PATH to run mkdesktop:\n' "$MKDESKTOP_BIN_DIR"
        printf '  export PATH="%s:$PATH"\n' "$MKDESKTOP_BIN_DIR"
        ;;
esac
