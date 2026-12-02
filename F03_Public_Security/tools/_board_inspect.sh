#!/bin/bash
echo "---models---"
ls -la /var/lib/models
echo "---rtmpose---"
ls -la /var/lib/models/rtmpose-t
echo "---vlm---"
ls -laR /var/lib/models/vlm/Qwen3VL 2>/dev/null | head -60
echo "---size---"
du -sh /var/lib/models/* 2>/dev/null
echo "---dev---"
ls /dev 2>/dev/null | grep -iE 'npu|dsp|mpp|vpu' || true
echo "---runtime---"
python3 - <<'PY'
for mod in ("onnxruntime", "onnx", "transformers", "torch"):
    try:
        m = __import__(mod)
        print(mod, getattr(m, "__version__", "?"))
        if mod == "onnxruntime":
            print("providers", m.get_available_providers())
    except Exception as e:
        print(mod, "missing:", e)
PY
echo "---npu-cli---"
command -v spacemit-ort || true
command -v axclrt_cli || true
command -v rknn_server || true
dpkg -l 2>/dev/null | grep -iE 'onnx|npu|spacemit' | head -20 || true
