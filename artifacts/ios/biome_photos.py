"""Written local Biome Photos records and their current library state."""
import logging
import sqlite3
import struct
from contextlib import closing
from datetime import timezone
from functools import partial

import blackboxprotobuf
from google.protobuf.message import DecodeError

from artifact_runner import open_db_readonly
from ccl_segb.ccl_segb_common import EntryState
from segb_records import read_biome_rows
from segb_schemas import PHOTOS_TYPES, get_schema, local_biome_stream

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
    "library_state", "filename", "moved_to_trash", "source_path", "offset",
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

_LOG = logging.getLogger(__name__)
_RECORD_ERRORS = (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error)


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


def _stream(path):
    stream = local_biome_stream(path)
    return stream if stream in PHOTOS_TYPES else None


def matches_archive_entry(path):
    return _stream(path) is not None


def _text(value):
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else None


def _report_rows(records, version, path, stream, adapter, *, library):
    schema = get_schema(stream)
    for record in records:
        if record.state != EntryState.Written:
            continue
        try:
            fields, _ = blackboxprotobuf.decode_message(record.data, schema["typedef"])
        except _RECORD_ERRORS as error:
            _LOG.warning("Could not decode %s record at offset %s: %s", path, record.data_start_offset, error)
            continue
        identifier = _text(fields.get("1"))
        code = fields.get("3")
        code = code if isinstance(code, int) else None
        filename, trashed, trashed_date = None, None, None
        state = None
        if identifier and library is not None:
            asset = library.get(identifier.upper())
            if asset is None:
                state = "Not in Photos.sqlite"
            else:
                filename, trashed, trashed_date = asset
                if trashed is not None:
                    state = "Trashed" if trashed else "In library"
        yield {
            "stream": stream,
            "segb_timestamp": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
            "asset_identifier": identifier,
            "type_code": code,
            "type_label": PHOTOS_TYPES[stream].get(code, "Unrecognized") if code is not None else None,
            "subset": _text(fields.get("2")) if stream == "Photos.Share" else None,
            "library_state": state,
            "filename": filename,
            "moved_to_trash": trashed_date,
            "source_path": adapter.ui_path_from_physical(path),
            "archive_entry": path,
            "offset": record.data_start_offset,
            "segb_version": version,
        }


def run(paths):
    try:
        library = _library(paths.get("photos_db"))
    except sqlite3.Error as error:
        _LOG.warning("Could not read Photos.sqlite for Biome correlation: %s", error)
        library = None
    rows = read_biome_rows(paths, _stream, partial(_report_rows, library=library))
    return sorted(rows, key=lambda row: row["segb_timestamp"], reverse=True)
