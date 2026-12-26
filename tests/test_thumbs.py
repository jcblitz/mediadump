import os
import shutil
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from helpers import (image_dims, make_gif, make_heic, make_image, make_video,
                     make_webp)
import thumbs as thumbs_mod
from library import Library
from thumbs import ThumbError, Thumbnails

JPEG_MAGIC = b"\xff\xd8"


class ThumbsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qiv-thumbs-"))
        self.root = self.tmp / "media"
        self.root.mkdir()
        self.lib = Library(self.root, self.tmp / "cache")
        self.thumbs = Thumbnails(self.tmp / "cache")

    def tearDown(self):
        self.lib.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def item(self, name):
        self.lib.scan()
        return next(i for i in self.lib.all_items() if i["name"] == name)

    def src(self, name):
        return self.root / name

    def assert_jpeg(self, path):
        self.assertTrue(path.exists())
        self.assertEqual(path.read_bytes()[:2], JPEG_MAGIC)

    def test_landscape_image_is_downscaled_to_640(self):
        make_image(self.src("big.jpg"), 2000, 1000)
        item = self.item("big.jpg")
        path = self.thumbs.ensure_thumb(self.src("big.jpg"), item)
        self.assertEqual(path, self.thumbs.thumb_path(item["thumb_key"]))
        self.assert_jpeg(path)
        self.assertEqual(image_dims(path), (640, 320))
        self.assertEqual([p.name for p in self.thumbs.thumbs_dir.iterdir()], [path.name])

    def test_portrait_image_fits_within_640(self):
        make_image(self.src("tall.png"), 300, 900)
        path = self.thumbs.ensure_thumb(self.src("tall.png"), self.item("tall.png"))
        width, height = image_dims(path)
        self.assertEqual(height, 640)
        self.assertLess(width, height)

    def test_small_image_is_not_upscaled(self):
        make_image(self.src("small.png"), 100, 50)
        path = self.thumbs.ensure_thumb(self.src("small.png"), self.item("small.png"))
        self.assertEqual(image_dims(path), (100, 50))

    def test_video_frame_is_extracted(self):
        make_video(self.src("clip.mp4"), seconds=2.0, width=320, height=240)
        path = self.thumbs.ensure_thumb(self.src("clip.mp4"), self.item("clip.mp4"))
        self.assert_jpeg(path)
        self.assertEqual(image_dims(path), (320, 240))

    def test_gif_and_webp_thumbnails(self):
        make_gif(self.src("anim.gif"))
        make_webp(self.src("tiny.webp"))
        for name in ("anim.gif", "tiny.webp"):
            path = self.thumbs.ensure_thumb(self.src(name), self.item(name))
            self.assert_jpeg(path)

    def test_heic_thumbnail_and_preview(self):
        if not make_heic(self.src("photo.heic"), 3000, 1500):
            self.skipTest("sips cannot produce HEIC here")
        item = self.item("photo.heic")
        thumb = self.thumbs.ensure_thumb(self.src("photo.heic"), item)
        self.assert_jpeg(thumb)
        self.assertEqual(image_dims(thumb), (640, 320))
        preview = self.thumbs.ensure_preview(self.src("photo.heic"), item)
        self.assertEqual(preview, self.thumbs.preview_path(item["thumb_key"]))
        self.assert_jpeg(preview)
        self.assertEqual(image_dims(preview), (2560, 1280))

    def test_preview_is_capped_at_2560(self):
        make_image(self.src("wide.png"), 3000, 1000)
        item = self.item("wide.png")
        preview = self.thumbs.ensure_preview(self.src("wide.png"), item)
        width, height = image_dims(preview)
        self.assertEqual(width, 2560)
        self.assertEqual(height, 853)

    def test_corrupt_file_raises_and_leaves_no_partial_file(self):
        self.src("bad.jpg").write_bytes(b"definitely not an image")
        item = self.item("bad.jpg")
        with self.assertRaises(ThumbError):
            self.thumbs.ensure_thumb(self.src("bad.jpg"), item)
        self.assertEqual(list(self.thumbs.thumbs_dir.iterdir()), [])

    def test_cached_thumbnail_is_reused_and_regenerated_when_deleted(self):
        make_image(self.src("a.jpg"))
        item = self.item("a.jpg")
        path = self.thumbs.ensure_thumb(self.src("a.jpg"), item)
        os.utime(path, (1_600_000_000, 1_600_000_000))
        self.thumbs.ensure_thumb(self.src("a.jpg"), item)
        self.assertEqual(path.stat().st_mtime, 1_600_000_000)
        path.unlink()
        again = self.thumbs.ensure_thumb(self.src("a.jpg"), item)
        self.assertTrue(again.exists())

    def test_modified_source_gets_new_key_and_stale_thumb_is_cleaned(self):
        make_image(self.src("a.jpg"), 120, 80)
        old = self.item("a.jpg")
        old_path = self.thumbs.ensure_thumb(self.src("a.jpg"), old)
        make_image(self.src("a.jpg"), 200, 100, "blue")
        st = self.src("a.jpg").stat()
        os.utime(self.src("a.jpg"), ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        new = self.item("a.jpg")
        self.assertNotEqual(old["thumb_key"], new["thumb_key"])
        new_path = self.thumbs.ensure_thumb(self.src("a.jpg"), new)
        self.assertNotEqual(old_path, new_path)
        self.assertEqual(image_dims(new_path), (200, 100))

        self.thumbs.cleanup(self.lib.keys())
        self.assertFalse(old_path.exists())
        self.assertTrue(new_path.exists())

    def test_cleanup_removes_only_stale_files(self):
        make_image(self.src("a.jpg"))
        item = self.item("a.jpg")
        keep = self.thumbs.ensure_thumb(self.src("a.jpg"), item)
        junk = self.thumbs.thumbs_dir / "deadbeefdeadbeef.jpg"
        junk.write_bytes(b"x")
        self.thumbs.cleanup(self.lib.keys())
        self.assertTrue(keep.exists())
        self.assertFalse(junk.exists())

    def test_concurrent_requests_generate_only_once(self):
        make_image(self.src("c.jpg"), 800, 600)
        item = self.item("c.jpg")
        original = thumbs_mod._make_image
        calls = []

        def slow(*args, **kwargs):
            calls.append(1)
            time.sleep(0.2)
            return original(*args, **kwargs)

        with mock.patch.object(thumbs_mod, "_make_image", side_effect=slow):
            with ThreadPoolExecutor(max_workers=6) as pool:
                paths = list(pool.map(
                    lambda _: self.thumbs.ensure_thumb(self.src("c.jpg"), item), range(6)
                ))
        self.assertEqual(len(set(paths)), 1)
        self.assertEqual(len(calls), 1)

    def test_rebuild_clears_cache_and_regenerates(self):
        make_image(self.src("a.jpg"))
        make_video(self.src("b.mp4"), seconds=1.0)
        self.src("broken.png").write_bytes(b"nope")
        self.lib.scan()
        items = self.lib.all_items()

        stale = self.thumbs.thumbs_dir / "stale1234567890ab.jpg"
        stale.write_bytes(b"old")
        (self.thumbs.previews_dir / "stale1234567890ab.jpg").write_bytes(b"old")

        progress = []
        errors = self.thumbs.rebuild(self.root, items,
                                     on_progress=lambda d, t: progress.append((d, t)))

        self.assertEqual(errors, 1)
        self.assertEqual(progress[-1], (3, 3))
        self.assertEqual(progress[0], (0, 3))
        self.assertFalse(stale.exists())
        self.assertEqual(list(self.thumbs.previews_dir.iterdir()), [])
        good = {i["name"]: i for i in items if i["name"] != "broken.png"}
        for item in good.values():
            self.assert_jpeg(self.thumbs.thumb_path(item["thumb_key"]))


if __name__ == "__main__":
    unittest.main()
