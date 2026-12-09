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
    provenance = {"source_path", "archive_entry", "offset"}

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

