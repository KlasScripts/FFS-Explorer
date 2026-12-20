"""Google Photos Labels (Android): what Google Photos recorded about each
picture on the phone (owner, 2026-12-20: "is there similar labelling in
android to ios where it indicates what is in the picture").

gphotos0.db: search_clusters holds the searchable groups Google Photos
offers (a label and a type), search_results ties each group to a picture by
dedup_key, local_media is the phone's own pictures (filepath,
media_store_id), and remote_media its cloud list, with the location and
where it came from. Checked 2026-12-20 on the Josh Hickman Android 14 (1,648
label links to pictures, 1,615 to a picture on the phone) and CTF25 Android
15 (2,109 / 2,106) images; CTF26 had none.

The codes are Google Photos' own, read from its code (the APK on the CTF25
Android 15 image, decompiled with jadx 1.5.7, 2026-12-20): search_clusters
.type is the enum PEOPLE 0, PLACES 1, THINGS 2, TEXT 3, UNKNOWN 4,
MEDIA_TYPE 5, DATE 6, ALBUM 7, OEM_SPECIAL_TYPE 8, PENDING_PERSON 9,
APP_PAGE 10, FLEX 11, REFINEMENT 12, SIMILAR_PHOTOS 13, DOCUMENTS 14,
SUGGESTIONS 15, FUNCTIONAL 16, TEXT_MOST_RELEVANT 17, TEXT_AUTOMATIC 18,
APPAREL 19 (written by its search-cluster code as that enum's value);
remote_media.location_source is UNKNOWN 0, USER 1, EXIF 2, INFERRED 3,
NO_LOCATION_SOURCE 4. Seen: THINGS with a Knowledge Graph id in chip_id
(Suit /m/01xyhv); DOCUMENTS (Screenshots, Meme, Book); FUNCTIONAL
(Receipts, Identity, Payment methods); PLACES; PEOPLE (one named "Kevin
Mallory" on Android 15, the rest unnamed); UNKNOWN groups have no label.
On the images every location_source 3 row had only an inferred location
and every 2 a location equal to the file's EXIF GPS. local_media's own
latitude is a copy of the EXIF GPS (313 of 313 matched), so it is not
shown. Pictures known only in the cloud are not listed; other accounts'
databases (gphotos1.db...) are not read. local_media's face counts are not
shown: empty, absent or -1 on every row.
"""

name = "Google Photos Labels"
category = "Media & Files"
description = (
    "What Google Photos recorded about each picture on the phone (gphotos0.db), one row per "
    "picture, linked to the file in the archive: the things it labelled in the picture, the "
    "people groups it is in (and their names, when the user named one), documents and "
    "functional categories (receipts, identity documents, payment methods...), places, "
    "captions, and its location with where that came from. The Android counterpart of the "
    "scene and people data in iOS Photos.sqlite.\n\n"
    "These are Google Photos' own analysis, made on the phone or on Google's servers (which is "
    "not established), and only for pictures Google Photos indexed: a picture with no label is "
    "not proof of what is or is not in it, and a label is not checked here. The group types and "
    "location sources are Google Photos' own codes, read from its decompiled code. People "
    "groups is how many PEOPLE groups list the picture: each is a person Google grouped faces "
    "into, so it is not a count of everyone in the picture (a face Google did not group is not "
    "counted). Location source: Set by the user (the location was entered or edited by hand), "
    "EXIF (from the file's GPS), Inferred by Google (estimated: the file has no GPS), None. "
    "Pictures known only in the cloud are not listed. Only gphotos0.db (the first account) is "
    "read."
)
app_path = "data/data/com.google.android.apps.photos"
files = {"photos": "databases/gphotos0.db"}
optional_files = {
    "photos_wal": "databases/gphotos0.db-wal",
    "photos_shm": "databases/gphotos0.db-shm",
}
timestamp_fields = {"taken": "ms"}
timeline_skip = {"taken": "The picture's taken time as Google Photos stored it; the event is in Media Store and the file's own metadata."}
core_fields = ["file_link", "things", "people_groups", "people_names", "documents", "functional", "places",
               "location_source", "latitude", "longitude", "inferred_latitude", "inferred_longitude",
               "caption", "user_caption", "taken", "file_in_archive"]
