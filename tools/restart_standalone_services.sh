#!/usr/bin/env bash
set -eu

for scenario in F01 F02 F03; do
  sudo systemctl restart "public-security@${scenario}"
done

sleep 3
for port in 18101 18102 18103; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 5 \
    "http://127.0.0.1:${port}/" 2>/dev/null || true)
  printf 'PORT %s %s\n' "$port" "${code:-FAIL}"
done
