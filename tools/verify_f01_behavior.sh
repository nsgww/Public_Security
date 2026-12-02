#!/usr/bin/env bash
set -eu

echo "=== before ==="
curl -sS 'http://127.0.0.1:18101/api/events?page=1&page_size=3&token=demo-duty-token'
echo

echo "=== update same thresholds ==="
curl -sS -X PUT \
  'http://127.0.0.1:18101/api/thresholds?camera_id=cam-f01&scenario=F01&token=demo-admin-token' \
  -H 'Content-Type: application/json' \
  --data-binary '{"warn_n":20,"warn_s":10,"esc_n":30,"esc_s":15,"rec_n":15,"rec_s":20}'
echo

echo "=== after ==="
curl -sS 'http://127.0.0.1:18101/api/events?page=1&page_size=3&token=demo-duty-token'
echo

echo "=== threshold override ==="
cat /opt/Public_Security/F01_Public_Security/config/site.thresholds.json
echo
