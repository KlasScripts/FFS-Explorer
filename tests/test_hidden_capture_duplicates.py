"""Saved duplicate rows of earlier GrayKey captures that the index now hides
(identical copies, ASSUMPTIONS.md A-72) are dropped at case open and each
group's size recounted."""
import importlib.util
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _module():
    spec = importlib.util.spec_from_file_location("ffs_explorer_main", os.path.join(ROOT, "ffs-explorer.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_hidden_captures_leave_the_saved_duplicate_groups():
    drop = _module()._without_hidden_captures
    sms, earlier = "Library/SMS/sms.db", "Library/SMS/sms [capture 1 of 2].db"
    photo = "Media/DCIM/100APPLE/IMG_0001.JPG"
    rows = {
        sms: {"md5": "a", "size": 10, "group_size": 2},
        earlier: {"md5": "a", "size": 10, "group_size": 2},
        photo: {"md5": "b", "size": 5, "group_size": 3},
        photo + ".copy": {"md5": "b", "size": 5, "group_size": 3},
        "Media/unpacked/IMG_0001.JPG": {"md5": "b", "size": 5, "group_size": 3},
    }
    listed = {sms, photo, photo + ".copy"}     # the unpacked copy joins the list later
    out = drop(rows, listed)
    assert sms not in out and earlier not in out           # group of one: no longer a duplicate
    assert {p: v["group_size"] for p, v in out.items()} == {
        photo: 3, photo + ".copy": 3, "Media/unpacked/IMG_0001.JPG": 3}
    assert drop(rows, listed | {earlier}) is rows           # nothing hidden: unchanged
