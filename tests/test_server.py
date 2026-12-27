import contextlib
import io
import json
import re
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from helpers import (image_dims, make_heic, make_image, make_video, start_server)
from server import (CONTENT_TYPES, Jobs, ViewerHTTPServer, default_cache_dir,
                    main, parse_range)

JPEG_MAGIC = b"\xff\xd8"


class ParseRangeTest(unittest.TestCase):
    def test_valid_ranges(self):
        self.assertEqual(parse_range("bytes=0-9", 100), (0, 9))
        self.assertEqual(parse_range("bytes=10-", 100), (10, 99))
        self.assertEqual(parse_range("bytes=-5", 100), (95, 99))
        self.assertEqual(parse_range("bytes=0-4, 10-20", 100), (0, 4))
        self.assertEqual(parse_range("bytes=5-9999", 100), (5, 99))
        self.assertEqual(parse_range("bytes=-9999", 100), (0, 99))

    def test_invalid_ranges(self):
        for header in ["bytes=100-", "bytes=5-4", "bytes=abc", "bytes=-0",
                       "bytes=-", "items=0-5", "bytes=0-5"]:
            size = 0 if header == "bytes=0-5" else 100
            with self.assertRaises(ValueError, msg=header):
                parse_range(header, size)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qiv-srv-"))
        self.root = self.tmp / "media"
        self.root.mkdir()
        self.cache = self.tmp / "cache"
        make_image(self.root / "one.jpg", 80, 60)
        make_image(self.root / "two.png", 40, 30)
        make_image(self.root / "sub" / "three.jpg", 50, 50)
        make_video(self.root / "clip.mp4", seconds=1.0,
                   creation_time="2024-07-04T12:30:00Z")
        self.server, self.app, self.base = start_server(self.root, self.cache)
        self.app.jobs.start_scan()
        self.assertTrue(self.app.jobs.wait(30))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, path, method="GET", headers=None, data=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     headers=headers or {}, data=data)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers), exc.read()
            finally:
                exc.close()

    def get(self, path, headers=None):
        return self.request(path, headers=headers)

    def post(self, path):
        return self.request(path, method="POST", data=b"")

    def json_get(self, path):
        status, _, body = self.get(path)
        self.assertEqual(status, 200)
        return json.loads(body)

    def items(self, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return self.json_get("/api/items" + (f"?{query}" if query else ""))

    def item(self, name):
        return next(i for i in self.items()["items"] if i["name"] == name)

    def rescan(self):
        status, _, _ = self.post("/api/rescan")
        self.assertEqual(status, 202)
        self.assertTrue(self.app.jobs.wait(30))

    # ---- items ----------------------------------------------------------

    def test_items_search_and_sort(self):
        data = self.items()
        self.assertEqual(data["total"], 4)
        self.assertEqual(len(data["items"]), 4)
        for key in ("id", "rel_path", "name", "kind", "ext", "taken_at",
                    "width", "height", "duration", "thumb_key"):
            self.assertIn(key, data["items"][0])

        self.assertEqual([i["name"] for i in self.items(q="three")["items"]], ["three.jpg"])
        self.assertEqual(self.items(q="zzz")["items"], [])
        self.assertEqual(self.items(q="zzz")["total"], 4)

        names = [i["name"] for i in self.items(sort="name")["items"]]
        self.assertEqual(names, ["clip.mp4", "one.jpg", "three.jpg", "two.png"])
        # clip.mp4 has a 2024 creation time; the images fall back to their (recent) mtime.
        newest = self.items(sort="newest")["items"]
        oldest = self.items(sort="oldest")["items"]
        self.assertEqual(newest[-1]["name"], "clip.mp4")
        self.assertEqual(oldest[0]["name"], "clip.mp4")
        self.assertEqual([i["taken_at"] for i in newest],
                         sorted((i["taken_at"] for i in newest), reverse=True))
        self.assertEqual([i["taken_at"] for i in oldest],
                         sorted(i["taken_at"] for i in oldest))

    def test_items_kind_filter(self):
        images = self.items(kind="image")
        self.assertEqual(sorted(i["name"] for i in images["items"]),
                         ["one.jpg", "three.jpg", "two.png"])
        self.assertTrue(all(i["kind"] == "image" for i in images["items"]))
        self.assertEqual(images["total"], 4)

        videos = self.items(kind="video")
        self.assertEqual([i["name"] for i in videos["items"]], ["clip.mp4"])
        self.assertEqual(videos["items"][0]["kind"], "video")
        self.assertEqual(videos["total"], 4)

        for params in ({"kind": "all"}, {}):
            data = self.items(**params)
            self.assertEqual(len(data["items"]), 4, params)
            self.assertEqual(data["total"], 4, params)
        self.assertEqual(self.json_get("/api/status")["item_count"], 4)

    def test_items_kind_filter_combines_with_search_and_sort(self):
        data = self.items(kind="image", q="three")
        self.assertEqual([i["name"] for i in data["items"]], ["three.jpg"])
        self.assertEqual(data["total"], 4)

        data = self.items(kind="video", q="three")
        self.assertEqual(data["items"], [])
        self.assertEqual(data["total"], 4)

        data = self.items(kind="video", q="clip")
        self.assertEqual([i["name"] for i in data["items"]], ["clip.mp4"])
        self.assertEqual(data["total"], 4)

        data = self.items(kind="image", sort="name")
        self.assertEqual([i["name"] for i in data["items"]],
                         ["one.jpg", "three.jpg", "two.png"])

        newest = self.items(kind="image", sort="newest")["items"]
        self.assertEqual(len(newest), 3)
        self.assertTrue(all(i["kind"] == "image" for i in newest))
        self.assertEqual([i["taken_at"] for i in newest],
                         sorted((i["taken_at"] for i in newest), reverse=True))

        oldest = self.items(kind="image", sort="oldest")["items"]
        self.assertEqual({i["name"] for i in oldest}, {"one.jpg", "three.jpg", "two.png"})
        self.assertEqual([i["taken_at"] for i in oldest],
                         sorted(i["taken_at"] for i in oldest))

    def test_items_kind_invalid_falls_back_to_all(self):
        for kind in ["bogus", "IMAGE", "Video", "photos", "video,image", "0"]:
            data = self.items(kind=kind)
            self.assertEqual(len(data["items"]), 4, kind)
            self.assertEqual(data["total"], 4, kind)
        status, _, body = self.get("/api/items?kind=")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(len(data["items"]), 4)
        self.assertEqual(data["total"], 4)

    def test_items_kind_empty_result_keeps_total(self):
        (self.root / "clip.mp4").unlink()
        self.rescan()
        data = self.items(kind="video")
        self.assertEqual(data["items"], [])
        self.assertEqual(data["total"], 3)
        data = self.items(kind="video", q="clip")
        self.assertEqual(data["items"], [])
        self.assertEqual(data["total"], 3)
        data = self.items(kind="image")
        self.assertEqual(sorted(i["name"] for i in data["items"]),
                         ["one.jpg", "three.jpg", "two.png"])
        self.assertEqual(data["total"], 3)

    def test_kind_filter_reflects_rescan(self):
        make_video(self.root / "second.mov", seconds=1.0)
        self.rescan()
        data = self.items(kind="video")
        self.assertEqual(sorted(i["name"] for i in data["items"]),
                         ["clip.mp4", "second.mov"])
        self.assertTrue(all(i["kind"] == "video" for i in data["items"]))
        self.assertEqual(data["total"], 5)
        data = self.items(kind="image")
        self.assertEqual(sorted(i["name"] for i in data["items"]),
                         ["one.jpg", "three.jpg", "two.png"])
        self.assertEqual(data["total"], 5)
        self.assertEqual(self.json_get("/api/status")["item_count"], 5)

    # ---- thumbnails & previews -----------------------------------------

    def test_thumb_endpoint(self):
        item = self.item("one.jpg")
        status, headers, body = self.get(f"/api/thumb/{item['id']}?v={item['thumb_key']}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertIn("immutable", headers["Cache-Control"])
        self.assertEqual(body[:2], JPEG_MAGIC)
        self.assertTrue((self.cache / "thumbs" / f"{item['thumb_key']}.jpg").is_file())

    def test_thumb_bad_ids(self):
        for tail in ["99999", "abc", "1/extra", "-1", "1.5"]:
            status, _, _ = self.get(f"/api/thumb/{tail}")
            self.assertEqual(status, 404, tail)

    def test_preview_endpoint_for_images_only(self):
        make_image(self.root / "wide.png", 3000, 1000)
        heic_ok = make_heic(self.root / "photo.heic", 3000, 1500)
        self.rescan()
        wide = self.item("wide.png")
        status, headers, body = self.get(f"/api/preview/{wide['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertEqual(body[:2], JPEG_MAGIC)
        if heic_ok:
            heic = self.item("photo.heic")
            status, _, body = self.get(f"/api/preview/{heic['id']}")
            self.assertEqual(status, 200)
            self.assertEqual(body[:2], JPEG_MAGIC)
            preview_file = self.cache / "previews" / f"{heic['thumb_key']}.jpg"
            self.assertEqual(image_dims(preview_file), (2560, 1280))
        video = self.item("clip.mp4")
        self.assertEqual(self.get(f"/api/preview/{video['id']}")[0], 404)

    def test_broken_media_thumb_returns_500(self):
        (self.root / "broken.jpg").write_bytes(b"not an image")
        self.rescan()
        item = self.item("broken.jpg")
        self.assertEqual(self.get(f"/api/thumb/{item['id']}")[0], 500)
        self.assertEqual(self.get(f"/api/media/{item['id']}")[0], 200)

    # ---- media streaming ------------------------------------------------

    def test_media_full_response(self):
        item = self.item("one.jpg")
        data = (self.root / "one.jpg").read_bytes()
        status, headers, body = self.get(f"/api/media/{item['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(body, data)
        self.assertEqual(headers["Content-Type"], "image/jpeg")
        self.assertEqual(headers["Accept-Ranges"], "bytes")
        self.assertEqual(int(headers["Content-Length"]), len(data))

    def test_media_range_requests(self):
        item = self.item("one.jpg")
        data = (self.root / "one.jpg").read_bytes()
        n = len(data)
        cases = [
            ("bytes=0-9", 0, 9),
            ("bytes=10-", 10, n - 1),
            ("bytes=-5", n - 5, n - 1),
            ("bytes=5-999999", 5, n - 1),
        ]
        for header, start, end in cases:
            status, headers, body = self.get(f"/api/media/{item['id']}", {"Range": header})
            self.assertEqual(status, 206, header)
            self.assertEqual(body, data[start:end + 1], header)
            self.assertEqual(headers["Content-Range"], f"bytes {start}-{end}/{n}", header)
            self.assertEqual(headers["Content-Length"], str(end - start + 1), header)

    def test_media_unsatisfiable_ranges(self):
        item = self.item("one.jpg")
        n = (self.root / "one.jpg").stat().st_size
        for header in ["bytes=999999-", "bytes=abc", "bytes=-0", "bytes=10-5"]:
            status, headers, _ = self.get(f"/api/media/{item['id']}", {"Range": header})
            self.assertEqual(status, 416, header)
            self.assertEqual(headers["Content-Range"], f"bytes */{n}", header)

    def test_video_media_has_video_content_type_and_ranges(self):
        item = self.item("clip.mp4")
        data = (self.root / "clip.mp4").read_bytes()
        status, headers, body = self.get(f"/api/media/{item['id']}", {"Range": "bytes=0-99"})
        self.assertEqual(status, 206)
        self.assertEqual(headers["Content-Type"], CONTENT_TYPES[".mp4"])
        self.assertEqual(body, data[:100])

    def test_media_missing_file_and_paths_outside_library(self):
        item = self.item("two.png")
        (self.root / "two.png").unlink()
        self.assertEqual(self.get(f"/api/media/{item['id']}")[0], 404)
        for path in ["/api/media/../../server.py", "/api/media/..%2F..%2Fserver.py",
                     "/server.py", "/static/../server.py", "/api/items/../server.py"]:
            self.assertEqual(self.get(path)[0], 404, path)

    # ---- static ---------------------------------------------------------

    def test_static_pages(self):
        status, headers, body = self.get("/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn(b"quick-imageview", body)
        for path, marker in [("/app.js", b"addEventListener"),
                             ("/style.css", b"#grid"),
                             ("/favicon.svg", b"<svg")]:
            status, _, body = self.get(path)
            self.assertEqual(status, 200, path)
            self.assertIn(marker, body, path)

    def test_static_filter_control(self):
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        select = re.search(r'<select\b[^>]*\bid="filter"[^>]*>(.*?)</select>', html, re.S)
        self.assertIsNotNone(select)
        self.assertIn('aria-label="Show"', select.group(0))
        options = re.findall(r'<option\b[^>]*\bvalue="([^"]+)"[^>]*>([^<]+)</option>',
                             select.group(1))
        self.assertEqual(options, [("all", "Everything"), ("image", "Images only"),
                                   ("video", "Videos only")])

    # ---- status & jobs --------------------------------------------------

    def test_status_fields(self):
        status = self.json_get("/api/status")
        self.assertFalse(status["busy"])
        self.assertIsNone(status["job"])
        self.assertEqual(status["item_count"], 4)
        self.assertEqual(status["root"], str(self.root.resolve()))
        self.assertEqual(status["scan_done"], 4)
        self.assertEqual(status["scan_total"], 4)
        self.assertIn("thumbs_done", status)
        self.assertIn("thumbs_total", status)

    def test_rescan_adds_new_file(self):
        make_image(self.root / "new.jpg")
        self.rescan()
        self.assertEqual(self.items()["total"], 5)
        self.assertEqual(self.json_get("/api/status")["scan_total"], 5)
        status, _, body = self.get("/api/status")
        self.assertEqual(json.loads(body)["busy"], False)

    def test_second_job_is_rejected_while_busy(self):
        release = threading.Event()
        entered = threading.Event()
        real_scan = self.app.library.scan

        def slow_scan(on_progress=None):
            entered.set()
            release.wait(15)
            return real_scan(on_progress=on_progress)

        with mock.patch.object(self.app.library, "scan", side_effect=slow_scan):
            self.assertEqual(self.post("/api/rescan")[0], 202)
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.post("/api/rescan")[0], 409)
            self.assertEqual(self.post("/api/thumbs/rebuild")[0], 409)
            status = self.json_get("/api/status")
            self.assertTrue(status["busy"])
            self.assertEqual(status["job"], "scan")
            release.set()
            self.assertTrue(self.app.jobs.wait(30))
        status = self.json_get("/api/status")
        self.assertFalse(status["busy"])
        self.assertIsNone(status["job"])

    def test_rebuild_endpoint(self):
        item = self.item("one.jpg")
        thumb_file = self.cache / "thumbs" / f"{item['thumb_key']}.jpg"
        self.assertEqual(self.get(f"/api/thumb/{item['id']}")[0], 200)
        self.assertTrue(thumb_file.exists())
        thumb_file.unlink()
        stale = self.cache / "thumbs" / "stale000000000000.jpg"
        stale.write_bytes(b"old")

        status, _, body = self.post("/api/thumbs/rebuild")
        self.assertEqual(status, 202)
        self.assertEqual(json.loads(body)["job"], "rebuild")
        self.assertTrue(self.app.jobs.wait(30))

        final = self.json_get("/api/status")
        self.assertFalse(final["busy"])
        self.assertEqual(final["thumbs_done"], 4)
        self.assertEqual(final["thumbs_total"], 4)
        for it in self.items()["items"]:
            self.assertTrue((self.cache / "thumbs" / f"{it['thumb_key']}.jpg").is_file(),
                            it["name"])
        self.assertFalse(stale.exists())
        self.assertEqual(self.get(f"/api/thumb/{item['id']}")[0], 200)

    def test_unknown_routes(self):
        self.assertEqual(self.get("/nope")[0], 404)
        self.assertEqual(self.post("/api/nope")[0], 404)

    # ---- connection resets ----------------------------------------------

    def test_connection_errors_are_not_reported(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            for exc in (ConnectionResetError(54, "reset"), BrokenPipeError(32, "pipe"),
                        ConnectionAbortedError(53, "aborted"), TimeoutError("timed out")):
                try:
                    raise exc
                except OSError:
                    self.server.handle_error(None, ("127.0.0.1", 1))
        self.assertEqual(err.getvalue(), "")

    def test_unexpected_handler_errors_are_still_reported(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            try:
                raise RuntimeError("boom")
            except RuntimeError:
                self.server.handle_error(None, ("127.0.0.1", 1))
        self.assertIn("RuntimeError: boom", err.getvalue())

    def test_aborted_media_connections_print_no_traceback(self):
        item = self.item("clip.mp4")
        port = self.server.server_address[1]
        err = io.StringIO()

        def reset(payload, read_bytes=0):
            conn = socket.create_connection(("127.0.0.1", port))
            conn.sendall(payload)
            if read_bytes:
                conn.recv(read_bytes)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            conn.close()

        with contextlib.redirect_stderr(err):
            # A finished keep-alive request followed by a reset, like a browser dropping an idle connection.
            reset(b"GET /api/status HTTP/1.1\r\nHost: x\r\n\r\n", read_bytes=4096)
            # A range request reset mid-body, like the <video> element aborting a probe.
            reset(f"GET /api/media/{item['id']} HTTP/1.1\r\nHost: x\r\nRange: bytes=0-\r\n\r\n".encode(),
                  read_bytes=16)
            reset(f"GET /api/media/{item['id']} HTTP/1.1\r\nHost: x\r\nRange: bytes=0-1\r\n\r\n".encode(),
                  read_bytes=8)
            time.sleep(0.5)
        self.assertEqual(err.getvalue(), "")
        self.assertEqual(self.get("/api/status")[0], 200)


class OrganizeServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qiv-srv-org-"))
        self.root = self.tmp / "media"
        self.root.mkdir()
        self.cache = self.tmp / "cache"
        make_image(self.root / "one.jpg", 80, 60)
        make_image(self.root / "two.jpg", 80, 60)
        make_image(self.root / "sub" / "three.jpg", 50, 50)
        self.server, self.app, self.base = start_server(self.root, self.cache)
        self.app.jobs.start_scan()
        self.assertTrue(self.app.jobs.wait(30))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, path, method="GET", headers=None, data=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     headers=headers or {}, data=data)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, dict(exc.headers), exc.read()
            finally:
                exc.close()

    def get(self, path):
        return self.request(path)

    def post(self, path):
        return self.request(path, method="POST", data=b"")

    def post_json(self, path, payload):
        return self.request(path, method="POST",
                            headers={"Content-Type": "application/json"},
                            data=json.dumps(payload).encode())

    def json_get(self, path):
        status, _, body = self.get(path)
        self.assertEqual(status, 200)
        return json.loads(body)

    def status(self):
        return self.json_get("/api/status")

    def items(self, **params):
        query = "&".join(f"{k}={v}" for k, v in params.items())
        return self.json_get("/api/items" + (f"?{query}" if query else ""))

    def item(self, name):
        return next(i for i in self.items()["items"] if i["name"] == name)

    def names(self):
        return sorted(i["name"] for i in self.items()["items"])

    def rescan(self):
        self.assertEqual(self.post("/api/rescan")[0], 202)
        self.assertTrue(self.app.jobs.wait(30))

    def test_rename_and_undo_endpoints(self):
        self.assertEqual(self.status()["undo_count"], 0)
        one = self.item("one.jpg")

        status, _, body = self.post_json(f"/api/items/{one['id']}/rename", {"name": "White Beach"})

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"files": [{"from": "one.jpg", "to": "white-beach.jpg"}]})
        after = self.item("white-beach.jpg")
        self.assertEqual(after["id"], one["id"])
        self.assertEqual(after["thumb_key"], one["thumb_key"])
        self.assertEqual(self.status()["undo_count"], 1)
        self.assertEqual(self.get(f"/api/thumb/{one['id']}")[0], 200)

        status, _, body = self.post("/api/organize/undo")

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["files"],
                         [{"from": "white-beach.jpg", "to": "one.jpg"}])
        self.assertEqual(self.item("one.jpg")["id"], one["id"])
        self.assertEqual(self.status()["undo_count"], 0)
        self.assertEqual(self.post("/api/organize/undo")[0], 404)

    def test_rename_conflict_validation_and_unknown(self):
        one, two = self.item("one.jpg"), self.item("two.jpg")

        status, _, body = self.post_json(f"/api/items/{two['id']}/rename", {"name": "ONE"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["suggested"], "one-2")

        self.assertEqual(self.post_json(f"/api/items/{one['id']}/rename", {"name": "!!!"})[0], 400)
        self.assertEqual(self.post_json(f"/api/items/{one['id']}/rename", {"name": 5})[0], 400)
        self.assertEqual(self.post_json(f"/api/items/{one['id']}/rename", {})[0], 400)
        self.assertEqual(self.post_json("/api/items/999/rename", {"name": "x"})[0], 404)
        self.assertEqual(self.post_json("/api/items/abc/rename", {"name": "x"})[0], 404)
        status, _, _ = self.request(f"/api/items/{one['id']}/rename", method="POST",
                                    headers={"Content-Type": "application/json"}, data=b"{oops")
        self.assertEqual(status, 400)
        self.assertEqual(self.names(), ["one.jpg", "three.jpg", "two.jpg"])
        self.assertEqual(self.status()["undo_count"], 0)

    def test_move_endpoints(self):
        one, two = self.item("one.jpg"), self.item("two.jpg")

        status, _, body = self.post_json(f"/api/items/{one['id']}/move", {"folder": "Travel/2024"})

        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["files"],
                         [{"from": "one.jpg", "to": "Travel/2024/one.jpg"}])
        self.assertIn("Travel/2024", self.items()["folders"])
        self.assertEqual([i["name"] for i in self.items(folder="Travel/2024")["items"]], ["one.jpg"])
        self.assertEqual([i["name"] for i in self.items(q="travel")["items"]], ["one.jpg"])

        status, _, body = self.post_json("/api/organize/move", {"ids": [two["id"]], "folder": "Trip"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["files"], [{"from": "two.jpg", "to": "Trip/two.jpg"}])

        make_image(self.root / "elsewhere" / "one.jpg", 80, 60)
        self.rescan()
        elsewhere = next(i for i in self.items()["items"] if i["rel_path"] == "elsewhere/one.jpg")
        status, _, body = self.post_json("/api/organize/move",
                                         {"ids": [elsewhere["id"]], "folder": "Travel/2024"})
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body)["conflicts"], ["one.jpg"])
        self.assertTrue((self.root / "elsewhere" / "one.jpg").is_file())

        self.assertEqual(self.post_json("/api/organize/move",
                                        {"ids": [one["id"]], "folder": "../x"})[0], 400)
        self.assertEqual(self.post_json("/api/organize/move",
                                        {"ids": [one["id"]], "folder": "Travel/2024"})[0], 400)

    def test_bulk_rename_dry_run_apply_and_undo(self):
        one, two = self.item("one.jpg"), self.item("two.jpg")
        payload = {"ids": [two["id"], one["id"]], "base": "Beach Days"}

        status, _, body = self.post_json("/api/organize/rename", {**payload, "dry_run": True})

        self.assertEqual(status, 200)
        plan = json.loads(body)["files"]
        self.assertEqual(plan, [
            {"from": "two.jpg", "to": "beach-days-01.jpg"},
            {"from": "one.jpg", "to": "beach-days-02.jpg"},
        ])
        self.assertEqual(self.names(), ["one.jpg", "three.jpg", "two.jpg"])

        status, _, body = self.post_json("/api/organize/rename", payload)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["files"], plan)
        self.assertEqual(self.names(),
                         ["beach-days-01.jpg", "beach-days-02.jpg", "three.jpg"])
        self.assertEqual(self.status()["undo_count"], 2)

        self.assertEqual(self.post("/api/organize/undo")[0], 200)
        self.assertEqual(self.names(), ["one.jpg", "three.jpg", "two.jpg"])

        self.assertEqual(self.post_json("/api/organize/rename",
                                        {"ids": [], "base": "x"})[0], 400)
        self.assertEqual(self.post_json("/api/organize/rename",
                                        {"ids": ["1"], "base": "x"})[0], 400)
        self.assertEqual(self.post_json("/api/organize/rename",
                                        {"ids": [one["id"]]})[0], 400)
        self.assertEqual(self.post_json("/api/organize/rename",
                                        {"ids": [one["id"]], "base": "!!!"})[0], 400)

    def test_companions_endpoint(self):
        one = self.item("one.jpg")
        (self.root / "one.AAE").write_text("<aae/>")
        make_image(self.root / "one.png", 40, 30)

        data = self.json_get(f"/api/items/{one['id']}/companions")

        self.assertEqual(data["files"], ["one.AAE", "one.png"])
        self.assertEqual(self.get("/api/items/999/companions")[0], 404)
        self.assertEqual(self.get("/api/items/abc/companions")[0], 404)

    def test_items_folder_filter_and_folders(self):
        data = self.items()
        self.assertEqual(data["folders"], ["sub"])
        self.assertEqual([i["name"] for i in self.items(folder="sub")["items"]], ["three.jpg"])
        self.assertEqual(self.items(folder="Travel")["items"], [])
        self.assertEqual(self.items(folder="Travel")["total"], 3)
        self.assertEqual([i["name"] for i in self.items(q="SUB")["items"]], ["three.jpg"])

    def test_organize_is_busy_during_a_scan(self):
        release = threading.Event()
        entered = threading.Event()
        real_scan = self.app.library.scan

        def slow_scan(on_progress=None):
            entered.set()
            release.wait(15)
            return real_scan(on_progress=on_progress)

        one = self.item("one.jpg")
        with mock.patch.object(self.app.library, "scan", side_effect=slow_scan):
            self.assertEqual(self.post("/api/rescan")[0], 202)
            self.assertTrue(entered.wait(5))
            status, _, body = self.post_json(f"/api/items/{one['id']}/rename", {"name": "beach"})
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(body)["error"], "busy")
            self.assertEqual(self.post("/api/organize/undo")[0], 409)
            release.set()
            self.assertTrue(self.app.jobs.wait(30))
        self.assertTrue((self.root / "one.jpg").is_file())
        self.assertEqual(self.post_json(f"/api/items/{one['id']}/rename",
                                        {"name": "beach"})[0], 200)

    def test_static_organize_controls(self):
        status, _, body = self.get("/")
        self.assertEqual(status, 200)
        html = body.decode()
        for marker in ['id="folder"', 'id="select"', 'id="undo"', 'id="selbar"',
                       'id="lb-rename"', 'id="lb-move"', 'id="rename-form"',
                       'id="name-dialog"', 'id="move-dialog"', 'id="folder-list"',
                       'id="toast"']:
            self.assertIn(marker, html)


class CacheDefaultTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qiv-cache-"))
        self.root = self.tmp / "media"
        self.root.mkdir()
        make_image(self.root / "a.jpg")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_main(self, argv):
        captured = {}

        def fake_serve(httpd):
            captured["app"] = httpd.app

        with mock.patch.object(Jobs, "start_scan", lambda jobs: True), \
                mock.patch.object(ViewerHTTPServer, "serve_forever", fake_serve):
            main(argv)
        return captured["app"]

    def test_cache_defaults_to_hidden_folder_in_root(self):
        app = self.run_main(["--root", str(self.root), "--no-open", "--port", "0"])

        self.assertEqual(app.library.cache_dir, self.root / ".quick-imageview")
        self.assertTrue((self.root / ".quick-imageview" / "index.db").is_file())
        self.assertTrue((self.root / ".quick-imageview" / "thumbs").is_dir())

    def test_cache_flag_overrides_default(self):
        custom = self.tmp / "elsewhere"
        app = self.run_main(["--root", str(self.root), "--cache", str(custom),
                             "--no-open", "--port", "0"])

        self.assertEqual(app.library.cache_dir, custom)
        self.assertTrue((custom / "index.db").is_file())
        self.assertFalse((self.root / ".quick-imageview").exists())

    def test_hidden_cache_folder_is_not_indexed(self):
        cache = default_cache_dir(self.root)
        server_, app, _ = start_server(self.root, cache)
        try:
            app.jobs.start_scan()
            self.assertTrue(app.jobs.wait(30))
            self.assertEqual(app.library.count(), 1)
            item = app.library.query()[0]
            thumb = app.thumbs.ensure_thumb(self.root / item["rel_path"], item)
            self.assertTrue(thumb.is_file())
            self.assertTrue(thumb.is_relative_to(cache / "thumbs"))

            app.jobs.start_scan()
            self.assertTrue(app.jobs.wait(30))
            self.assertEqual([i["rel_path"] for i in app.library.query()], ["a.jpg"])
        finally:
            server_.shutdown()
            server_.server_close()
            app.close()


if __name__ == "__main__":
    unittest.main()
