"""The shared ignore list (user_media_ignore_list.py) as every stage sees it:
FfsAdapter.ignore_test resolves an app entry, stored by bundle id, to this
case's container GUID; the header scan, zip discovery and User Media then
leave the same files out (owner, 2026-12-12)."""
import os
import pickle
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

from adapters.ffs import FfsAdapter
from header_counts import _header_candidate_matches

APP = "mobile/Containers/Data/Application"
GUID = "1A2B3C4D-0000-0000-0000-000000000001"
ENTRIES = ["*@2x.png*", f"{APP}/com.netflix.Netflix", "mobile/Media/iTunes_Control/iTunes/Artwork"]


def _adapter(fmt=FfsAdapter.FORMAT_CELLEBRITE):
    ad = FfsAdapter(fmt, "filesystem2", "filesystem1")
    ad.set_guid_map({GUID: "com.netflix.Netflix"}, {})
    return ad


def test_app_entry_matches_its_guid_folder_and_patterns_still_match():
    test = _adapter().ignore_test(ENTRIES)
    assert test(f"{APP}/{GUID}/Library/Caches/poster.jpg")
    assert not test(f"{APP}/9999-OTHER/Library/photo.jpg")
    assert test("mobile/Media/iTunes_Control/iTunes/Artwork/Caches/100x100/00/abc")
    assert test(f"{APP}/9999-OTHER/icon@2x.png")
    assert not test("mobile/Media/DCIM/100APPLE/IMG_0001.HEIC")


def test_graykey_paths_match_the_same_entries():
    ad = _adapter(FfsAdapter.FORMAT_GRAYKEY)
    test = ad.ignore_test(ENTRIES)
    assert test(f"private/var/{APP}/{GUID}/Documents/a.png")
    assert test("private/var/mobile/Media/iTunes_Control/iTunes/Artwork/x")


def test_empty_list_is_no_test_and_the_adapter_still_pickles():
    ad = _adapter()
    assert ad.ignore_test([]) is None
    ad.ignore_test(ENTRIES)
    copy = pickle.loads(pickle.dumps(ad))           # a stage in another process
    assert copy.ignore_test(ENTRIES)(f"{APP}/{GUID}/x.jpg")


def test_header_scan_still_reads_ignored_files():
    """Owner decision, 2026-12-12: ignored files are still typed, so they
    stay reviewable ("Show Media Excluded by Ignore List"); an extensionless
    album cover skipped by the scan was no longer a picture anywhere."""
    ad = _adapter()
    assert ad.ignore_test(ENTRIES)(f"{APP}/{GUID}/Library/poster")
    folders = tuple(ad.scan_folders())
    path = f"{APP}/{GUID}/Library/poster"
    assert _header_candidate_matches(path, folders, 1, ())
    assert _header_candidate_matches(path, folders, 2, ())


def test_user_media_folders_are_the_scan_folders():
    ad = _adapter()
    assert ad.user_media_folders() == ad.scan_folders()
    # the whole partition minus the exclude list (2026-12-13)
    assert ad.user_media_folders() == ['']
    assert "containers/Bundle/" in ad.scan_excludes()
    assert not any("mobile/Library/SMS/".startswith(e) for e in ad.scan_excludes())
