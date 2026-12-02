#!/usr/bin/env bash
set -eu

BASE='http://127.0.0.1:18101'

echo "=== before ==="
curl -sS "$BASE/api/health?token=demo-duty-token"
echo
curl -sS "$BASE/api/events?page=1&page_size=3&token=demo-duty-token"
echo

echo "=== save current zones again ==="
zones=$(curl -sS "$BASE/api/zones?camera_id=cam-f01&token=demo-duty-token")
payload=$(printf '%s' "$zones" | python3 -c '
import json, sys
data = json.load(sys.stdin)["data"]
scenario = data["scenarios"][0]
print(json.dumps({"zones": scenario["zones"]}, ensure_ascii=False))
')
curl -sS -X PUT \
  "$BASE/api/zones?camera_id=cam-f01&scenario=F01&token=demo-admin-token" \
  -H 'Content-Type: application/json' \
  --data-binary "$payload"
echo

echo "=== after ==="
curl -sS "$BASE/api/health?token=demo-duty-token"
echo
curl -sS "$BASE/api/events?page=1&page_size=3&token=demo-duty-token"
echo
