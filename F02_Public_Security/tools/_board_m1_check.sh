#!/bin/bash
echo "---events---"
curl -s -H 'X-Token: demo-duty-token' 'http://127.0.0.1:18996/api/events?page_size=20' \
  > /tmp/k3m1_events.json
python3 - <<'PY'
import json

data = json.load(open("/tmp/k3m1_events.json", encoding="utf-8"))["data"]
print("total", data["total"])
for e in data["items"]:
    print(e["scenario"], e["stage"], e["camera_id"],
          e.get("detail", {}).get("reason", ""))
PY
echo "---clips---"
ls /tmp/k3m1demo2/evidence/*.mp4 2>/dev/null | wc -l
for f in $(ls /tmp/k3m1demo2/evidence/*.mp4 2>/dev/null | head -2); do
  ffprobe -v error -show_entries format=duration,size -of csv=p=0 "$f"
done
echo "---cleanup---"
pkill -f 'run_demo.py --speed 0 --frames 300 --port 18996' || true
sleep 1
pgrep -af 'port 18996' || echo stopped
