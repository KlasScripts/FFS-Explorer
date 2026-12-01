import plistlib

from safari_shared import sqlite_rows

name = "Safari Bookmarks"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 5
description = (
    "Saved URL entries from Safari Bookmarks.db with their folder, hidden flag and the "
    "date added. Date Added and Preview Text come from the bookmark's extra_attributes "
    "(com.apple.Bookmark): in a controlled test (gtlab Simulator, iOS 27.2, 2026-12-01) "
    "Date Added was the moment Add to Bookmarks was tapped, and Preview Text held the "
    "page's own text. Safari's built-in bookmarks carried the date Safari first set itself "
    "up (all within one second on the Simulator), not a user action. Locally Added is 1 for a bookmark made on this device in that test. "
    "Deleting a bookmark in that test removed its row (the deleted flag was not used) "
    "and left its URL in the WAL: see Safari - Deleted & Changed Bookmarks. A row whose "
    "deleted flag is set is listed with Deleted Flag = 1, not hidden."
)
app_path = "mobile/Library/Safari"
files = {"bookmarks": "Bookmarks.db"}
timestamp_fields = {"date_added": "s"}
timeline_fields = {
    "date_added": {
        "meaning": "A Safari bookmark was added (com.apple.Bookmark DateAdded)",
        "event_name": "Bookmark added",
        "detail": ["title", "url"],
        "caution": "Checked once (iOS 27.2 Simulator). A synced bookmark may carry the date it was added on another device.",
    },
}
core_fields = ["date_added", "title", "url", "folder", "hidden"]
record_source = [{"label": "Bookmark", "file_key": "bookmarks", "table": "bookmarks",
                  "rowid_fields": ["id"]}]
deleted_tables = [
    {
        "category": "Browsers",
        "script": "safari_deleted_bookmarks",
        "name": "Safari — Deleted & Changed Bookmarks",
        "description": ("Earlier or deleted bookmarks records found in Bookmarks.db or its "
                        "SQLite sidecars. In a controlled test (iOS 27.2) deleting a bookmark "
                        "removed its row and left the URL in the WAL. A recovered row is "
                        "evidence of a stored record, not of when it was deleted."),
        "file_key": "bookmarks",
        "table": "bookmarks",
        "fields": {"id": "id", "title": "title", "url": "url", "parent": "parent",
                   "hidden": "hidden", "deleted": "deleted_flag"},
        "version_fields": ["title", "url", "parent", "hidden", "deleted"],
    },
]


def _attributes(blob):
    try:
        data = plistlib.loads(bytes(blob)) if blob else {}
    except Exception:
        return {}
    inner = data.get("com.apple.Bookmark") if isinstance(data, dict) else None
    return inner if isinstance(inner, dict) else {}


def run(paths):
    rows = sqlite_rows(paths["bookmarks"], "bookmarks",
                       ("id", "title", "url", "parent", "hidden", "deleted", "locally_added",
                        "extra_attributes"), required=("id", "url"))
    folders = {r["id"]: r["title"] for r in sqlite_rows(paths["bookmarks"], "bookmarks",
                                                        ("id", "title"), required=("id",))}
    out = []
    for row in rows:
        if not row["url"]:
            continue
        attrs = _attributes(row["extra_attributes"])
        added = attrs.get("DateAdded")
        if added is not None and hasattr(added, "timestamp"):
            from datetime import timezone
            added = (added if added.tzinfo else added.replace(tzinfo=timezone.utc)).timestamp()
        else:
            added = None
        out.append({
            "date_added": added, "title": row["title"], "url": row["url"],
            "folder": folders.get(row["parent"]), "parent": row["parent"],
            "hidden": row["hidden"], "deleted_flag": row["deleted"],
            "locally_added": row["locally_added"],
            "preview_text": attrs.get("PreviewText") or None, "id": row["id"],
        })
    return out
