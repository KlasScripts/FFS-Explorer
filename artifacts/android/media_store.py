"""Media Files: Origin (Android, script media_store): every file Android's MediaProvider lists in its
external.db (owner, 2026-12-20: "look at external.db on android and make a
report that ties into the file browser like photos.sql").

external.db, table files: one row per file on shared storage (pictures,
videos, audio, downloads, documents), with its path, size, MIME type, the
app that wrote it (owner_package_name), the times MediaProvider recorded,
the taken time it read from the file, and its trashed / pending / favourite
state. Each row is linked to the file in the archive (File Browser Linked
Report, thumbnails). Folder rows (format 12289, MTP "association") are left
out. media_type is AOSP MediaStore.Files.FileColumns (0 none, 1 image,
2 audio, 3 video, 4 playlist, 5 subtitle, 6 document).

No picture-content labels: external.db has none (checked 2026-12-20 on the
Josh Hickman and CTF26 Android 14 and CTF25 Android 15 images); Google
Photos' labels are in the Google Photos Labels report. Deleted and changed
rows of this table are in Media Store — Deleted & Changed File Records
(made from Media Trash). Columns added in later Android versions are read
when there (OPTIONAL).
"""

name = "Media Files: Origin"
category = "Media & Files"
description = (
    "Every file Android's media database (MediaProvider external.db, table files) lists on "
    "shared storage, one row per file, linked to the file in the archive: its path, size and "
    "type, the app that wrote it, when MediaProvider added it, the file's modified time and "
    "the taken time MediaProvider read from the file, and whether it is trashed, pending or a "
    "favourite. Folders are left out.\n\n"
    "A row is what MediaProvider last recorded, not proof the file is still there: File in "
    "archive says whether the archive holds it. Owner is the app MediaProvider recorded as "
    "having written the file (owner_package_name); it is blank for files from before Android "
    "10 or added by a media scan. Taken is MediaStore datetaken (from the file's EXIF or video "
    "container); for a picture whose EXIF has no time-zone offset, how MediaProvider turned "
    "its local time into UTC is not established here. Expires is when a trashed or pending "
    "file is due to be removed.\n\n"
    "Source (worked out) is FFS Explorer's reading of the stored fields, not something Android "
    "recorded; Source: reasons lists the fields it came from. The first rule that fits: in "
    "DCIM/Restored written by Google Photos = Restored from the cloud; a download_uri that is a "
    "URL = Downloaded; written by an app whose package name contains 'camera' = Camera app on "
    "this device; written by System UI or a screenshot app = Screenshot on this device; written "
    "by com.android.shell = the shell user (adb or a shell command, e.g. files pushed over USB); "
    "written by the download manager with no URL = Download manager; any other owner = Saved by "
    "an app (named in reasons: a messaging app, a social app, a gallery vault...); no owner = "
    "Unknown (files from before Android 10 or found by a media scan). Then, if the Download "
    "Manager (downloads.db) has a URL for a download saved to the file's path, an app-saved or "
    "unknown file is Downloaded, and the reasons add that URL and the app that requested it "
    "(Download Manager columns; the Downloads report has every download).\n\n"
    "Camera vs this device (worked out) compares the camera make and model in the file's own "
    "metadata (EXIF, as Process Case read it) with the make and model the case read for this "
    "device (its name, or its build.prop model code, Hardware ID: a Samsung writes SM-S536DL in "
    "EXIF for a Galaxy A53 5G, CTF26): Same make and model; Same make, model differs; Different camera (taken "
    "on another device, then came here); No camera in the file's metadata (screenshots, apps "
    "that strip it); EXIF not read (Process Case's media metadata stage has not read the file). "
    "The same model does not prove this handset: another phone of the same model writes the same. "
    "On the Android 14 test image 89 pictures match its Pixel 7a and 3 from an iPhone 11 and a "
    "Galaxy S23 were saved by Tutanota and Gmail.\n\n"
    "Rows with Source 'Not in Media Store' are pictures, videos and audio the header scan found "
    "on user 0's shared storage that MediaStore has no row for (a .nomedia or hidden folder, or "
    "never scanned); Android/data and Android/obb are left out (MediaStore does not index them; "
    "the app reports cover them). They need Process Case's header scan; other users' storage is "
    "not covered. Google Photos says whether Google Photos lists the file (local_media) and "
    "whether its cloud list (remote_media) has it; that is not proof a backup finished.\n\n"
    "Downloaded from and Download page are MediaStore download_uri and "
    "referer_uri, set by the app that saved the file. In Downloads collection is is_download: AOSP "
    "describes it as the item being in the Downloads collection, which does not by itself show the "
    "file was downloaded (Discord and Slack set a source; other rows have none). The value "
    "non-dwnldmngr-download-dont-retry2download is a placeholder, not a source (seen on the "
    "Android 14 test image). On the test images: Discord and Slack attachment URLs (Android 14), "
    "Google Photos' googleusercontent.com for files in DCIM/Restored (Android 15); Download page "
    "was empty on every row. external.db holds no labels for what is in a picture: see "
    "Google Photos Labels. Deleted and changed rows: Media Store — Deleted & Changed File "
    "Records (under Media Trash)."
)
app_path = "data/data/com.google.android.providers.media.module"
files = {"external_db": "databases/external.db"}
optional_files = {
    "external_db_wal": "databases/external.db-wal",
    "external_db_shm": "databases/external.db-shm",
}
timestamp_fields = {"date_added": "s", "date_modified": "s", "date_taken": "ms", "date_expires": "s",
                    "dm_last_changed": "ms"}
