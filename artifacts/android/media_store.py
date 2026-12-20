"""Media Store (Android): every file Android's MediaProvider lists in its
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

name = "Media Store"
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
    "Unknown (files from before Android 10 or found by a media scan). It does not compare the "
    "picture's EXIF camera make and model with this phone: a picture saved by an app can still "
    "have been taken on this phone earlier.\n\n"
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
timestamp_fields = {"date_added": "s", "date_modified": "s", "date_taken": "ms", "date_expires": "s"}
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
timeline_skip = {"date_expires": "When a trashed or pending file is due to be removed: a deadline, not an event."}
core_fields = ["path", "file_link", "media_type", "mime_type", "size", "source_worked_out",
               "source_reasons", "owner", "date_added",
               "date_modified", "date_taken", "in_downloads", "download_uri", "trashed", "pending", "favourite",
               "file_in_archive"]
media_fields = ["file_link"]
link_fields = ["file_link"]
column_labels = {"source_worked_out": "Source (worked out)", "source_reasons": "Source: reasons", "file_link": "File", "in_downloads": "In Downloads collection", "download_uri": "Downloaded from", "referer_uri": "Download page", "file_in_archive": "File in archive", "date_taken": "Taken",
                 "date_expires": "Expires", "owner": "Owner (app)", "media_store_id": "Media store id"}
byte_fields = ["size"]

# The SQLite recipe (sql_recipe): the shared code runs this query.
sql_file = "external_db"
sql_table = "files"
sql_query = """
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
           OPTIONAL(f.generation_modified) AS generation_modified,
           -- Source (worked out): the first rule that fits; not recorded by Android.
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
                ELSE 'Unknown' END AS source_worked_out,
           'owner: ' || COALESCE(NULLIF(OPTIONAL(f.owner_package_name), ''), 'none recorded')
             || '; folder: ' || COALESCE(f.relative_path, '')
             || CASE WHEN COALESCE(OPTIONAL(f.download_uri), '') <> ''
                     THEN '; download_uri: ' || OPTIONAL(f.download_uri) ELSE '' END AS source_reasons
    FROM files f
    WHERE f.format IS NOT 12289
    ORDER BY f._id
"""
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
