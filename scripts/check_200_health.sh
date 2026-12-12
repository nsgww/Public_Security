#!/bin/bash
for port in 18101 18102 18103; do
  echo "== $port =="
  curl -s "http://127.0.0.1:${port}/api/health" | python3 -c "
import sys, json
d = json.load(sys.stdin)['data']
s = d['sources'][0]
keys = ['camera_id', 'state', 'source', 'detector_model', 'inference_ms',
        'inference_error', 'preview_fps', 'preview_frames_out']
print({k: s.get(k) for k in keys})
"
done
