"""Share Sheet Feedback — what the ShareSheet.Feedback Biome stream records."""
import logging
import sqlite3
import struct
from contextlib import closing
from datetime import timezone
from functools import partial

import blackboxprotobuf
from google.protobuf.message import DecodeError

from artifact_runner import decode_plist_blob, open_db_readonly
from ccl_segb.ccl_segb_common import EntryState
from segb_records import read_biome_rows
from segb_schemas import (
    SHARE_SHEET_ENGAGEMENT,
    SHARE_SHEET_FEEDBACK,
    get_schema,
    local_biome_stream,
)

name = "Share Sheet — Feedback"
category = "Usage & Activity"
app_group_label = "Share Sheet"
description = (
    "Written local Biome ShareSheet.Feedback records. Each row is one share-sheet "
    "session: which app opened the sheet (Source Bundle ID), which activity or "
    "extension was chosen (Target / Transport Bundle ID — often a UIKit activity "
    "such as copy or save to Camera Roll), engagement type, and attachments "
    "(UTI, URL, Photos local identifier when present). This does not prove that "
    "a listed item was successfully sent."
)
# Photos.sqlite is optional for matching attachment photoLocalIdentifier
# values to filenames. ShareSheet.Feedback segments are found anywhere in
# the archive via matches_archive_entry (same pattern as biome_photos).
app_path = "mobile/Media/PhotoData"
files = {}
optional_files = {
    "photos_db": "Photos.sqlite",
    "photos_wal": "Photos.sqlite-wal",
    "photos_shm": "Photos.sqlite-shm",
}
core_fields = [
    "segb_timestamp", "source_bundle_id", "target_bundle_id", "transport_bundle_id",
    "engagement_type", "index_selected", "attachment_count",
    "attachment_photo_ids", "matched_filenames", "source_path", "offset",
]
timestamp_fields = {"segb_timestamp": "s"}
timeline_fields = {
    "segb_timestamp": {
        "meaning": "Biome recorded share-sheet feedback",
        "event_name": "Share sheet feedback",
        "detail": ["source_bundle_id", "target_bundle_id", "engagement_type"],
    },
}
link_fields = ["source_path"]

_LOG = logging.getLogger(__name__)
_DECODE_ERRORS = (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error)


def matches_archive_entry(path):
    return local_biome_stream(path) == SHARE_SHEET_FEEDBACK


def _text(value):
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("latin-1", "replace")
    if value is None:
        return None
    return str(value)


def _joined(value):
    if isinstance(value, list):
        parts = [part for part in (_text(item) for item in value) if part]
        return ", ".join(parts) if parts else None
    text = _text(value)
    if not text:
        return None
    return text.replace(",", ", ")


def _int32(value):
    if not isinstance(value, int):
        return None
    return value - (1 << 64) if value >= 1 << 63 else value


def _attachment_url(value):
    if isinstance(value, dict):
        return (_text(value.get("NS.base")) or "") + (_text(value.get("NS.relative")) or "") or None
    return _text(value)


def _attachments(blob):
    """Field 4: NSKeyedArchiver list of _PSAttachment objects."""
    if not isinstance(blob, (bytes, bytearray)) or not blob:
        return 0, None, None, None
    items = decode_plist_blob(bytes(blob))
    if not isinstance(items, list):
        return 0, None, None, None
    objects = [item for item in items if isinstance(item, dict)]
    utis = [u for u in (_text(item.get("UTI")) for item in objects) if u]
    urls = [u for u in (_attachment_url(item.get("contentURL")) for item in objects) if u]
    photos = [p for p in (_text(item.get("photoLocalIdentifier")) for item in objects) if p]
    return (
        len(objects),
        ", ".join(utis) if utis else None,
        ", ".join(urls) if urls else None,
        ", ".join(photos) if photos else None,
    )


def _library(db_path):
    if not db_path:
        return None
    with closing(open_db_readonly(db_path)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(ZASSET)")}
        if not {"ZUUID", "ZFILENAME"} <= columns:
            return None
        return {
            uuid.upper(): filename
            for uuid, filename in db.execute("SELECT ZUUID, ZFILENAME FROM ZASSET")
            if isinstance(uuid, str)
        }


def _matched_filenames(photo_ids, library):
    if not photo_ids or library is None:
        return None
    names = []
    for part in photo_ids.split(", "):
        name = library.get(part.upper())
        if name:
            names.append(name)
    return ", ".join(names) if names else None


def _report_rows(records, version, path, _stream, adapter, *, library):
    schema = get_schema(SHARE_SHEET_FEEDBACK)
    for record in records:
        if record.state != EntryState.Written:
            continue
        try:
            fields, _ = blackboxprotobuf.decode_message(record.data, schema["typedef"])
        except _DECODE_ERRORS as error:
            _LOG.warning(
                "Could not decode ShareSheet.Feedback at offset %s in %s: %s",
                record.data_start_offset, path, error,
            )
            continue
        engagement = fields.get("20")
        visible = fields.get("17")
        count, utis, urls, photo_ids = _attachments(fields.get("4"))
        yield {
            "segb_timestamp": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
            "source_bundle_id": _text(fields.get("15")),
            "target_bundle_id": _text(fields.get("2")),
            "transport_bundle_id": _text(fields.get("16")),
            "supported_bundle_ids": _joined(fields.get("11")),
            "engagement_type": (
                SHARE_SHEET_ENGAGEMENT.get(engagement)
                if isinstance(engagement, int) else None
            ),
            "engagement_type_raw": engagement if engagement is not None else None,
            "index_selected": _int32(fields.get("21")),
            "visible_suggestions": visible if isinstance(visible, float) else None,
            "reason_type": _text(fields.get("13")),
            "reason": _text(fields.get("14")),
            "location_uuids": _joined(fields.get("5")),
            "extension_context_uuid": _text(fields.get("3")),
            "attachment_count": count,
            "attachment_utis": utis,
            "attachment_urls": urls,
            "attachment_photo_ids": photo_ids,
            "matched_filenames": _matched_filenames(photo_ids, library),
            "source_path": adapter.ui_path_from_physical(path),
            "archive_entry": path,
            "offset": record.data_start_offset,
            "segb_version": version,
        }


def run(paths):
    try:
        library = _library(paths.get("photos_db"))
    except sqlite3.Error as error:
        _LOG.warning("Could not read Photos.sqlite for Share Sheet photo ids: %s", error)
        library = None
    rows = read_biome_rows(
        paths, matches_archive_entry, partial(_report_rows, library=library))
    return sorted(rows, key=lambda row: row["segb_timestamp"], reverse=True)
