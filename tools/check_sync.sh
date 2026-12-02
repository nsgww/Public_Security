#!/usr/bin/env bash
set -u

ROOT=/opt/Public_Security
cd "$ROOT" || exit 1

echo "HOST=$(hostname)"
echo "DATE=$(date '+%F %T %z')"

echo "--- processes ---"
ps -eo pid,user,pcpu,pmem,args | grep -E '[r]un_demo.py|[w]ebrtc_bridge.py' || true

echo "--- ports ---"
for port in 18101 18102 18103 18104 18082 18083; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 2 \
    "http://127.0.0.1:${port}/" 2>/dev/null || true)
  printf 'PORT %s %s\n' "$port" "${code:-FAIL}"
done

for project in F01_Public_Security F02_Public_Security \
  F03_Public_Security F04_Public_Security; do
  echo "--- ${project} ---"
  printf 'python_files='
  find "${project}/src/k3edge" -type f -name '*.py' 2>/dev/null | wc -l
  if [ -f "${project}/src/k3edge/config/thresholds.py" ]; then
    echo "thresholds=yes"
  else
    echo "thresholds=no"
  fi
  override="${project}/config/site.thresholds.json"
  if [ -f "$override" ]; then
    echo "override=yes"
    cat "$override"
  else
    echo "override=no"
  fi
done

echo "--- health ---"
for port in 18101 18102 18103 18104; do
  echo "PORT ${port}"
  curl -sS --max-time 3 \
    "http://127.0.0.1:${port}/api/health?token=demo-duty-token" || true
  echo
done