timeline_fields = {
    "date_added": {
        "meaning": "File added to Android's media database (MediaStore date_added)",
        "event_name": "Added to media store", "app": "owner", "detail": ["path", "mime_type"],
        "caution": ("When MediaProvider first recorded the file, which can be a media scan "
                    "long after the file was written."),
    },
    "date_modified": {
        "meaning": "File's modified time as MediaProvider recorded it (MediaStore date_modified)",
        "event_name": "File modified", "app": "owner", "detail": ["path", "mime_type"],
        "caution": "The file's own modified time when MediaProvider last read it.",
    },
    "date_taken": {
        "meaning": "Taken time MediaProvider read from the file (MediaStore datetaken)",
        "event_name": "Picture or video taken", "app": "owner", "detail": ["path", "mime_type"],
        "caution": ("From the file's EXIF or video container. Without an EXIF time-zone "
                    "offset, how MediaProvider turned local time into UTC is not established."),
    },
}
timeline_skip = {"date_expires": "When a trashed or pending file is due to be removed: a deadline, not an event.",
                 "dm_last_changed": "The Download Manager's time for the file; on the Timeline from the Downloads report."}
core_fields = ["path", "file_link", "media_type", "mime_type", "size", "source_worked_out",
               "source_reasons", "camera_worked_out", "exif_camera", "google_photos", "owner", "date_added",
               "date_modified", "date_taken", "in_downloads", "download_uri", "trashed", "pending", "favourite",
               "file_in_archive"]
media_fields = ["file_link"]
link_fields = ["file_link"]
column_labels = {"camera_worked_out": "Camera vs this device (worked out)", "exif_camera": "Camera (EXIF)",
                 "exif_taken": "Taken (EXIF, as written)", "exif_taken_offset": "Taken offset (EXIF)",
                 "exif_gps": "GPS (EXIF)", "dm_source_url": "Download Manager: URL",
                 "dm_requested_by": "Download Manager: requested by", "dm_last_changed": "Download Manager: last changed", "this_device": "This device (case)", "google_photos": "Google Photos",
                 "source_worked_out": "Source (worked out)", "source_reasons": "Source: reasons", "file_link": "File", "in_downloads": "In Downloads collection", "download_uri": "Downloaded from", "referer_uri": "Download page", "file_in_archive": "File in archive", "date_taken": "Taken",
                 "date_expires": "Expires", "owner": "Owner (app)", "media_store_id": "Media store id"}
byte_fields = ["size"]
hidden_fields = ["ui_path", "source_base", "reasons_base"]

# The SQLite recipe (sql_recipe): the shared code runs this query, joining
# the case's own databases (device_info: make and model; media_metadata: the
# EXIF Process Case read; header_types: the header scan's file types) and
# Google Photos' gphotos0.db. Four versions, tried in order (the run log says
# which ran): without Google Photos, and without the case databases (e.g.
# before Process Case), the columns they give are empty.
sql_file = "external_db"
sql_table = "files"
optional_files["gphotos"] = "../com.google.android.apps.photos/databases/gphotos0.db"
optional_files["gphotos_wal"] = "../com.google.android.apps.photos/databases/gphotos0.db-wal"
optional_files["downloads"] = "../com.android.providers.downloads/databases/downloads.db"
optional_files["downloads_wal"] = "../com.android.providers.downloads/databases/downloads.db-wal"
sql_attach = {"gp": "gphotos", "results": "_case_db", "cache": "_case_cache", "dl": "downloads"}

