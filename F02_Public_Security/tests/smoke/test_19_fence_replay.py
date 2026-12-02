"""Smoke 19: recorded-scene replay exports frames, video and JSON report."""
import json
import importlib.util
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        print("fence replay skipped (ffmpeg not installed)")
        return
    if importlib.util.find_spec("cv2") is None:
        print("fence replay skipped (opencv not installed)")
        return
    with tempfile.TemporaryDirectory(prefix="k3t19_") as tmp:
        tmp_path = Path(tmp)
        video = tmp_path / "input.mp4"
        subprocess.run([
            "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
            "-i", "testsrc=size=320x180:rate=5", "-t", "2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
        ], check=True)
        out = tmp_path / "result"
        proc = subprocess.run([
            sys.executable, str(ROOT / "scripts" / "replay_detect.py"),
            "--config", str(ROOT / "config" / "site.fence.yaml"),
            "--video", str(video), "--output", str(out),
            "--detector", "blob", "--max-frames", "2",
        ], capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stderr
        report = json.loads((out / "report.json").read_text(encoding="utf-8"))
        assert report["processed_frames"] == 2, report
        assert len(report["frames"]) == 2, report["frames"]
        assert (out / "frames" / "frame_0001.jpg").exists()
        assert (out / "annotated.mp4").stat().st_size > 0
        smooth = out / "annotated_smooth.mp4"
        render = subprocess.run([
            sys.executable, str(ROOT / "scripts" / "render_detection_video.py"),
            str(video), str(out / "report.json"), str(smooth),
            "--config", str(ROOT / "config" / "site.fence.yaml"),
        ], capture_output=True, text=True, timeout=60)
        assert render.returncode == 0, render.stderr
        probe = subprocess.check_output([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=avg_frame_rate,nb_frames",
            "-of", "json", str(smooth),
        ], text=True)
        stream = json.loads(probe)["streams"][0]
        assert stream["avg_frame_rate"] == "5/1", stream
        assert int(stream["nb_frames"]) == 10, stream
    print("fence replay ok")


if __name__ == "__main__":
    main()
