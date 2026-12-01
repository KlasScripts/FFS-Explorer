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
