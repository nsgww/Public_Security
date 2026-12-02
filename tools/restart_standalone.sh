#!/usr/bin/env bash
set -eu

ROOT=/opt/Public_Security
STAMP=$(date '+%Y%m%d-%H%M%S')
BACKUP_DIR="$ROOT/data/backups"
mkdir -p "$BACKUP_DIR"

for project in F01_Public_Security F02_Public_Security \
  F03_Public_Security F04_Public_Security; do
  override="$ROOT/$project/config/site.thresholds.json"
  if [ -f "$override" ]; then
    cp -p "$override" "$BACKUP_DIR/${project}.site.thresholds.${STAMP}.json"
  fi
done

for project in F01_Public_Security F02_Public_Security \
  F03_Public_Security F04_Public_Security; do
  echo "--- stop $project ---"
  (cd "$ROOT/$project" && bash start.sh stop) || true
done

sleep 1

for project in F01_Public_Security F02_Public_Security \
  F03_Public_Security F04_Public_Security; do
  echo "--- start $project ---"
  (cd "$ROOT/$project" && bash start.sh bg)
done

sleep 3
for port in 18101 18102 18103 18104; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 \
    "http://127.0.0.1:${port}/" 2>/dev/null || true)
  printf 'PORT %s %s\n' "$port" "${code:-FAIL}"
done
