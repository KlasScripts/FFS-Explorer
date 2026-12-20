"""Downloads (Android): Android's Download Manager database (owner,
2026-12-20: system apps that give evidence of photo provenance).

com.android.providers.downloads/databases/downloads.db, table downloads:
one row per download an app handed to the Download Manager (or, with
destination 6, a finished download an app registered without it), with the
source URL, the app that asked for it (notificationpackage), where it was
saved (_data), type, sizes, status and the last change time; request_headers
holds the headers the app sent (User-Agent, and on the Josh Hickman Android
14 image Slack's Authorization bearer tokens). Status and destination codes
are AOSP's (frameworks/base core/java/android/provider/Downloads.java,
Downloads.Impl, read 2026-12-20).

Checked 2026-12-20: Josh Hickman Android 14 6 rows (Discord and Slack
attachment downloads, 3 registered without a URL), CTF25 Android 15 23
(Google Photos restores from googleusercontent.com into DCIM/Restored),
CTF26 11 (Play Store and Facebook app manager, all pending, no file).
No report read this database before.
"""

name = "Downloads"
category = "Media & Files"
description = (
    "Every download in Android's Download Manager database (downloads.db), one row per "
    "download, linked to the saved file in the archive: the source URL, the page it came from "
    "(referer), the app that asked for it, where it was saved, type, size, status, when it last "
    "changed, and the request headers the app sent.\n\n"
    "Requested by is notificationpackage, the app that handed the download over. Destination 6 "
    "(Registered by an app) is a download an app finished itself and registered with the "
    "Download Manager: such rows can have no URL (the value non-dwnldmngr-download-dont-"
    "retry2download is a placeholder, not a source). Last changed (lastmod) is when the "
    "Download Manager last updated the row; for a finished download that is about when it "
    "completed, not when it was requested. Request headers can hold credentials (Slack "
    "bearer tokens on the Android 14 test image): treat them as such. Status and destination "
    "are AOSP's codes (Downloads.Impl). A row can outlive its file; File in archive says "
    "whether the archive holds it. The same files' MediaStore rows are in Media Files: Origin."
)
app_path = "data/data/com.android.providers.downloads"
files = {"downloads": "databases/downloads.db"}
optional_files = {"downloads_wal": "databases/downloads.db-wal",
                  "downloads_shm": "databases/downloads.db-shm"}
timestamp_fields = {"last_changed": "ms"}
timeline_fields = {
    "last_changed": {
        "meaning": "Download Manager last updated the download (downloads.lastmod)",
        "event": "status", "app": "requested_by", "detail": ["source_url", "path"],
        "caution": ("For a finished download about when it completed; a later change to the row "
                    "(e.g. hidden from the Downloads list) moves it."),
    },
}
core_fields = ["last_changed", "source_url", "referer", "requested_by", "path", "file_link", "title",
               "mime_type", "total_bytes", "status", "destination", "deleted", "request_headers",
               "file_in_archive"]
media_fields = ["file_link"]
link_fields = ["file_link"]
byte_fields = ["total_bytes", "current_bytes"]
column_labels = {"source_url": "Source URL", "referer": "Referer", "requested_by": "Requested by (app)",
                 "file_link": "File", "last_changed": "Last changed", "request_headers": "Request headers",
                 "file_in_archive": "File in archive", "download_id": "Download id"}

# The SQLite recipe (sql_recipe): the shared code runs this query; the
# second is for a database without request_headers.
sql_file = "downloads"
sql_table = "downloads"
_DOWNLOADS = """
    SELECT d.rowid AS raw_rowid, d._id AS download_id, d.uri AS source_url, d.referer,
           d.notificationpackage AS requested_by, d._data AS path, d.title, d.description,
           d.mimetype AS mime_type, d.total_bytes, d.current_bytes, d.status AS status_code,
           d.destination AS destination_code, OPTIONAL(d.deleted) AS deleted_code, d.lastmod AS last_changed,
           OPTIONAL(d.is_visible_in_downloads_ui) AS visible_in_downloads, d.useragent AS user_agent,
           d.etag, OPTIONAL(d.mediastore_uri) AS mediastore_uri, OPTIONAL(d.errorMsg) AS error_message,"""
sql_query = [
    _DOWNLOADS + """
           (SELECT group_concat(h.header || ': ' || h.value, ' | ') FROM request_headers h
            WHERE h.download_id = d._id) AS request_headers
    FROM downloads d ORDER BY d.lastmod""",
    _DOWNLOADS + """
           NULL AS request_headers
    FROM downloads d ORDER BY d.lastmod""",
]
sql_labels = {
    "status": ("status_code", {190: "Pending", 192: "Running", 193: "Paused by app", 194: "Waiting to retry",
                               195: "Waiting for network", 196: "Queued for Wi-Fi",
                               198: "Insufficient space", 199: "Device not found", 200: "Success",
                               400: "Bad request", 406: "Not acceptable", 411: "Length required",
                               412: "Precondition failed", 488: "File already exists", 489: "Cannot resume",
                               490: "Cancelled", 491: "Unknown error", 492: "File error",
                               493: "Unhandled redirect", 494: "Unhandled HTTP code", 495: "HTTP data error",
                               496: "HTTP exception", 497: "Too many redirects", 498: "Blocked",
                               "*": "Other (see status_code)"}),
    "destination": ("destination_code", {0: "External storage", 1: "Cache partition",
                                         2: "Cache partition (purgeable)", 3: "Cache partition (no roaming)",
                                         4: "File chosen by the app", 5: "System cache",
                                         6: "Registered by an app (not downloaded by the Download Manager)",
                                         "*": "Other"}),
    "deleted": ("deleted_code", {1: "Yes", "*": ""}),
}
sql_paths = {"file_link": ("path", {"device_path": True})}
sql_labels["file_in_archive"] = ("file_link", {"": "No", "*": "Yes"})
