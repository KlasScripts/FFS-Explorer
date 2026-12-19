"""Written local Biome Photos records and their current library state."""
import logging
import sqlite3
from contextlib import closing

from artifact_runner import open_db_readonly
from segb_records import biome_report_rows
from segb_schemas import PHOTOS_TYPES

name = "Photos — Biome Activity"
category = "Media & Files"
app_group_label = "Photos"
description = (
    "Written local SEGB records from Photos.Delete, Photos.Share and Photos.Engagement. "
    "Library State compares the recorded identifier with the acquired Photos.sqlite. "
    "SEGB Timestamp is the record timestamp. Use Photos — Deletion History to establish "
    "the permanent deletion transaction time."
)
app_path = "mobile/Media/PhotoData"
files = {}
optional_files = {
    "photos_db": "Photos.sqlite", "photos_wal": "Photos.sqlite-wal",
    "photos_shm": "Photos.sqlite-shm",
}
core_fields = [
    "stream", "segb_timestamp", "asset_identifier", "type_label", "type_code", "subset",
    "library_state", "filename", "moved_to_trash", "source_path",
]
timestamp_fields = {"segb_timestamp": "s", "moved_to_trash": "cocoa_s"}
# What each time means on the Timeline (2026-12-19).
timeline_fields = {'segb_timestamp': {'meaning': "Photos Biome record written (the SEGB record's "
                                                 'timestamp)',
                                      'event': 'type_label',
                                      'app_name': 'Photos',
                                      'detail': ['stream', 'filename', 'asset_identifier'],
                                      'caution': 'When Photos logged the record, read from the '
                                                 'SEGB file; not proof the user acted at that '
                                                 'moment.'},
                   'moved_to_trash': {'meaning': 'Asset moved to Recently Deleted (Photos.sqlite '
                                                 'ZTRASHEDDATE of the asset named by the record)',
                                      'event_name': 'Moved to Recently Deleted',
                                      'app_name': 'Photos',
                                      'detail': ['filename', 'asset_identifier']}}
link_fields = ["source_path"]
# The asset's files (and picture) through Photos Metadata, by ZUUID (B-102).
photo_uuid_fields = ["asset_identifier"]

# The Biome recipe (segb_records.biome_report_rows) reads the three Photos
# streams' written records with their built-in schemas; the type label and
# the library state are worked out below.
biome_stream = tuple(PHOTOS_TYPES)
biome_columns = {"asset_identifier": "1", "_subset": "2", "type_code": "3"}

_LOG = logging.getLogger(__name__)


def _library(db_path):
    if not db_path:
        return None
    with closing(open_db_readonly(db_path)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(ZASSET)")}
        if not {"ZUUID", "ZFILENAME", "ZTRASHEDSTATE"} <= columns:
            return None
        trash_date = "ZTRASHEDDATE" if "ZTRASHEDDATE" in columns else "NULL"
        return {
            uuid.upper(): (filename, trashed, date)
            for uuid, filename, trashed, date in db.execute(
                f"SELECT ZUUID, ZFILENAME, ZTRASHEDSTATE, {trash_date} FROM ZASSET"
            )
            if isinstance(uuid, str)
        }


def run(paths):
    try:
        library = _library(paths.get("photos_db"))
    except sqlite3.Error as error:
        _LOG.warning("Could not read Photos.sqlite for Biome correlation: %s", error)
        library = None
    rows = []
    for row in biome_report_rows(paths, globals()):
        stream, code, identifier = row["stream"], row["type_code"], row["asset_identifier"]
        code = code if isinstance(code, int) else None
        subset = row.pop("_subset")
        filename = trashed = trashed_date = state = None
        if identifier and library is not None:
            asset = library.get(str(identifier).upper())
            if asset is None:
                state = "Not in Photos.sqlite"
            else:
                filename, trashed, trashed_date = asset
                if trashed is not None:
                    state = "Trashed" if trashed else "In library"
        row.update(segb_timestamp=row.pop("record_time"), type_code=code,
                   type_label=PHOTOS_TYPES[stream].get(code, "Unrecognized") if code is not None else None,
                   subset=subset if stream == "Photos.Share" else None,
                   library_state=state, filename=filename, moved_to_trash=trashed_date)
        rows.append(row)
    return rows
