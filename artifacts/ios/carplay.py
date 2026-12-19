"""CarPlay: paired cars, connection sessions, the last car connection,
CarKit connection events and CarPlay's recent-app list, one row per
observation, never joined. Field meanings follow iLEAPP's documented
CarPlay artifacts (cited in the notes); a value whose meaning is not
established is shown as stored and said so. See carplay.notes.md."""
import datetime
import io
import plistlib
import struct

import blackboxprotobuf
from google.protobuf.message import DecodeError

from artifact_runner import log_note
from ccl_segb.ccl_segb_common import EntryState
from ccl_segb.ccl_segb import read_segb_stream
from segb_records import read_biome_rows
from segb_schemas import get_schema, local_biome_stream

name = "CarPlay"
category = "Device & App Info"
description = (
    "CarPlay on this iPhone: the cars it is paired with, CarPlay connection "
    "sessions from Biome, the last car connection locationd kept, CarKit's "
    "connection events and the apps CarPlay lists as recently used. One row "
    "per observation, in time order. Checked against one documented image "
    "(iOS 17.3, Josh Hickman): see the notes for what was and was not "
    "verified. A missing row is not proof that CarPlay was not used: these "
    "sources keep a short history."
)
device_wide = True
existence_check_paths = (
    "com.apple.carplay.plist", "_DKEvent.Carplay.IsConnected",
    "com.apple.internal.carkitd.plist", "com.apple.CarPlayApp.plist",
)
core_fields = ["timestamp", "end_time", "kind", "event", "vehicle", "app", "detail", "source"]
hidden_fields = ["source_path", "plist_key", "raw_offset", "raw_length"]
timestamp_fields = {"timestamp": "s", "end_time": "s", "creation_time": "s", "other_time": "s"}
timeline_fields = {
    "timestamp": {
        "meaning": "CarPlay observation (Kind and Event say what the time is)",
        "event": "event", "app": "app",
        "detail": ["kind", "vehicle", "source"],
        "caution": "A Recent app time's meaning is not established; see the report notes.",
    },
}
timeline_skip = {
    "end_time": "the end of the row's session or connection, shown in the row",
    "creation_time": "when Biome wrote the record, not an event",
    "other_time": "a locationd time whose meaning is not established",
}
link_fields = ["source_path"]
# Record hex: a Biome record's own bytes; a plist row opens its top-level
# key (the decoded plist in the Text tab).
record_source = [
    {"label": "Biome record", "ui_path_field": "source_path",
     "source_match": ["Biome _DKEvent.Carplay.IsConnected"]},
    {"label": "Plist entry", "ui_path_field": "source_path", "plist_key_field": "plist_key",
     "source_match": ["com.apple.carplay.plist", "locationd cache.plist",
                      "com.apple.internal.carkitd.plist", "com.apple.CarPlayApp.plist"]},
]

