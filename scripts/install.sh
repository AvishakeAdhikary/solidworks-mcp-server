#!/bin/sh
# SolidWorks MCP server installer for Linux, macOS and WSL.
#
#   curl -LsSf https://raw.githubusercontent.com/AvishakeAdhikary/solidworks-mcp-server/main/scripts/install.sh | sh
#
# SolidWorks itself runs only on Windows, so this script does one of two things:
#   * WSL: installs the Windows server (through powershell.exe and install.ps1),
#     then registers the MCP clients inside WSL with the Windows executable, so a
#     Linux-side agent drives SolidWorks on the host over WSL interop.
#   * Linux/macOS: installs in offline mode -- plan authoring, inspect_cad_plan,
#     describe_cad_ops, skills and dry runs work; live CAD tools report that
#     SolidWorks is unavailable.
#
# Environment (all optional):
#   SOLIDWORKS_MCP_HOME         install directory (default: ${XDG_DATA_HOME:-~/.local/share}/solidworks-mcp/server)
#   SOLIDWORKS_MCP_REF          branch or tag to install (default: main)
#   SOLIDWORKS_MCP_SOURCE       local checkout to copy instead of downloading (CI)
#   SOLIDWORKS_MCP_SCOPE        global | project | local   (skips the question)
#   SOLIDWORKS_MCP_CLIENTS      comma list, 'all' or 'detected'
#   SOLIDWORKS_MCP_PROJECT_DIR  project directory for project/local scope
#   SOLIDWORKS_MCP_YES          1 = never prompt; use defaults
#   SOLIDWORKS_MCP_NO_REGISTER  1 = install only; do not register clients
#   SOLIDWORKS_MCP_WSL_BRIDGE   0 = on WSL, skip the Windows install (offline mode)

set -eu

REPO="https://github.com/AvishakeAdhikary/solidworks-mcp-server"
REF="${SOLIDWORKS_MCP_REF:-main}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
TARGET="${SOLIDWORKS_MCP_HOME:-$DATA_HOME/solidworks-mcp/server}"

