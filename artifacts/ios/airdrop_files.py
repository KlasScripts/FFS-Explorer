"""AirDrop evidence from Photos, Biome and Unified Logs."""
import logging
from math import isfinite
import sqlite3
from contextlib import closing
from uuid import UUID

from artifact_runner import open_db_readonly
from segb_records import biome_matches, biome_report_rows
from timeline import to_unix_seconds
from airdrop_log_summary import row_kind
from unified_log_case import matches_archive_entry as matches_unified_log, report_rows

name = "AirDrop"
category = "Media & Files"
requires_report = "unified_log_important"
files_folder = "AirDrop — File Evidence"
description = (
    "Photos imports, outbound Biome share records, and AirDrop Unified Log events. "
    "Each row records evidence from its own source. A share record or server "
    "transaction status alone cannot establish per-file delivery. "
    "Kind: Transfer rows say what was sent or received and what became of it; "
    "Background rows (scans, setting changes, snapshots, Share Sheet activity) "
    "are kept but describe no transfer. Filter Kind to see transfers only."
)
app_path = "mobile/Media/PhotoData"
files = {}
optional_files = {"photos_db": "Photos.sqlite"}
core_fields = ["timestamp", "kind", "source", "message", "rule_labels"]
column_labels = {
    "timestamp": "Timestamp", "kind": "Kind", "source": "Source",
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
        "detail": ["source", "rule_labels"],
        "caution": "AirDrop observations can describe discovery or settings. Delivery requires file or transfer evidence.",
    }
}
timeline_skip = {
    "imported_at": "Photos added time is included in the common Timestamp",
    "segb_timestamp": "Biome event time is included in the common Timestamp",
}
link_fields = ["media_path", "source_path"]
# A Biome share names the asset only by its ZUUID: linked through Photos
# Metadata as well (B-102).
photo_uuid_fields = ["asset_uuid"]

# The Biome recipe (segb_records.biome_report_rows), once per share stream:
# Photos.Share (type 5 is AirDrop, field 1 the asset id) and the older
# _DKEvent.Photos.Share.Airdrop (the asset id in its metadata list).
_SHARES = (
    {"biome_stream": "Photos.Share", "biome_where": {"_type": 5},
     "biome_columns": {"_uuid": "1", "_type": "3"}},
    {"biome_stream": "_DKEvent.Photos.Share.Airdrop",
     "biome_columns": {"_uuid": "7[_DKPhotosMetadataKey.identifier].2.3"}},
)
_LOG = logging.getLogger(__name__)
_is_share = [biome_matches(d) for d in _SHARES]


def _share_stream(path):
    return any(m(path) for m in _is_share)


def matches_archive_entry(path):
    return (("/" + path.lstrip("/")).endswith("/mobile/Media/PhotoData/Photos.sqlite")
            or _share_stream(path)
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


def _uuid(value):
    try:
        return str(UUID(value)).upper() if isinstance(value, str) else None
    except ValueError:
        return None


def _shares(paths):
    for decl in _SHARES:
        for r in biome_report_rows(paths, decl):
            uuid = _uuid(r["_uuid"])
            if uuid:
                yield {"source": "Biome", "direction": "Outbound", "evidence": "AirDrop share recorded",
                       "asset_uuid": uuid, "segb_timestamp": r["record_time"],
                       "source_path": r["source_path"], "raw_offset": r["raw_offset"],
                       "raw_length": r["raw_length"], "stream": decl["biome_stream"]}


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
    rows.extend(_shares(paths))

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
                     else f"AirDrop share recorded for {item}"),
            rule_labels=row["evidence"], kind="Transfer",
        )
        if directory and filename:
            media = f"{media_root}/{directory}/{filename}"
            if adapter.resolve(media) in names:
                row["media_path"] = media
    if any(map(matches_unified_log, names)):
        for row in report_rows(paths, "airdrop"):
            row.update(source="Unified Log", evidence="AirDrop log event",
                       kind=row_kind(row.get("rule_labels")))
            rows.append(row)
    rows.sort(key=lambda row: (
        row["timestamp"] is None, row["timestamp"] if row["timestamp"] is not None else 0
    ))
    return [{**dict.fromkeys(core_fields), **row} for row in rows]
