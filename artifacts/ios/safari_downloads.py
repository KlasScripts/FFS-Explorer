import re
import struct


name = "Safari Downloads"
app_group_label = "Safari"
category = "Browsers"
group_sort_key = 6
description = (
    "Safari's download list (Downloads.plist in Safari's container). Checked with a real "
    "download on the gtlab Simulator (iOS 27.2, 2026-12-01), where Safari writes SourceURL, "
    "DateAdded, DateFinished, BytesLoaded, BytesExpected, MIMEType, State and the saved "
    "file's location (inside BookmarkData). The older DownloadEntry* key names are also "
    "read; no real file with them has been seen. "
    "Date Added was when Safari fetched the file, 40 ms after the test server sent it and "
    "22 s before the user tapped Download in Safari's dialog: tapping the link fetches the "
    "file; the dialog decides whether it is kept. Date Finished was 0.6 s after the "
    "Download tap (a 6 KB file). Saved Path is the path stored in the bookmark; "
    "File In Extraction is that file's place in this archive, when present. "
    "A listed download does not establish that the file still exists."
)
app_bundle_id = "com.apple.mobilesafari"
files = {}
optional_files = {"downloads": "Library/Safari/Downloads/Downloads.plist"}
timestamp_fields = {"date_added": "s", "date_finished": "s"}
timeline_fields = {
    "date_added": {
        "meaning": "Safari fetched a file for download (Downloads.plist DateAdded)",
        "app_name": "Safari", "event_name": "Download fetched",
        "detail": ["url"],
        "caution": "Before the user chose to keep it: the confirmation came 22 s later in the test.",
    },
    "date_finished": {
        "meaning": "Safari finished a download (Downloads.plist DateFinished)",
        "app_name": "Safari", "event_name": "Download finished",
        "detail": ["saved_path"],
        "caution": "Seconds after the user tapped Download in one test; a large file takes longer.",
    },
}
core_fields = ["date_added", "date_finished", "url", "saved_path", "file_in_extraction", "bytes_loaded"]
link_fields = ["file_in_extraction"]


def _bookmark_path(blob):
    """The file path stored in an Apple bookmark ('book' data). The header's
    u32 at offset 12 is where the data area starts; the first array record
    (type 0x0601) lists, as offsets into that area, the path's components,
    each a UTF-8 string record (u32 length, u32 type 0x0101). None when the
    data does not follow that shape."""
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 16 or not blob.startswith(b"book"):
        return None
    base = struct.unpack_from("<I", blob, 12)[0]
    o = base + 4                          # skip the data area's first u32 (offset to the table of contents)
    while o + 8 <= len(blob):
        n, kind = struct.unpack_from("<II", blob, o)
        if kind == 0x0601:                # first array: the path components
            parts = []
            for k in range(n // 4):
                at = base + struct.unpack_from("<I", blob, o + 8 + 4 * k)[0]
                if at + 8 > len(blob):
                    return None
                ln, t = struct.unpack_from("<II", blob, at)
                if t != 0x0101 or at + 8 + ln > len(blob):
                    return None
                parts.append(blob[at + 8:at + 8 + ln].decode("utf-8", "replace"))
            return "/" + "/".join(parts) if parts else None
        o += 8 + n + (-n % 4)             # records are padded to 4 bytes
    return None


def _archive_path(saved, paths):
    """The saved path as a place in this archive: from 'mobile/Containers/...'."""
    if not saved:
        return None
    m = re.search(r"/(mobile/Containers/.+)$", saved) or re.search(r"/data/(Containers/.+)$", saved)
    if not m:
        return None
    rel = m.group(1) if m.group(1).startswith("mobile/") else "mobile/" + m.group(1)
    to_ui = paths.get("_ui_path_for")
    return to_ui(rel) if to_ui else rel


# Each entry of the DownloadHistory array (older iOS: the DownloadEntry*
# keys). The saved path is read in run(), from the bookmark data first.
plist_file = "downloads"
plist_rows = "DownloadHistory"
plist_columns = {
    "date_added": "DateAdded||DownloadEntryDateAddedKey:date",
    "date_finished": "DateFinished:date",
    "url": "SourceURL||DownloadEntryURL",
    "saved_path": "none()", "file_in_extraction": "none()", "file_note": "none()",
    "bytes_loaded": "BytesLoaded|DownloadEntryProgressBytesSoFar",
    "bytes_expected": "BytesExpected|DownloadEntryProgressTotalToLoad",
    "mime_type": "MIMEType", "uti": "UTI", "state": "State",
    "identifier": "Identifier||DownloadEntryIdentifier",
    "_bookmark": "BookmarkData", "_entry_path": "DownloadEntryPath",
}


def run(paths):
    from plist_recipe import plist_report_rows

    names = set(paths.get("_zip_names") or [])
    adapter = paths.get("_adapter")
    rows = plist_report_rows(paths, globals())
    for row in rows:
        saved = _bookmark_path(row.pop("_bookmark")) or row.pop("_entry_path")
        row.pop("_entry_path", None)
        ui = _archive_path(saved, paths)
        present = None
        if ui and adapter is not None and names:
            present = adapter.resolve(ui) in names
        row["saved_path"] = saved
        row["file_in_extraction"] = ui if present else None
        row["file_note"] = None if present else "not in this extraction" if present is False else None
    return rows
