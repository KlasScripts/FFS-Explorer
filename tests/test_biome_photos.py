import io
import sqlite3
import struct
import zipfile
import zlib
from contextlib import closing

from adapters.ffs import FfsAdapter
from artifact_runner import load_artifacts, run_artifact
from ccl_segb.ccl_segb import read_segb_stream
from ccl_segb.ccl_segb_common import EntryState


def _segment(payload, *, repeated=False):
    body = struct.pack("<Ii", zlib.crc32(payload), 0) + payload
    end = len(body)
    body += bytes(-end % 4)
    trailers = [(end, 1, 817940709.136776)]
    if repeated:
        trailers += [(0, 0, 0), (end, 3, 817940710.0), (end + 1, 1, 817940711.0)]
    return (
        struct.pack("<4sid16s", b"SEGB", len(trailers), 817937637.0, bytes(16))
        + body
        + b"".join(struct.pack("<2id", *row) for row in trailers)
    )


def test_segb2_repeated_end_offset_preserves_both_states():
    version, records = read_segb_stream(io.BytesIO(_segment(b"x", repeated=True)))
    written, deleted = records
    assert version == "v2"
    assert (written.state, deleted.state) == (EntryState.Written, EntryState.Deleted)
    assert written.data == deleted.data == b"x"
    assert written.data_start_offset == deleted.data_start_offset == 32
    assert written.timestamp1 != deleted.timestamp1
    assert written.crc_passed and deleted.crc_passed


def test_biome_photos_archive_report_with_optional_library(tmp_path):
    uuid = "FA6707BA-893B-4770-88C9-205D95E2A62D"
    payload = b"\x0a\x24" + uuid.encode() + b"\x18\x03"
    source = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE ZASSET (ZUUID TEXT, ZFILENAME TEXT, ZTRASHEDSTATE INT, ZTRASHEDDATE REAL)")
        db.execute("INSERT INTO ZASSET VALUES (?, 'IMG_0008.JPG', 1, 817940709.158913)", (uuid,))
    prefix = "filesystem2/mobile/Library/Biome/streams/restricted/Photos.Engagement/local/"
    share = "filesystem2/private/var/db/biome/streams/restricted/Photos.Share/local/789"
    archive = tmp_path / "capture.zip"
    mod = dict(load_artifacts("ios")[0])["biome_photos"]
    for with_db in (False, True):
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(prefix + "123", _segment(payload, repeated=True))
            z.writestr(prefix + "tombstone/456", _segment(payload))
            z.writestr(prefix + "not-a-segment", b"text")
            z.writestr(share, _segment(b"\x12\x09shareMenu\x18\x01"))
            if with_db:
                z.write(source, "filesystem2/mobile/Media/PhotoData/Photos.sqlite")
        with zipfile.ZipFile(archive) as z:
            adapter = FfsAdapter.detect(z)
            rows, error = run_artifact("biome_photos", mod, str(archive), adapter,
                                       str(tmp_path / str(with_db)), zip_obj=z)
        assert not error
        by_stream = {row["stream"]: row for row in rows}
        assert len(rows) == 2
        row = by_stream["Photos.Engagement"]
        assert row["asset_identifier"] == uuid
        assert (row["type_code"], row["type_label"], row["offset"]) == (3, "High", 32)
        assert row["source_path"] == prefix.removeprefix("filesystem2/") + "123"
        assert row["library_state"] == ("Trashed" if with_db else None)
        assert row["filename"] == ("IMG_0008.JPG" if with_db else None)
        shared = by_stream["Photos.Share"]
        assert (shared["subset"], shared["type_label"], shared["archive_entry"]) == (
            "shareMenu", "Extension", share,
        )
        assert shared["library_state"] is None
