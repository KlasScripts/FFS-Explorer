import shutil
import sqlite3
from contextlib import closing

import artifact_runner


def test_safari_reports_preserve_live_and_deleted_record_identity(tmp_path):
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    source = tmp_path / "source.db"
    captured = tmp_path / "History.db"
    search_url = "https://www.google.co.uk/search?q=fern+%2B+leaf"
    deleted_url = "https://example.org/safari-deletion-control"
    with closing(sqlite3.connect(source, isolation_level=None)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE history_items(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "url TEXT NOT NULL, visit_count INTEGER, status_code INTEGER)")
        db.execute("CREATE TABLE history_visits(id INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "history_item INTEGER NOT NULL, visit_time REAL NOT NULL, title TEXT, "
                   "redirect_source INTEGER, redirect_destination INTEGER, origin INTEGER)")
        db.executemany("INSERT INTO history_items VALUES (?, ?, 1, 0)", [
            (1, search_url), (2, deleted_url), (3, "https://google.co.uk.example.org/search?q=unrelated"),
        ])
        db.executemany("INSERT INTO history_visits VALUES (?, ?, ?, ?, NULL, NULL, 0)", [
            (11, 1, 750000000.25, "Google search"), (12, 2, 750000001.25, "Deleted control"),
            (13, 3, 750000002.25, "Unrelated"),
        ])
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("BEGIN")
        db.execute("DELETE FROM history_visits WHERE id = 12")
        db.execute("DELETE FROM history_items WHERE id = 2")
        db.execute("COMMIT")
        for suffix in ("", "-wal"):
            shutil.copyfile(f"{source}{suffix}", f"{captured}{suffix}")

    paths = {"history": str(captured)}
    assert [r["visit_id"] for r in modules["safari_history"].run(paths)] == [11, 13]
    [search] = modules["safari_search"].run(paths)
    assert (search["search_term"], search["visit_time"], search["url"]) == (
        "fern + leaf", 750000000.25, search_url,
    )
    [visit] = modules["safari_deleted_visits"].run(paths)
    [item] = modules["safari_deleted_history_items"].run(paths)
    assert (visit["status"], visit["row_id"], visit["history_item_id"]) == ("Deleted", 12, 2)
    assert (item["status"], item["row_id"], item["url"]) == ("Deleted", 2, deleted_url)


def test_only_root_private_group_sets_private_mode(tmp_path):
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    path = tmp_path / "SafariTabs.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("CREATE TABLE bookmarks(id INTEGER PRIMARY KEY, parent INTEGER, "
                   "title TEXT, url TEXT, type INTEGER)")
        db.executemany("INSERT INTO bookmarks VALUES (?, ?, ?, ?, ?)", [
            (1, None, "Private", None, 1),
            (2, None, "Local", None, 1),
            (3, 2, "Private", None, 1),
            (4, 1, "Private test page", "https://example.org/1", 0),
            (5, 3, "Normal test page", "https://example.org/2", 0),
            (6, 99, "Unknown test page", "https://example.org/3", 0),
        ])
    rows = modules["safari_tabs"].run({"safari_tabs": str(path)})
    assert {r["safari_tab_id"]: r["browsing_mode"] for r in rows} == {
        4: "Private", 5: "Normal", 6: "Unknown",
    }


def test_favicons_keep_both_tables_and_their_times_apart(tmp_path):
    """Schema as on iOS 16.5, 17, 18 and the iOS 27.2 Simulator. Values from
    the gtlab Simulator run (2026-11-30): a Google search, and a control URL
    deleted from History that stays in rejected_resources."""
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    db_path = tmp_path / "Favicons.db"
    search = ("https://www.google.com/search?q=gtlab+safari+fern+1130&ie=UTF-8&oe=UTF-8"
              "&hl=en-gb&client=safari&sei=BcINa5-RFsLPhbIP0uvgwQE")
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TABLE page_url (url TEXT NOT NULL ON CONFLICT FAIL UNIQUE ON CONFLICT REPLACE,
                                   uuid TEXT NOT NULL ON CONFLICT FAIL);
            CREATE TABLE icon_info (uuid TEXT PRIMARY KEY NOT NULL, url TEXT NOT NULL, timestamp INTEGER,
                                    width INTEGER DEFAULT 0, height INTEGER DEFAULT 0,
                                    has_generated_representations INTEGER DEFAULT 0);
            CREATE TABLE rejected_resources (page_url TEXT NOT NULL ON CONFLICT FAIL,
                                             icon_url TEXT NOT NULL ON CONFLICT FAIL, timestamp INTEGER,
                                             UNIQUE(page_url, icon_url));
        """)
        db.execute("INSERT INTO icon_info VALUES ('G', 'https://www.gstatic.com/favicon.ico', 817748224.0055, 32, 32, 0)")
        db.executemany("INSERT INTO page_url VALUES (?, 'G')", [("https://www.google.com",), (search,)])
        db.execute("INSERT INTO rejected_resources VALUES ('https://example.org/?gtlab-delete-control-1130', "
                   "'data:,', 817756576.05018306)")
        db.commit()

    rows = modules["safari_favicons"].run({"favicons": str(db_path)})
    assert [r["source"] for r in rows] == ["page_url", "page_url", "rejected_resources"]
    found = rows[1]
    assert found["search_term"] == "gtlab safari fern 1130"
    assert found["icon_saved"] == 817748224.0055 and found["icon_rejected"] is None
    assert found["pages_sharing_icon"] == 2
    # sei token: 2026-11-30 18:35:49.36 UTC, Safari's visit was 18:35:49.44
    assert abs(found["google_token_time"] - 1796063749.362655) < 1e-6
    rejected = rows[2]
    assert rejected["page_url"] == "https://example.org/?gtlab-delete-control-1130"
    assert rejected["icon_rejected"] == 817756576.05018306 and rejected["icon_saved"] is None
    assert rejected["rejected_rowid"] == 1 and rejected["page_rowid"] is None


def test_google_token_time_refuses_implausible_values():
    from safari_shared import google_token_time
    assert google_token_time("https://www.google.com/search?q=x") is None
    assert google_token_time("https://www.google.com/search?q=x&ei=AAAA") is None        # too short
    assert google_token_time("https://www.google.com/search?q=x&ei=AAAAAAA") is None     # 1970


def test_cache_db_records_read_response_by_shape_and_utc_time(tmp_path):
    import plistlib
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    db_path = tmp_path / "Cache.db"
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 40
    url = ("https://cdn2.smoot.apple.com/image?.sig=x&domain=kg&image_url="
           "https%3A%2F%2Fupload.wikimedia.org%2Fpic.jpg")
    response = plistlib.dumps({"Version": 1, "Array": [
        {"_CFURLString": url}, 0.0, 0, 200, {"Content-Type": "image/jpeg", "Date": "Fri, 12 Jan 2024 00:37:37 GMT"},
        "image/jpeg", "__CFURLResponseNullTokenString__"]}, fmt=plistlib.FMT_BINARY)
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TABLE cfurl_cache_response(entry_ID INTEGER PRIMARY KEY AUTOINCREMENT, version INTEGER,
                hash_value INTEGER, storage_policy INTEGER, request_key TEXT UNIQUE,
                time_stamp NOT NULL DEFAULT CURRENT_TIMESTAMP, partition TEXT);
            CREATE TABLE cfurl_cache_blob_data(entry_ID INTEGER PRIMARY KEY, response_object BLOB,
                request_object BLOB, proto_props BLOB, user_info BLOB);
            CREATE TABLE cfurl_cache_receiver_data(entry_ID INTEGER PRIMARY KEY, isDataOnFS INTEGER, receiver_data BLOB);
        """)
        db.execute("INSERT INTO cfurl_cache_response VALUES (1, 0, 0, 0, ?, '2024-01-12 00:37:37', NULL)", (url,))
        db.execute("INSERT INTO cfurl_cache_blob_data VALUES (1, ?, NULL, NULL, NULL)", (response,))
        db.execute("INSERT INTO cfurl_cache_receiver_data VALUES (1, 0, ?)", (jpeg,))
        db.commit()
    [row] = modules["safari_cache_records"].run({"cache": str(db_path), "_parser_files_dir": str(tmp_path / "out")})
    assert row["cached"] == 1705019857.0                   # 2024-01-12 00:37:37 UTC
    assert row["status"] == 200 and row["content_type"] == "image/jpeg"
    assert row["suggestion_image_url"] == "https://upload.wikimedia.org/pic.jpg"
    assert row["stored_in"] == "Cache.db" and row["body_size"] == len(jpeg)
    assert open(row["decoded_media_path"], "rb").read() == jpeg