say() { printf '%s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}
has() { command -v "$1" >/dev/null 2>&1; }

download() { # url -> stdout
    if has curl; then
        curl -LsSf "$1"
    elif has wget; then
        wget -qO- "$1"
    else
        die "curl or wget is required"
    fi
}

is_wsl() {
    [ -n "${WSL_DISTRO_NAME:-}" ] && return 0
    [ -r /proc/version ] && grep -qi microsoft /proc/version
}

# Whether prompts can be read from the terminal even when this script is piped.
have_tty() {
    [ "${SOLIDWORKS_MCP_YES:-0}" = "1" ] && return 1
    (: </dev/tty) 2>/dev/null
}

ensure_uv() {
    has uv && return 0
    say "Installing uv (https://astral.sh/uv) ..."
    download https://astral.sh/uv/install.sh | sh
    for dir in "$HOME/.local/bin" "$HOME/.cargo/bin"; do
        if [ -d "$dir" ]; then
            PATH="$dir:$PATH"
        fi
    done
    export PATH
    has uv || die "uv was installed but is not on PATH; open a new shell and re-run this installer"
}

# Copy a source tree into $TARGET, keeping an existing .venv.
copy_tree() {
    mkdir -p "$TARGET"
    find "$TARGET" -mindepth 1 -maxdepth 1 ! -name .venv -exec rm -rf {} +
    (cd "$1" && tar --exclude=./.git --exclude=./.venv --exclude='*/__pycache__' -cf - .) |
        (cd "$TARGET" && tar -xf -)
}

fetch() {
    mkdir -p "$(dirname "$TARGET")"
    if [ -n "${SOLIDWORKS_MCP_SOURCE:-}" ]; then
        say "Copying $SOLIDWORKS_MCP_SOURCE ..."
        copy_tree "$SOLIDWORKS_MCP_SOURCE"
    elif has git; then
        if [ -d "$TARGET/.git" ]; then
            say "Updating $TARGET ($REF) ..."
            git -C "$TARGET" fetch --quiet --depth 1 origin "$REF"
            git -C "$TARGET" checkout --quiet --force FETCH_HEAD
        else
            [ -e "$TARGET" ] && die "$TARGET exists but is not a git checkout; remove it or set SOLIDWORKS_MCP_HOME"
            say "Cloning $REPO ($REF) ..."
            git clone --quiet --depth 1 --branch "$REF" "$REPO.git" "$TARGET"
        fi
    else
        tmp=$(mktemp -d)
        say "Downloading $REPO ($REF) ..."
        download "$REPO/archive/$REF.tar.gz" | tar -xzf - -C "$tmp"
        set -- "$tmp"/*/
        copy_tree "$1"
        rm -rf "$tmp"
    fi
}

# Run the Windows installer on the host; print the Windows executable as a WSL path.
wsl_bridge() {
    has powershell.exe || return 1
    has wslpath || return 1
    script=$(wslpath -w "$TARGET/scripts/install.ps1")
    say "Installing the Windows server on the host (powershell.exe) ..." >&2
    # Pass the answers through to Windows; /p converts paths between the two systems.
    WSLENV="${WSLENV:+$WSLENV:}SOLIDWORKS_MCP_REF:SOLIDWORKS_MCP_SCOPE:SOLIDWORKS_MCP_CLIENTS:SOLIDWORKS_MCP_YES:SOLIDWORKS_MCP_PROJECT_DIR/p:SOLIDWORKS_MCP_SOURCE/p"
    export WSLENV
    if have_tty; then
        powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script" </dev/tty >&2
    else
        powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script" >&2
    fi
    # shellcheck disable=SC2016 # PowerShell variables, expanded by powershell.exe
    win_home=$(powershell.exe -NoProfile -Command \
        '$h = $env:SOLIDWORKS_MCP_HOME; if (-not $h) { $h = Join-Path $env:LOCALAPPDATA "solidworks-mcp\server" }; $h' |
        tr -d '\r')
    exe=$(wslpath -u "$win_home\\.venv\\Scripts\\solidworks-mcp.exe")
    [ -f "$exe" ] || return 1
    printf '%s\n' "$exe"
}

register() {
    if [ "${SOLIDWORKS_MCP_NO_REGISTER:-0}" = "1" ]; then
        say "Installed. Register later with: uv run --project \"$TARGET\" solidworks-mcp install"
        return 0
    fi
    if have_tty; then
        uv run --quiet --no-sync --project "$TARGET" solidworks-mcp install </dev/tty
    else
        uv run --quiet --no-sync --project "$TARGET" solidworks-mcp install
    fi
}

main() {
    say "SolidWorks MCP server installer"
    say "  install directory: $TARGET"
    ensure_uv
    fetch
    say "Syncing the environment (uv sync) ..."
    uv sync --quiet --locked --no-dev --project "$TARGET"

    if is_wsl && [ "${SOLIDWORKS_MCP_WSL_BRIDGE:-1}" != "0" ]; then
        if exe=$(wsl_bridge); then
            say "Registering MCP clients inside WSL with the Windows server: $exe"
            SOLIDWORKS_MCP_COMMAND="$exe"
            export SOLIDWORKS_MCP_COMMAND
        else
            warn "Windows install through powershell.exe failed; continuing in offline mode."
        fi
    else
        case "$(uname -s)" in
            MINGW* | MSYS* | CYGWIN*)
                warn "On Windows, prefer scripts/install.ps1; continuing with this shell's environment." ;;
            *)
                warn "SolidWorks runs only on Windows. Installing in offline mode: plans, skills and dry runs"
                warn "work; live CAD tools report SolidWorks as unavailable. Use WSL or Windows for live CAD." ;;
        esac
    fi
    register
}

main "$@"
