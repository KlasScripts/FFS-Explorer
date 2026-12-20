"""Google Photos Labels (Android): what Google Photos recorded about each
picture on the phone (owner, 2026-12-20: "is there similar labelling in
android to ios where it indicates what is in the picture").

gphotos0.db: search_clusters holds the searchable groups Google Photos
offers (a label and a type), search_results ties each group to a picture by
dedup_key, and local_media is the phone's own pictures (filepath,
media_store_id). Checked 2026-12-20 on the Josh Hickman Android 14 (1,648
label links to pictures, 1,615 to a picture on the phone) and CTF25 Android
15 (2,109 / 2,106) images; CTF26 had none. Types seen, as stored:
  2   things in the picture, each with a Knowledge Graph id in chip_id
      (Suit /m/01xyhv, Selfies /m/0sgh53y, Forests /m/02zr8)
  14  document and picture kinds (Screenshots, Meme, Book, Posters)
  16  document categories (Receipts, Identity, Payment methods, Shipping labels)
  1   places (Holly Springs, Fuquay-Varina)
  0   a name on one Android 15 group ("Kevin Mallory"), blank on others
  4   no label text at all (1,289 links on Android 15)
What 0 and 4 are is not established (face groups would fit; not checked),
so they are listed by type number only. Pictures known only in the cloud
(not in local_media) are not listed. Other accounts' databases
(gphotos1.db...) are not read: on CTF26, the only image with one, it was
empty. local_media's face counts are not shown: face_count was empty
(Android 14) or absent (Android 15) and face_count_value -1 on every row.
"""

name = "Google Photos Labels"
category = "Media & Files"
description = (
    "What Google Photos recorded about each picture on the phone (gphotos0.db): the things it "
    "labelled in the picture, document kinds and categories, places and captions, one row per "
    "picture, linked to the file in the archive. The Android counterpart of "
    "the scene labels in iOS Photos.sqlite.\n\n"
    "These are Google Photos' own analysis, made on the phone or on Google's servers (which is "
    "not established), and only for pictures Google Photos indexed: a picture with no label is "
    "not proof of what is or is not in it, and a label is not checked here. Things carry "
    "Google's Knowledge Graph id. Two group types are listed by number only because what they "
    "are is not established: type 0 (on the Android 15 test image one held a person's name) and "
    "type 4 (no label text). Pictures known only in the cloud are not listed. Only gphotos0.db "
    "(the first account) is read."
)
app_path = "data/data/com.google.android.apps.photos"
files = {"photos": "databases/gphotos0.db"}
optional_files = {
    "photos_wal": "databases/gphotos0.db-wal",
    "photos_shm": "databases/gphotos0.db-shm",
}
timestamp_fields = {"taken": "ms"}
timeline_skip = {"taken": "The picture's taken time as Google Photos stored it; the event is in Media Store and the file's own metadata."}
core_fields = ["file_link", "things", "document_kinds", "document_categories", "places",
               "type_0_groups", "type_4_groups", "caption", "user_caption", "taken", "file_in_archive"]
media_fields = ["file_link"]
link_fields = ["file_link"]
column_labels = {"file_link": "File", "things": "Things in the picture (Google labels)",
                 "document_kinds": "Kinds (type 14)", "document_categories": "Document categories (type 16)",
                 "places": "Places (type 1)", "type_0_groups": "Type 0 groups",
                 "type_4_groups": "Type 4 groups (no label)", "thing_ids": "Knowledge Graph ids",
                 "file_in_archive": "File in archive", "media_store_id": "Media store id"}

# The labels of one type for the picture, as stored (search_results by dedup_key).
_TYPE = """(SELECT group_concat(c.label, '; ') FROM search_results r
            JOIN search_clusters c ON c._id = r.search_cluster_id
            WHERE r.dedup_key = lm.dedup_key AND c.type {} AND COALESCE(c.label, '') <> '')"""

# The SQLite recipe (sql_recipe): the shared code runs this query.
sql_file = "photos"
sql_table = "local_media"
sql_query = f"""
    SELECT lm.rowid AS raw_rowid, lm.filepath AS path, lm.filename, lm.mime_type,
           lm.media_store_id, lm.utc_timestamp AS taken,
           {_TYPE.format('= 2')} AS things,
           (SELECT group_concat(c.chip_id, '; ') FROM search_results r
            JOIN search_clusters c ON c._id = r.search_cluster_id
            WHERE r.dedup_key = lm.dedup_key AND c.type = 2) AS thing_ids,
           {_TYPE.format('= 14')} AS document_kinds,
           {_TYPE.format('= 16')} AS document_categories,
           {_TYPE.format('= 1')} AS places,
           {_TYPE.format('= 0')} AS type_0_groups,
           (SELECT count(*) FROM search_results r JOIN search_clusters c ON c._id = r.search_cluster_id
            WHERE r.dedup_key = lm.dedup_key AND c.type = 4) AS type_4_groups,
           OPTIONAL(lm.caption) AS caption, OPTIONAL(lm.user_specified_caption) AS user_caption
    FROM local_media lm
    ORDER BY lm.utc_timestamp
"""
sql_paths = {"file_link": ("path", {"device_path": True})}
sql_labels = {"file_in_archive": ("file_link", {"": "No", "*": "Yes"})}