def test_downloads_read_ios27_keys_and_bookmark_path(tmp_path):
    """Keys and values as Safari wrote them on the gtlab Simulator (iOS 27.2,
    2026-12-01); the bookmark is built in the same layout (header u32 at 12
    = data start; first 0x0601 array = offsets of the path strings)."""
    import datetime as dt
    import plistlib
    import struct
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    comps = ["private", "var", "mobile", "Containers", "Shared", "AppGroup", "GUID",
             "File Provider Storage", "Downloads", "gt-download-1201.zip"]
    data, offsets = b"\x00\x00\x00\x00", []
    for c in comps:
        offsets.append(len(data))
        raw = c.encode()
        data += struct.pack("<II", len(raw), 0x0101) + raw + b"\x00" * (-len(raw) % 4)
    arr = struct.pack("<II", 4 * len(offsets), 0x0601) + b"".join(struct.pack("<I", o) for o in offsets)
    # the path array must be the first array record: put it before the strings
    shift = len(arr)
    arr = struct.pack("<II", 4 * len(offsets), 0x0601) + b"".join(struct.pack("<I", o + shift) for o in offsets)
    body = b"\x00\x00\x00\x00" + arr + data[4:]
    header = b"book" + struct.pack("<I", 48 + len(body)) + b"\x00" * 4 + struct.pack("<I", 48) + b"\x00" * 32
    entry = {"SourceURL": "http://localhost:8741/files/gt-download-1201.zip",
             "DateAdded": dt.datetime(2026, 12, 1, 6, 2, 21, 297616),
             "DateFinished": dt.datetime(2026, 12, 1, 6, 2, 43, 656981),
             "BytesLoaded": 5751, "BytesExpected": 5751, "MIMEType": "application/zip",
             "UTI": "public.zip-archive", "State": 4, "Identifier": "12AFD6A5",
             "BookmarkData": header + body}
    path = tmp_path / "Downloads.plist"
    path.write_bytes(plistlib.dumps({"DownloadHistory": [entry]}, fmt=plistlib.FMT_BINARY))
    [row] = modules["safari_downloads"].run({"downloads": str(path)})
    assert row["url"] == "http://localhost:8741/files/gt-download-1201.zip"
    assert row["date_added"] == 1796104941.297616 and row["date_finished"] == 1796104963.656981
    assert row["saved_path"] == "/" + "/".join(comps)
    assert row["bytes_loaded"] == 5751 and row["mime_type"] == "application/zip"
    assert modules["safari_downloads"]._archive_path(row["saved_path"], {}) == \
        "mobile/Containers/Shared/AppGroup/GUID/File Provider Storage/Downloads/gt-download-1201.zip"


