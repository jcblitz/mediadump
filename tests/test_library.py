import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from helpers import make_gif, make_heic, make_image, make_video, make_webp
from library import Library, timestamp_from_name


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qiv-lib-"))
        self.root = self.tmp / "media"
        self.root.mkdir()
        self.lib = Library(self.root, self.tmp / "cache")

    def tearDown(self):
        self.lib.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def names(self):
        return {item["name"] for item in self.lib.query()}

    def test_scan_indexes_supported_files_and_skips_others(self):
        make_image(self.root / "a.jpg", 120, 80)
        make_image(self.root / "sub" / "b.png", 60, 40)
        make_video(self.root / "c.mp4", seconds=1.5, width=160, height=120)
        make_gif(self.root / "d.gif")
        make_webp(self.root / "e.webp")
        (self.root / "notes.txt").write_text("not media")
        make_image(self.root / ".hidden.jpg")
        make_image(self.root / ".secret" / "x.jpg")

        summary = self.lib.scan()

        self.assertEqual(summary, {"total": 5, "added": 5, "updated": 0,
                                   "removed": 0, "unchanged": 0})
        self.assertEqual(self.names(), {"a.jpg", "b.png", "c.mp4", "d.gif", "e.webp"})
        items = {i["name"]: i for i in self.lib.query()}
        self.assertEqual((items["a.jpg"]["kind"], items["a.jpg"]["width"],
                          items["a.jpg"]["height"], items["a.jpg"]["ext"]),
                         ("image", 120, 80, ".jpg"))
        self.assertEqual(items["b.png"]["rel_path"], "sub/b.png")
        self.assertEqual(items["c.mp4"]["kind"], "video")
        self.assertAlmostEqual(items["c.mp4"]["duration"], 1.5, delta=0.2)
        self.assertEqual(items["d.gif"]["kind"], "image")
        self.assertIsNone(items["d.gif"]["duration"])
        self.assertEqual((items["e.webp"]["width"], items["e.webp"]["height"]), (1, 1))

    def test_video_creation_time_is_used(self):
        make_video(self.root / "clip.mp4", creation_time="2024-07-04T12:30:00Z")
        self.lib.scan()
        expected = int(datetime(2024, 7, 4, 12, 30, tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.lib.query()[0]["taken_at"], expected)

    def test_filename_timestamp_fallback(self):
        make_image(self.root / "IMG_20240704_123456.jpg")
        make_image(self.root / "PXL_20240704_123456789.jpg")
        make_image(self.root / "holiday-2023-01-05.jpg")
        self.lib.scan()
        expected = int(datetime(2024, 7, 4, 12, 34, 56).timestamp())
        items = {i["name"]: i for i in self.lib.query()}
        self.assertEqual(items["IMG_20240704_123456.jpg"]["taken_at"], expected)
        self.assertEqual(items["PXL_20240704_123456789.jpg"]["taken_at"], expected)
        self.assertEqual(items["holiday-2023-01-05.jpg"]["taken_at"],
                         int(datetime(2023, 1, 5).timestamp()))

    def test_mtime_fallback(self):
        img = make_image(self.root / "random-name.jpg")
        os.utime(img, (1700000000, 1700000000))
        self.lib.scan()
        self.assertEqual(self.lib.query()[0]["taken_at"], 1700000000)

    def test_timestamp_from_name_rejects_non_dates(self):
        for name in ["IMG_0001.jpg", "20241399.jpg", "2024.jpg", "photo.png"]:
            self.assertIsNone(timestamp_from_name(name), name)
        self.assertIsNotNone(timestamp_from_name("20240704.jpg"))

    def test_rescan_skips_unchanged_files(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "b.jpg")
        self.lib.scan()
        with mock.patch("library.subprocess.run", wraps=subprocess.run) as run:
            summary = self.lib.scan()
        self.assertEqual(summary["unchanged"], 2)
        self.assertEqual(summary["added"] + summary["updated"], 0)
        self.assertEqual(run.call_count, 0)

    def test_rescan_picks_up_added_modified_and_removed(self):
        make_image(self.root / "a.jpg", 120, 80)
        make_image(self.root / "b.jpg")
        self.lib.scan()
        before = {i["name"]: i for i in self.lib.query()}

        make_image(self.root / "c.png")
        a = self.root / "a.jpg"
        make_image(a, 200, 100, "blue")
        st = a.stat()
        os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
        (self.root / "b.jpg").unlink()

        summary = self.lib.scan()

        self.assertEqual(summary, {"total": 2, "added": 1, "updated": 1,
                                   "removed": 1, "unchanged": 0})
        after = {i["name"]: i for i in self.lib.query()}
        self.assertEqual(set(after), {"a.jpg", "c.png"})
        self.assertEqual(after["a.jpg"]["id"], before["a.jpg"]["id"])
        self.assertNotEqual(after["a.jpg"]["thumb_key"], before["a.jpg"]["thumb_key"])
        self.assertEqual((after["a.jpg"]["width"], after["a.jpg"]["height"]), (200, 100))
        self.assertIsNone(self.lib.get_item(before["b.jpg"]["id"]))
        self.assertEqual(self.lib.count(), 2)

    def test_progress_callback(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "b.jpg")
        calls = []
        self.lib.scan(on_progress=lambda done, total: calls.append((done, total)))
        self.assertEqual(calls[0], (0, 2))
        self.assertEqual(calls[-1], (2, 2))

    def test_query_search_escapes_like_wildcards(self):
        for name in ["100% real.jpg", "a_b.jpg", "axb.jpg", "a\\b.jpg", "MIDDLE.JPG"]:
            make_image(self.root / "tmp.jpg")
            (self.root / "tmp.jpg").rename(self.root / name)

        self.lib.scan()

        def names(q):
            return {i["name"] for i in self.lib.query(q)}

        self.assertEqual(names("100%"), {"100% real.jpg"})
        self.assertEqual(names("a_b"), {"a_b.jpg"})
        self.assertEqual(names("a\\b"), {"a\\b.jpg"})
        self.assertEqual(names("mid"), {"MIDDLE.JPG"})
        self.assertEqual(names("zzz"), set())
        self.assertEqual(len(names("")), 5)
        self.assertEqual(len(names("   ")), 5)

    def test_query_sorting(self):
        for name, ts in [("oldest.jpg", 1700000000), ("middle.jpg", 1700000100),
                         ("newest.jpg", 1700000200), ("aardvark.jpg", 1700000150)]:
            img = make_image(self.root / name)
            os.utime(img, (ts, ts))
        self.lib.scan()

        def order(sort):
            return [i["name"] for i in self.lib.query(sort=sort)]

        self.assertEqual(order("newest"), ["newest.jpg", "aardvark.jpg",
                                           "middle.jpg", "oldest.jpg"])
        self.assertEqual(order("oldest"), ["oldest.jpg", "middle.jpg",
                                           "aardvark.jpg", "newest.jpg"])
        self.assertEqual(order("name"), ["aardvark.jpg", "middle.jpg",
                                         "newest.jpg", "oldest.jpg"])
        self.assertEqual(order("bogus"), order("newest"))

    def test_query_kind_filter(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "b.png")
        make_gif(self.root / "d.gif")
        make_webp(self.root / "e.webp")
        make_video(self.root / "c.mp4")
        make_video(self.root / "f.mov")
        self.lib.scan()

        images = self.lib.query(kind="image")
        self.assertEqual({i["name"] for i in images}, {"a.jpg", "b.png", "d.gif", "e.webp"})
        self.assertTrue(all(i["kind"] == "image" for i in images))
        videos = self.lib.query(kind="video")
        self.assertEqual({i["name"] for i in videos}, {"c.mp4", "f.mov"})
        self.assertTrue(all(i["kind"] == "video" for i in videos))
        every = {"a.jpg", "b.png", "c.mp4", "d.gif", "e.webp", "f.mov"}
        self.assertEqual({i["name"] for i in self.lib.query(kind="all")}, every)
        self.assertEqual({i["name"] for i in self.lib.query()}, every)

    def test_query_kind_invalid_falls_back_to_all(self):
        make_image(self.root / "a.jpg")
        make_video(self.root / "c.mp4")
        self.lib.scan()
        for kind in ["", "bogus", "IMAGE", "Video", "images", "video "]:
            names = {i["name"] for i in self.lib.query(kind=kind)}
            self.assertEqual(names, {"a.jpg", "c.mp4"}, repr(kind))

    def test_query_kind_combines_with_search_and_sort(self):
        for name, ts in [("cat-old.jpg", 1700000100), ("cat-new.jpg", 1700000200),
                         ("dog.jpg", 1700000050)]:
            img = make_image(self.root / name)
            os.utime(img, (ts, ts))
        make_video(self.root / "cat-clip.mp4")
        self.lib.scan()

        def names(**kwargs):
            return [i["name"] for i in self.lib.query(**kwargs)]

        self.assertEqual(names(q="cat", kind="image", sort="oldest"),
                         ["cat-old.jpg", "cat-new.jpg"])
        self.assertEqual(names(q="cat", kind="image", sort="newest"),
                         ["cat-new.jpg", "cat-old.jpg"])
        self.assertEqual(names(q="cat", kind="image", sort="name"),
                         ["cat-new.jpg", "cat-old.jpg"])
        self.assertEqual(names(q="cat", kind="video"), ["cat-clip.mp4"])
        self.assertEqual(names(q="dog", kind="video"), [])
        self.assertEqual(names(q="cat", sort="name"),
                         ["cat-clip.mp4", "cat-new.jpg", "cat-old.jpg"])

    def test_broken_image_is_still_indexed(self):
        bad = self.root / "broken.jpg"
        bad.write_bytes(b"not really a jpeg")
        os.utime(bad, (1700000000, 1700000000))
        self.lib.scan()
        item = self.lib.query()[0]
        self.assertEqual(item["name"], "broken.jpg")
        self.assertIsNone(item["width"])
        self.assertEqual(item["taken_at"], 1700000000)

    def test_heic_dimensions_come_from_sips(self):
        if not make_heic(self.root / "photo.heic", 400, 300):
            self.skipTest("sips cannot produce HEIC here")
        self.lib.scan()
        item = self.lib.query()[0]
        self.assertEqual((item["kind"], item["ext"]), ("image", ".heic"))
        self.assertEqual((item["width"], item["height"]), (400, 300))


if __name__ == "__main__":
    unittest.main()
