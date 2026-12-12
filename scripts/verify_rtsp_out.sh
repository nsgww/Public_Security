#!/bin/bash
set -x
ffmpeg -version 2>&1 | head -1
gst-inspect-1.0 openh264enc 2>&1 | head -2
gst-inspect-1.0 rtph264pay 2>&1 | head -2
gst-inspect-1.0 souphttpsrc 2>&1 | head -2
gst-inspect-1.0 jpegdec 2>&1 | head -2
echo bianbu | sudo -S systemctl reset-failed f01-rtsp-output@F01.service
echo bianbu | sudo -S systemctl restart f01-rtsp-output@F01.service
sleep 6
systemctl is-active f01-rtsp-output@F01.service
ss -tlnp 2>/dev/null | grep 8554
