"""Photos Metadata shows ZASSET.ZUUID, which the parser already reads."""
import sqlite3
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
