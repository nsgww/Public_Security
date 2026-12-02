#!/usr/bin/env bash
set -eu

BASE='http://127.0.0.1:18101'
AUTH='token=demo-admin-token'

echo "=== thresholds before ==="
curl -sS "$BASE/api/thresholds?camera_id=cam-f01&$AUTH"
echo

echo "=== set only watch thresholds ==="
curl -sS -X PUT \
  "$BASE/api/thresholds?camera_id=cam-f01&scenario=F01&$AUTH" \
  -H 'Content-Type: application/json' \
  --data-binary '{"warn_n":20,"warn_s":10,"esc_n":30,"esc_s":15,"rec_n":15,"rec_s":20}'
echo

echo "=== repeat identical update ==="
curl -sS -X PUT \
  "$BASE/api/thresholds?camera_id=cam-f01&scenario=F01&$AUTH" \
  -H 'Content-Type: application/json' \
  --data-binary '{"warn_n":20,"warn_s":10,"esc_n":30,"esc_s":15,"rec_n":15,"rec_s":20}'
echo

echo "=== thresholds after ==="
curl -sS "$BASE/api/thresholds?camera_id=cam-f01&$AUTH"
echo

echo "=== open event count ==="
curl -sS "$BASE/api/health?token=demo-duty-token"
echo

echo "=== latest events ==="
curl -sS "$BASE/api/events?page=1&page_size=8&token=demo-duty-token"
echo
