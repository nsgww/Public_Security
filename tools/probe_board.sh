#!/bin/bash
echo bianbu | sudo -S chown -R bianbu:bianbu /opt/Public_Security 2>/dev/null
ls -ld /opt/Public_Security
pip3 --version 2>&1 | head -1
python3 -c 'import cv2; print("cv2", cv2.__version__)' 2>&1 | tail -1
python3 -c 'import numpy; print("numpy", numpy.__version__)' 2>&1 | tail -1
python3 -c 'import yaml; print("pyyaml ok")' 2>&1 | tail -1
which ffmpeg ffprobe || echo no-ffmpeg
python3 -m venv --help >/dev/null 2>&1 && echo venv-ok || echo venv-missing
curl -sI --max-time 5 https://pypi.org/simple/ 2>&1 | head -1 || echo no-internet
