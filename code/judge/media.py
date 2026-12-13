"""Images and video frames the model can see. Frames are cut with ffmpeg at the
first frame and at each reported segment boundary, and cached on disk."""
from __future__ import annotations

import base64
import shutil
import subprocess
import threading
from pathlib import Path

_locks: dict = {}
_guard = threading.Lock()

FRAME_DIR = Path(__file__).resolve().parents[1] / "cache" / "frames"


def image_block(path: Path) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                         "data": base64.standard_b64encode(path.read_bytes()).decode("ascii")}}


def frame_times(segments: list[dict], limit: int = 6) -> list[float]:
    """Seconds to sample: the opening plus the start of each later segment."""
    times = sorted({0.0} | {round(s["segment_start_ms"] / 1000, 2) for s in segments})
    return times[:limit]


def video_frames(path: Path, times: list[float]) -> list[tuple[float, Path]]:
    if shutil.which("ffmpeg") is None:
        return []
    out = []
    target = FRAME_DIR / path.stem
    target.mkdir(parents=True, exist_ok=True)
    with _guard:
        lock = _locks.setdefault(path.stem, threading.Lock())
    with lock:
        return _frames(path, times, target)


def _frames(path: Path, times: list[float], target: Path) -> list[tuple[float, Path]]:
    out = []
    for t in times:
        f = target / f"{t:06.2f}.jpg"
        if not f.exists():
            # a frame just after the boundary, so the shot that the segment opens on is the one shown
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", f"{t + 0.15:.2f}", "-i", str(path), "-frames:v", "1",
                            "-vf", "scale='min(768,iw)':-2", "-q:v", "4", str(f)], check=False, timeout=60)
        if f.exists() and f.stat().st_size > 0:
            out.append((t, f))
    return out
