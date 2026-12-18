"""AirDrop evidence from Photos, Biome and Unified Logs."""
import logging
from math import isfinite
import sqlite3
import struct
from contextlib import closing
from datetime import timezone
from uuid import UUID

import blackboxprotobuf
from google.protobuf.message import DecodeError

from artifact_runner import is_capture_alias, open_db_readonly
from ccl_segb.ccl_segb_common import EntryState
from segb_records import read_biome_rows
from segb_schemas import get_schema, local_biome_stream
from timeline import to_unix_seconds
from unified_log_case import matches_archive_entry as matches_unified_log, report_rows

name = "AirDrop"
category = "Media & Files"
requires_report = "unified_log_important"
files_folder = "AirDrop — File Evidence"
description = (
    "Photos imports, outbound Biome share records, files left in PhotoData/OutgoingTemp, "
    "and AirDrop Unified Log events. Each row records evidence from its own source. "
    "A share record, an OutgoingTemp copy, or a server transaction status alone cannot "
    "establish per-file delivery. On an iPhone 12 running iOS 18.4, checked 8 Dec 2026, "
    "no log line said a transfer was accepted or declined. Its lines with the word accepted "
    "were validation records and an open/move prompt logged after the item was already in "
    "Photos; neither is shown as acceptance. Checked for that phone and version only."
)
app_path = "mobile/Media/PhotoData"
files = {}
optional_files = {"photos_db": "Photos.sqlite"}
core_fields = ["timestamp", "source", "kind", "message", "rule_labels"]
column_labels = {
    "timestamp": "Timestamp", "source": "Source", "kind": "Kind",
    "message": "Message", "rule_labels": "Rule Labels",
    "peer_device_name": "Peer Device Name as Logged",
    "peer_role": "Peer Role", "peer_airdrop_id": "Peer AirDrop ID",
}
hidden_fields = ["log_record_id"]
unified_log_context = True
timestamp_fields = {"imported_at": "cocoa_s", "segb_timestamp": "s", "timestamp": "s"}
timeline_fields = {
    "timestamp": {
        "meaning": "Recorded time of the Photos import, Biome share or Unified Log observation",
        "event": "message",
        "detail": ["kind", "source", "rule_labels"],
        "caution": "AirDrop observations can describe discovery or settings. Delivery requires file or transfer evidence.",
    }
}
timeline_skip = {
    "imported_at": "Photos added time is included in the common Timestamp",
    "segb_timestamp": "Biome event time is included in the common Timestamp",
}
link_fields = ["media_path", "source_path"]

_LEGACY_STREAM = "_DKEvent.Photos.Share.Airdrop"
_MODERN_STREAM = "Photos.Share"
_STREAMS = {_LEGACY_STREAM, _MODERN_STREAM}
_OUTGOING_TEMP = "/photodata/outgoingtemp/"
_LOG = logging.getLogger(__name__)
_DISCOVERABILITY = {
    "Discoverability changed", "Everyone mode expired", "Scanning mode", "Scan started",
}
_TRANSFER = {
    "Send started", "Sending to peer", "Incoming request", "Upload request received",
    "Upload request sent", "Send cancellation", "Receive cancellation", "Receiver cancelled",
    "Transfer failure", "Received item opened", "Transfer accepted", "Transfer declined",
    "Server transaction completed", "Server transaction ended", "Upload finished",
    "Send ended", "Peer details recorded",
}


def _share_stream(path):
    stream = local_biome_stream(path)
    return stream if stream in _STREAMS else None


def matches_archive_entry(path):
    return (("/" + path.lstrip("/")).endswith("/mobile/Media/PhotoData/Photos.sqlite")
            or _share_stream(path) is not None
            or matches_unified_log(path))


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


def _shares(records, _version, entry, stream, adapter):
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
                "source": "Biome", "direction": "Outbound", "evidence": "AirDrop share recorded",
                "asset_uuid": uuid, "archive_entry": entry,
                "segb_timestamp": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
                "source_path": adapter.ui_path_from_physical(entry), "offset": record.data_start_offset,
                "stream": stream,
            }


