from safari_shared import sqlite_rows

name = "Safari Bookmarks"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 5
description = "Saved URL entries from Safari Bookmarks.db with their stored parent IDs and hidden flags."
app_path = "mobile/Library/Safari"
files = {"bookmarks": "Bookmarks.db"}
core_fields = ["title", "url", "hidden"]
record_source = [{"label": "Bookmark", "file_key": "bookmarks", "table": "bookmarks",
                  "rowid_fields": ["id"]}]


def run(paths):
    rows = sqlite_rows(paths["bookmarks"], "bookmarks",
                       ("id", "title", "url", "parent", "hidden", "deleted"), required=("id", "url"))
    return [row for row in rows if row["url"] and not row["deleted"]]
