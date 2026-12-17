#!/usr/bin/env bash
# ============================================================================
# Hermes Agent + Tiiny Pocket Lab — Universal Linux Installer
# ============================================================================
# Usage (one-line remote install on any supported Linux host):
#   curl -fsSL https://raw.githubusercontent.com/US4LKW/hermes-tiiny-commander/main/install.sh | bash
#
# Usage (from cloned repository):
#   ./install.sh
#   ./install.sh --web --port 8787
#   ./install.sh --console --mode install|update|repair|uninstall
# ============================================================================
set -euo pipefail

if [ "$(uname -s)" != "Linux" ]; then
  echo "Error: This installer targets Linux hosts with systemd." >&2
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 (>= 3.10) is required. Install it via: sudo apt-get install -y python3" >&2
  exit 1
fi

python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "Error: Python 3.10+ is required (found $(python3 --version 2>&1))." >&2
  exit 1
}

MISSING_PKGS=""
for req_cmd in curl tar git; do
  if ! command -v "$req_cmd" >/dev/null 2>&1; then
    MISSING_PKGS="${MISSING_PKGS} ${req_cmd}"
  fi
done
if [ -n "$MISSING_PKGS" ]; then
  echo "Error: Missing required base tool(s):${MISSING_PKGS}" >&2
  echo "Install them first (Debian/Ubuntu): sudo apt-get update && sudo apt-get install -y${MISSING_PKGS}" >&2
  exit 1
fi

SCRIPT_SOURCE="${BASH_SOURCE[0]:-}"
SCRIPT_DIR=""
if [ -n "$SCRIPT_SOURCE" ] && [ -f "$SCRIPT_SOURCE" ]; then
  SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_SOURCE")" && pwd)"
fi

WORK_ROOT="$SCRIPT_DIR"
CLEANUP_DIR=""

if [ -z "$WORK_ROOT" ] || [ ! -d "$WORK_ROOT/installer" ]; then
  REPO="${HERMES_TIINY_REPO:-US4LKW/hermes-tiiny-commander}"
  BRANCH="${HERMES_TIINY_BRANCH:-main}"
  if [ -z "$REPO" ]; then
    echo "Error: installer/ directory not found alongside install.sh." >&2
    echo "Clone the repository first, or set HERMES_TIINY_REPO=<owner>/<repo>." >&2
    exit 1
  fi
  if ! command -v curl >/dev/null 2>&1; then
    echo "Error: curl is required for remote bootstrap." >&2
    exit 1
  fi
  CLEANUP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/hermes-tiiny-release.XXXXXX")"
  trap 'rm -rf "$CLEANUP_DIR"' EXIT
  TAR_URL="https://github.com/${REPO}/archive/refs/heads/${BRANCH}.tar.gz"
  echo "Fetching release bundle from ${TAR_URL}..."
  curl -fsSL "$TAR_URL" | tar -xzf - -C "$CLEANUP_DIR"
  WORK_ROOT="$(find "$CLEANUP_DIR" -maxdepth 3 -type d -name installer -printf '%h\n' | head -n 1)"
  if [ -z "$WORK_ROOT" ] || [ ! -d "$WORK_ROOT/installer" ]; then
    echo "Error: Downloaded archive does not contain an installer/ directory." >&2
    exit 1
  fi
fi

# Prevent inherited PYTHONPATH / PYTHONHOME from shadowing stdlib or Hermes runtime
unset PYTHONPATH PYTHONHOME

# Auto-configure systemd user session bus if invoked after `sudo -i -u <user>`
CURRENT_UID="$(id -u)"
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/${CURRENT_UID}" ]; then
  export XDG_RUNTIME_DIR="/run/user/${CURRENT_UID}"
fi
if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ] && [ -S "/run/user/${CURRENT_UID}/bus" ]; then
  export DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${CURRENT_UID}/bus"
fi

# Reattach stdin to /dev/tty when launched via `curl ... | bash` so interactive menus and
# masked prompts work smoothly without EOFError.
# IMPORTANT: Do NOT use `exec` here — keeping bash as parent ensures the `EXIT` trap
# ALWAYS removes `$CLEANUP_DIR` (/tmp/hermes-tiiny-release.*) on exit, error, or Ctrl+C!
set +e
if [ ! -t 0 ] && [ -r /dev/tty ] && [ -w /dev/tty ]; then
  env PYTHONPATH="$WORK_ROOT" python3 -B -m installer "$@" </dev/tty
  RC=$?
else
  env PYTHONPATH="$WORK_ROOT" python3 -B -m installer "$@"
  RC=$?
fi
set -e
exit "$RC"
