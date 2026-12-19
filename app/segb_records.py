"""Shared input and capture comparison for SEGB artifact reports."""

import io
import logging
import re
import struct
from collections import Counter
from itertools import chain

from ccl_segb.ccl_segb import read_segb_stream

_LOG = logging.getLogger(__name__)


def read_biome_rows(paths, entry_kind, decode_rows, *, entries=None):
    """Read matching segments and return the report rows.

    The report supplies a stream or segment kind for each matching entry and
    turns the SEGB records into findings. Archive and capture handling happen
    here so neither step depends on a particular report.
    """
    read = paths["_read_zip_bytes"]
    adapter = paths["_adapter"]
    rows_by_entry = {}
    for entry in paths["_zip_names"] if entries is None else entries:
        kind = entry_kind(entry)
        if not kind:
            continue
        data = read(entry)
        if not data:
            continue
        try:
            version, records = read_segb_stream(io.BytesIO(data))
            rows_by_entry.setdefault(entry, []).extend(
                decode_rows(records, version, entry, kind, adapter))
        except (OSError, OverflowError, ValueError, struct.error) as error:
            _LOG.warning("Could not read remaining SEGB records in %s: %s", entry, error)
    return biome_capture_rows(rows_by_entry, adapter)


def biome_capture_rows(rows_by_entry, adapter):
    """Keep the newest provenance for repeated findings from a GrayKey segment."""
    if getattr(adapter, "format", None) != "graykey":
        return list(chain.from_iterable(rows_by_entry.values()))

    from zip_cd_cache import capture_alias, capture_marker

    per_segment = {}
    for entry in rows_by_entry:
        folder, slash, leaf = entry.rpartition("/")
        marker = capture_marker(leaf)
        if marker:
            base = folder + slash + leaf.replace(marker, "", 1)
            ordinal, total = (int(value) for value in re.findall(r"\d+", marker))
            if base in rows_by_entry and entry == capture_alias(base, ordinal, total):
                per_segment.setdefault(base, []).append((ordinal, entry))

    if not per_segment:
        return list(chain.from_iterable(rows_by_entry.values()))

    older = {entry for versions in per_segment.values() for _, entry in versions}
    rows = []
    provenance = {"source_path", "archive_entry", "offset", "raw_offset", "raw_length"}

    def key(row):
        return tuple((field, repr(value)) for field, value in sorted(row.items())
                     if field not in provenance)

    for entry, newest in rows_by_entry.items():
        if entry in older:
            continue
        rows.extend(newest)
        if entry not in per_segment:
            continue
        # Compare occurrences across captures. Two equal rows in a single
        # capture remain two observations, even if the other capture has one.
        seen = Counter(map(key, newest))
        for _, earlier in sorted(per_segment[entry], reverse=True):
            counts = Counter()
            for row in rows_by_entry[earlier]:
                signature = key(row)
                counts[signature] += 1
                if counts[signature] > seen[signature]:
                    rows.append(row)
            seen |= counts
    return rows



# ── The Biome recipe (owner, 2026-12-19: reports declare, the shared code reads) ──
#
# A report declares its stream and the schema fields it wants; this reads
# the segments, decodes each record and returns the rows, each with the
# standard columns below. A report declaring biome_stream and no run() gets
# run() and matches_archive_entry from these (artifact_runner), and Record
# hex from the standard columns (artifact_viewer). The declarations
# (app/report_api.py):
#   biome_stream    the stream name, or several (a 'stream' column says which)
#   biome_columns   {column: schema field path, e.g. "2", "4.4", or "7[key].2.3"
#                   (field 7's entry whose field 1 is key: _DKEvent metadata)}
#   biome_labels    {column: (source column, {value: label})}: a readable
#                   column made from another; a value with no label is shown as stored
#   biome_where     {column: value}: only rows whose column has that value
#   biome_records   record states read: ("Written",) by default
#   biome_segments  ("local",) by default; "tombstone" adds deleted segments
#   biome_typedef   a typedef to decode with instead of the built-in schema
STANDARD_COLUMNS = ("record_time", "record_state", "segment", "source_path",
                    "raw_offset", "raw_length")


def biome_segment(path, streams):
    """'local' or 'tombstone' for a segment file of one of *streams*, else
    None (a stream's own metadata and lock files are not segments)."""
    parts = path.split("/")
    for i in range(len(parts) - 4):
        if (parts[i].lower() == "biome" and parts[i + 1] == "streams"
                and parts[i + 2] in {"public", "restricted"} and parts[i + 3] in streams
                and parts[i + 4] == "local"):
            rest = parts[i + 5:]
            if len(rest) == 1 and rest[0] and not rest[0].startswith("."):
                return "local"
            if len(rest) == 2 and rest[0] == "tombstone" and rest[1] and not rest[1].startswith("."):
                return "tombstone"
    return None


