#!/bin/bash
echo "---detection-dir---"
find /var/lib/models/detection -maxdepth 2 | head -40
echo "---review-dir---"
find /var/lib/models/review -maxdepth 2 | head -40
echo "---llm-dir---"
find /var/lib/models/llm -maxdepth 3 | head -40
echo "---ort-location---"
python3 -c "import onnxruntime, os; print(onnxruntime.__file__)"
python3 - <<'PY'
import onnxruntime as ort
print("providers", ort.get_available_providers())
print("build", ort.get_build_info())
PY
echo "---provider-libs---"
find /usr /opt -iname '*onnxruntime*' -o -iname '*spacemit*ep*' 2>/dev/null | head -30
echo "---pip-spacemit---"
python3 -m pip list 2>/dev/null | grep -iE 'spacemit|onnx|llama|mnn|ncnn' || true
echo "---llama-version---"
llama-cli --version 2>&1 | head -5
