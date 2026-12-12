import grp
import os
import pwd
import shutil
import subprocess
import sys

print("python:", sys.version.split()[0])

try:
    import onnxruntime as ort
    print("onnxruntime:", ort.__version__)
    print("ort_file:", ort.__file__)
    print("providers:", ort.get_available_providers())
except Exception as exc:
    print("onnxruntime: IMPORT FAILED:", exc)

try:
    import cv2
    print("cv2:", cv2.__version__)
except Exception as exc:
    print("cv2: IMPORT FAILED:", exc)

try:
    import numpy
    print("numpy:", numpy.__version__)
except Exception as exc:
    print("numpy: IMPORT FAILED:", exc)

try:
    import yaml
    print("yaml:", yaml.__version__)
except Exception as exc:
    print("yaml: IMPORT FAILED:", exc)

for tool in ("ffmpeg", "ffprobe"):
    path = shutil.which(tool)
    print(tool, ":", path or "MISSING")
    if path:
        out = subprocess.run([tool, "-version"], capture_output=True, text=True)
        lines = (out.stdout or out.stderr).splitlines()
        print("  ", lines[0] if lines else "")

for node in ("/dev/udma", "/dev/v2d_dev", "/dev/dma_heap/system"):
    exists = os.path.exists(node)
    readable = os.access(node, os.R_OK | os.W_OK) if exists else False
    print("dev:", node, "exists=" + str(exists), "rw=" + str(readable))

user = pwd.getpwuid(os.getuid()).pw_name
groups = [g.gr_name for g in grp.getgrall() if user in g.gr_mem]
groups.append(grp.getgrgid(pwd.getpwuid(os.getuid()).pw_gid).gr_name)
print("user:", user, "groups:", sorted(set(groups)))
