"""Safari — Page Activity (Biome): App.Activity Safari records matched to History.db."""
import sqlite3
import struct
import zipfile
import zlib
from contextlib import closing

from adapters.ffs import FfsAdapter
from artifact_runner import load_artifacts, run_artifact

COCOA = 978307200
RECORD_UNIX = 1731460691.0          # 2024-11-13 01:18:11 UTC, as on the CTF25 image


def _field(number, text):
    data = text.encode()
    return _varint((number << 3) | 2) + _varint(len(data)) + data


def _varint(n):
    out = b""
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out += bytes([byte | 0x80])
        else:
            return out + bytes([byte])


def _record(title, url, bundle="com.apple.mobilesafari", page="78E5"):
    from urllib.parse import quote
    payload = f"v1.0/NSUserActivityTypeBrowsingWeb/t='{quote(title)}'&url='{quote(url, safe='')}'"
    return (_field(1, bundle) + _field(8, f"DefaultProfile.{page}") + _field(14, payload)
            + _field(16, "spotlight"))


def _segment(*payloads):
    """A SEGB v2 file holding *payloads* as written records, each at RECORD_UNIX + i."""
    body, trailers = b"", []
    for i, payload in enumerate(payloads):
        start = len(body)
        body += struct.pack("<Ii", zlib.crc32(payload), 0) + payload
        body += bytes(-len(body) % 4)
        trailers.append((start + 8 + len(payload), 1, RECORD_UNIX - COCOA + i))
    return (struct.pack("<4sid16s", b"SEGB", len(trailers), RECORD_UNIX - COCOA, bytes(16))
            + body + b"".join(struct.pack("<2id", *t) for t in trailers))


def _history(path, rows):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE history_items (id INTEGER PRIMARY KEY, url TEXT)")
        db.execute("CREATE TABLE history_visits (id INTEGER PRIMARY KEY, history_item INT, "
                   "visit_time REAL, title TEXT)")
        for i, (url, unix) in enumerate(rows, 1):
            db.execute("INSERT INTO history_items VALUES (?, ?)", (i, url))
            db.execute("INSERT INTO history_visits VALUES (?, ?, ?, 't')", (i, i, unix - COCOA))


def test_parse_payload_and_segment_paths():
    mod = dict(load_artifacts("ios")[0])["safari_page_activity"]
    assert mod.parse_payload("v1.0/NSUserActivityTypeBrowsingWeb/t='a%20b'&url='https:%2F%2Fx.test%2F%3Fq=1%2520'") == (
        "NSUserActivityTypeBrowsingWeb", "a b", "https://x.test/?q=1%20")
    assert mod.parse_payload("v1.0/other") is None
    base = "filesystem1/private/var/mobile/Library/Biome/streams/restricted/App.Activity/local/"
    assert mod.segment_kind(base + "749699179000000") == "local"
    assert mod.segment_kind(base + "tombstone/752503955865185") == "tombstone"
    assert mod.segment_kind(base + ".DS_Store") is None
    assert mod.segment_kind(base.replace("App.Activity", "App.Intent") + "1") is None


def test_report_matches_history_by_exact_url(tmp_path):
    seen, gone, other = "https://www.google.com/search?q=x", "https://gone.test/", "https://y.test/"
    history = tmp_path / "History.db"
    _history(history, [(seen, RECORD_UNIX - 5.6), (other, RECORD_UNIX - 86400)])
    prefix = "filesystem1/private/var/mobile/Library/Biome/streams/restricted/App.Activity/local/"
    archive = tmp_path / "capture.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "749699179000000", _segment(
            _record("x - Google Search", seen), _record("Gone", gone, page="AAAA"),
            _record("Mail", "https://mail.test/", bundle="com.apple.mobilemail"),
            _record("Y", other, page="BBBB")))
        z.writestr(prefix + "tombstone/1", _segment(_record("Old", gone, page="CCCC")))
        z.write(history, "filesystem1/private/var/mobile/Library/Safari/History.db")
    mod = dict(load_artifacts("ios")[0])["safari_page_activity"]
    with zipfile.ZipFile(archive) as z:
        rows, error = run_artifact("safari_page_activity", mod, str(archive), FfsAdapter.detect(z),
                                   str(tmp_path / "case"), zip_obj=z)
    assert not error
    by = {(r["url"], r["segment"]): r for r in rows}
    assert len(rows) == 4                                  # the Mail record is not Safari
    hit = by[(seen, "local")]
    assert (hit["title"], hit["history_match"], hit["seconds_after_visit"]) == (
        "x - Google Search", "Visit +5.6 s", 5.6)
    assert hit["record_time"] == RECORD_UNIX and hit["page_identifier"] == "78E5"
    assert hit["profile"] == "DefaultProfile" and hit["host"] == "www.google.com"
    assert by[(gone, "local")]["history_match"] == "URL not in History.db"
    assert by[(other, "local")]["history_match"].startswith("URL in History.db, nearest visit +")
    assert by[(gone, "tombstone")]["segment"] == "tombstone"
    assert hit["source_path"].endswith("App.Activity/local/749699179000000")


def test_without_history_db(tmp_path):
    prefix = "filesystem1/private/var/mobile/Library/Biome/streams/restricted/App.Activity/local/"
    archive = tmp_path / "capture.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "1", _segment(_record("T", "https://t.test/")))
    mod = dict(load_artifacts("ios")[0])["safari_page_activity"]
    with zipfile.ZipFile(archive) as z:
        rows, error = run_artifact("safari_page_activity", mod, str(archive), FfsAdapter.detect(z),
                                   str(tmp_path / "case"), zip_obj=z)
    assert not error and [r["history_match"] for r in rows] == ["History.db not available"]
