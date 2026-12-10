#!/usr/bin/env bash
# Restart one project when runtime resources or preview health stay unhealthy.
set -euo pipefail

SCENARIO="${1:?scenario_required}"
ROOT="${K3_ROOT:-/opt/Public_Security}"

case "$SCENARIO" in
  F01) PORT=18101 ;;
  F02) PORT=18102 ;;
  F03) PORT=18103 ;;
  F04) PORT=18104 ;;
  *) echo "unknown scenario: $SCENARIO" >&2; exit 2 ;;
esac

MAX_THREADS="${K3_WATCHDOG_THREADS:-180}"
MAX_FDS="${K3_WATCHDOG_FDS:-1024}"
MAX_PREVIEW_AGE_MS="${K3_WATCHDOG_PREVIEW_AGE_MS:-15000}"
FAILURES_TO_RESTART="${K3_WATCHDOG_FAILURES:-2}"
STATE_FILE="/run/public-security-watchdog-${SCENARIO}.count"
HEALTH_FILE="$(mktemp)"
trap 'rm -f "$HEALTH_FILE"' EXIT

BAD=""
if ! curl -fsS --max-time 8 \
    "http://127.0.0.1:${PORT}/api/health" -o "$HEALTH_FILE"; then
  BAD="health_unreachable"
else
  BAD="$(python3 - "$HEALTH_FILE" "$MAX_THREADS" "$MAX_FDS" \
    "$MAX_PREVIEW_AGE_MS" <<'PY'
import json
import sys

path, max_threads, max_fds, max_age = sys.argv[1:]
try:
    with open(path, encoding="utf-8") as stream:
        payload = json.load(stream)
except (OSError, ValueError) as exc:
    print(f"health_invalid:{exc}")
    raise SystemExit(0)

data = payload.get("data") if isinstance(payload, dict) else None
if not isinstance(data, dict):
    print("health_invalid:data")
    raise SystemExit(0)

reasons = []
guard = data.get("runtime_guard") or {}
try:
    if int(guard.get("threads") or 0) > int(max_threads):
        reasons.append("threads")
except (TypeError, ValueError):
    pass
try:
    if int(guard.get("open_fds") or 0) > int(max_fds):
        reasons.append("open_fds")
except (TypeError, ValueError):
    pass

for source in data.get("sources") or []:
    if not isinstance(source, dict):
        continue
    source_type = str(source.get("source_type") or source.get("source") or "")
    state = str(source.get("state") or "")
    if source_type in ("none", "disconnected") or state in (
            "none", "disconnected", "exhausted"):
        continue
    try:
        fps = float(source.get("preview_fps") or 0.0)
    except (TypeError, ValueError):
        fps = 0.0
    try:
        age_ms = float(source.get("preview_age_ms") or 0.0)
    except (TypeError, ValueError):
        age_ms = 0.0
    if fps <= 0.05 or age_ms > float(max_age):
        reasons.append(f"preview:{source.get('camera_id', '')}")

print("ok" if not reasons else ",".join(sorted(set(reasons))))
PY
)"
fi

if [ "$BAD" = "ok" ]; then
  rm -f "$STATE_FILE"
  exit 0
fi

COUNT=0
if [ -f "$STATE_FILE" ]; then
  COUNT="$(cat "$STATE_FILE" 2>/dev/null || echo 0)"
fi
case "$COUNT" in *[!0-9]*|"") COUNT=0 ;; esac
COUNT=$((COUNT + 1))
printf '%s\n' "$COUNT" > "$STATE_FILE"

echo "${SCENARIO} unhealthy (${BAD}), consecutive=${COUNT}"
if [ "$COUNT" -lt "$FAILURES_TO_RESTART" ]; then
  exit 0
fi

systemctl restart "public-security@${SCENARIO}.service"
rm -f "$STATE_FILE"
echo "${SCENARIO} restarted by runtime watchdog"
