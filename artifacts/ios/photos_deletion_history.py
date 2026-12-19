"""Asset deletion events retained in the Photos persistent history."""
from contextlib import closing
from math import isfinite
from uuid import UUID

from artifact_runner import open_db_readonly

name = "Photos — Deletion History"
category = "Media & Files"
app_group_label = "Photos"
description = (
    "Photos.sqlite persistent-history delete events for the Asset entity. "
    "Deletion Recorded is the transaction time. Moved to Trash and Deletion Reason come "
    "from the asset tombstone when its layout can be recognised. "
    "Deletion Reason is the stored Photos reason string and may differ from the UI route. "
    "Asset Row Inserted is the time of a single earlier insert for the same entity and row "
    "ID, when available. It is a database event, not the camera capture time. "
    "Use Asset UUID and Asset Row ID to cross-check Photos — Deleted & Changed Assets "
    "for filenames or other recovered metadata. A row ID can be reused or renumbered "
    "across store rebuilds. Confirm with UUID where available. "
    "History coverage varies by acquisition and retention. A deletion transaction "
    "does not establish which person initiated it or whether image bytes survive."
)
app_path = "mobile/Media/PhotoData"
files = {"photos_db": "Photos.sqlite"}
optional_files = {"photos_wal": "Photos.sqlite-wal", "photos_shm": "Photos.sqlite-shm"}

# A deleted asset whose file is still in the case (trashed, not yet purged)
# links to it through Photos Metadata, by ZUUID (B-102).
photo_uuid_fields = ["asset_uuid"]
core_fields = ["deletion_recorded", "asset_uuid", "asset_row_id", "moved_to_trash",
               "deletion_reason", "asset_row_inserted", "transaction_context"]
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
record_source = [
    {"label": "Deletion change", "file_key": "photos_db", "table": "ACHANGE",
     "rowid_fields": ["change_id"]},
    {"label": "Deletion transaction", "file_key": "photos_db", "table": "ATRANSACTION",
     "rowid_fields": ["transaction_id"]},
    {"label": "Earlier insert change", "file_key": "photos_db", "table": "ACHANGE",
     "rowid_fields": ["insert_change_id"]},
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


def run(paths):
    with closing(open_db_readonly(paths["photos_db"])) as db:
        change = {row[1] for row in db.execute("PRAGMA table_info(ACHANGE)")}
        if not {"Z_PK", "ZENTITY", "ZENTITYPK", "ZCHANGETYPE", "ZTRANSACTIONID"} <= change:
            return []
        entities = {row[1] for row in db.execute("PRAGMA table_info(Z_PRIMARYKEY)")}
        if not {"Z_ENT", "Z_NAME", "Z_SUPER"} <= entities:
            return []

        transaction = {row[1] for row in db.execute("PRAGMA table_info(ATRANSACTION)")}
        strings = {row[1] for row in db.execute("PRAGMA table_info(ATRANSACTIONSTRING)")}
        has_transaction = "Z_PK" in transaction
        has_context = (has_transaction and "ZCONTEXTNAMETS" in transaction
                       and {"Z_PK", "ZNAME"} <= strings)
        transaction_join = (
            "LEFT JOIN ATRANSACTION t ON t.Z_PK = c.ZTRANSACTIONID" if has_transaction else ""
        )
        context_join = (
            "LEFT JOIN ATRANSACTIONSTRING s ON s.Z_PK = t.ZCONTEXTNAMETS" if has_context else ""
        )
        timestamp = "t.ZTIMESTAMP" if has_transaction and "ZTIMESTAMP" in transaction else "NULL"
        context = "s.ZNAME" if has_context else "NULL"
        inline_context = "t.ZCONTEXTNAME" if has_transaction and "ZCONTEXTNAME" in transaction else "NULL"
        # iOS 27.2 has an additional tombstone column. Keep its stored
        # value for examination without assigning it a meaning.
        slots = range(7 if "ZTOMBSTONE6" in change else 6)
        tombstones = ", ".join(
            f"c.{column}" if column in change else "NULL"
            for column in (f"ZTOMBSTONE{i}" for i in slots)
        )

        rows = db.execute(f"""
            WITH asset_changes AS (
                SELECT c.*
                FROM ACHANGE c JOIN Z_PRIMARYKEY e ON e.Z_ENT = c.ZENTITY
                WHERE e.Z_NAME = 'Asset' AND e.Z_SUPER = 0 AND c.ZCHANGETYPE IN (0, 2)
            ),
            history AS (
                SELECT c.*, {timestamp} AS history_time,
                       COALESCE({context}, {inline_context}) AS history_context
                FROM asset_changes c
                {transaction_join}
                {context_join}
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
            SELECT c.Z_PK, c.ZENTITYPK, c.ZTRANSACTIONID, c.history_time,
                   c.history_context, i.insert_id, i.insert_time, {tombstones}
            FROM history c
            LEFT JOIN candidate_inserts i ON i.ZENTITY = c.ZENTITY AND i.ZENTITYPK = c.ZENTITYPK
                AND i.first_delete_id = c.Z_PK AND i.insert_id < c.Z_PK
                AND i.insert_time <= c.history_time
            WHERE c.ZCHANGETYPE = 2
            ORDER BY c.history_time DESC, c.Z_PK DESC
        """)
        return [_event(row) for row in rows]


def _event(row):
    change_id, asset_id, transaction_id, recorded, context, insert_id, inserted, *raw = row
    tombstones = [_text(value) for value in raw]
    asset_uuid = _uuid(raw[0])
    # Recognised in the iOS 17 Josh Hickman image. Require the UUID in
    # both slots and the trash flag before interpreting positional fields.
    legacy_layout = asset_uuid and asset_uuid == _uuid(raw[5]) and tombstones[1] == "1"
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
        "change_id": change_id,
        "transaction_id": transaction_id,
        "insert_change_id": insert_id,
        **{f"tombstone_{i}": value for i, value in enumerate(tombstones)},
    }
