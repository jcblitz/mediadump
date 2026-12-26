import json
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from helpers import (image_dims, make_heic, make_image, make_video, start_server)
from server import CONTENT_TYPES, parse_range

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


if __name__ == "__main__":
    unittest.main()