# Source (worked out): the first rule that fits; not recorded by Android.
_SOURCE = """
           CASE WHEN f.relative_path LIKE 'DCIM/Restored/%'
                     AND OPTIONAL(f.owner_package_name) = 'com.google.android.apps.photos'
                THEN 'Restored from the cloud (Google Photos)'
                WHEN OPTIONAL(f.download_uri) LIKE 'http%' THEN 'Downloaded'
                WHEN OPTIONAL(f.owner_package_name) LIKE '%camera%' THEN 'Camera app on this device'
                WHEN OPTIONAL(f.owner_package_name) IN ('com.android.systemui', 'com.miui.screenshot')
                     OR OPTIONAL(f.owner_package_name) LIKE '%screenshot%' THEN 'Screenshot on this device'
                WHEN OPTIONAL(f.owner_package_name) = 'com.android.shell'
                THEN 'Written by the shell user (adb or a shell command)'
                WHEN OPTIONAL(f.owner_package_name) LIKE 'com.android.providers.downloads%'
                THEN 'Download manager (no source URL)'
                WHEN COALESCE(OPTIONAL(f.owner_package_name), '') <> '' THEN 'Saved by an app'
                ELSE 'Unknown' END AS source_base,
           'owner: ' || COALESCE(NULLIF(OPTIONAL(f.owner_package_name), ''), 'none recorded')
             || '; folder: ' || COALESCE(f.relative_path, '')
             || CASE WHEN COALESCE(OPTIONAL(f.download_uri), '') <> ''
                     THEN '; download_uri: ' || OPTIONAL(f.download_uri) ELSE '' END AS reasons_base"""

_MEDIA_STORE_ROWS = f"""
    SELECT f.rowid AS raw_rowid, f._id AS media_store_id, f._data AS path,
           f._display_name AS display_name, f.media_type AS media_type_code, f.mime_type,
           f._size AS size, OPTIONAL(f.owner_package_name) AS owner,
           f.date_added, f.date_modified, f.datetaken AS date_taken,
           OPTIONAL(f.date_expires) AS date_expires,
           OPTIONAL(f.is_trashed) AS is_trashed, OPTIONAL(f.is_pending) AS is_pending,
           OPTIONAL(f.is_favorite) AS is_favorite, OPTIONAL(f.is_download) AS is_download,
           OPTIONAL(f.download_uri) AS download_uri, OPTIONAL(f.referer_uri) AS referer_uri,
           f.width, f.height, f.orientation, f.duration, f.latitude, f.longitude,
           OPTIONAL(f.relative_path) AS relative_path, OPTIONAL(f.volume_name) AS volume_name,
           OPTIONAL(f.generation_added) AS generation_added,
           OPTIONAL(f.generation_modified) AS generation_modified,{_SOURCE},
           CASE WHEN f._data LIKE '/storage/emulated/0/%'
                THEN 'data/media/0/' || substr(f._data, 21) END AS ui_path
    FROM files f
    WHERE f.format IS NOT 12289"""

# Pictures, videos and audio the header scan typed on user 0's shared
# storage that MediaStore has no row for (Android/data and Android/obb are
# app folders MediaStore does not index; their files are in the app reports).
_NOT_INDEXED_ROWS = """
    SELECT NULL, NULL, '/storage/emulated/0/' || substr(h.ui_path, 14), NULL,
           CASE h.detected_type WHEN 'Video' THEN 3 WHEN 'Audio' THEN 2 ELSE 1 END, NULL,
           NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
           NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
           'Not in Media Store',
           'header scan type: ' || h.detected_type || '; MediaStore has no row for this file '
             || '(a .nomedia or hidden folder, or never scanned)',
           h.ui_path
    FROM cache.header_types h
    WHERE h.ui_path LIKE 'data/media/0/%'
      AND h.detected_type IN ('Picture', 'Graphic', 'Video', 'Audio')
      AND h.ui_path NOT LIKE 'data/media/0/Android/data/%'
      AND h.ui_path NOT LIKE 'data/media/0/Android/obb/%'
      AND NOT EXISTS (SELECT 1 FROM files f2 WHERE f2._data = '/storage/emulated/0/' || substr(h.ui_path, 14))"""

# Camera (worked out): the EXIF camera Process Case read, against the make and
# model the case read for this device.
_CAMERA = """
           mm.camera AS exif_camera, mm.taken AS exif_taken, mm.taken_offset AS exif_taken_offset,
           mm.gps AS exif_gps, dev.make || ' ' || dev.model AS this_device,
           CASE WHEN COALESCE(e.media_type_code, 0) NOT IN (1, 3) THEN ''
                WHEN mm.ui_path IS NULL THEN 'EXIF not read (Process Case media metadata)'
                WHEN COALESCE(mm.camera, '') = '' THEN 'No camera in the file''s metadata'
                WHEN dev.model IS NULL THEN 'This device''s model not known'
                WHEN lower(mm.camera) IN (lower(dev.make || ' ' || dev.model), lower(dev.model),
                                          lower(dev.make || ' ' || dev.code), lower(dev.code))
                THEN 'Same make and model as this device'
                WHEN lower(mm.camera) LIKE lower(dev.make) || ' %' THEN 'Same make, model differs'
                ELSE 'Different camera' END AS camera_worked_out"""
