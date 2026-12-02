#!/usr/bin/env bash
set -u

cd /opt/Public_Security || exit 1

echo "=== thresholds ==="
curl -sS 'http://127.0.0.1:18101/api/thresholds?camera_id=cam-f01&token=demo-duty-token'
echo

echo "=== zones ==="
curl -sS 'http://127.0.0.1:18101/api/zones?camera_id=cam-f01&token=demo-duty-token'
echo

echo "=== sources ==="
curl -sS 'http://127.0.0.1:18101/api/sources?camera_id=cam-f01&token=demo-duty-token'
echo

echo "=== recent events ==="
curl -sS 'http://127.0.0.1:18101/api/events?page=1&page_size=50&token=demo-duty-token'
echo

echo "=== threshold override file ==="
cat F01_Public_Security/config/site.thresholds.json 2>/dev/null || true
echo

echo "=== source override file ==="
cat F01_Public_Security/config/site.sources.json 2>/dev/null || true
echo

echo "=== zone override file ==="
cat F01_Public_Security/config/site.zones.json 2>/dev/null || true
echo

echo "=== log tail ==="
tail -80 F01_Public_Security/data/demo.log 2>/dev/null || true
