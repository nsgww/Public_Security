#!/usr/bin/env bash
set -eu

for port in 18101 18102 18103; do
  echo "=== ${port} ==="
  html=$(curl -sS --max-time 5 "http://127.0.0.1:${port}/")
  printf '%s' "$html" | grep -q 'class="header-status"' \
    && echo 'header-status OK' || echo 'header-status MISSING'
  printf '%s' "$html" | grep -q 'class="token-wrap"' \
    && echo 'token-wrap OK' || echo 'token-wrap MISSING'
  if printf '%s' "$html" | grep -q '>K3<'; then
    echo 'K3 FOUND'
  else
    echo 'K3 ABSENT'
  fi
  printf '%s' "$html" | grep -o 'F0[123] [^<]*' | head -n 1 || true
done

for port in 18101 18102 18103; do
  echo "=== health ${port} ==="
  curl -sS --max-time 5 "http://127.0.0.1:${port}/api/health" |
    python3 -c 'import json, sys
data = json.load(sys.stdin)
body = data.get("data", {})
print(data.get("ok"), body.get("site_id"),
      [item.get("camera_id") for item in body.get("sources", [])])'
done

for scenario in F01 F02 F03; do
  echo "=== service ${scenario} ==="
  systemctl is-active "public-security@${scenario}"
  systemctl show "public-security@${scenario}" -p MainPID --value
done
