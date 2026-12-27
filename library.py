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
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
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
CREATE TABLE IF NOT EXISTS ops (
    id INTEGER PRIMARY KEY,
    batch INTEGER NOT NULL,          -- joins the file moves of one rename/move so undo reverts them together
    old_path TEXT NOT NULL,
    new_path TEXT NOT NULL,
    at INTEGER NOT NULL,
    undone INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ops_batch ON ops(batch);
"""

_NAME_TIME = re.compile(r"(?<!\d)((?:19|20)\d{2})(\d{2})(\d{2})[_\-. ]?(\d{2})(\d{2})(\d{2})")
_NAME_DATE = re.compile(r"(?<!\d)((?:19|20)\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)")
_NON_NAME = re.compile(r"[\W_]+")


class OrganizeError(Exception):
    """A rename/move/undo failure that maps onto an HTTP status code."""

    def __init__(self, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def normalize_name(raw: str) -> str:
    """Turn free text into a lowercase, hyphen-separated filename stem."""
    text = unicodedata.normalize("NFC", str(raw or "")).lower()
    return _NON_NAME.sub("-", text).strip("-")


def dirname_of(rel_path: str) -> str:
    return rel_path.rsplit("/", 1)[0] if "/" in rel_path else ""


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
        # Serializes filesystem-changing work: scans/rebuilds take it for their whole run,
        # organize operations try-acquire it and report "busy" when a job is running.
        self.fs_lock = threading.Lock()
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

    def query(self, q: str = "", sort: str = "newest", kind: str = "all",
              folder: str = "") -> list[dict]:
        order = SORTS.get(sort, SORTS["newest"])
        where: list[str] = []
        params: list = []
        q = (q or "").strip()
        if q:
            escaped = q.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append("lower(rel_path) LIKE ? ESCAPE '\\'")
            params.append(f"%{escaped}%")
        if kind in ("image", "video"):
            where.append("kind = ?")
            params.append(kind)
        sql = f"SELECT {COLUMNS} FROM items"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order}"
        with self._lock:
            rows = [dict(row) for row in self._conn.execute(sql, params)]
        if folder:
            rows = [row for row in rows if dirname_of(row["rel_path"]) == folder]
        return rows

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

    def folders(self) -> list[str]:
        with self._lock:
            rels = [row[0] for row in self._conn.execute("SELECT rel_path FROM items")]
        return sorted({dirname_of(rel) for rel in rels} - {""})

    # ---- organizing -----------------------------------------------------

    @contextmanager
    def _exclusive(self):
        if not self.fs_lock.acquire(blocking=False):
            raise OrganizeError("busy", 409)
        try:
            yield
        finally:
            self.fs_lock.release()

    @staticmethod
    def _join(folder: str, name: str) -> str:
        return f"{folder}/{name}" if folder else name

    def _require_item(self, item_id: int) -> dict:
        item = self.get_item(item_id)
        if item is None:
            raise OrganizeError("Item not found", 404)
        if not (self.root / item["rel_path"]).is_file():
            raise OrganizeError("File not found on disk; rescan first", 404)
        return item

    def _selected_items(self, ids) -> list[dict]:
        if not isinstance(ids, list) or not ids:
            raise OrganizeError("No items selected")
        items: list[dict] = []
        seen: set[int] = set()
        for item_id in ids:
            if not isinstance(item_id, int) or isinstance(item_id, bool):
                raise OrganizeError("Item ids must be integers")
            if item_id in seen:
                continue
            seen.add(item_id)
            items.append(self._require_item(item_id))
        return items

    def companions(self, rel_path: str) -> list[str]:
        """Other non-hidden files in the same folder sharing the base name."""
        name = rel_path.rsplit("/", 1)[-1]
        stem = os.path.splitext(name)[0].casefold()
        try:
            entries = list(os.scandir(self.root / dirname_of(rel_path)))
        except OSError:
            return []
        found = [
            entry.name for entry in entries
            if entry.name != name and not entry.name.startswith(".")
            and entry.is_file() and os.path.splitext(entry.name)[0].casefold() == stem
        ]
        return sorted(found)

    def _units(self, items: list[dict], include_companions: bool) -> list[tuple[str, list[str]]]:
        """Group selected items into (folder, member filenames) units.

        With companions on, same-base-name files join the unit and any companion
        that was itself selected is skipped later so it is only renamed once.
        """
        claimed: set[int] = set()
        units: list[tuple[str, list[str]]] = []
        for item in items:
            if item["id"] in claimed:
                continue
            rel = item["rel_path"]
            folder = dirname_of(rel)
            name = item["name"]
            members = [name] + (self.companions(rel) if include_companions else [])
            if include_companions:
                for other in members[1:]:
                    with self._lock:
                        row = self._conn.execute(
                            "SELECT id FROM items WHERE rel_path = ?",
                            (self._join(folder, other),),
                        ).fetchone()
                    if row is not None:
                        claimed.add(row[0])
            units.append((folder, members))
        return units

    def _dir_entries(self, folder_abs: Path) -> dict[str, str]:
        """Map case-folded entry name -> absolute path for one directory."""
        try:
            return {e.name.casefold(): str(folder_abs / e.name) for e in os.scandir(folder_abs)}
        except OSError:
            return {}

    def _clean_stem(self, raw, ext: str) -> str:
        text = str(raw or "").strip()
        if ext and text.lower().endswith(ext.lower()) and len(text) > len(ext):
            text = text[: -len(ext)]
        stem = normalize_name(text)
        if not stem:
            raise OrganizeError("Name must include letters or numbers")
        return stem

    @staticmethod
    def _clean_folder(folder) -> str:
        if not isinstance(folder, str):
            raise OrganizeError("Folder must be text")
        text = folder.strip()
        if "\0" in text or ":" in text:
            raise OrganizeError("Folder names cannot contain ':'")
        parts = []
        for segment in text.split("/"):
            if not segment:
                continue
            if segment in (".", "..") or segment.startswith("."):
                raise OrganizeError("Folder cannot use '.'/'..' or hidden names")
            parts.append(segment)
        return "/".join(parts)

    def _targets(self, stem: str, names: list[str]) -> list[str]:
        targets = [stem + os.path.splitext(name)[1] for name in names]
        for target in targets:
            if len(target.encode("utf-8")) > 255:
                raise OrganizeError("Name is too long")
        return targets

    def _conflicts(self, folder: str, old_names: list[str], new_names: list[str]) -> list[str]:
        entries = self._dir_entries(self.root / folder)
        own = {name.casefold() for name in old_names}
        return [name for name in new_names
                if name.casefold() in entries and name.casefold() not in own]

    def _suggest_stem(self, folder: str, old_names: list[str], base: str) -> str:
        for number in range(2, 10000):
            candidate = f"{base}-{number}"
            try:
                targets = self._targets(candidate, old_names)
            except OrganizeError:
                break
            if not self._conflicts(folder, old_names, targets):
                return candidate
        raise OrganizeError("No free name is available", 409)

    def _apply_moves(self, pairs: list[tuple[str, str]], create_dirs: bool = False) -> None:
        """Move files on disk as one all-or-nothing batch via temporary names.

        `pairs` holds (old_rel_path, new_rel_path). A destination that exists and
        is not itself a source aborts the batch before anything is touched.
        Sources are first renamed to hidden temp names in their own folder and
        only then to their targets, so case-only renames, swaps inside the batch
        and rollback after a partial failure are all safe.
        """
        if not pairs:
            return
        srcs = [self.root / old for old, _ in pairs]
        dsts = [self.root / new for _, new in pairs]
        src_keys = {str(path).casefold() for path in srcs}
        if len(src_keys) != len(srcs) or len({str(p).casefold() for p in dsts}) != len(dsts):
            raise OrganizeError("Duplicate source or target file", 400)
        for src in srcs:
            if not src.is_file():
                raise OrganizeError(f"File not found: {src.name}", 404)

        conflicts: list[str] = []
        for dst in dsts:
            parent = dst.parent
            if create_dirs:
                try:
                    parent.mkdir(parents=True, exist_ok=True)
                except OSError:
                    raise OrganizeError("Could not create the destination folder", 400) from None
            if not parent.is_dir():
                raise OrganizeError("Destination folder not found", 400)
            existing = self._dir_entries(parent).get(dst.name.casefold())
            if existing is not None and str(existing).casefold() not in src_keys:
                conflicts.append(dst.name)
        if conflicts:
            raise OrganizeError("A file with that name already exists", 409, conflicts=conflicts)
        for src, dst in zip(srcs, dsts):
            try:
                if os.stat(src.parent).st_dev != os.stat(dst.parent).st_dev:
                    raise OrganizeError("Cannot move files across volumes", 400)
            except OSError:
                raise OrganizeError("Destination folder not found", 400) from None

        tmps = [src.with_name(f".qiv-tmp-{uuid.uuid4().hex}") for src in srcs]
        moved = placed = 0
        try:
            for i in range(len(pairs)):
                os.rename(srcs[i], tmps[i])
                moved += 1
            for i in range(len(pairs)):
                os.rename(tmps[i], dsts[i])
                placed += 1
        except OSError as exc:
            for i in range(placed):
                try:
                    os.rename(dsts[i], tmps[i])
                except OSError:
                    pass
            for i in range(moved):
                if os.path.lexists(tmps[i]):
                    try:
                        os.rename(tmps[i], srcs[i])
                    except OSError:
                        pass
            raise OrganizeError(f"Rename failed: {exc.strerror or exc}", 500) from None

    def _update_paths(self, pairs: list[tuple[str, str]]) -> None:
        with self._lock:
            ids = {}
            for old, _ in pairs:
                row = self._conn.execute(
                    "SELECT id FROM items WHERE rel_path = ?", (old,)).fetchone()
                if row is not None:
                    ids[old] = row[0]
            if not ids:
                return
            # Two steps so swapped/permuted rel_path values never collide with UNIQUE.
            temp = f".qiv-tmp-{uuid.uuid4().hex}"
            self._conn.execute("BEGIN")
            try:
                for row_id in ids.values():
                    self._conn.execute("UPDATE items SET rel_path = ? WHERE id = ?",
                                       (f"{temp}-{row_id}", row_id))
                for old, new in pairs:
                    if old in ids:
                        self._conn.execute(
                            "UPDATE items SET rel_path = ?, name = ? WHERE id = ?",
                            (new, new.rsplit("/", 1)[-1], ids[old]))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def _record_ops(self, pairs: list[tuple[str, str]]) -> int:
        with self._lock:
            batch = self._conn.execute(
                "SELECT COALESCE(MAX(batch), 0) + 1 FROM ops").fetchone()[0]
            now = int(time.time())
            self._conn.executemany(
                "INSERT INTO ops (batch, old_path, new_path, at) VALUES (?, ?, ?, ?)",
                [(batch, old, new, now) for old, new in pairs],
            )
        return batch

    @staticmethod
    def _files(pairs: list[tuple[str, str]]) -> list[dict]:
        return [{"from": old, "to": new} for old, new in pairs]

    def rename_item(self, item_id: int, name: str, include_companions: bool = True) -> list[dict]:
        with self._exclusive():
            item = self._require_item(item_id)
            rel = item["rel_path"]
            folder = dirname_of(rel)
            members = [item["name"]] + (self.companions(rel) if include_companions else [])
            stem = self._clean_stem(name, item["ext"])
            targets = self._targets(stem, members)
            if targets == members:
                raise OrganizeError("That is already the name")
            if self._conflicts(folder, members, targets):
                suggested = self._suggest_stem(folder, members, stem)
                raise OrganizeError("A file with that name already exists", 409,
                                    suggested=suggested)
            pairs = [(self._join(folder, old), self._join(folder, new))
                     for old, new in zip(members, targets)]
            self._apply_moves(pairs)
            self._update_paths(pairs)
            self._record_ops(pairs)
            return self._files(pairs)

    def _move_units(self, items: list[dict], folder: str,
                    include_companions: bool) -> list[dict]:
        folder = self._clean_folder(folder)
        target = self.root / folder
        try:
            resolved = target.resolve()
        except OSError:
            raise OrganizeError("Invalid folder", 400) from None
        if not resolved.is_relative_to(self.root):
            raise OrganizeError("Folder must be inside the library", 400)
        units = self._units(items, include_companions)
        if any(src == folder for src, _ in units):
            raise OrganizeError("Some items are already in that folder")
        pairs = [(self._join(src, name), self._join(folder, name))
                 for src, members in units for name in members]
        entries = self._dir_entries(target)
        src_keys = {str(self.root / old).casefold() for old, _ in pairs}
        taken: set[str] = set()
        conflicts: list[str] = []
        for _, new in pairs:
            name = new.rsplit("/", 1)[-1]
            key = name.casefold()
            existing = entries.get(key)
            if (existing is not None and str(existing).casefold() not in src_keys) or key in taken:
                conflicts.append(name)
            taken.add(key)
        if conflicts:
            raise OrganizeError("The folder already contains files with these names", 409,
                                conflicts=sorted(set(conflicts)))
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise OrganizeError("Could not create that folder", 400) from None
        self._apply_moves(pairs)
        self._update_paths(pairs)
        self._record_ops(pairs)
        return self._files(pairs)

    def move_item(self, item_id: int, folder: str, include_companions: bool = True) -> list[dict]:
        with self._exclusive():
            return self._move_units([self._require_item(item_id)], folder, include_companions)

    def move_many(self, ids, folder: str, include_companions: bool = True) -> list[dict]:
        with self._exclusive():
            if not isinstance(folder, str):
                raise OrganizeError("Folder must be text")
            return self._move_units(self._selected_items(ids), folder, include_companions)

    def _plan_rename_many(self, items: list[dict], base, include_companions: bool) -> list[tuple[str, str]]:
        if not isinstance(base, str):
            raise OrganizeError("Name must be text")
        stem_base = normalize_name(base)
        if not stem_base:
            raise OrganizeError("Name must include letters or numbers")
        units = self._units(items, include_companions)
        width = max(2, len(str(len(units))))
        taken = {folder: {name.casefold() for name in self._dir_entries(self.root / folder)}
                 for folder, _ in units}
        for folder, members in units:
            taken[folder].difference_update(name.casefold() for name in members)
        pairs: list[tuple[str, str]] = []
        for index, (folder, members) in enumerate(units, 1):
            number = index
            while True:
                targets = self._targets(f"{stem_base}-{number:0{width}d}", members)
                if not any(target.casefold() in taken[folder] for target in targets):
                    break
                number += 1
            taken[folder].update(target.casefold() for target in targets)
            pairs.extend((self._join(folder, old), self._join(folder, new))
                         for old, new in zip(members, targets))
        return pairs

    def plan_rename_many(self, ids, base, include_companions: bool = True) -> list[dict]:
        with self._exclusive():
            items = self._selected_items(ids)
            pairs = self._plan_rename_many(items, base, include_companions)
            for old, _ in pairs:
                if not (self.root / old).is_file():
                    raise OrganizeError("File not found on disk; rescan first", 404)
            return self._files(pairs)

    def rename_many(self, ids, base, include_companions: bool = True) -> list[dict]:
        with self._exclusive():
            items = self._selected_items(ids)
            pairs = self._plan_rename_many(items, base, include_companions)
            self._apply_moves(pairs)
            self._update_paths(pairs)
            self._record_ops(pairs)
            return self._files(pairs)

    def undo_count(self) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT batch FROM ops WHERE undone = 0 ORDER BY batch DESC LIMIT 1").fetchone()
            if row is None:
                return 0
            return self._conn.execute(
                "SELECT COUNT(*) FROM ops WHERE batch = ? AND undone = 0", (row[0],)
            ).fetchone()[0]

    def undo_last(self) -> list[dict]:
        with self._exclusive():
            with self._lock:
                row = self._conn.execute(
                    "SELECT batch FROM ops WHERE undone = 0 ORDER BY batch DESC LIMIT 1"
                ).fetchone()
                if row is None:
                    raise OrganizeError("Nothing to undo", 404)
                batch = row[0]
                restore = [
                    (r["new_path"], r["old_path"])
                    for r in self._conn.execute(
                        "SELECT old_path, new_path FROM ops WHERE batch = ? ORDER BY id DESC",
                        (batch,),
                    )
                ]
            if any(not (self.root / cur).is_file() for cur, _ in restore):
                raise OrganizeError("Can't undo: a file has been moved or removed", 409)
            try:
                self._apply_moves(restore, create_dirs=True)
            except OrganizeError as exc:
                if exc.status == 409:
                    raise OrganizeError("Can't undo: an original name is in use again", 409,
                                        conflicts=exc.extra.get("conflicts", [])) from None
                raise
            self._update_paths(restore)
            with self._lock:
                self._conn.execute("UPDATE ops SET undone = 1 WHERE batch = ?", (batch,))
            return self._files(restore)
