"""SQLite-backed index of a folder tree of photos and videos."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat as stat_mod
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif"}
VIDEO_EXTS = {".mov", ".mp4", ".m4v"}
HEIC_EXTS = {".heic", ".heif"}
MEDIA_EXTS = IMAGE_EXTS | VIDEO_EXTS

SORTS = {
    "newest": "taken_at DESC, id DESC",
    "oldest": "taken_at ASC, id ASC",
    "name": "name COLLATE NOCASE ASC, id ASC",
}

COLUMNS = "id, rel_path, name, kind, ext, taken_at, width, height, duration, thumb_key"

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    rel_path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    ext TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime INTEGER NOT NULL,          -- source st_mtime_ns; with size, detects changes
    taken_at INTEGER NOT NULL,       -- epoch seconds, sort key
    width INTEGER,
    height INTEGER,
    duration REAL,                   -- seconds, videos only
    thumb_key TEXT NOT NULL          -- changes whenever size or mtime changes
);
CREATE INDEX IF NOT EXISTS idx_items_taken ON items(taken_at DESC, id);
"""

_NAME_TIME = re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})[_\-. ]?(\d{2})(\d{2})(\d{2})")
_NAME_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")


def make_thumb_key(rel_path: str, size: int, mtime_ns: int) -> str:
    return hashlib.sha1(f"{rel_path}|{size}|{mtime_ns}".encode()).hexdigest()[:16]


def timestamp_from_name(name: str) -> int | None:
    """Extract a capture timestamp embedded in a filename, interpreted as local time."""
    m = _NAME_TIME.search(name)
    if m:
        try:
            return int(datetime(*(int(g) for g in m.groups())).timestamp())
        except ValueError:
            pass
    m = _NAME_DATE.search(name)
    if m:
        try:
            return int(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3))).timestamp())
        except ValueError:
            pass
    return None


def _parse_iso(value) -> int | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = int(dt.timestamp())
    return ts if 315532800 <= ts <= 4102444800 else None  # 1980..2100


def _rotation(stream: dict) -> int:
    try:
        for side in stream.get("side_data_list") or []:
            if "rotation" in side:
                return int(round(float(side["rotation"])))
    except (TypeError, ValueError):
        pass
    try:
        return int(round(float((stream.get("tags") or {}).get("rotate", 0))))
    except (TypeError, ValueError):
        return 0


def _run_ffprobe(path: Path) -> dict:
    cmd = ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return json.loads(proc.stdout) if proc.returncode == 0 else {}
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return {}