def _decl(decl, name, default=None):
    value = decl.get(name) if isinstance(decl, dict) else getattr(decl, name, None)
    return default if value is None else value


def _streams(decl):
    s = _decl(decl, "biome_stream")
    return (s,) if isinstance(s, str) else tuple(s or ())


def _field(fields, path):
    """The value at *path* ("2", "4.4"; "7[key].2.3" picks, from field 7's
    entries, the one whose field 1 is *key*: _DKEvent metadata lists)."""
    value = fields
    for part in _split_path(str(path)):
        key = None
        if part.endswith("]") and "[" in part:
            part, key = part[:-1].split("[", 1)
        if not isinstance(value, dict):
            return None
        value = value.get(part)
        if key is not None:
            entries = value if isinstance(value, list) else [value]
            value = next((e for e in entries if isinstance(e, dict)
                          and e.get("1") in (key, key.encode())), None)
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, float) and value != value or value in (float("inf"), float("-inf")):
        return None
    return value if not isinstance(value, (dict, list)) else repr(value)


def _split_path(path):
    """Split on dots outside [...] (a key can contain dots)."""
    parts, cur, depth = [], "", 0
    for ch in path:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == "." and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    return parts


def biome_matches(decl):
    """matches_archive_entry for a report declaring the Biome recipe."""
    streams, segments = _streams(decl), tuple(_decl(decl, "biome_segments", ("local",)))
    return lambda path: biome_segment(path, streams) in segments


def biome_report_rows(paths, decl):
    """The rows of a report declaring the Biome recipe (*decl*: the report
    module, or its globals()). Each has the declared columns and
    STANDARD_COLUMNS; records that cannot be decoded are named in the run
    log and left out."""
    import blackboxprotobuf
    from google.protobuf.message import DecodeError
    from ccl_segb.ccl_segb_common import EntryState
    from artifact_runner import log_note
    from segb_schemas import get_schema
    from datetime import timezone

    streams = _streams(decl)
    segments = tuple(_decl(decl, "biome_segments", ("local",)))
    states = set(_decl(decl, "biome_records", ("Written",)))
    columns = _decl(decl, "biome_columns", {})
    labels = _decl(decl, "biome_labels", {})
    where = _decl(decl, "biome_where", {})
    custom = _decl(decl, "biome_typedef")
    errors = (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error)

    def kind(entry):
        seg = biome_segment(entry, streams)
        return seg if seg in segments else None

    def decode(records, _version, entry, seg, adapter):
        stream = next(s for s in streams if f"/{s}/" in entry)
        typedef = custom or (get_schema(stream) or {}).get("typedef")
        ui = adapter.ui_path_from_physical(entry)
        for record in records:
            state = "Written" if record.state == EntryState.Written else record.state.name
            if state not in states:
                continue
            fields = {}
            if record.data:
                try:
                    fields, _ = blackboxprotobuf.decode_message(bytes(record.data), typedef)
                except errors as error:
                    if state == "Written":
                        log_note(f"{ui}: record at offset {record.data_start_offset} not decoded "
                                 f"({type(error).__name__}); not in this report")
                        continue
            row = {col: _field(fields, path) for col, path in columns.items()}
            if any(row.get(col) != value for col, value in where.items()):
                continue
            for col, (source, names) in labels.items():
                value = row.get(source)
                row[col] = names.get(value, None if value is None else str(value))
            if len(streams) > 1:
                row["stream"] = stream
            row.update({
                "record_time": record.timestamp1.replace(tzinfo=timezone.utc).timestamp(),
                "record_state": state, "segment": seg, "source_path": ui,
                "raw_offset": record.data_start_offset, "raw_length": len(record.data or b""),
            })
            yield row

    rows = read_biome_rows(paths, kind, decode)
    if "tombstone" not in segments:
        # said, not silently left out: records the report does not read
        n = 0
        for entry in paths["_zip_names"]:
            if biome_segment(entry, streams) == "tombstone":
                try:
                    n += sum(1 for _ in read_segb_stream(io.BytesIO(paths["_read_zip_bytes"](entry) or b""))[1])
                except (OSError, ValueError, struct.error):
                    continue
        if n:
            log_note(f"{', '.join(streams)}: {n} record(s) in deleted (tombstone) segments are not "
                     "read by this report")
    return sorted(rows, key=lambda r: r["record_time"], reverse=True)
