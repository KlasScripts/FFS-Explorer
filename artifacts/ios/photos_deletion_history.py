"""Asset deletion events retained in the Photos persistent history."""
from math import isfinite
from uuid import UUID


name = "Photos — Deletion History"
category = "Media & Files"
app_group_label = "Photos"
description = (
    "Photos.sqlite persistent-history delete events for the Asset entity. "
    "Deletion Recorded is the transaction time. A deleted row keeps a few of its values "
    "(ZTOMBSTONE0..n); which value is in which slot is read from the library's own Core Data "
    "model (Z_MODELCACHE): the properties it marks as kept on deletion, in name order "
    "(Tombstones Read As lists them). So Asset UUID is the asset's uuid, Cloud Asset GUID its "
    "iCloud id (empty for a photo not in iCloud Photos, such as Shared with You), Deletion "
    "Reason the stored reason string (from iOS 16), Moved to Trash its trashedDate and "
    "Trashed Reason the stored code (from iOS 16.5). That slot order is observed, not "
    "documented by Apple: checked 2026-12-20 on 820 deletion rows of 11 libraries, iOS 14.7 "
    "to 18 (Andrew Rathbun's public test libraries and the iOS 16.5, 17 and 18 test images, "
    "Shared with You libraries included). Without a readable model, only the iOS 17 and iOS "
    "27.2 simulator layouts are read, by position. iOS 11 has no persistent history. "
    "Deletion Reason may differ from the UI route. Asset Row Inserted is the time of a "
    "single earlier insert for the same entity and row ID, when available. It is a database "
    "event, not the camera capture time. Use Asset UUID and Asset Row ID to cross-check "
    "Photos — Deleted & Changed Assets for filenames or other recovered metadata. A row ID "
    "can be reused or renumbered across store rebuilds. Confirm with UUID where available. "
    "Shared with You photos (received or sent in Messages and other apps) have a library of "
    "their own; Source says which library a row is from. "
    "History coverage varies by acquisition and retention. A deletion transaction does not "
    "establish which person initiated it or whether image bytes survive."
)
app_path = "mobile/Media/PhotoData"
files = {"photos_db": "Photos.sqlite"}
optional_files = {"photos_wal": "Photos.sqlite-wal", "photos_shm": "Photos.sqlite-shm",
                  # The Shared with You library: a Photos.sqlite of its own,
                  # with its own history and model.
                  "swy_db": "../../Library/Photos/Libraries/Syndication.photoslibrary/database/Photos.sqlite"}
# Which library a row is from (record_source picks that database by it).
_LIBRARIES = (("photos_db", "Photos library"), ("swy_db", "Shared with You library"))

# A deleted asset whose file is still in the case (trashed, not yet purged)
# links to it through Photos Metadata, by ZUUID (B-102).
photo_uuid_fields = ["asset_uuid"]
core_fields = ["deletion_recorded", "asset_uuid", "asset_row_id", "moved_to_trash",
               "deletion_reason", "asset_row_inserted", "transaction_context",
               "cloud_asset_guid"]
timestamp_fields = {field: "cocoa_s" for field in
                    ("deletion_recorded", "moved_to_trash", "asset_row_inserted")}
timeline_fields = {'deletion_recorded': {'meaning': 'Photos recorded deletion of an Asset row',
                                         'event_name': 'Photos asset deletion recorded',
                                         'detail': ['asset_uuid',
                                                    'asset_row_id',
                                                    'deletion_reason']},
                   'moved_to_trash': {'meaning': "Asset moved to Recently Deleted, as Photos' "
                                                 'deletion record keeps it',
                                      'event_name': 'Moved to Recently Deleted',
                                      'app_name': 'Photos',
                                      'detail': ['asset_uuid', 'deletion_reason']},
                   'asset_row_inserted': {'meaning': "The deleted asset's row was added to "
                                                     'Photos.sqlite (its earlier insert change)',
                                          'event_name': 'Photos asset row added',
                                          'app_name': 'Photos',
                                          'detail': ['asset_uuid', 'asset_row_id'],
                                          'caution': 'When the database row was written: for a '
                                                     'synced or imported library this can be later '
                                                     'than the photo itself.'}}
