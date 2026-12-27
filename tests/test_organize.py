import os
import shutil
import tempfile
import unittest
from pathlib import Path

from helpers import make_image
from library import Library, OrganizeError, normalize_name


class NormalizeTest(unittest.TestCase):
    def test_phrase_becomes_hyphenated(self):
        self.assertEqual(normalize_name("White Sandy Beach, Summer!"),
                         "white-sandy-beach-summer")

    def test_separator_runs_collapse(self):
        self.assertEqual(normalize_name("  --a__b..c::d//e  "), "a-b-c-d-e")

    def test_unicode_letters_are_kept(self):
        self.assertEqual(normalize_name("Café Crème 2024"), "café-crème-2024")

    def test_no_letters_or_digits_gives_empty(self):
        self.assertEqual(normalize_name("  !!! --- "), "")


class OrganizeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="qiv-org-"))
        self.root = self.tmp / "media"
        self.root.mkdir()
        self.lib = Library(self.root, self.tmp / "cache")

    def tearDown(self):
        self.lib.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def scan(self):
        self.lib.scan()

    def item(self, name):
        return next(i for i in self.lib.query() if i["name"] == name)

    def item_at(self, rel_path):
        return next(i for i in self.lib.query() if i["rel_path"] == rel_path)

    def names(self):
        return sorted(i["name"] for i in self.lib.query())

    def assertOrganizeError(self, status, fn, *args, **kwargs):
        with self.assertRaises(OrganizeError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.status, status)
        return ctx.exception

    # ---- rename ---------------------------------------------------------

    def test_rename_updates_disk_and_index_in_place(self):
        make_image(self.root / "IMG_0001.jpg")
        make_image(self.root / "other.jpg")
        self.scan()
        before = self.item("IMG_0001.jpg")
        ids = sorted(i["id"] for i in self.lib.query())

        files = self.lib.rename_item(before["id"], "White Sandy Beach, Summer!")

        self.assertEqual(files, [{"from": "IMG_0001.jpg",
                                  "to": "white-sandy-beach-summer.jpg"}])
        self.assertFalse((self.root / "IMG_0001.jpg").exists())
        self.assertTrue((self.root / "white-sandy-beach-summer.jpg").is_file())
        after = self.lib.get_item(before["id"])
        self.assertEqual(after["rel_path"], "white-sandy-beach-summer.jpg")
        self.assertEqual(after["name"], "white-sandy-beach-summer.jpg")
        self.assertEqual(after["thumb_key"], before["thumb_key"])
        self.assertEqual(sorted(i["id"] for i in self.lib.query()), ids)
        self.assertEqual(self.lib.scan()["unchanged"], 2)

    def test_rename_strips_pasted_own_extension_and_keeps_ext_case(self):
        make_image(self.root / "photo.jpg")
        os.rename(self.root / "photo.jpg", self.root / "Photo.JPG")
        self.scan()
        item = self.item("Photo.JPG")

        files = self.lib.rename_item(item["id"], "White Beach.JPG")

        self.assertEqual(files, [{"from": "Photo.JPG", "to": "white-beach.JPG"}])
        self.assertIn("white-beach.JPG", os.listdir(self.root))

    def test_rename_lowercases_case_only_change(self):
        make_image(self.root / "photo.jpg")
        os.rename(self.root / "photo.jpg", self.root / "Photo.JPG")
        self.scan()
        item = self.item("Photo.JPG")

        files = self.lib.rename_item(item["id"], "photo")

        self.assertEqual(files, [{"from": "Photo.JPG", "to": "photo.JPG"}])
        self.assertEqual(os.listdir(self.root), ["photo.JPG"])

    def test_rename_to_same_name_is_rejected(self):
        make_image(self.root / "beach.jpg")
        self.scan()
        self.assertOrganizeError(400, self.lib.rename_item, self.item("beach.jpg")["id"], "beach")

    def test_rename_rejects_invalid_names(self):
        make_image(self.root / "a.jpg")
        self.scan()
        item = self.item("a.jpg")
        for raw in ["", "   ", "!!!", "- -", "..." ]:
            self.assertOrganizeError(400, self.lib.rename_item, item["id"], raw)
        self.assertOrganizeError(400, self.lib.rename_item, item["id"], "x" * 260)
        self.assertTrue((self.root / "a.jpg").is_file())

    def test_rename_unknown_item(self):
        self.assertOrganizeError(404, self.lib.rename_item, 999, "beach")

    def test_rename_conflict_suggests_next_free_name(self):
        make_image(self.root / "beach.jpg")
        make_image(self.root / "Beach-2.JPG")
        make_image(self.root / "IMG_1.jpg")
        self.scan()
        item = self.item("IMG_1.jpg")

        err = self.assertOrganizeError(409, self.lib.rename_item, item["id"], "BEACH!")
        self.assertEqual(err.extra["suggested"], "beach-3")
        self.assertTrue((self.root / "IMG_1.jpg").is_file())

        files = self.lib.rename_item(item["id"], "beach-3")
        self.assertEqual(files[0]["to"], "beach-3.jpg")

    # ---- companions -----------------------------------------------------

    def test_companions_renamed_when_included(self):
        make_image(self.root / "IMG_9.jpg")
        make_image(self.root / "IMG_9.png")
        (self.root / "IMG_9.AAE").write_text("<aae/>")
        self.scan()
        item = self.item("IMG_9.jpg")
        self.assertEqual(self.lib.companions("IMG_9.jpg"), ["IMG_9.AAE", "IMG_9.png"])

        files = self.lib.rename_item(item["id"], "beach", include_companions=True)

        self.assertEqual(files, [
            {"from": "IMG_9.jpg", "to": "beach.jpg"},
            {"from": "IMG_9.AAE", "to": "beach.AAE"},
            {"from": "IMG_9.png", "to": "beach.png"},
        ])
        self.assertEqual(self.names(), ["beach.jpg", "beach.png"])
        self.assertTrue((self.root / "beach.AAE").is_file())

    def test_companions_left_alone_when_excluded(self):
        make_image(self.root / "IMG_9.jpg")
        make_image(self.root / "IMG_9.png")
        (self.root / "IMG_9.AAE").write_text("<aae/>")
        self.scan()
        item = self.item("IMG_9.jpg")

        files = self.lib.rename_item(item["id"], "beach", include_companions=False)

        self.assertEqual(files, [{"from": "IMG_9.jpg", "to": "beach.jpg"}])
        self.assertEqual(self.names(), ["IMG_9.png", "beach.jpg"])
        self.assertTrue((self.root / "IMG_9.AAE").is_file())

    def test_companion_conflict_suggests_name_free_for_every_member(self):
        make_image(self.root / "IMG_9.jpg")
        make_image(self.root / "IMG_9.png")
        make_image(self.root / "beach.png")
        self.scan()
        item = self.item("IMG_9.jpg")

        err = self.assertOrganizeError(409, self.lib.rename_item, item["id"], "beach")
        self.assertEqual(err.extra["suggested"], "beach-2")
        self.assertEqual(sorted(os.listdir(self.root)), ["IMG_9.jpg", "IMG_9.png", "beach.png"])

    # ---- move -----------------------------------------------------------

    def test_move_creates_folder_and_updates_index(self):
        make_image(self.root / "a.jpg")
        self.scan()
        item = self.item("a.jpg")

        files = self.lib.move_item(item["id"], " Travel/2024/ ")

        self.assertEqual(files, [{"from": "a.jpg", "to": "Travel/2024/a.jpg"}])
        self.assertTrue((self.root / "Travel" / "2024" / "a.jpg").is_file())
        after = self.lib.get_item(item["id"])
        self.assertEqual(after["rel_path"], "Travel/2024/a.jpg")
        self.assertEqual(after["thumb_key"], item["thumb_key"])
        self.assertEqual(self.lib.folders(), ["Travel/2024"])
        self.assertEqual(self.lib.scan()["unchanged"], 1)

    def test_move_to_root_and_back(self):
        make_image(self.root / "sub" / "a.jpg")
        self.scan()
        item = self.item("a.jpg")
        self.lib.move_item(item["id"], "")
        self.assertEqual(self.lib.get_item(item["id"])["rel_path"], "a.jpg")
        self.assertEqual(self.lib.folders(), [])

    def test_move_rejects_invalid_or_same_folder(self):
        make_image(self.root / "sub" / "a.jpg")
        self.scan()
        item = self.item("a.jpg")
        for folder in ["../escape", "x/../y", ".hidden", "x/.y", "a:b"]:
            self.assertOrganizeError(400, self.lib.move_item, item["id"], folder)
        self.assertOrganizeError(400, self.lib.move_item, item["id"], "sub")
        self.assertTrue((self.root / "sub" / "a.jpg").is_file())

    def test_move_conflict_moves_nothing(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "b.jpg")
        make_image(self.root / "sub" / "a.jpg")
        self.scan()
        ids = [self.item_at("a.jpg")["id"], self.item_at("b.jpg")["id"]]

        err = self.assertOrganizeError(409, self.lib.move_many, ids, "sub")

        self.assertEqual(err.extra["conflicts"], ["a.jpg"])
        self.assertTrue((self.root / "a.jpg").is_file())
        self.assertTrue((self.root / "b.jpg").is_file())
        self.assertEqual({i["rel_path"] for i in self.lib.query()},
                         {"a.jpg", "b.jpg", "sub/a.jpg"})

    def test_move_batch_with_duplicate_target_names_is_a_conflict(self):
        make_image(self.root / "x" / "a.jpg")
        make_image(self.root / "y" / "a.jpg")
        self.scan()
        ids = [self.item_at("x/a.jpg")["id"], self.item_at("y/a.jpg")["id"]]

        self.assertOrganizeError(409, self.lib.move_many, ids, "z")
        self.assertFalse((self.root / "z").exists())
        self.assertTrue((self.root / "x" / "a.jpg").is_file())
        self.assertTrue((self.root / "y" / "a.jpg").is_file())

    def test_move_many_moves_companions_with_their_item(self):
        make_image(self.root / "a.jpg")
        (self.root / "a.AAE").write_text("<aae/>")
        make_image(self.root / "b.jpg")
        self.scan()
        ids = [self.item("a.jpg")["id"], self.item("b.jpg")["id"]]

        files = self.lib.move_many(ids, "Trip")

        self.assertEqual([f["to"] for f in files],
                         ["Trip/a.jpg", "Trip/a.AAE", "Trip/b.jpg"])
        self.assertEqual(sorted(os.listdir(self.root / "Trip")), ["a.AAE", "a.jpg", "b.jpg"])

    # ---- bulk rename ----------------------------------------------------

    def test_bulk_rename_numbers_in_order_and_dry_run_changes_nothing(self):
        for name in ["a.jpg", "b.jpg", "c.jpg"]:
            make_image(self.root / name)
        self.scan()
        ids = [self.item(n)["id"] for n in ("c.jpg", "a.jpg", "b.jpg")]

        plan = self.lib.plan_rename_many(ids, "White Sandy Beach!")

        self.assertEqual([f["to"] for f in plan], [
            "white-sandy-beach-01.jpg",
            "white-sandy-beach-02.jpg",
            "white-sandy-beach-03.jpg",
        ])
        self.assertEqual(self.names(), ["a.jpg", "b.jpg", "c.jpg"])

        files = self.lib.rename_many(ids, "White Sandy Beach!")

        self.assertEqual(files, plan)
        self.assertEqual(self.names(), [
            "white-sandy-beach-01.jpg", "white-sandy-beach-02.jpg", "white-sandy-beach-03.jpg"])
        self.assertEqual(self.lib.query(q="white-sandy-beach-01")[0]["rel_path"],
                         "white-sandy-beach-01.jpg")

    def test_bulk_rename_padding_for_ten_or_more(self):
        for i in range(10):
            make_image(self.root / f"img{i}.jpg")
        self.scan()
        ids = [self.item(f"img{i}.jpg")["id"] for i in range(10)]

        files = self.lib.rename_many(ids, "beach")

        self.assertEqual(files[0]["to"], "beach-01.jpg")
        self.assertEqual(files[9]["to"], "beach-10.jpg")

    def test_bulk_rename_skips_existing_and_planned_names(self):
        make_image(self.root / "beach-01.jpg")
        make_image(self.root / "a.jpg")
        make_image(self.root / "b.jpg")
        self.scan()
        ids = [self.item("a.jpg")["id"], self.item("b.jpg")["id"]]

        plan = self.lib.plan_rename_many(ids, "beach")

        self.assertEqual([f["to"] for f in plan], ["beach-02.jpg", "beach-03.jpg"])

    def test_bulk_rename_treats_companions_as_one_unit(self):
        make_image(self.root / "IMG_1.jpg")
        make_image(self.root / "IMG_1.png")
        (self.root / "IMG_1.AAE").write_text("<aae/>")
        make_image(self.root / "IMG_2.jpg")
        self.scan()
        ids = [self.item(n)["id"] for n in ("IMG_1.jpg", "IMG_1.png", "IMG_2.jpg")]

        files = self.lib.rename_many(ids, "beach", include_companions=True)

        self.assertEqual([f["to"] for f in files], [
            "beach-01.jpg", "beach-01.AAE", "beach-01.png", "beach-02.jpg"])
        self.assertEqual(self.names(), ["beach-01.jpg", "beach-01.png", "beach-02.jpg"])

    def test_bulk_rename_without_companions_numbers_each_item(self):
        make_image(self.root / "IMG_1.jpg")
        make_image(self.root / "IMG_1.png")
        self.scan()
        ids = [self.item(n)["id"] for n in ("IMG_1.jpg", "IMG_1.png")]

        files = self.lib.rename_many(ids, "beach", include_companions=False)

        self.assertEqual([f["to"] for f in files], ["beach-01.jpg", "beach-02.png"])

    def test_bulk_rename_spans_folders_and_handles_swaps(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "sub" / "b.jpg")
        self.scan()
        ids = [self.item("a.jpg")["id"], self.item("b.jpg")["id"]]

        files = self.lib.rename_many(ids, "beach")

        self.assertEqual([f["to"] for f in files],
                         ["beach-01.jpg", "sub/beach-02.jpg"])
        self.assertTrue((self.root / "beach-01.jpg").is_file())
        self.assertTrue((self.root / "sub" / "beach-02.jpg").is_file())

    def test_bulk_rename_can_swap_names(self):
        make_image(self.root / "beach-02.jpg")
        make_image(self.root / "beach-01.jpg")
        self.scan()
        ids = [self.item("beach-02.jpg")["id"], self.item("beach-01.jpg")["id"]]

        files = self.lib.rename_many(ids, "beach")

        self.assertEqual(files, [
            {"from": "beach-02.jpg", "to": "beach-01.jpg"},
            {"from": "beach-01.jpg", "to": "beach-02.jpg"},
        ])
        self.assertEqual(self.names(), ["beach-01.jpg", "beach-02.jpg"])
        self.lib.undo_last()
        self.assertEqual(self.names(), ["beach-01.jpg", "beach-02.jpg"])

    def test_bulk_rename_rejects_bad_input(self):
        make_image(self.root / "a.jpg")
        self.scan()
        item = self.item("a.jpg")
        self.assertOrganizeError(400, self.lib.plan_rename_many, [], "beach")
        self.assertOrganizeError(400, self.lib.plan_rename_many, ["x"], "beach")
        self.assertOrganizeError(400, self.lib.plan_rename_many, [item["id"]], "!!!")
        self.assertOrganizeError(404, self.lib.plan_rename_many, [999], "beach")

    # ---- undo -----------------------------------------------------------

    def test_undo_rename_restores_file_and_index(self):
        make_image(self.root / "IMG_1.jpg")
        self.scan()
        item = self.item("IMG_1.jpg")
        self.assertEqual(self.lib.undo_count(), 0)
        self.lib.rename_item(item["id"], "beach")
        self.assertEqual(self.lib.undo_count(), 1)

        files = self.lib.undo_last()

        self.assertEqual(files, [{"from": "beach.jpg", "to": "IMG_1.jpg"}])
        self.assertTrue((self.root / "IMG_1.jpg").is_file())
        self.assertFalse((self.root / "beach.jpg").exists())
        self.assertEqual(self.lib.get_item(item["id"])["name"], "IMG_1.jpg")
        self.assertEqual(self.lib.undo_count(), 0)
        self.assertOrganizeError(404, self.lib.undo_last)

    def test_undo_steps_back_through_several_operations(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "b.jpg")
        self.scan()
        a, b = self.item("a.jpg"), self.item("b.jpg")
        self.lib.rename_item(a["id"], "first")
        self.lib.move_item(b["id"], "Trip")
        self.assertEqual(self.lib.undo_count(), 1)

        self.lib.undo_last()
        self.assertEqual({i["rel_path"] for i in self.lib.query()}, {"first.jpg", "b.jpg"})
        self.assertEqual(self.lib.undo_count(), 1)
        self.lib.undo_last()
        self.assertEqual({i["rel_path"] for i in self.lib.query()}, {"a.jpg", "b.jpg"})
        self.assertEqual(self.lib.undo_count(), 0)

    def test_undo_bulk_restores_every_file(self):
        for name in ["a.jpg", "b.jpg", "c.jpg"]:
            make_image(self.root / name)
        (self.root / "a.AAE").write_text("<aae/>")
        self.scan()
        ids = [self.item(n)["id"] for n in ("a.jpg", "b.jpg", "c.jpg")]
        files = self.lib.rename_many(ids, "beach")
        self.assertEqual(self.lib.undo_count(), len(files))

        self.lib.undo_last()

        self.assertEqual(self.names(), ["a.jpg", "b.jpg", "c.jpg"])
        self.assertTrue((self.root / "a.AAE").is_file())

    def test_undo_move_recreates_missing_folders(self):
        make_image(self.root / "sub" / "a.jpg")
        self.scan()
        item = self.item("a.jpg")
        self.lib.move_item(item["id"], "Trip")
        shutil.rmtree(self.root / "sub")

        self.lib.undo_last()

        self.assertTrue((self.root / "sub" / "a.jpg").is_file())
        self.assertEqual(self.lib.get_item(item["id"])["rel_path"], "sub/a.jpg")

    def test_undo_conflict_changes_nothing(self):
        make_image(self.root / "IMG_1.jpg")
        self.scan()
        item = self.item("IMG_1.jpg")
        self.lib.rename_item(item["id"], "beach")
        make_image(self.root / "IMG_1.jpg")  # a new file took the old name

        self.assertOrganizeError(409, self.lib.undo_last)

        self.assertTrue((self.root / "beach.jpg").is_file())
        self.assertTrue((self.root / "IMG_1.jpg").is_file())
        self.assertEqual(self.lib.undo_count(), 1)

    def test_undo_fails_when_current_file_is_gone(self):
        make_image(self.root / "IMG_1.jpg")
        self.scan()
        item = self.item("IMG_1.jpg")
        self.lib.rename_item(item["id"], "beach")
        (self.root / "beach.jpg").unlink()

        self.assertOrganizeError(409, self.lib.undo_last)
        self.assertEqual(self.lib.undo_count(), 1)

    def test_undo_after_rescan(self):
        make_image(self.root / "IMG_1.jpg")
        self.scan()
        item = self.item("IMG_1.jpg")
        self.lib.rename_item(item["id"], "beach")
        self.assertEqual(self.lib.scan()["unchanged"], 1)

        self.lib.undo_last()

        self.assertTrue((self.root / "IMG_1.jpg").is_file())

    # ---- queries --------------------------------------------------------

    def test_query_folder_filter_and_path_search(self):
        make_image(self.root / "a.jpg")
        make_image(self.root / "Travel" / "beach.jpg")
        make_image(self.root / "Travel" / "2024" / "x.jpg")
        self.scan()

        self.assertEqual({i["name"] for i in self.lib.query(q="travel")},
                         {"beach.jpg", "x.jpg"})
        self.assertEqual({i["name"] for i in self.lib.query(folder="Travel")}, {"beach.jpg"})
        self.assertEqual({i["name"] for i in self.lib.query(folder="Travel/2024")}, {"x.jpg"})
        self.assertEqual(self.lib.query(folder="nowhere"), [])
        self.assertEqual(self.lib.folders(), ["Travel", "Travel/2024"])

    # ---- locking --------------------------------------------------------

    def test_operations_report_busy_while_fs_lock_is_held(self):
        make_image(self.root / "a.jpg")
        self.scan()
        item = self.item("a.jpg")
        with self.lib.fs_lock:
            for call in (lambda: self.lib.rename_item(item["id"], "beach"),
                         lambda: self.lib.move_item(item["id"], "sub"),
                         lambda: self.lib.rename_many([item["id"]], "beach"),
                         lambda: self.lib.move_many([item["id"]], "sub"),
                         lambda: self.lib.undo_last()):
                err = self.assertOrganizeError(409, call)
                self.assertEqual(str(err), "busy")
        self.assertTrue((self.root / "a.jpg").is_file())
        self.assertEqual(self.names(), ["a.jpg"])