def _share_message(stream, item):
    """Type 5 is the same Photos.Share record Photos — Biome Activity can list."""
    if stream == _MODERN_STREAM:
        return (
            f"Photos share record for {item} (AirDrop, type 5). "
            "The same record Photos — Biome Activity can show; not a second event."
        )
    return f"AirDrop share recorded for {item}"


def _observation_kind(source, rule_labels):
    """Keep discoverability and scan rows apart from files and transfer markers."""
    if source in ("Photos", "OutgoingTemp"):
        return "File"
    if source == "Biome":
        return "Share record"
    if rule_labels in _DISCOVERABILITY:
        return "Discoverability"
    if rule_labels in _TRANSFER:
        return "Transfer"
    return "Context"


def _outgoing_temp_rows(names, adapter):
    """Files left in PhotoData/OutgoingTemp. A directory entry is not a file.

    The zip time is not used. On the iPhone 12, iOS 18.4 image those copies
    carried the empty DOS date, which is not a send time.
    """
    rows = []
    for entry in sorted(set(names)):
        if not entry or entry.endswith("/") or is_capture_alias(entry):
            continue
        ui = adapter.ui_path_from_physical(entry) if adapter is not None else None
        shown = (ui or entry).replace("\\", "/")
        if _OUTGOING_TEMP not in ("/" + shown.lstrip("/")).casefold():
            continue
        filename = shown.rstrip("/").rsplit("/", 1)[-1]
        if not filename:
            continue
        path = (ui or shown).lstrip("/")
        rows.append({
            "source": "OutgoingTemp", "direction": "Outbound",
            "evidence": "File left in PhotoData/OutgoingTemp",
            "timestamp": None, "library_filename": filename,
            "media_path": path, "source_path": path, "archive_entry": entry,
            "message": (
                f"File in PhotoData/OutgoingTemp: {filename}. "
                "A copy left on disk while a send was prepared, not a record that it was delivered."
            ),
            "rule_labels": "Prepared send copy",
        })
    return rows


def run(paths):
    try:
        assets = _assets(paths.get("photos_db"))
    except sqlite3.Error as error:
        _LOG.warning("Could not read AirDrop import evidence: %s", error)
        assets = {}
    adapter = paths["_adapter"]
    names = set(paths["_zip_names"])
    database = paths.get("_ui_paths", {}).get("photos_db")
    rows = [
        {"source": "Photos", "direction": "Inbound", "evidence": "Photos import attributed to sharingd",
         "asset_uuid": uuid, "imported_at": asset[2], "source_path": database}
        for uuid, asset in assets.items() if asset[4] == "com.apple.sharingd"
    ]
    rows.extend(read_biome_rows(paths, _share_stream, _shares, entries=sorted(names)))

    media_root = paths["_ui_path_for"]("mobile/Media")
    for row in rows:
        directory, filename, _, original, _ = assets.get(row["asset_uuid"], (None,) * 5)
        row.update(original_filename=original, library_filename=filename, media_path=None)
        inbound = row["source"] == "Photos"
        timestamp = to_unix_seconds(row.get("imported_at"), "cocoa_s") if inbound else row["segb_timestamp"]
        if inbound and timestamp == to_unix_seconds(0, "cocoa_s"):
            timestamp = None
        item = original or filename or row["asset_uuid"]
        row.update(
            timestamp=timestamp if timestamp is not None and isfinite(timestamp) else None,
            message=(f"Imported into Photos via AirDrop: {item}" if inbound
                     else _share_message(row.get("stream"), item)),
            rule_labels=row["evidence"],
        )
        if directory and filename:
            media = f"{media_root}/{directory}/{filename}"
            if adapter.resolve(media) in names:
                row["media_path"] = media
    rows.extend(_outgoing_temp_rows(names, adapter))
    if any(map(matches_unified_log, names)):
        for row in report_rows(paths, "airdrop"):
            row.update(source="Unified Log", evidence="AirDrop log event")
            rows.append(row)
    for row in rows:
        row["kind"] = _observation_kind(row.get("source"), row.get("rule_labels"))
    rows.sort(key=lambda row: (
        row["timestamp"] is None, row["timestamp"] if row["timestamp"] is not None else 0
    ))
    return [{**dict.fromkeys(core_fields), **row} for row in rows]