_STREAM = "_DKEvent.Carplay.IsConnected"
_COCOA = datetime.datetime(2001, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
_ERRORS = (DecodeError, ValueError, TypeError, KeyError, IndexError, struct.error)
# file name endings (after the user folder) -> source label
_PLISTS = {
    "mobile/Library/Preferences/com.apple.carplay.plist": "com.apple.carplay.plist",
    "root/Library/Caches/locationd/cache.plist": "locationd cache.plist",
    "mobile/Library/Preferences/com.apple.internal.carkitd.plist": "com.apple.internal.carkitd.plist",
    "mobile/Library/Preferences/com.apple.CarPlayApp.plist": "com.apple.CarPlayApp.plist",
}


def _cocoa(value):
    """Cocoa seconds -> Unix seconds, or None for a value that is not a time
    (not a number, NaN/infinite, NSDate distantPast/distantFuture)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or abs(value) > 1e10:
        return None
    return value + _COCOA


def _plist_date(value):
    """A plist date (naive, UTC) -> Unix seconds; the Cocoa reference date
    itself (2001-01-01 00:00:00) is a zero, not a time -> None."""
    if not isinstance(value, datetime.datetime):
        return None
    secs = value.replace(tzinfo=datetime.timezone.utc).timestamp()
    return None if secs == _COCOA else secs


def _row(**kw):
    base = dict.fromkeys(["timestamp", "end_time", "creation_time", "other_time", "kind",
                          "event", "vehicle", "app", "detail", "event_type", "transport",
                          "source", "source_path", "plist_key", "raw_offset", "raw_length"])
    base.update(kw)
    return base


# ── Biome _DKEvent.Carplay.IsConnected ───────────────────────────────────

def _stream(path):
    return _STREAM if local_biome_stream(path) == _STREAM else None


def _sessions(records, _version, entry, _kind, adapter):
    """Written records only (a deleted or partial record is not decoded).
    Fields as iLEAPP's Biome - Carplay names them from CoreDuet's _DKPREvent:
    2 startDate, 3 endDate, 8 creationDate (Cocoa seconds), 4.4 the value's
    integerValue (Is Connected, as stored)."""
    typedef = get_schema(_STREAM)["typedef"]
    ui = adapter.ui_path_from_physical(entry)
    for record in records:
        if record.state != EntryState.Written:
            continue
        try:
            fields, _ = blackboxprotobuf.decode_message(record.data, typedef)
        except _ERRORS as error:
            log_note(f"{ui}: a record at offset {record.data_start_offset} could not be "
                     f"decoded ({error}); it is not in this report")
            continue
        value = fields.get("4", {}).get("4") if isinstance(fields.get("4"), dict) else None
        if value == 1:
            event = "Connected (value 1)"
        elif value == 0:
            event = "Not connected (value 0)"
        else:
            event = f"Value as stored: {value!r}"
        yield _row(
            timestamp=_cocoa(fields.get("2")), end_time=_cocoa(fields.get("3")),
            creation_time=_cocoa(fields.get("8")),
            kind="Session", event=event,
            detail="Start and end of the period this CarPlay state held",
            source="Biome _DKEvent.Carplay.IsConnected", source_path=ui,
            raw_offset=record.data_start_offset, raw_length=len(record.data))


def _deleted_records(paths):
    """How many records the stream's deleted (tombstone) segments hold: not
    decoded or reported (unverified), only counted for the run log."""
    read, total = paths["_read_zip_bytes"], 0
    for entry in paths["_zip_names"]:
        if f"/{_STREAM}/local/tombstone/" not in entry or entry.endswith("/"):
            continue
        try:
            _version, records = read_segb_stream(io.BytesIO(read(entry) or b""))
            total += sum(1 for _ in records)
        except (OSError, ValueError, struct.error):
            continue
    return total


# ── plists ───────────────────────────────────────────────────────────────

def _paired_cars(data, ui, label):
    """com.apple.carplay.plist 'pairings': one row per paired car (no time
    is stored with a pairing)."""
    for pid, info in (data.get("pairings") or {}).items():
        if not isinstance(info, dict):
            continue
        links = [t for t, k in (("USB", "supportsUSBCarPlay"), ("wireless", "supportsWirelessCarPlay"))
                 if info.get(k) is True]
        yield _row(kind="Paired car", event="Paired", vehicle=info.get("name"),
                   detail=f"Pairing {pid}; supports CarPlay over: {', '.join(links) or 'not stated'}",
                   source=label, source_path=ui, plist_key="pairings")


def _last_connection(data, ui, label):
    """locationd's LastVehicleConnectionV2 ([connected, disconnected, name,
    '', '', other]) or LastVehicleConnection ([connected, other, name,
    disconnected]), as iLEAPP's 'Last Car Connection' maps them (Josh
    Hickman, 'Ridin' With Apple CarPlay', 2019)."""
    for key in ("LastVehicleConnectionV2", "LastVehicleConnection"):
        arr = data.get(key)
        if not isinstance(arr, list) or len(arr) < 4:
            continue
        nums = [x for x in arr if isinstance(x, (int, float)) and not isinstance(x, bool)]
        texts = [x for x in arr if isinstance(x, str) and x]
        if key.endswith("V2"):
            connected, disconnected = arr[0], arr[1]
            other = arr[5] if len(arr) > 5 else None
        else:
            connected, other, disconnected = arr[0], arr[1], arr[3]
        yield _row(timestamp=_cocoa(connected), end_time=_cocoa(disconnected),
                   other_time=_cocoa(other), kind="Last connection",
                   event="Last car connection (connected to disconnected)",
                   vehicle=texts[0] if texts else None,
                   detail=f"{key}: {len(nums)} numbers as stored; Other Time's meaning is not established",
                   source=label, source_path=ui, plist_key=key)


