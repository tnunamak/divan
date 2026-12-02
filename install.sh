#!/bin/sh
# Install divan: curl -fsSL https://raw.githubusercontent.com/tnunamak/divan/main/install.sh | sh
set -eu

PACKAGE="divan-cli"
UV_INSTALLER="https://astral.sh/uv/install.sh"
BIN_DIR="${XDG_BIN_HOME:-${HOME}/.local/bin}"
DRY_RUN=0
AGENTS=0

say() { printf "  %s\n" "$@"; }
err() { printf "  error: %s\n" "$@" >&2; }

print_help() {
  cat <<USAGE
Usage: install.sh [--agents] [--dry-run] [--help]

Installs divan (the "${PACKAGE}" package) with uv. If uv is missing, installs
it first with the official uv installer, without editing your shell rc files.
Run it again to upgrade.

  --agents    Also run 'divan agent setup -y' to add the divan plugin to the
              coding agents found on this machine.
  --dry-run   Print what would happen; change nothing.
  --help      Show this help.
USAGE
}

for arg in "$@"; do
  case "$arg" in
    --agents) AGENTS=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --help|-h) print_help; exit 0 ;;
    *) err "unknown option: $arg (try --help)"; exit 2 ;;
  esac
done

run() {
  if [ "$DRY_RUN" = 1 ]; then say "[dry-run] would run: $*"; return 0; fi
  "$@"
}

fetch() {
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1"
  elif command -v wget >/dev/null 2>&1; then wget -qO- "$1"
  else err "need curl or wget"; exit 1
  fi
}

# uv puts tools in BIN_DIR; make it visible to this script only.
PATH="${BIN_DIR}:${PATH}"

if ! command -v uv >/dev/null 2>&1; then
  say "uv not found; installing it with the official installer (shell rc files are left alone)."
  if [ "$DRY_RUN" = 1 ]; then
    say "[dry-run] would run: curl -fsSL ${UV_INSTALLER} | UV_NO_MODIFY_PATH=1 sh"
  else
    fetch "$UV_INSTALLER" | UV_NO_MODIFY_PATH=1 sh
    command -v uv >/dev/null 2>&1 || { err "uv installed but not found in ${BIN_DIR}"; exit 1; }
  fi
fi

if [ "$DRY_RUN" = 0 ] && uv tool list 2>/dev/null | grep -q "^${PACKAGE} "; then
  say "${PACKAGE} is installed; upgrading."
  run uv tool upgrade "$PACKAGE"
else
  run uv tool install "$PACKAGE"
fi

TOOL_BIN="$BIN_DIR"
if [ "$DRY_RUN" = 0 ]; then TOOL_BIN="$(uv tool dir --bin)"; fi

if [ "$AGENTS" = 1 ]; then
  run "${TOOL_BIN}/divan" agent setup -y
fi

if [ "$DRY_RUN" = 0 ]; then
  say "divan is installed in ${TOOL_BIN}."
  say "If 'divan' is not found, add that folder to your PATH:"
  say "  export PATH=\"${TOOL_BIN}:\$PATH\"     (add this line to your shell's rc file)"
  if [ "$AGENTS" = 0 ]; then say "Next: divan join <git-url>   then   divan agent setup"; fi
fi
