from safari_shared import plist_entries, plist_utc

name = "Safari Downloads"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 6
description = "Download list entries as recorded by Safari. A listed path does not establish that the file still exists."
app_bundle_id = "com.apple.mobilesafari"
files = {}
optional_files = {"downloads": "Library/Safari/Downloads/Downloads.plist"}
timestamp_fields = {"date_added": "s"}
core_fields = ["date_added", "url", "stored_path", "bytes_received", "total_bytes"]


def run(paths):
    if not paths.get("downloads"):
        return []
    return [{
        "date_added": plist_utc(entry.get("DownloadEntryDateAddedKey")),
        "url": entry.get("DownloadEntryURL"), "stored_path": entry.get("DownloadEntryPath"),
        "bytes_received": entry.get("DownloadEntryProgressBytesSoFar"),
        "total_bytes": entry.get("DownloadEntryProgressTotalToLoad"),
        "identifier": entry.get("DownloadEntryIdentifier"),
    } for entry in plist_entries(paths["downloads"], "DownloadHistory")]