media_fields = ["file_link"]
link_fields = ["file_link"]
column_labels = {"file_link": "File", "things": "Things in the picture (THINGS)",
                 "people_groups": "People groups (PEOPLE)", "people_names": "People named",
                 "documents": "Documents (DOCUMENTS)", "functional": "Categories (FUNCTIONAL)",
                 "places": "Places (PLACES)", "unknown_groups": "UNKNOWN groups (no label)",
                 "thing_ids": "Knowledge Graph ids", "location_source": "Location source",
                 "latitude": "Latitude (Google Photos)", "longitude": "Longitude (Google Photos)",
                 "inferred_latitude": "Inferred latitude", "inferred_longitude": "Inferred longitude",
                 "file_in_archive": "File in archive", "media_store_id": "Media store id"}

# The labels of one type for the picture, as stored (search_results by dedup_key).
_TYPE = """(SELECT group_concat(c.label, '; ') FROM search_results r
            JOIN search_clusters c ON c._id = r.search_cluster_id
            WHERE r.dedup_key = lm.dedup_key AND c.type {} AND COALESCE(c.label, '') <> '')"""

_COUNT = """(SELECT count(*) FROM search_results r JOIN search_clusters c ON c._id = r.search_cluster_id
            WHERE r.dedup_key = lm.dedup_key AND c.type {})"""
# The picture's cloud record (remote_media, by dedup_key): location and its source.
_REMOTE = """(SELECT {col} FROM remote_media {a} WHERE {a}.dedup_key = lm.dedup_key LIMIT 1)"""

# The SQLite recipe (sql_recipe): the shared code runs this query; the
# second is for a database without remote_media.
sql_file = "photos"
sql_table = "local_media"
_LABELS = f"""
    SELECT lm.rowid AS raw_rowid, lm.filepath AS path, lm.filename, lm.mime_type,
           lm.media_store_id, lm.utc_timestamp AS taken,
           {_TYPE.format('= 2')} AS things,
           (SELECT group_concat(c.chip_id, '; ') FROM search_results r
            JOIN search_clusters c ON c._id = r.search_cluster_id
            WHERE r.dedup_key = lm.dedup_key AND c.type = 2) AS thing_ids,
           {_COUNT.format('= 0')} AS people_groups,
           {_TYPE.format('= 0')} AS people_names,
           {_TYPE.format('= 14')} AS documents,
           {_TYPE.format('= 16')} AS functional,
           {_TYPE.format('= 1')} AS places,
           {_COUNT.format('= 4')} AS unknown_groups,
           OPTIONAL(lm.caption) AS caption, OPTIONAL(lm.user_specified_caption) AS user_caption"""
sql_query = [
    _LABELS + f""",
           {_REMOTE.format(col='OPTIONAL(rm1.location_source)', a='rm1')} AS location_source_code,
           {_REMOTE.format(col='rm2.latitude', a='rm2')} AS latitude,
           {_REMOTE.format(col='rm3.longitude', a='rm3')} AS longitude,
           {_REMOTE.format(col='OPTIONAL(rm4.inferred_latitude)', a='rm4')} AS inferred_latitude,
           {_REMOTE.format(col='OPTIONAL(rm5.inferred_longitude)', a='rm5')} AS inferred_longitude
    FROM local_media lm ORDER BY lm.utc_timestamp""",
    _LABELS + """,
           NULL AS location_source_code, NULL AS latitude, NULL AS longitude,
           NULL AS inferred_latitude, NULL AS inferred_longitude
    FROM local_media lm ORDER BY lm.utc_timestamp""",
]
sql_paths = {"file_link": ("path", {"device_path": True})}
sql_labels = {"file_in_archive": ("file_link", {"": "No", "*": "Yes"}),
              "location_source": ("location_source_code", {0: "Unknown", 1: "Set by the user", 2: "EXIF",
                                                           3: "Inferred by Google", 4: "None", "*": "Other"})}
