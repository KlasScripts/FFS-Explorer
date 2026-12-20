name = "Chrome Bookmarks"
app_group_label = "Chrome"
group_sort_key = 5
description = (
    "Chrome bookmarks, from the plain-JSON Default/Bookmarks file -- "
    "walks all three root folders (Bookmarks bar, Other bookmarks, "
    "Mobile bookmarks) recursively, one row per url-type node, with "
    "`folder` showing the full nested folder path it lives in. "
    "No real bookmark exists anywhere on Joshua Hickman's documented "
    "Android 14 image across all three of its installed browsers "
    "(checked directly -- 0 url-type nodes in each), so this parser's "
    "extraction logic is only structurally verified against that real "
    "(empty) JSON schema plus a synthetic example matching Chromium's "
    "documented node shape -- not yet exercised against a real "
    "populated bookmark. Selecting a row loads the WHOLE Bookmarks file "
    "into the Hex/Text preview panel (there is no separate on-disk cell "
    "per bookmark the way a SQLite row has -- every row shares the same "
    "one JSON file) -- the Text tab is the useful view here, not Hex "
    "(a small JSON file's own bytes are already plain, readable text; "
    "hex would just show its ASCII/UTF-8 bytes as illegible hex pairs)."
)
app_path = "data/data/com.android.chrome"
# No required files -- Bookmarks is declared optional below and run()
# returns [] if it's missing, rather than the whole parser failing to
# run. `files` must still exist (even empty) for the multi-file API to
# activate at all -- see artifact_runner.py's hasattr(module, 'files')
# check.
files = {}
optional_files = {
    "bookmarks": "app_chrome/Default/Bookmarks",
}

timestamp_fields = {
    "date_added": "webkit_us",
    "date_modified": "webkit_us",
    "date_last_used": "webkit_us",
}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'date_added': {'meaning': 'Bookmark added (Bookmarks date_added)',
                                  'event_name': 'Chrome bookmark added',
                                  'app_name': 'Chrome',
                                  'detail': ['name', 'url']},
                   'date_last_used': {'meaning': 'Bookmark last opened (Bookmarks date_last_used)',
                                      'event_name': 'Chrome bookmark opened',
                                      'app_name': 'Chrome',
                                      'detail': ['name', 'url']}}
timeline_skip = {'date_modified': "when a bookmark folder's contents last changed (a record stamp)"}
# What was bookmarked, its link, and when are the essentials; folder/
# date_modified/date_last_used are useful detail, not needed for a first
# pass.
core_fields = ["name", "url", "date_added"]

# A plain JSON file, not a SQLite table -- no per-row on-disk cell to jump
# to the way a SQL row has, so this uses the ui_path_field record_source
# shape (see artifacts/android/chrome_sessions.py, the first user of it)
# rather than table/rowid_fields: every row cites the SAME whole file
# (offset 0, length = the real file's own size), which is enough for the
# Hex/Text preview panel to load it -- the Text tab is what actually
# matters here (see description above), Hex is along for the ride via the
# same load.
hidden_fields = ["raw_ui_path", "raw_offset", "raw_length"]
record_source = [
    {"label": "Bookmarks File", "ui_path_field": "raw_ui_path"},
]


# Every bookmark (a "url" node) under any of the roots, at any depth, with
# the names of the folders above it. Chrome stores the times as WebKit
# microseconds in strings. The whole file is the row's Record hex span.
json_file = "bookmarks"
json_rows = "roots/*/children**"
json_where = {"type": "url"}
json_columns = {
    "name": "name", "url": "url", "folder": "ancestors(name)",
    "date_added": "date_added:int", "date_modified": "date_modified:int",
    "date_last_used": "date_last_used:int", "raw_guid": "guid", "raw_id": "id",
    "raw_ui_path": "path()", "raw_offset": "offset()", "raw_length": "size()",
}