# Each library's rows point into its own database (source_match on "source").
record_source = [
    {"label": "Deletion change", "file_key": "photos_db", "table": "ACHANGE",
     "rowid_fields": ["change_id"], "source_match": ["Photos library"]},
    {"label": "Deletion transaction", "file_key": "photos_db", "table": "ATRANSACTION",
     "rowid_fields": ["transaction_id"], "source_match": ["Photos library"]},
    {"label": "Earlier insert change", "file_key": "photos_db", "table": "ACHANGE",
     "rowid_fields": ["insert_change_id"], "source_match": ["Photos library"]},
    {"label": "Deletion change (Shared with You)", "file_key": "swy_db", "table": "ACHANGE",
     "rowid_fields": ["change_id"], "source_match": ["Shared with You library"]},
    {"label": "Deletion transaction (Shared with You)", "file_key": "swy_db", "table": "ATRANSACTION",
     "rowid_fields": ["transaction_id"], "source_match": ["Shared with You library"]},
    {"label": "Earlier insert change (Shared with You)", "file_key": "swy_db", "table": "ACHANGE",
     "rowid_fields": ["insert_change_id"], "source_match": ["Shared with You library"]},
]


def _text(value):
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return "0x" + value.hex()
    return str(value) if value is not None else None


def _uuid(value):
    try:
        return str(UUID(_text(value))).upper()
    except (ValueError, TypeError, AttributeError):
        return None


