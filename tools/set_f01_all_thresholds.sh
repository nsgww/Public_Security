#!/usr/bin/env bash
set -eu

curl -sS -X PUT \
  'http://127.0.0.1:18101/api/thresholds?camera_id=cam-f01&scenario=F01&token=demo-admin-token' \
  -H 'Content-Type: application/json' \
  --data-binary '{"warn_n":20,"warn_s":10,"esc_n":30,"esc_s":15,"rec_n":15,"rec_s":20,"queue_warn_n":20,"queue_warn_s":10,"queue_esc_n":30,"queue_esc_s":15,"queue_rec_n":15,"queue_rec_s":20}'
echo

curl -sS \
  'http://127.0.0.1:18101/api/thresholds?camera_id=cam-f01&token=demo-duty-token'
echo

curl -sS \
  'http://127.0.0.1:18101/api/health?token=demo-duty-token'
echo
