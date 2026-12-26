"""Shared test helpers: generate small media fixtures with ffmpeg/sips."""

from __future__ import annotations

import base64
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def run_ffmpeg(*args) -> None:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *map(str, args)],
        check=True, capture_output=True,
    )


def make_image(path: Path, width=120, height=80, color="red") -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg("-f", "lavfi", "-i", f"color=c={color}:s={width}x{height}",
               "-frames:v", "1", path)
    return path


def make_video(path: Path, seconds=1.0, width=160, height=120, creation_time=None) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    args = ["-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=10",
            "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if creation_time:
        args += ["-metadata", f"creation_time={creation_time}"]
    run_ffmpeg(*args, path)
    return path


def make_gif(path: Path, width=64, height=48) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg("-f", "lavfi", "-i", f"testsrc=size={width}x{height}:rate=10", "-t", "0.5", path)
    return path


TINY_WEBP = base64.b64decode("UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA")


def make_webp(path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(TINY_WEBP)
    return path


def make_heic(path: Path, width=400, height=300) -> bool:
    """Convert a generated JPEG to HEIC with sips. Returns False if unsupported."""
    path = Path(path)
    src = path.with_name(path.name + ".src.jpg")
    make_image(src, width, height, "green")
    proc = subprocess.run(["sips", "-s", "format", "heic", str(src), "--out", str(path)],
                          capture_output=True)
    src.unlink(missing_ok=True)
    return proc.returncode == 0 and path.exists() and path.stat().st_size > 0


def start_server(root: Path, cache: Path):
    """Start the app on an ephemeral port. Returns (server, app, base_url)."""
    from server import make_server

    server = make_server(root, cache, port=0)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                     daemon=True).start()
    return server, server.app, f"http://127.0.0.1:{server.server_address[1]}"


def image_dims(path: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    width, height = out.split(",")
    return int(width), int(height)
