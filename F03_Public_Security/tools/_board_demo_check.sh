#!/bin/bash
# M0 板上验收：run_demo 启动后健康/事件/信控回读检查
set -e
cd /opt/Public_Security

DATA_DIR=$(mktemp -d /tmp/k3demo.XXXXXX)
nohup python3 scripts/run_demo.py --speed 0 --frames 200 --port 18990 --data "$DATA_DIR" \
  > /tmp/k3demo.log 2>&1 &
PID=$!
echo "[check] demo pid=$PID data=$DATA_DIR"

sleep 5
echo "[check] health t+5s:"
curl -s http://127.0.0.1:18990/api/health
echo

sleep 25
echo "[check] health t+30s:"
curl -s http://127.0.0.1:18990/api/health
echo
echo "[check] events:"
curl -s -H "X-Token: demo-duty-token" "http://127.0.0.1:18990/api/events?page_size=20"
echo
echo "[check] signal readback:"
curl -s -H "X-Token: demo-traffic-token" http://127.0.0.1:18990/api/signal/readback
echo

kill "$PID" 2>/dev/null || true
sleep 1
echo "[check] log tail:"
tail -6 /tmp/k3demo.log
