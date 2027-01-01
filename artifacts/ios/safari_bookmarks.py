import plistlib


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
        "app_name": "Safari", "event_name": "Bookmark added",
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


sql_file = "bookmarks"
# Each bookmark with its folder's title (the row its parent names); columns
# an older Bookmarks.db lacks are empty (id and url must be there).
sql_query = """
    SELECT b.id AS id, OPTIONAL(b.title) AS title, b.url AS url, OPTIONAL(b.parent) AS parent,
           OPTIONAL(b.hidden) AS hidden, OPTIONAL(b.deleted) AS deleted_flag,
           OPTIONAL(b.locally_added) AS locally_added, OPTIONAL(b.extra_attributes) AS extra_attributes,
           OPTIONAL(f.title) AS folder
    FROM bookmarks b
    LEFT JOIN {bookmarks?} f ON f.id = b.parent
"""


def run(paths):
    from datetime import timezone

    from sql_recipe import sql_report_rows

    out = []
    for row in sql_report_rows(paths, globals()):
        if not row["url"]:
            continue
        attrs = _attributes(row["extra_attributes"])
        added = attrs.get("DateAdded")
        if added is not None and hasattr(added, "timestamp"):
            added = (added if added.tzinfo else added.replace(tzinfo=timezone.utc)).timestamp()
        else:
            added = None
        out.append({
            "date_added": added, "title": row["title"], "url": row["url"],
            "folder": row["folder"], "parent": row["parent"],
            "hidden": row["hidden"], "deleted_flag": row["deleted_flag"],
            "locally_added": row["locally_added"],
            "preview_text": attrs.get("PreviewText") or None, "id": row["id"],
        })
    return out
