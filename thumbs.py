"""Thumbnail and preview generation backed by an on-disk cache."""

from __future__ import annotations

import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

THUMB_SIZE = 640
THUMB_QUALITY = 70
THUMB_QSCALE = 4
PREVIEW_SIZE = 2560
PREVIEW_QUALITY = 82
PREVIEW_QSCALE = 2
NO_FFMPEG_IMAGE_EXTS = {".heic", ".heif"}  # ffmpeg cannot decode HEIC grid images; sips only


class ThumbError(Exception):
    pass


def _scale_filter(size: int) -> str:
    return f"scale='min({size},iw)':'min({size},ih)':force_original_aspect_ratio=decrease"


def _run(cmd: list[str]) -> bool:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _valid(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0


def _make_image_sips(src: Path, out: Path, size: int, quality: int) -> bool:
    cmd = ["sips", "-Z", str(size), "-s", "format", "jpeg",
           "-s", "formatOptions", str(quality), str(src), "--out", str(out)]
    return _run(cmd) and _valid(out)


def _make_image_ffmpeg(src: Path, out: Path, size: int, qscale: int) -> bool:
    cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(src), "-frames:v", "1", "-an",
           "-vf", _scale_filter(size), "-q:v", str(qscale), str(out)]
    return _run(cmd) and _valid(out)


def _make_image(src: Path, ext: str, out: Path, size: int, quality: int, qscale: int) -> bool:
    if _make_image_sips(src, out, size, quality):
        return True
    out.unlink(missing_ok=True)
    if ext in NO_FFMPEG_IMAGE_EXTS:
        return False
    return _make_image_ffmpeg(src, out, size, qscale)


def _make_video_frame(src: Path, out: Path, size: int, duration: float | None) -> bool:
    seek = min(1.0, duration / 2.0) if duration and duration > 0 else 0.0

    def attempt(at: float) -> bool:
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", str(src),
               "-frames:v", "1", "-an", "-vf", _scale_filter(size),
               "-q:v", str(THUMB_QSCALE), str(out)]
        return _run(cmd) and _valid(out)

    if attempt(seek):
        return True
    out.unlink(missing_ok=True)
    return seek > 0 and attempt(0.0)


class Thumbnails:
    def __init__(self, cache_dir: Path):
        self.thumbs_dir = Path(cache_dir) / "thumbs"
        self.previews_dir = Path(cache_dir) / "previews"
        self.thumbs_dir.mkdir(parents=True, exist_ok=True)
        self.previews_dir.mkdir(parents=True, exist_ok=True)
        self._sem = threading.Semaphore(4)  # caps concurrent sips/ffmpeg processes
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}

    def thumb_path(self, key: str) -> Path:
        return self.thumbs_dir / f"{key}.jpg"

    def preview_path(self, key: str) -> Path:
        return self.previews_dir / f"{key}.jpg"

    def _lock_for(self, name: str) -> threading.Lock:
        with self._lock:
            return self._key_locks.setdefault(name, threading.Lock())

    def _ensure(self, path: Path, lock_name: str, produce) -> Path:
        if _valid(path):
            return path
        with self._lock_for(lock_name):
            if _valid(path):
                return path
            tmp = path.with_name(f".tmp-{threading.get_ident()}-{path.name}")
            try:
                with self._sem:
                    ok = produce(tmp)
                if not ok or not _valid(tmp):
                    raise ThumbError(f"could not generate {path.name}")
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
        return path

    @staticmethod
    def _size(item: dict, limit: int) -> int:
        dims = [item.get("width"), item.get("height")]
        if all(dims):
            return min(limit, max(dims))
        return limit

    def ensure_thumb(self, src: Path, item: dict) -> Path:
        src = Path(src)
        key = item["thumb_key"]
        size = self._size(item, THUMB_SIZE)
        if item["kind"] == "video":
            produce = lambda out: _make_video_frame(src, out, size, item.get("duration"))
        else:
            produce = lambda out: _make_image(
                src, item["ext"], out, size, THUMB_QUALITY, THUMB_QSCALE
            )
        return self._ensure(self.thumb_path(key), f"t:{key}", produce)

    def ensure_preview(self, src: Path, item: dict) -> Path:
        src = Path(src)
        key = item["thumb_key"]
        size = self._size(item, PREVIEW_SIZE)
        produce = lambda out: _make_image(
            src, item["ext"], out, size, PREVIEW_QUALITY, PREVIEW_QSCALE
        )
        return self._ensure(self.preview_path(key), f"p:{key}", produce)

    def cleanup(self, valid_keys: set[str]) -> None:
        """Delete cached files whose source item no longer exists."""
        for folder in (self.thumbs_dir, self.previews_dir):
            for path in folder.iterdir():
                if path.name.startswith("."):
                    continue
                if path.suffix == ".jpg" and path.stem in valid_keys:
                    continue
                try:
                    path.unlink()
                except OSError:
                    pass

    def rebuild(self, root: Path, items: list[dict], on_progress=None) -> int:
        """Clear the cache and regenerate every thumbnail. Returns the failure count."""
        for folder in (self.thumbs_dir, self.previews_dir):
            for path in folder.iterdir():
                try:
                    path.unlink()
                except OSError:
                    pass
        total = len(items)
        if on_progress:
            on_progress(0, total)
        state = {"done": 0, "errors": 0}
        lock = threading.Lock()

        def work(item: dict) -> None:
            failed = False
            try:
                self.ensure_thumb(Path(root) / item["rel_path"], item)
            except Exception:
                failed = True
            with lock:
                state["done"] += 1
                state["errors"] += failed
                if on_progress:
                    on_progress(state["done"], total)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(work, items))
        return state["errors"]
