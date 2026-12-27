"""Local web server for quick-imageview."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from library import Library, OrganizeError
from thumbs import ThumbError, Thumbnails

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
CONTENT_TYPES = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".gif": "image/gif", ".webp": "image/webp",
    ".heic": "image/heic", ".heif": "image/heif",
    ".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/mp4",
}
CHUNK_SIZE = 256 * 1024


def parse_range(header: str, size: int) -> tuple[int, int]:
    """Parse a single-range `bytes=` header into inclusive (start, end)."""
    header = (header or "").strip()
    if not header.lower().startswith("bytes=") or size <= 0:
        raise ValueError("unsupported range")
    spec = header[6:].split(",", 1)[0].strip()
    first, sep, last = spec.partition("-")
    if not sep:
        raise ValueError("malformed range")
    try:
        if first == "":
            suffix = int(last)
            if suffix <= 0:
                raise ValueError("bad suffix")
            start, end = max(0, size - suffix), size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
    except ValueError:
        raise ValueError("malformed range") from None
    if start < 0 or start >= size or end < start:
        raise ValueError("unsatisfiable range")
    return start, min(end, size - 1)


class Jobs:
    """Runs at most one background scan or thumbnail rebuild at a time."""

    def __init__(self, library: Library, thumbs: Thumbnails):
        self.library = library
        self.thumbs = thumbs
        self._lock = threading.Lock()
        self._idle = threading.Event()
        self._idle.set()
        self._state = {
            "busy": False, "job": None,
            "scan_done": 0, "scan_total": 0,
            "thumbs_done": 0, "thumbs_total": 0,
            "error": None,
        }

    def _begin(self, job: str) -> bool:
        with self._lock:
            if self._state["busy"]:
                return False
            self._state.update(busy=True, job=job, scan_done=0, scan_total=0,
                               thumbs_done=0, thumbs_total=0, error=None)
            self._idle.clear()
            return True

    def _finish(self) -> None:
        with self._lock:
            self._state.update(busy=False, job=None)
            self._idle.set()

    def _update(self, **fields) -> None:
        with self._lock:
            self._state.update(fields)

    def start_scan(self) -> bool:
        if not self._begin("scan"):
            return False
        threading.Thread(target=self._scan, daemon=True).start()
        return True

    def _scan(self) -> None:
        try:
            with self.library.fs_lock:
                self.library.scan(on_progress=lambda d, t: self._update(scan_done=d, scan_total=t))
                self.thumbs.cleanup(self.library.keys())
        except Exception as exc:
            self._update(error=str(exc))
        finally:
            self._finish()

    def start_rebuild(self) -> bool:
        if not self._begin("rebuild"):
            return False
        items = self.library.all_items()
        self._update(thumbs_total=len(items))
        threading.Thread(target=self._rebuild, args=(items,), daemon=True).start()
        return True

    def _rebuild(self, items: list[dict]) -> None:
        try:
            with self.library.fs_lock:
                self.thumbs.rebuild(self.library.root, items,
                                    on_progress=lambda d, t: self._update(thumbs_done=d, thumbs_total=t))
        except Exception as exc:
            self._update(error=str(exc))
        finally:
            self._finish()

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._state)

    def wait(self, timeout: float | None = None) -> bool:
        return self._idle.wait(timeout)


class App:
    def __init__(self, root: Path, cache_dir: Path):
        self.library = Library(root, cache_dir)
        self.thumbs = Thumbnails(cache_dir)
        self.jobs = Jobs(self.library, self.thumbs)

    def close(self) -> None:
        self.library.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 60

    @property
    def app(self) -> App:
        return self.server.app

    def log_message(self, format, *args):  # noqa: A002 - base class signature
        pass

    # ---- responses ------------------------------------------------------

    def _send_bytes(self, data: bytes, content_type: str, status: int = 200,
                    headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj, status: int = 200) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode()
        self._send_bytes(body, "application/json", status, {"Cache-Control": "no-store"})

    def _status(self) -> dict:
        return {**self.app.jobs.snapshot(),
                "item_count": self.app.library.count(),
                "undo_count": self.app.library.undo_count(),
                "root": str(self.app.library.root)}

    # ---- GET ------------------------------------------------------------

    def do_GET(self):
        try:
            self._route_get()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _route_get(self) -> None:
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        if path == "/api/status":
            self._send_json(self._status())
        elif path == "/api/items":
            q = (query.get("q") or [""])[0]
            sort = (query.get("sort") or ["newest"])[0]
            kind = (query.get("kind") or ["all"])[0]
            folder = (query.get("folder") or [""])[0]
            self._send_json({"items": self.app.library.query(q, sort, kind, folder),
                             "total": self.app.library.count(),
                             "folders": self.app.library.folders()})
        elif path.startswith("/api/items/") and path.endswith("/companions"):
            tail = path[len("/api/items/"):-len("/companions")]
            item = self._item_from_tail(tail)
            if item is None:
                self._send_json({"error": "not found"}, 404)
            else:
                self._send_json({"files": self.app.library.companions(item["rel_path"])})
        elif path.startswith("/api/thumb/"):
            self._serve_generated(path[len("/api/thumb/"):], preview=False)
        elif path.startswith("/api/preview/"):
            self._serve_generated(path[len("/api/preview/"):], preview=True)
        elif path.startswith("/api/media/"):
            self._serve_media(path[len("/api/media/"):])
        elif path in STATIC_FILES:
            self._serve_static(path)
        else:
            self._send_json({"error": "not found"}, 404)

    def _item_from_tail(self, tail: str) -> dict | None:
        if not (tail.isascii() and tail.isdigit()):
            return None
        return self.app.library.get_item(int(tail))

    def _serve_static(self, path: str) -> None:
        name, content_type = STATIC_FILES[path]
        try:
            data = (STATIC_DIR / name).read_bytes()
        except OSError:
            return self._send_json({"error": "not found"}, 404)
        self._send_bytes(data, content_type, 200, {"Cache-Control": "no-cache"})

    def _serve_generated(self, tail: str, preview: bool) -> None:
        item = self._item_from_tail(tail)
        if item is None or (preview and item["kind"] != "image"):
            return self._send_json({"error": "not found"}, 404)
        src = self.app.library.root / item["rel_path"]
        if not src.is_file():
            return self._send_json({"error": "file not found"}, 404)
        try:
            if preview:
                path = self.app.thumbs.ensure_preview(src, item)
            else:
                path = self.app.thumbs.ensure_thumb(src, item)
            data = path.read_bytes()
        except (ThumbError, OSError):
            return self._send_json({"error": "could not generate image"}, 500)
        self._send_bytes(data, "image/jpeg", 200,
                         {"Cache-Control": "private, max-age=31536000, immutable"})

    def _serve_media(self, tail: str) -> None:
        item = self._item_from_tail(tail)
        if item is None:
            return self._send_json({"error": "not found"}, 404)
        path = self.app.library.root / item["rel_path"]
        try:
            handle = open(path, "rb")
        except OSError:
            return self._send_json({"error": "file not found"}, 404)

        with handle:
            size = os.fstat(handle.fileno()).st_size
            range_header = self.headers.get("Range")
            if range_header:
                try:
                    start, end = parse_range(range_header, size)
                except ValueError:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            else:
                start, end, status = 0, size - 1, 200

            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type",
                             CONTENT_TYPES.get(item["ext"], "application/octet-stream"))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-cache")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()

            remaining = length
            if not remaining:
                return
            handle.seek(start)
            while remaining > 0:
                chunk = handle.read(min(CHUNK_SIZE, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    # ---- POST -----------------------------------------------------------

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            path = urlsplit(self.path).path
            if path == "/api/rescan":
                return self._job_response(self.app.jobs.start_scan())
            if path == "/api/thumbs/rebuild":
                return self._job_response(self.app.jobs.start_rebuild())
            try:
                data = json.loads(body) if body.strip() else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                return self._send_json({"error": "invalid JSON"}, 400)
            if not isinstance(data, dict):
                return self._send_json({"error": "invalid JSON"}, 400)
            if path == "/api/organize/undo":
                return self._organize(lambda: self.app.library.undo_last())
            if path == "/api/organize/rename":
                return self._organize_bulk_rename(data)
            if path == "/api/organize/move":
                return self._organize_bulk_move(data)
            parts = path.split("/")
            if len(parts) == 5 and parts[:3] == ["", "api", "items"] and parts[4] in ("rename", "move"):
                item = self._item_from_tail(parts[3])
                if item is None:
                    return self._send_json({"error": "not found"}, 404)
                include = self._companions_flag(data)
                if parts[4] == "rename":
                    name = data.get("name")
                    if not isinstance(name, str):
                        return self._send_json({"error": "name must be text"}, 400)
                    return self._organize(
                        lambda: self.app.library.rename_item(item["id"], name, include))
                folder = data.get("folder", "")
                if not isinstance(folder, str):
                    return self._send_json({"error": "folder must be text"}, 400)
                return self._organize(
                    lambda: self.app.library.move_item(item["id"], folder, include))
            self._send_json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _job_response(self, started: bool) -> None:
        if started:
            self._send_json(self._status(), 202)
        else:
            self._send_json({"error": "busy", **self._status()}, 409)

    @staticmethod
    def _companions_flag(data: dict) -> bool:
        return data.get("companions", True) is not False

    def _organize(self, action) -> None:
        try:
            files = action()
        except OrganizeError as exc:
            return self._send_json({"error": str(exc), **exc.extra}, exc.status)
        self._send_json({"files": files})

    def _organize_ids(self, data: dict) -> list[int] | None:
        ids = data.get("ids")
        if (not isinstance(ids, list) or not ids
                or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
            self._send_json({"error": "ids must be a non-empty list of item ids"}, 400)
            return None
        return ids

    def _organize_bulk_rename(self, data: dict) -> None:
        ids = self._organize_ids(data)
        if ids is None:
            return
        base = data.get("base")
        if not isinstance(base, str):
            return self._send_json({"error": "base must be text"}, 400)
        include = self._companions_flag(data)
        library = self.app.library
        if data.get("dry_run") is True:
            return self._organize(lambda: library.plan_rename_many(ids, base, include))
        self._organize(lambda: library.rename_many(ids, base, include))

    def _organize_bulk_move(self, data: dict) -> None:
        ids = self._organize_ids(data)
        if ids is None:
            return
        folder = data.get("folder", "")
        if not isinstance(folder, str):
            return self._send_json({"error": "folder must be text"}, 400)
        include = self._companions_flag(data)
        self._organize(lambda: self.app.library.move_many(ids, folder, include))


class ViewerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address, app: App):
        self.app = app
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        # Browsers reset idle keep-alive and aborted media connections; not a server error.
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def default_cache_dir(root: Path) -> Path:
    """Cache lives in a hidden folder inside the library so it travels with it."""
    return Path(root) / ".quick-imageview"


def make_server(root: Path, cache_dir: Path, port: int = 8765,
                host: str = "127.0.0.1") -> ViewerHTTPServer:
    return ViewerHTTPServer((host, port), App(root, cache_dir))


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(
        description="Browse a folder of photos and videos in your browser.")
    parser.add_argument("--root", required=True, type=Path,
                        help="folder to scan (subfolders included)")
    parser.add_argument("--port", type=int, default=8765,
                        help="port on 127.0.0.1 (default: 8765)")
    parser.add_argument("--cache", type=Path, default=None,
                        help="where the index and thumbnails are stored "
                             "(default: <root>/.quick-imageview)")
    parser.add_argument("--no-open", action="store_true",
                        help="do not open the browser automatically")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error(f"--root is not a directory: {args.root}")
    cache_dir = args.cache or default_cache_dir(args.root)
    try:
        server = make_server(args.root, cache_dir, args.port)
    except OSError as exc:
        sys.exit(f"quick-imageview: cannot listen on 127.0.0.1:{args.port}: {exc}")

    app = server.app
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"quick-imageview: {app.library.root}")
    print(f"Serving at {url}  (Ctrl+C to stop)")
    app.jobs.start_scan()
    if not args.no_open:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()