def _sips_dims(path: Path) -> tuple[int, int] | None:
    try:
        proc = subprocess.run(
            ["sips", "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    mw = re.search(r"pixelWidth:\s*(\d+)", proc.stdout)
    mh = re.search(r"pixelHeight:\s*(\d+)", proc.stdout)
    if mw and mh and int(mw.group(1)) > 0 and int(mh.group(1)) > 0:
        return int(mw.group(1)), int(mh.group(1))
    return None


def probe_media(path: Path, kind: str, ext: str) -> dict:
    """Return width, height, duration, created (epoch seconds or None)."""
    data = _run_ffprobe(path)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = [s for s in streams if s.get("codec_type") == "video"]
    info = {"width": None, "height": None, "duration": None, "created": None}

    if video:
        stream = video[0]
        width, height = stream.get("width"), stream.get("height")
        if width and height and width > 0 and height > 0:
            if _rotation(stream) % 180 == 90:
                width, height = height, width
            info["width"], info["height"] = width, height

    if kind == "video":
        raw = fmt.get("duration") or (video[0].get("duration") if video else None)
        try:
            info["duration"] = float(raw) if raw not in (None, "N/A") else None
        except (TypeError, ValueError):
            pass

    created = _parse_iso((fmt.get("tags") or {}).get("creation_time"))
    if created is None and video:
        created = _parse_iso((video[0].get("tags") or {}).get("creation_time"))
    info["created"] = created

    # ffprobe sees the individual HEVC tiles of a HEIC grid, not the real image size.
    if kind == "image" and ext in HEIC_EXTS:
        dims = _sips_dims(path)
        if dims:
            info["width"], info["height"] = dims
        else:
            info["width"] = info["height"] = None
    return info


class Library:
    def __init__(self, root: Path, cache_dir: Path):
        self.root = Path(root).resolve()
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(self.cache_dir / "index.db"), check_same_thread=False, isolation_level=None
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- scanning -------------------------------------------------------

    def _walk(self) -> dict[str, tuple[Path, int, int]]:
        found: dict[str, tuple[Path, int, int]] = {}
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext not in MEDIA_EXTS:
                    continue
                path = Path(dirpath) / name
                try:
                    st = path.stat()
                except OSError:
                    continue
                if not stat_mod.S_ISREG(st.st_mode):
                    continue
                rel = path.relative_to(self.root).as_posix()
                found[rel] = (path, st.st_size, st.st_mtime_ns)
        return found

    def scan(self, on_progress=None) -> dict:
        """Reconcile the index with the filesystem, probing only new/changed files."""
        found = self._walk()
        with self._lock:
            existing = {
                row["rel_path"]: (row["size"], row["mtime"], row["thumb_key"])
                for row in self._conn.execute("SELECT rel_path, size, mtime, thumb_key FROM items")
            }

        removed = [rel for rel in existing if rel not in found]
        changed = [
            rel for rel, (_, size, mtime_ns) in found.items()
            if existing.get(rel, (None, None, None))[:2] != (size, mtime_ns)
        ]
        total = len(found)
        done = total - len(changed)
        if on_progress:
            on_progress(done, total)

        added = sum(1 for rel in changed if rel not in existing)
        updated = len(changed) - added

        def work(rel):
            path, size, mtime_ns = found[rel]
            ext = os.path.splitext(rel)[1].lower()
            kind = "video" if ext in VIDEO_EXTS else "image"
            return rel, kind, ext, probe_media(path, kind, ext)

        if changed:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(work, rel) for rel in changed]
                for future in as_completed(futures):
                    rel, kind, ext, info = future.result()
                    path, size, mtime_ns = found[rel]
                    name = path.name
                    taken_at = info["created"] or timestamp_from_name(name) or mtime_ns // 1_000_000_000
                    key = make_thumb_key(rel, size, mtime_ns)
                    with self._lock:
                        self._conn.execute(
                            """
                            INSERT INTO items (rel_path, name, kind, ext, size, mtime, taken_at,
                                               width, height, duration, thumb_key)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(rel_path) DO UPDATE SET
                                name=excluded.name, kind=excluded.kind, ext=excluded.ext,
                                size=excluded.size, mtime=excluded.mtime, taken_at=excluded.taken_at,
                                width=excluded.width, height=excluded.height,
                                duration=excluded.duration, thumb_key=excluded.thumb_key
                            """,
                            (rel, name, kind, ext, size, mtime_ns, taken_at,
                             info["width"], info["height"], info["duration"], key),
                        )
                    done += 1
                    if on_progress:
                        on_progress(done, total)

        if removed:
            with self._lock:
                self._conn.executemany(
                    "DELETE FROM items WHERE rel_path = ?", [(rel,) for rel in removed]
                )
            if on_progress:
                on_progress(total, total)

        return {"total": total, "added": added, "updated": updated,
                "removed": len(removed), "unchanged": total - len(changed)}

    # ---- queries --------------------------------------------------------

    def query(self, q: str = "", sort: str = "newest", kind: str = "all") -> list[dict]:
        order = SORTS.get(sort, SORTS["newest"])
        where: list[str] = []
        params: list = []
        q = (q or "").strip()
        if q:
            escaped = q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("lower(name) LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped}%")
        if kind in ("image", "video"):
            where.append("kind = ?")
            params.append(kind)
        sql = f"SELECT {COLUMNS} FROM items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order}"
        with self._lock:
            return [dict(row) for row in self._conn.execute(sql, params)]

    def get_item(self, item_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {COLUMNS} FROM items WHERE id = ?", (item_id,)
            ).fetchone()
        return dict(row) if row else None

    def all_items(self) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._conn.execute(f"SELECT {COLUMNS} FROM items")]

    def keys(self) -> set[str]:
        with self._lock:
            return {row["thumb_key"] for row in self._conn.execute("SELECT thumb_key FROM items")}

    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM items").fetchone()[0]
