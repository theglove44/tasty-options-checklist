#!/usr/bin/env bash
# Install both dashboards as systemd user services (Linux counterpart of
# install_dashboard_service.sh, which targets macOS launchd).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
INDEX_UNIT="tasty-options-checklist-dashboard.service"
OTHER_UNIT="tasty-options-checklist-other-dashboard.service"
DASHBOARD_HOST="0.0.0.0"
DASHBOARD_PORT="8765"
OTHER_DASHBOARD_PORT="8766"
DRY_RUN=false

usage() {
  echo "Usage: $0 [--host ADDRESS|tailscale] [--port PORT] [--other-port PORT] [--dry-run]" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host) DASHBOARD_HOST="${2:?--host requires an address, tailscale, or 0.0.0.0}"; shift 2 ;;
    --port) DASHBOARD_PORT="${2:?--port requires a port number}"; shift 2 ;;
    --other-port) OTHER_DASHBOARD_PORT="${2:?--other-port requires a port number}"; shift 2 ;;
    --dry-run) DRY_RUN=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 2 ;;
  esac
done

validate_port() {
  local port="$1" name="$2"
  if [[ ! "$port" =~ ^[0-9]+$ ]] || (( port < 1 || port > 65535 )); then
    echo "$name must be between 1 and 65535." >&2
    exit 2
  fi
}
validate_port "$DASHBOARD_PORT" "Dashboard port"
validate_port "$OTHER_DASHBOARD_PORT" "Other dashboard port"
if [[ "$DASHBOARD_PORT" == "$OTHER_DASHBOARD_PORT" ]]; then
  echo "Dashboard port and other dashboard port must be different." >&2
  exit 2
fi
if [[ ! -x "${PROJECT_DIR}/.venv/bin/python" ]]; then
  echo "Project virtual environment is missing: ${PROJECT_DIR}/.venv/bin/python" >&2
  exit 1
fi

# The services need write access to the private data folder named in .env.
DATA_DIR="$PROJECT_DIR"
if [[ -f "${PROJECT_DIR}/.env" ]]; then
  configured="$(sed -n 's/^TOC_PRIVATE_DATA_ROOT=//p' "${PROJECT_DIR}/.env" | tail -1 | tr -d '"'"'"'')"
  if [[ -n "$configured" ]]; then
    configured="${configured/#\~/$HOME}"
    [[ "$configured" = /* ]] || configured="${PROJECT_DIR}/${configured}"
    DATA_DIR="$configured"
  fi
fi
if [[ ! -d "$DATA_DIR" ]]; then
  echo "Private data folder does not exist: ${DATA_DIR}" >&2
  exit 1
fi

rendered=()
cleanup() { rm -f "${rendered[@]:-}"; }
trap cleanup EXIT
render_unit() {
  local unit="$1" source temp
  source="${PROJECT_DIR}/config/${unit}"
  if [[ ! -f "$source" ]]; then echo "Missing unit template: $source" >&2; exit 1; fi
  temp="$(mktemp "${TMPDIR:-/tmp}/${unit}.XXXXXX")"
  sed -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" -e "s|__DATA_DIR__|${DATA_DIR}|g" \
    -e "s|__DASHBOARD_HOST__|${DASHBOARD_HOST}|g" -e "s|__DASHBOARD_PORT__|${DASHBOARD_PORT}|g" \
    -e "s|__OTHER_DASHBOARD_PORT__|${OTHER_DASHBOARD_PORT}|g" "$source" > "$temp"
  if grep -q "__[A-Z_]*__" "$temp"; then
    echo "Unrendered placeholder left in ${unit}." >&2
    exit 1
  fi
  rendered+=("$temp")
}
render_unit "$INDEX_UNIT"
render_unit "$OTHER_UNIT"

# Refuse to take a port from anything other than our own running service.
preflight_port() {
  local port="$1" unit="$2"
  if ss -Hltn "sport = :${port}" 2>/dev/null | grep -q .; then
    if ! systemctl --user is-active --quiet "$unit" 2>/dev/null; then
      echo "Port ${port} is already used by another process; service not installed." >&2
      exit 1
    fi
  fi
}
preflight_port "$DASHBOARD_PORT" "$INDEX_UNIT"
preflight_port "$OTHER_DASHBOARD_PORT" "$OTHER_UNIT"

if "$DRY_RUN"; then
  echo "Dry run: both units rendered; no files or services were changed."
  for i in "${!rendered[@]}"; do
    unit="$INDEX_UNIT"; [[ $i -eq 1 ]] && unit="$OTHER_UNIT"
    echo "Would install ${HOME}/.config/systemd/user/${unit}:"
    grep "^ExecStart=" "${rendered[$i]}"
  done
  exit 0
fi

unit_dir="${HOME}/.config/systemd/user"
mkdir -p "$unit_dir"
cp "${rendered[0]}" "${unit_dir}/${INDEX_UNIT}"
cp "${rendered[1]}" "${unit_dir}/${OTHER_UNIT}"
systemctl --user daemon-reload
systemctl --user enable "$INDEX_UNIT" "$OTHER_UNIT"
systemctl --user restart "$INDEX_UNIT" "$OTHER_UNIT"

echo "Dashboard services installed."
echo "Index URL: http://$(hostname):${DASHBOARD_PORT}/"
echo "Other URL: http://$(hostname):${OTHER_DASHBOARD_PORT}/"
echo "Services: ${INDEX_UNIT}; ${OTHER_UNIT}"
echo "Logs: journalctl --user -u ${INDEX_UNIT} -u ${OTHER_UNIT}"
if ! loginctl show-user "$(id -un)" -p Linger 2>/dev/null | grep -q "Linger=yes"; then
  echo "Note: user lingering is off, so these services stop when you log out."
  echo "Enable it once with: sudo loginctl enable-linger $(id -un)"
fi