def _timestamp(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    # Limit to plausible Cocoa dates for Photos. Preserve the raw tombstones.
    return seconds if isfinite(seconds) and 200_000_000 <= seconds < 3_000_000_000 else None


sql_file = "photos_db"
# Delete events (ZCHANGETYPE 2) of the Asset entity in Photos' persistent
# history, with the transaction's time and context name and the single
# earlier insert of the same entity row, when there is one. Written with
# the recipe's schema markers: the transaction tables, and the context
# name on ATRANSACTIONSTRING, are left out where a version lacks them; a
# version without the required ACHANGE / Z_PRIMARYKEY columns lists
# nothing (sql_optional). iOS 27.2 has an additional tombstone column
# (ZTOMBSTONE6): kept for examination without assigning it a meaning; the
# second query is for a version without it.
_HISTORY = """
    WITH asset_changes AS (
        SELECT ch.Z_PK, ch.ZENTITY, ch.ZENTITYPK, ch.ZCHANGETYPE, ch.ZTRANSACTIONID,
               OPTIONAL(ch.ZTOMBSTONE0) AS ZTOMBSTONE0, OPTIONAL(ch.ZTOMBSTONE1) AS ZTOMBSTONE1,
               OPTIONAL(ch.ZTOMBSTONE2) AS ZTOMBSTONE2, OPTIONAL(ch.ZTOMBSTONE3) AS ZTOMBSTONE3,
               OPTIONAL(ch.ZTOMBSTONE4) AS ZTOMBSTONE4, OPTIONAL(ch.ZTOMBSTONE5) AS ZTOMBSTONE5{t6_inner}
        FROM ACHANGE ch JOIN Z_PRIMARYKEY e ON e.Z_ENT = ch.ZENTITY
        WHERE e.Z_NAME = 'Asset' AND e.Z_SUPER = 0 AND ch.ZCHANGETYPE IN (0, 2)
    ),
    history AS (
        SELECT ac.*, OPTIONAL(t.ZTIMESTAMP) AS history_time,
               COALESCE(OPTIONAL(s.ZNAME), OPTIONAL(t.ZCONTEXTNAME)) AS history_context
        FROM asset_changes ac
        LEFT JOIN {{ATRANSACTION?}} t ON t.Z_PK = ac.ZTRANSACTIONID
        LEFT JOIN {{ATRANSACTIONSTRING?}} s ON s.Z_PK = t.ZCONTEXTNAMETS
    ),
    candidate_inserts AS (
        SELECT ZENTITY, ZENTITYPK,
               MIN(CASE WHEN ZCHANGETYPE = 0 THEN Z_PK END) AS insert_id,
               MIN(CASE WHEN ZCHANGETYPE = 0 THEN history_time END) AS insert_time,
               MIN(CASE WHEN ZCHANGETYPE = 2 THEN Z_PK END) AS first_delete_id
        FROM history
        GROUP BY ZENTITY, ZENTITYPK
        HAVING SUM(ZCHANGETYPE = 0) = 1
    )
    SELECT h.Z_PK, h.ZENTITYPK, h.ZTRANSACTIONID, h.history_time,
           h.history_context, i.insert_id, i.insert_time,
           h.ZTOMBSTONE0, h.ZTOMBSTONE1, h.ZTOMBSTONE2, h.ZTOMBSTONE3, h.ZTOMBSTONE4,
           h.ZTOMBSTONE5{t6_outer}
    FROM history h
    LEFT JOIN candidate_inserts i ON i.ZENTITY = h.ZENTITY AND i.ZENTITYPK = h.ZENTITYPK
        AND i.first_delete_id = h.Z_PK AND i.insert_id < h.Z_PK
        AND i.insert_time <= h.history_time
    WHERE h.ZCHANGETYPE = 2
    ORDER BY h.history_time DESC, h.Z_PK DESC
"""
sql_query = [_HISTORY.format(t6_inner=", ch.ZTOMBSTONE6 AS ZTOMBSTONE6", t6_outer=", h.ZTOMBSTONE6"),
             _HISTORY.format(t6_inner="", t6_outer="")]
sql_optional = True


# The library's own Core Data model (Z_MODELCACHE): it names the Asset
# properties persistent history keeps in ZTOMBSTONE0..n (coredata_model).
_MODEL = {"sql_file": "photos_db", "sql_query": "SELECT Z_CONTENT FROM Z_MODELCACHE",
          "sql_lookup": True, "sql_optional": True}


def run(paths):
    from coredata_model import history_tombstones
    from sql_recipe import sql_report_rows
    out = []
    for key, source in _LIBRARIES:
        if key not in paths:
            continue
        model = sql_report_rows(paths, {**_MODEL, "sql_file": key})
        names = history_tombstones(model[0]["Z_CONTENT"], "Asset") if model else None
        decl = {"sql_file": key, "sql_query": sql_query, "sql_optional": True}
        out += [{**_event(tuple(r.values()), names), "source": source}
                for r in sql_report_rows(paths, decl)]
    return out


def _event(row, names=None):
    change_id, asset_id, transaction_id, recorded, context, insert_id, inserted, *raw = row
    tombstones = [_text(value) for value in raw]
    cloud_guid = cloud_state = trashed_reason = None
    if names:
        # Each slot named by the library's own model (coredata_model).
        kept = dict(zip(names, raw))
        asset_uuid = _uuid(kept.get("uuid"))
        cloud_guid = _text(kept.get("cloudAssetGUID"))
        cloud_state = kept.get("cloudDeleteState")
        reason = _text(kept.get("deleteReason"))
        trash_time = _timestamp(kept.get("trashedDate"))
        trashed_reason = kept.get("trashedReason")
        read_as = ", ".join(names[:len(raw)])
    else:
        # No readable model: the layouts recognised by position only.
        asset_uuid = _uuid(raw[0])
        # Recognised in the iOS 17 Josh Hickman image. Require the UUID in
        # both slots and the trash flag before interpreting positional fields.
        legacy_layout = asset_uuid and len(raw) > 5 and asset_uuid == _uuid(raw[5]) and tombstones[1] == "1"
        trash_time = _timestamp(tombstones[3]) if legacy_layout else None
        reason = tombstones[2] if legacy_layout else None
        # Both iOS 27.2 simulator purges used this slot pattern. Leave
        # other layouts as raw values until they can be verified.
        if (len(raw) == 7 and raw[0] is None and tombstones[1] == "0"
                and tombstones[3] == "3" and tombstones[5] == "1"):
            candidate_uuid = _uuid(raw[6])
            candidate_date = _timestamp(tombstones[4])
            if candidate_uuid and candidate_date is not None and tombstones[2]:
                asset_uuid = candidate_uuid
                trash_time = candidate_date
                reason = tombstones[2]
        read_as = "no model: by position"
    deletion_time = _timestamp(recorded)
    if trash_time is not None and deletion_time is not None and trash_time > deletion_time:
        trash_time = None
    return {
        "deletion_recorded": deletion_time,
        "asset_uuid": asset_uuid,
        "asset_row_id": asset_id,
        "moved_to_trash": trash_time,
        "deletion_reason": reason,
        "asset_row_inserted": _timestamp(inserted),
        "transaction_context": context,
        "cloud_asset_guid": cloud_guid,
        "cloud_delete_state": cloud_state,
        "trashed_reason": trashed_reason,
        "tombstones_read_as": read_as,
        "change_id": change_id,
        "transaction_id": transaction_id,
        "insert_change_id": insert_id,
        **{f"tombstone_{i}": value for i, value in enumerate(tombstones)},
    }
