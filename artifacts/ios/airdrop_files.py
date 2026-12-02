"""File-level AirDrop evidence from Photos imports and Biome share records."""
import io
import logging
import sqlite3
import struct
from contextlib import closing
from datetime import timezone
from uuid import UUID

import blackboxprotobuf
from google.protobuf.message import DecodeError

from artifact_runner import open_db_readonly
from ccl_segb.ccl_segb import read_segb_stream
from ccl_segb.ccl_segb_common import EntryState
from segb_schemas import get_schema, local_biome_stream

name = "AirDrop — File Evidence"
category = "Media & Files"
app_group_label = "Photos"
description = (
    "Photo and video files attributed to an AirDrop import, and outbound Photos "
    "share records that name AirDrop. An outbound share does not establish transfer "
    "completion. Coverage depends on the acquired Photos library and Biome segments."
)
app_path = "mobile/Media/PhotoData"
files = {}
optional_files = {"photos_db": "Photos.sqlite"}
core_fields = [
    "direction", "evidence", "imported_at", "segb_timestamp", "original_filename",
    "library_filename", "asset_uuid", "media_path", "source_path", "offset",
]
timestamp_fields = {"imported_at": "cocoa_s", "segb_timestamp": "s"}
link_fields = ["media_path", "source_path"]

_LEGACY_STREAM = "_DKEvent.Photos.Share.Airdrop"
_MODERN_STREAM = "Photos.Share"
_STREAMS = {_LEGACY_STREAM, _MODERN_STREAM}
_LOG = logging.getLogger(__name__)


def matches_archive_entry(path):
    return (("/" + path.lstrip("/")).endswith("/mobile/Media/PhotoData/Photos.sqlite")
            or local_biome_stream(path) in _STREAMS)


def _assets(path):
    if path is None:
        return {}
    with closing(open_db_readonly(path)) as db:
        assets = {row[1] for row in db.execute("PRAGMA table_info(ZASSET)")}
        attributes = {row[1] for row in db.execute("PRAGMA table_info(ZADDITIONALASSETATTRIBUTES)")}
        if "ZUUID" not in assets:
            return {}
        join_attributes = "ZADDITIONALATTRIBUTES" in assets and "Z_PK" in attributes
        fields = [
            ("a", assets, "ZDIRECTORY"), ("a", assets, "ZFILENAME"), ("a", assets, "ZADDEDDATE"),
            ("aa", attributes if join_attributes else (), "ZORIGINALFILENAME"),
            ("aa", attributes if join_attributes else (), "ZIMPORTEDBYBUNDLEIDENTIFIER"),
        ]
        values = ", ".join(f"{table}.{column}" if column in columns else "NULL"
                           for table, columns, column in fields)
        join = ("LEFT JOIN ZADDITIONALASSETATTRIBUTES aa ON aa.Z_PK = a.ZADDITIONALATTRIBUTES"
                if join_attributes else "")
        return {
            uuid.upper(): (directory, filename, added, original, importer)
            for uuid, directory, filename, added, original, importer in db.execute(
                f"SELECT a.ZUUID, {values} FROM ZASSET a {join}"
            )
            if isinstance(uuid, str)
        }


def _share_uuid(stream, data):
    if stream == _MODERN_STREAM:
        message, _ = blackboxprotobuf.decode_message(data, get_schema(stream)["typedef"])
        if message.get("3") != 5:
            return None
        identifier = message.get("1")
    else:
        message, _ = blackboxprotobuf.decode_message(data)
        metadata = message.get("7", [])
        if isinstance(metadata, dict):
            metadata = [metadata]
        identifier = next(
            (field["2"].get("3") for field in metadata
             if isinstance(field, dict) and field.get("1") == b"_DKPhotosMetadataKey.identifier"
             and isinstance(field.get("2"), dict)),
            None,
        )
    if isinstance(identifier, bytes):
        identifier = identifier.decode("ascii")
    return str(UUID(identifier)).upper() if isinstance(identifier, str) else None


def _shares(data, stream, entry, adapter):
    _, records = read_segb_stream(io.BytesIO(data))
    for record in records:
        if record.state != EntryState.Written:
            continue
        try:
            uuid = _share_uuid(stream, record.data)
        except (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error) as error:
            _LOG.warning("Unreadable AirDrop share at %s:%s: %s", entry, record.data_start_offset, error)
            continue
        if uuid:
            yield {
                "direction": "Outbound", "evidence": "AirDrop share recorded",
                "asset_uuid": uuid, "archive_entry": entry,
                "segb_timestamp": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
                "source_path": adapter.ui_path_from_physical(entry), "offset": record.data_start_offset,
                "stream": stream,
            }


def run(paths):
    try:
        assets = _assets(paths.get("photos_db"))
    except sqlite3.Error as error:
        _LOG.warning("Could not read AirDrop import evidence: %s", error)
        assets = {}
    read, adapter = paths["_read_zip_bytes"], paths["_adapter"]
    names = set(paths["_zip_names"])
    database = paths.get("_ui_paths", {}).get("photos_db")
    rows = [
        {"direction": "Inbound", "evidence": "Photos import attributed to sharingd",
         "asset_uuid": uuid, "imported_at": asset[2], "source_path": database}
        for uuid, asset in assets.items() if asset[4] == "com.apple.sharingd"
    ]
    for entry in sorted(names):
        stream = local_biome_stream(entry)
        if stream not in _STREAMS:
            continue
        data = read(entry)
        if data:
            try:
                rows.extend(_shares(data, stream, entry, adapter))
            except (OSError, OverflowError, ValueError, struct.error) as error:
                _LOG.warning("Could not read remaining AirDrop records in %s: %s", entry, error)

    media_root = paths["_ui_path_for"]("mobile/Media")
    for row in rows:
        directory, filename, _, original, _ = assets.get(row["asset_uuid"], (None,) * 5)
        row.update(original_filename=original, library_filename=filename, media_path=None)
        if directory and filename:
            media = f"{media_root}/{directory}/{filename}"
            if adapter.resolve(media) in names:
                row["media_path"] = media
    return rows
