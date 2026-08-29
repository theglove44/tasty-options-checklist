#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
INDEX_LABEL="local.tasty-options-checklist.dashboard"
OTHER_LABEL="local.tasty-options-checklist.other-dashboard"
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

rendered=()
cleanup() { rm -f "${rendered[@]:-}"; }
trap cleanup EXIT
render_plist() {
  local label="$1" port="$2" source temp
  source="${PROJECT_DIR}/config/${label}.plist"
  if [[ ! -f "$source" ]]; then echo "Missing plist template: $source" >&2; exit 1; fi
  temp="$(mktemp "${TMPDIR:-/tmp}/${label}.XXXXXX.plist")"
  sed -e "s|__PROJECT_DIR__|${PROJECT_DIR}|g" -e "s|__HOME_DIR__|${HOME}|g" \
    -e "s|__DASHBOARD_HOST__|${DASHBOARD_HOST}|g" -e "s|__DASHBOARD_PORT__|${DASHBOARD_PORT}|g" \
    -e "s|__OTHER_DASHBOARD_PORT__|${OTHER_DASHBOARD_PORT}|g" "$source" > "$temp"
  /usr/bin/plutil -lint "$temp" >/dev/null
  rendered+=("$temp")
}
render_plist "$INDEX_LABEL" "$DASHBOARD_PORT"
render_plist "$OTHER_LABEL" "$OTHER_DASHBOARD_PORT"

owned_listener() {
  local pid="$1" command cwd
  cwd="$(/usr/sbin/lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')"
  command="$(/bin/ps -p "$pid" -o command= 2>/dev/null || true)"
  [[ "$cwd" == "$PROJECT_DIR" ]] && [[ "$command" == *"tasty_checklist.py dashboard"* || "$command" == *"tasty_checklist.py other-dashboard"* || "$command" == *"tasty_checklist.py spx-0dte-dashboard"* ]]
}
preflight_port() {
  local port="$1" pid
  pid="$(/usr/sbin/lsof -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
  [[ -z "$pid" ]] && return
  if ! owned_listener "$pid"; then
    echo "Port ${port} is already used by another process (PID ${pid}); service not installed." >&2
    exit 1
  fi
  if "$DRY_RUN"; then
    echo "Would stop owned dashboard listener on port ${port} (PID ${pid})."
  fi
}
preflight_port "$DASHBOARD_PORT"
preflight_port "$OTHER_DASHBOARD_PORT"

if "$DRY_RUN"; then
  echo "Dry run: both plists rendered and passed plutil lint; no files or services were changed."
  for i in "${!rendered[@]}"; do echo "Would install ${rendered[$i]} as ${HOME}/Library/LaunchAgents/$([[ $i -eq 0 ]] && echo "$INDEX_LABEL" || echo "$OTHER_LABEL").plist"; done
  exit 0
fi

mkdir -p "${HOME}/Library/LaunchAgents" "${HOME}/Library/Logs"
for index in 0 1; do
  label="$INDEX_LABEL"; port="$DASHBOARD_PORT"
  [[ $index -eq 1 ]] && label="$OTHER_LABEL" && port="$OTHER_DASHBOARD_PORT"
  pid="$(/usr/sbin/lsof -nP -tiTCP:"$port" -sTCP:LISTEN 2>/dev/null || true)"
  if [[ -n "$pid" ]] && owned_listener "$pid"; then
    /bin/kill "$pid"
    for _ in {1..50}; do /usr/sbin/lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1 || break; /bin/sleep 0.1; done
  fi
  dest="${HOME}/Library/LaunchAgents/${label}.plist"
  /bin/launchctl bootout "gui/$(id -u)/${label}" 2>/dev/null || true
  /bin/cp "${rendered[$index]}" "$dest"
  /bin/launchctl bootstrap "gui/$(id -u)" "$dest"
done

echo "Dashboard services installed."
echo "Index URL: http://127.0.0.1:${DASHBOARD_PORT}/"
echo "Other URL: http://127.0.0.1:${OTHER_DASHBOARD_PORT}/"
echo "Services: ${INDEX_LABEL}; ${OTHER_LABEL}"
echo "Logs: ${HOME}/Library/Logs/tasty-options-dashboard.log; ${HOME}/Library/Logs/tasty-options-other-dashboard.log"