def test_tabs_mark_browserstate_rows_closed_and_read_both_time_units(tmp_path):
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    db = tmp_path / "BrowserState.db"
    with closing(sqlite3.connect(db)) as c:
        c.execute("CREATE TABLE tabs (id INTEGER PRIMARY KEY, uuid TEXT, title TEXT, url TEXT, "
                  "private_browsing INTEGER, last_viewed_time REAL)")
        c.executemany("INSERT INTO tabs VALUES (?, ?, ?, ?, 0, ?)", [
            (1, "A", "Google", "https://www.google.com/", 1796105346.341986),   # iOS 27.2 (Unix)
            (2, "B", "Twitter image", "https://ton.twitter.com/x.jpg", 742060073.124095),  # Josh iOS 17 (Cocoa)
        ])
        c.commit()
    rows = modules["safari_tabs"].run({"browser_state": str(db)})
    assert [r["tab_state"].split(" ")[0] for r in rows] == ["Closed", "Closed"]
    assert rows[0]["closed_time"] == 1796105346.341986 and rows[0]["closed_time_unit"].startswith("Unix")
    assert abs(rows[1]["closed_time"] - 1720367273.124095) < 1e-6 and rows[1]["closed_time_unit"].startswith("Cocoa")


def test_bookmarks_date_added_preview_and_deleted_flag_rows_listed(tmp_path):
    import datetime as dt
    import plistlib
    modules = dict(artifact_runner.load_artifacts("ios")[0])
    db_path = tmp_path / "Bookmarks.db"
    attrs = plistlib.dumps({"com.apple.Bookmark": {"PreviewText": "GT download gt1201 Download the test ZIP",
                                                   "DateAdded": dt.datetime(2026, 12, 1, 6, 12, 46, 429958)}},
                           fmt=plistlib.FMT_BINARY)
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE bookmarks (id INTEGER PRIMARY KEY, title TEXT, url TEXT, parent INTEGER, "
                   "hidden INTEGER, deleted INTEGER, locally_added INTEGER, extra_attributes BLOB)")
        db.executemany("INSERT INTO bookmarks VALUES (?, ?, ?, ?, 0, ?, ?, ?)", [
            (0, "Root", None, None, 0, 0, None),
            (13, "GT download gt1201", "http://localhost:8741/download.html?v=2", 0, 0, 1, attrs),
            (14, "Flagged", "https://example.org/flagged", 0, 1, 0, None),
        ])
        db.commit()
    rows = modules["safari_bookmarks"].run({"bookmarks": str(db_path)})
    assert [r["id"] for r in rows] == [13, 14]
    assert rows[0]["date_added"] == 1796105566.429958 and rows[0]["folder"] == "Root"
    assert rows[0]["preview_text"].startswith("GT download") and rows[0]["locally_added"] == 1
    assert rows[1]["deleted_flag"] == 1                      # listed, not hidden
