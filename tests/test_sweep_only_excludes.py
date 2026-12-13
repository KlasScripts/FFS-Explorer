"""Folders left out of the embedded-media sweep only (owner, 2026-12-13):
Android's data/vendor/mbrain, MediaTek telemetry whose 55 databases on the
Android 15 image hold no blob values. It stays in the header scan, Keyword
Search's "All User Data" and the Timeline; only the sweep skips it."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import embedded_media_scan as ems
import scan_rules
from adapters.ffs import FfsAdapter

DB = 'data/vendor/mbrain/mbrain_2025_03_03_08_35_53'


def test_mbrain_is_out_of_the_sweep_only():
    assert 'data/vendor/mbrain/' in scan_rules.embedded_media_excludes('android')
    assert not any(DB.startswith(p) for p in scan_rules.exclude_prefixes('android'))
    rows = {p: (why, checked) for p, why, checked in scan_rules.embedded_media_exclude_rules('android')}
    why, checked = rows['data/vendor/mbrain/']
    assert why and checked
    assert scan_rules.embedded_media_excludes('ios') == ()


def test_sweep_candidates_leave_it_out_and_keep_its_neighbours():
    ad = FfsAdapter(FfsAdapter.FORMAT_ZIP_EXTRAS, 'Dump', 'Dump')
    meta = {DB: {'size': 4096}, 'data/vendor/other/x.db': {'size': 4096},
            'data/data/com.whatsapp/databases/msgstore.db': {'size': 4096}}
    ov = {p: 'Database' for p in meta}
    folders = tuple(ad.scan_folders())
    sweep = tuple(ad.scan_excludes()) + tuple(ad.embedded_media_excludes())
    sq, _ = ems.enumerate_candidates(meta, ov, folders, sweep)
    assert DB not in sq
    assert 'data/vendor/other/x.db' in sq and 'data/data/com.whatsapp/databases/msgstore.db' in sq
    sq_all, _ = ems.enumerate_candidates(meta, ov, folders, tuple(ad.scan_excludes()))
    assert DB in sq_all                       # the header scope still has it