_NO_CAMERA = """
           NULL AS exif_camera, NULL AS exif_taken, NULL AS exif_taken_offset, NULL AS exif_gps,
           NULL AS this_device, CASE WHEN COALESCE(e.media_type_code, 0) IN (1, 3)
           THEN 'EXIF not read (case databases not available)' ELSE '' END AS camera_worked_out"""
_PHOTOS = """
           CASE WHEN e.media_store_id IS NULL OR lm._id IS NULL THEN 'Not in Google Photos'
                WHEN EXISTS (SELECT 1 FROM gp.remote_media r WHERE r.dedup_key = lm.dedup_key)
                THEN 'Also in Google Photos'' cloud list'
                ELSE 'In Google Photos, on the phone only' END AS google_photos"""
_NO_PHOTOS = """
           'Google Photos database not on the phone' AS google_photos"""


# The Download Manager's latest record of a download saved to the file's path.
_DOWNLOAD = """(SELECT {col} FROM dl.downloads {a} WHERE {a}._data = e.path ORDER BY {a}.lastmod DESC LIMIT 1)"""
_DOWNLOADS = f"""
           {_DOWNLOAD.format(col='d1.uri', a='d1')} AS dm_source_url,
           {_DOWNLOAD.format(col='d2.notificationpackage', a='d2')} AS dm_requested_by,
           {_DOWNLOAD.format(col='d3.lastmod', a='d3')} AS dm_last_changed"""
_NO_DOWNLOADS = """
           NULL AS dm_source_url, NULL AS dm_requested_by, NULL AS dm_last_changed"""
# Source (worked out) and its reasons: the rule above, then a Download
# Manager URL makes an app-saved or unknown file Downloaded.
_FINAL_SOURCE = """
    SELECT x.*,
           CASE WHEN x.source_base IN ('Saved by an app', 'Unknown', 'Download manager (no source URL)')
                     AND x.dm_source_url LIKE 'http%' THEN 'Downloaded'
                ELSE x.source_base END AS source_worked_out,
           x.reasons_base || CASE WHEN x.dm_source_url IS NOT NULL
                THEN '; Download Manager: ' || x.dm_source_url
                     || COALESCE(' (requested by ' || x.dm_requested_by || ')', '') ELSE '' END AS source_reasons
    FROM ({inner}) x"""


def _query(photos: bool, case: bool, downloads: bool) -> str:
    rows = _MEDIA_STORE_ROWS + ("\n    UNION ALL" + _NOT_INDEXED_ROWS if case else "")
    inner = f"""
    WITH dev AS ({"SELECT max(CASE WHEN field_name = 'Make' THEN data END) AS make, "
                  "max(CASE WHEN field_name = 'Model' THEN data END) AS model, "
                  "max(CASE WHEN field_name = 'Hardware ID' THEN data END) AS code FROM results.device_info"
                  if case else "SELECT NULL AS make, NULL AS model, NULL AS code"}),
         entries AS ({rows})
    SELECT e.*,{_CAMERA if case else _NO_CAMERA},{_PHOTOS if photos else _NO_PHOTOS},{_DOWNLOADS if downloads else _NO_DOWNLOADS}
    FROM entries e CROSS JOIN dev
    {"LEFT JOIN cache.media_metadata mm ON mm.ui_path = e.ui_path" if case else ""}
    {"LEFT JOIN gp.local_media lm ON lm.media_store_id = e.media_store_id" if photos else ""}"""
    return _FINAL_SOURCE.format(inner=inner) + """
    ORDER BY x.media_store_id IS NULL, x.media_store_id, x.path
"""


# Every combination, the fullest first: the first that runs is used.
sql_query = [_query(p, c, d) for c, p, d in sorted(
    ((c, p, d) for c in (True, False) for p in (True, False) for d in (True, False)),
    key=lambda t: (-t[0] * 2 - t[1] - t[2], not t[0]))]
sql_labels = {
    "media_type": ("media_type_code", {0: "None", 1: "Image", 2: "Audio", 3: "Video", 4: "Playlist",
                                       5: "Subtitle", 6: "Document", "*": "Other"}),
    "trashed": ("is_trashed", {1: "Yes", "*": ""}),
    "pending": ("is_pending", {1: "Yes", "*": ""}),
    "favourite": ("is_favorite", {1: "Yes", "*": ""}),
    "in_downloads": ("is_download", {1: "Yes", "*": ""}),
}
sql_paths = {"file_link": ("path", {"device_path": True})}
sql_labels["file_in_archive"] = ("file_link", {"": "No", "*": "Yes"})
