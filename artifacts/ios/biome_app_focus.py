"""Local App.InFocus events using the existing SEGB reader and schema."""
import logging
import math
import struct
from datetime import timezone

import blackboxprotobuf
from google.protobuf.message import DecodeError

from ccl_segb.ccl_segb_common import EntryState
from segb_records import read_biome_rows
from segb_schemas import get_schema, local_biome_stream

name = "App Focus — Biome"
category = "Device & App Info"
description = (
    "Local Biome App.InFocus events. Foreground and Background describe changes "
    "in app focus. Unlabelled fields are shown as stored."
)
app_path = "mobile/Library/Biome"
files = {}
core_fields = ["start_time", "bundle_id", "action", "record_time", "record_state", "source_path"]
timestamp_fields = {"start_time": "cocoa_s", "record_time": "s"}
# What each time means on the Timeline (2026-12-19).
timeline_skip = {'record_time': 'when Biome wrote the record, not the app event (start_time is on '
                                'the Timeline)'}
timeline_fields = {
    "start_time": {
        "meaning": "Biome recorded a change in app focus",
        "event_name": "App focus",
        "detail": ["bundle_id", "action"],
    },
}
link_fields = ["source_path"]

_STREAM = "App.InFocus"
_ACTIONS = {0: "Background", 1: "Foreground"}
_LOG = logging.getLogger(__name__)
_DECODE_ERRORS = (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error)


def matches_archive_entry(path):
    return local_biome_stream(path) == _STREAM


def _rows(records, _version, path, _kind, adapter):
    schema = get_schema(_STREAM)["typedef"]
    for record in records:
        fields = {}
        if record.state == EntryState.Written:
            try:
                fields, _ = blackboxprotobuf.decode_message(record.data, schema)
            except _DECODE_ERRORS as error:
                _LOG.warning("Could not decode App.InFocus record at offset %s: %s",
                             record.data_start_offset, type(error).__name__)
        elif record.state != EntryState.Deleted:
            continue

        action_code = fields.get("3")
        start = fields.get("4")
        yield {
            "start_time": start if isinstance(start, (int, float)) and math.isfinite(start) else None,
            "bundle_id": fields.get("6"),
            "action": _ACTIONS.get(action_code, str(action_code)) if isinstance(action_code, int) else None,
            "action_code": action_code,
            "record_time": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
            "record_state": record.state.name,
            "field_2": fields.get("2"),
            "field_9": fields.get("9"),
            "field_10": fields.get("10"),
            "source_path": adapter.ui_path_from_physical(path),
            "offset": record.data_start_offset,
        }


def run(paths):
    rows = read_biome_rows(paths, matches_archive_entry, _rows)
    return sorted(rows, key=lambda row: row["record_time"], reverse=True)