def _carkit_events(data, ui, label):
    """carkitd's CARConnectionTimeEventStoreKey: one row per stored event,
    event name and type number as stored (no names for the numbers)."""
    for ev in data.get("CARConnectionTimeEventStoreKey") or []:
        if not isinstance(ev, dict):
            continue
        payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
        when = _plist_date(ev.get("timestamp"))
        vehicle = " ".join(str(payload[k]) for k in ("iAPManufacturer", "iAPModel", "name")
                           if payload.get(k)) or None
        transport = ev.get("transportType") or payload.get("transportType")
        parts = [f"Event type {ev.get('eventType')} (as stored)"]
        if transport:
            parts.append(f"transport {transport}")
        if when is None and isinstance(ev.get("timestamp"), datetime.datetime):
            parts.append("stored time is the Cocoa reference date (a zero, not a time)")
        detail = "; ".join(parts)
        yield _row(timestamp=when, kind="Connection event", event=ev.get("event"),
                   event_type=ev.get("eventType"), transport=transport, vehicle=vehicle,
                   detail=detail, source=label, source_path=ui,
                   plist_key="CARConnectionTimeEventStoreKey")


def _recent_apps(data, ui, label):
    """CarPlayApp's CARRecentAppHistory: {bundle id: Unix seconds}. What
    the time marks is not established (iLEAPP says the same)."""
    for bundle, secs in (data.get("CARRecentAppHistory") or {}).items():
        if isinstance(secs, bool) or not isinstance(secs, (int, float)):
            continue
        yield _row(timestamp=float(secs), kind="Recent app",
                   event="Listed as recently used in CarPlay (time's meaning not established)",
                   app=bundle, source=label, source_path=ui, plist_key="CARRecentAppHistory")


_READERS = {
    "com.apple.carplay.plist": _paired_cars,
    "locationd cache.plist": _last_connection,
    "com.apple.internal.carkitd.plist": _carkit_events,
    "com.apple.CarPlayApp.plist": _recent_apps,
}


def run(paths):
    from zip_cd_cache import is_capture_alias

    adapter, read = paths["_adapter"], paths["_read_zip_bytes"]
    rows = list(read_biome_rows(paths, _stream, _sessions))
    deleted = _deleted_records(paths)
    if deleted:
        log_note(f"{_STREAM}: {deleted} record(s) in the stream's deleted (tombstone) "
                 "segment are not in this report (their recovery is not verified)")
    for entry in paths["_zip_names"]:
        if entry.endswith("/") or is_capture_alias(entry):
            continue
        ui = adapter.ui_path_from_physical(entry) or ''      # None outside user data
        label = next((lab for tail, lab in _PLISTS.items() if ui.endswith(tail)), None)
        if label is None:
            continue
        try:
            data = plistlib.loads(read(entry))
        except Exception as error:
            log_note(f"{ui}: not read ({error}); nothing from it is in this report")
            continue
        if isinstance(data, dict):
            rows.extend(_READERS[label](data, ui, label))
    rows.sort(key=lambda r: (r["timestamp"] is None, r["timestamp"] or 0, r["kind"] or ""))
    return rows
