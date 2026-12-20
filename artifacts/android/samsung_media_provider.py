"""Samsung Media Provider (Android): Samsung's own media database, media.db
(owner, 2026-12-20: "can we use aleap samsung parser of its metadata db").

com.samsung.android.providers.media/databases/media.db, table files: what
Samsung's Gallery knows about each file, beyond Android's external.db: the
app and web page a screenshot was taken from (captured_app, captured_url),
the camera (cam_model), an original file hash, whether it is hidden in the
Gallery (is_hide), its location and address. Joined per file (scene, faces
and usertag rows by sec_media_id = files._id, as ALEAPP's
samsungMediaProvider.py does): Samsung's scene labels, QR / barcode text,
OCR text (ocr_tags, newer versions), the examiner-visible user tags and the
number of face rows. Columns and their meaning cross-checked against
ALEAPP samsungMediaProvider.py (2026-12-20).

Checked on the CTF26 Galaxy A53 (Android 14) image: 2 files; the Chrome
screenshot (2025-12-09 20:38:14 UTC) has captured_app com.android.chrome
and captured_url https://www.99restaurants.com/locations/vermont/williston/,
which Chrome's history visited at 20:36:04 UTC; its scene label is
cap_others. faces, usertag, location were empty there; nothing yet to check
the face count or tags against.
"""

name = "Samsung Media Provider"
category = "Media & Files"
description = (
    "What Samsung's own media database (media.db, Samsung Gallery) records about each file, "
    "one row per file, linked to the file in the archive: the app and web page a screenshot was "
    "taken from (Captured app, Captured URL), the camera Samsung recorded, Samsung's scene "
    "labels, QR / barcode and OCR text found in the picture, user tags, how many face rows it "
    "has, whether it is hidden in the Gallery, its location and address, and an original file "
    "hash.\n\n"
    "All values are as stored. Captured URL: on the CTF26 test image the one screenshot taken in "
    "Chrome holds the page Chrome's history visited two minutes before it, which fits the page "
    "on screen; that is one example, not a rule established from Samsung's code. Scene labels, "
    "QR and OCR text are Samsung's own analysis and can be partial or wrong; a QR value that is "
    "a URL does not show anyone opened it. Faces is the number of rows in Samsung's faces table "
    "for the file (the face detections Samsung stored), not a checked count of people: no test "
    "image had face rows yet. Restored time is date_restored as stored; what sets it is not "
    "established (it was set on a camera photo on CTF26), so it is not put on the Timeline. "
    "Android's own record of the same files is Media Files: Origin."
)
app_path = "data/data/com.samsung.android.providers.media"
files = {"media": "databases/media.db"}
optional_files = {"media_wal": "databases/media.db-wal", "media_shm": "databases/media.db-shm"}
timestamp_fields = {"date_taken": "ms", "date_added": "s", "date_modified": "s", "date_restored": "ms"}
timeline_fields = {
    "date_taken": {
        "meaning": "Taken time as Samsung's media database recorded it (media.db datetaken)",
        "event_name": "Picture or video taken", "app": "owner", "detail": ["path", "captured_url"],
        "caution": "From the file's metadata; for a screenshot, when it was taken.",
    },
    "date_added": {
        "meaning": "File added to Samsung's media database (media.db date_added)",
        "event_name": "Added to Samsung media database", "app": "owner", "detail": ["path"],
        "caution": "When the media provider first recorded the file, which can be later than it was written.",
    },
    "date_modified": {
        "meaning": "File's modified time as Samsung's media database recorded it",
        "event_name": "File modified", "app": "owner", "detail": ["path"],
        "caution": "The file's own modified time when the provider last read it.",
    },
}
timeline_skip = {"date_restored": "date_restored as stored; what sets it is not established."}
core_fields = ["path", "file_link", "date_taken", "owner", "captured_app", "captured_url", "camera",
               "scene_labels", "qr_barcode", "ocr_text", "user_tags", "faces", "hidden", "address",
               "latitude", "longitude", "file_in_archive"]
media_fields = ["file_link"]
link_fields = ["file_link"]
byte_fields = ["size"]
column_labels = {"file_link": "File", "owner": "Owner (app)", "captured_app": "Captured app",
                 "captured_url": "Captured URL", "camera": "Camera (Samsung)", "scene_labels": "Scene labels",
                 "qr_barcode": "QR / barcode", "ocr_text": "OCR text", "user_tags": "User tags",
                 "faces": "Faces (rows)", "hidden": "Hidden in Gallery", "date_restored": "Restored (as stored)",
                 "file_in_archive": "File in archive", "original_file_hash": "Original file hash"}

# The SQLite recipe (sql_recipe): the shared code runs this query. Scene,
# faces and usertag rows join files by sec_media_id = files._id. The second
# query is for a database without the usertag or faces tables.
sql_file = "media"
sql_table = "files"
_FILE_COLUMNS = """
    SELECT f.rowid AS raw_rowid, f._id AS samsung_media_id, f._data AS path, f._display_name AS display_name,
           f.mime_type, f._size AS size, OPTIONAL(f.owner_package_name) AS owner,
           OPTIONAL(f.captured_app) AS captured_app, OPTIONAL(f.captured_url) AS captured_url,
           REPLACE(OPTIONAL(f.cam_model), ';', ' ') AS camera,
           f.datetaken AS date_taken, f.date_added, f.date_modified, OPTIONAL(f.date_restored) AS date_restored,
           OPTIONAL(f.original_file_hash) AS original_file_hash,
           CASE WHEN f.latitude = 0 AND f.longitude = 0 THEN NULL ELSE f.latitude END AS latitude,
           CASE WHEN f.latitude = 0 AND f.longitude = 0 THEN NULL ELSE f.longitude END AS longitude,
           OPTIONAL(f.addr) AS address, OPTIONAL(f.is_hide) AS is_hide, OPTIONAL(f.is_favorite) AS is_favorite,
           OPTIONAL(f.is_trashed) AS is_trashed, OPTIONAL(f.sef_file_type) AS sef_file_type,
           f.bucket_display_name AS album,
           (SELECT group_concat(s1.scene_name, '; ') FROM scene s1
            WHERE s1.sec_media_id = f._id AND COALESCE(s1.scene_name, '') <> '') AS scene_labels,
           (SELECT group_concat(s2.scene_qr_barcode_info, ' | ') FROM scene s2
            WHERE s2.sec_media_id = f._id AND COALESCE(s2.scene_qr_barcode_info, '') <> '') AS qr_barcode,
           (SELECT group_concat(REPLACE(OPTIONAL(s3.ocr_tags), char(31), ' | '), ' | ') FROM scene s3
            WHERE s3.sec_media_id = f._id AND COALESCE(OPTIONAL(s3.ocr_tags), '') <> '') AS ocr_text"""
sql_query = [
    _FILE_COLUMNS + """,
           (SELECT group_concat(u.tag, '; ') FROM usertag u WHERE u.sec_media_id = f._id) AS user_tags,
           (SELECT count(*) FROM faces fc WHERE fc.sec_media_id = f._id) AS faces
    FROM files f ORDER BY f.datetaken""",
    _FILE_COLUMNS + """,
           NULL AS user_tags, NULL AS faces
    FROM files f ORDER BY f.datetaken""",
]
sql_labels = {"hidden": ("is_hide", {1: "Yes", "*": ""})}
sql_paths = {"file_link": ("path", {"device_path": True})}
sql_labels["file_in_archive"] = ("file_link", {"": "No", "*": "Yes"})
