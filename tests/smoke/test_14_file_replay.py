"""冒烟 14：录像文件回放源（ffmpeg 解码、时间戳、尺寸）。"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from k3edge.ingestion.file_replay import FileReplaySource  # noqa: E402


def main() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        print("file replay skipped (ffmpeg not installed)")
        return
    tmp = Path(tempfile.mkdtemp(prefix="k3t14_"))
    video = tmp / "clip.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-v", "error", "-f", "lavfi",
        "-i", "testsrc=size=320x180:rate=8", "-t", "1",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ], check=True)

    src = FileReplaySource("cam-test", str(video), width=160, height=90, fps=4)
    seen = []
    src.set_frame_sink(
        lambda data, width, height: seen.append((len(data), width, height)))
    frames = []
    for attempt in range(2):
        src = FileReplaySource(
            "cam-test", str(video), width=160, height=90, fps=4)
        src.set_frame_sink(
            lambda data, width, height: seen.append(
                (len(data), width, height)))
        src.open()
        frames = []
        for _ in range(3):
            fr = src.read()
            if fr is None:
                break
            frames.append(fr)
        src.close()
        if len(frames) == 3:
            break
        if attempt == 0:
            print("file replay retry")
    assert len(frames) == 3, "回放提前结束"
    assert frames[0].image.shape == (90, 160, 3), frames[0].image.shape
    assert frames[1].ts > frames[0].ts and frames[2].ts > frames[1].ts
    assert len(seen) >= 3, seen
    assert seen[0] == (160 * 90 * 3, 160, 90), seen[0]
    assert src.status()["state"] == "ok"
    print("file replay ok")


if __name__ == "__main__":
    main()
