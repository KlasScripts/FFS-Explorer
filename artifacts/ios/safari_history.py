from safari_shared import HISTORY_FILES, HISTORY_TIME, HISTORY_VISITS_QUERY

name = "Safari Web History"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 1
description = ("One row per live visit in Safari History.db. Visit and redirect URLs are "
               "resolved through their stored IDs. Origin and load flags are shown as stored. "
               "A URL missing from this history does not establish that it was never opened.")
app_path = "mobile/Library/Safari"
files = HISTORY_FILES
timestamp_fields = HISTORY_TIME
timeline_fields = {"visit_time": {"meaning": "Visit time stored by Safari",
                                 "app_name": "Safari", "detail": ["title", "url"]}}
record_source = [
    {"label": "Visit", "file_key": "history", "table": "history_visits", "rowid_fields": ["visit_id"]},
    {"label": "History Item", "file_key": "history", "table": "history_items", "rowid_fields": ["history_item_id"]},
]
core_fields = ["visit_time", "url", "title"]
deleted_tables = [
    {
        "category": "Browsers",
        "script": "safari_deleted_visits",
        "name": "Safari — Deleted & Changed Visits",
        "description": ("Earlier or deleted history_visits records found in History.db or its SQLite "
                        "sidecars. A recovered row is evidence of a stored record. Its absence "
                        "does not establish whether deletion or private browsing took place."),
        "file_key": "history",
        "table": "history_visits",
        "fields": {"id": "visit_id", "history_item": "history_item_id",
                   "visit_time": "visit_time", "title": "title",
                   "redirect_source": "redirect_source_id",
                   "redirect_destination": "redirect_destination_id", "origin": "origin"},
        "timestamp_fields": HISTORY_TIME,
        "timeline_fields": {"visit_time": {
            "meaning": "visit_time of a deleted or older history_visits record (Visit)",
            "event": "status", "app_name": "Safari", "detail": ["title"],
            "caution": ("A recovered record: see its Status and How Found. What the column records is "
                        "as in the main report.")}},
        "version_fields": ["history_item", "visit_time", "title", "redirect_source", "redirect_destination"],
        "links": [{"name": "linked_history_item", "what": "History Item", "column": "history_item",
                   "table": "history_items", "key": "id", "report": "safari_deleted_history_items"}],
    },
    {
        "category": "Browsers",
        "script": "safari_deleted_history_items",
        "name": "Safari — Deleted & Changed History Items",
        "description": ("Earlier or deleted history_items records. Each record contains the stored "
                        "URL and its item ID. A URL item by itself does not give a visit time."),
        "file_key": "history",
        "table": "history_items",
        "fields": {"id": "history_item_id", "url": "url", "visit_count": "visit_count",
                   "status_code": "status_code"},
        "version_fields": ["url", "visit_count", "status_code"],
    },
]


# The visits with their URLs (safari_shared.HISTORY_VISITS_QUERY).
sql_file = "history"
sql_query = HISTORY_VISITS_QUERY
