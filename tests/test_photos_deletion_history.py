import shutil
import sqlite3
from contextlib import closing

from artifact_runner import load_artifacts


def test_photos_deletion_history_uses_committed_wal_and_asset_entity(tmp_path):
    source = tmp_path / "source.sqlite"
    capture = tmp_path / "Photos.sqlite"
    asset_uuid = "2B5B58C9-0C1E-481E-9018-1C38DC5A894F"
    with closing(sqlite3.connect(source, isolation_level=None)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA wal_autocheckpoint=0;
            CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME TEXT, Z_SUPER INTEGER);
            INSERT INTO Z_PRIMARYKEY VALUES (3, 'AdditionalAssetAttributes', 0), (27, 'Asset', 0);
            CREATE TABLE ATRANSACTION (Z_PK INTEGER PRIMARY KEY, ZTIMESTAMP REAL, ZCONTEXTNAMETS INTEGER);
            CREATE TABLE ATRANSACTIONSTRING (Z_PK INTEGER PRIMARY KEY, ZNAME TEXT);
            INSERT INTO ATRANSACTIONSTRING VALUES (1, 'Maintenance');
            INSERT INTO ATRANSACTION VALUES (1, 700000000, NULL), (2, 710000000, 1);
            CREATE TABLE ACHANGE (
                Z_PK INTEGER PRIMARY KEY, ZCHANGETYPE INTEGER, ZENTITY INTEGER, ZENTITYPK INTEGER,
                ZTRANSACTIONID INTEGER, ZTOMBSTONE0 BLOB, ZTOMBSTONE1 BLOB, ZTOMBSTONE2 BLOB,
                ZTOMBSTONE3 BLOB, ZTOMBSTONE5 BLOB, ZTOMBSTONE6 BLOB
            );
            INSERT INTO ACHANGE VALUES (1, 0, 27, 345, 1, NULL, NULL, NULL, NULL, NULL, NULL);
            PRAGMA wal_checkpoint(TRUNCATE);
            INSERT INTO ACHANGE VALUES (2, 2, 3, 345, 2, NULL, NULL, NULL, NULL, NULL, NULL);
            INSERT INTO ACHANGE VALUES (3, 2, 27, 346, 2, NULL, NULL, NULL, '705000000', NULL, NULL);
        """)
        db.execute("INSERT INTO ACHANGE VALUES (4, 2, 27, 345, 2, ?, ?, ?, ?, ?, ?)",
                   (asset_uuid.encode(), b"1", b"Deleting expired asset from trash",
                    b"705000000", asset_uuid.encode(), b"\xff\x00"))
        for suffix in ("", "-wal"):
            shutil.copyfile(f"{source}{suffix}", f"{capture}{suffix}")

    mod = dict(load_artifacts("ios")[0])["photos_deletion_history"]
    wal = (tmp_path / "Photos.sqlite-wal").read_bytes()
    deleted, unknown = mod.run({"photos_db": str(capture)})
    assert (deleted["asset_uuid"], deleted["asset_row_id"]) == (asset_uuid, 345)
    assert (deleted["change_id"], deleted["insert_change_id"], deleted["transaction_id"]) == (4, 1, 2)
    assert (deleted["asset_row_inserted"], deleted["moved_to_trash"],
            deleted["deletion_recorded"]) == (700000000, 705000000, 710000000)
    assert deleted["deletion_reason"] == "Deleting expired asset from trash"
    assert deleted["transaction_context"] == "Maintenance"
    assert deleted["tombstone_6"] == "0xff00"
    assert unknown["asset_row_id"] == 346
    assert unknown["moved_to_trash"] is None
    assert unknown["asset_row_inserted"] is None
    assert (tmp_path / "Photos.sqlite-wal").read_bytes() == wal


def test_photos_deletion_history_decodes_verified_ios_27_tombstone():
    mod = dict(load_artifacts("ios")[0])["photos_deletion_history"]
    asset_uuid = "FA6707BA-893B-4770-88C9-205D95E2A62D"
    reason = "User deleted asset in trashedState"
    row = (488, 8, 113, 817940920.525834, "Photos", 459, 817940641.473464,
           None, "0", reason, "3", "817940709.158913", "1", asset_uuid)
    event = mod._event(row)
    assert event["asset_uuid"] == asset_uuid
    assert event["moved_to_trash"] == 817940709.158913
    assert event["deletion_reason"] == reason
    assert event["tombstone_6"] == asset_uuid

    unrecognized = mod._event((*row[:-2], "0", asset_uuid))
    assert unrecognized["asset_uuid"] is None
    assert unrecognized["moved_to_trash"] is None
    assert unrecognized["deletion_reason"] is None
