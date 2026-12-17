"""Photos Metadata shows ZASSET.ZUUID, which the parser already reads."""
import os
import sqlite3
import sys
from contextlib import closing

from artifact_runner import load_artifacts


def _photos(path, columns, rows):
    placeholders = ", ".join("?" * len(rows[0]))
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"CREATE TABLE ZASSET ({columns})")
        db.executemany(f"INSERT INTO ZASSET VALUES ({placeholders})", rows)
        db.commit()


def test_photos_metadata_shows_zuuid(tmp_path):
    db_path = tmp_path / "Photos.sqlite"
    zuuid = "2B5B58C9-0C1E-481E-9018-1C38DC5A894F"
    _photos(db_path,
            "Z_PK INTEGER PRIMARY KEY, ZUUID TEXT, ZDIRECTORY TEXT, ZFILENAME TEXT",
            [(1, zuuid, "DCIM/100APPLE", "IMG_0001.HEIC"),
             (2, None, "DCIM/100APPLE", "IMG_0002.JPG"),
             (3, "SKIP-ME", "", "IMG_0003.JPG")])
    mod = dict(load_artifacts("ios")[0])["photos_metadata"]
    rows = {row["asset_path"]: row for row in mod.run({"photos_db": str(db_path)})}
    assert set(rows) == {"DCIM/100APPLE/IMG_0001.HEIC", "DCIM/100APPLE/IMG_0002.JPG"}
    assert rows["DCIM/100APPLE/IMG_0001.HEIC"]["ZUUID"] == zuuid
    assert rows["DCIM/100APPLE/IMG_0002.JPG"]["ZUUID"] == ""


def test_photos_metadata_zuuid_blank_when_the_column_is_absent(tmp_path):
    db_path = tmp_path / "Photos.sqlite"
    _photos(db_path,
            "Z_PK INTEGER PRIMARY KEY, ZDIRECTORY TEXT, ZFILENAME TEXT",
            [(1, "DCIM/100APPLE", "IMG_0001.HEIC")])
    mod = dict(load_artifacts("ios")[0])["photos_metadata"]
    rows = mod.run({"photos_db": str(db_path)})
    assert len(rows) == 1
    assert rows[0]["asset_path"] == "DCIM/100APPLE/IMG_0001.HEIC"
    assert rows[0]["ZUUID"] == ""


def test_file_browser_photo_columns_carry_the_zuuid(tmp_path):
    """F-184: the File Browser's photo columns show each file's ZUUID,
    under the ZUUID heading (values and headers in the same order)."""
    import importlib.util
    import sqlite3
    from contextlib import closing
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for p in (os.path.join(root, 'app'), root):
        if p not in sys.path:
            sys.path.insert(0, p)
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_zuuid', os.path.join(root, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    from artifact_db import write_artifact_results
    with closing(sqlite3.connect(tmp_path / 'caseresults.db')) as db:
        write_artifact_results(db, 'photos_metadata', [{
            'asset_path': 'DCIM/100APPLE/IMG_0001.HEIC', 'Taken': '700000000',
            'Added': '700000100', 'Original Name': 'IMG_0001.HEIC',
            'ZUUID': 'FDF958BF-70CD-46D0-8E67-ED630476F98A', 'Album': 'Trip'}])
        db.commit()
    got = m._build_photo_index(str(tmp_path), {})['DCIM/100APPLE/IMG_0001.HEIC']
    cols = dict(zip(m._PHOTO_HEADERS, got))
    assert len(got) == len(m._PHOTO_HEADERS)
    assert cols['ZUUID'] == 'FDF958BF-70CD-46D0-8E67-ED630476F98A'
    assert cols['Original Name'] == 'IMG_0001.HEIC' and cols['Album'] == 'Trip'
    assert cols['Taken'] == '700000000' and cols['Added'] == '700000100'


def test_live_photo_video_gets_the_photos_zuuid_labelled(tmp_path):
    """A Live Photo's same-named .MOV has no asset of its own: the File
    Browser shows the photo's ZUUID on it, labelled; a .MOV the library
    lists itself keeps its own ZUUID."""
    import importlib.util
    from contextlib import closing as _closing
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    spec = importlib.util.spec_from_file_location('ffs_main_live', os.path.join(root, 'ffs-explorer.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    from artifact_db import write_artifact_results
    with _closing(sqlite3.connect(tmp_path / 'caseresults.db')) as db:
        write_artifact_results(db, 'photos_metadata', [
            {'asset_path': 'DCIM/100APPLE/IMG_0001.HEIC', 'ZUUID': 'AAAA', 'Live Photo': 'Live Photo'},
            {'asset_path': 'DCIM/100APPLE/IMG_0003.HEIC', 'ZUUID': 'CCCC', 'Live Photo': 'Live Photo'},
            {'asset_path': 'DCIM/100APPLE/IMG_0003.MOV', 'ZUUID': 'DDDD', 'Live Photo': ''},
            {'asset_path': 'DCIM/100APPLE/IMG_0004.HEIC', 'ZUUID': 'EEEE', 'Live Photo': ''}])
        db.commit()
    idx = m._build_photo_index(str(tmp_path), {})
    zi = m._PHOTO_HEADERS.index('ZUUID')
    assert idx['DCIM/100APPLE/IMG_0001.MOV'][zi] == 'AAAA (Live Photo video of IMG_0001.HEIC)'
    assert idx['DCIM/100APPLE/IMG_0003.MOV'][zi] == 'DDDD'           # its own asset wins
    assert 'DCIM/100APPLE/IMG_0004.MOV' not in idx                    # not a Live Photo
