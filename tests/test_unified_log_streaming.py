import io
import sqlite3
import tarfile
import zipfile

import pytest

import unified_log_case
from unified_log_case import _stage_sysdiagnose
from unified_log_events import extract_airdrop
from zip_cd_cache import _extract_cd_payload
from zip_entry import ZipEntry


@pytest.mark.parametrize("method", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
def test_sysdiagnose_is_staged_from_zip_stream(tmp_path, method):
    trace = b"synthetic trace contents"
    archive_bytes = io.BytesIO()
    with tarfile.open(fileobj=archive_bytes, mode="w:gz") as archive:
        for name in ("capture.logarchive/Persist/example.tracev3",
                     "capture.logarchive/Persist/../../unsafe.tracev3"):
            member = tarfile.TarInfo(name)
            member.size = len(trace)
            archive.addfile(member, io.BytesIO(trace))
    path = tmp_path / "evidence.zip"
    member_name = "sysdiagnose_test.tar.gz"
    with zipfile.ZipFile(path, "w", compression=method) as archive:
        archive.writestr(member_name, archive_bytes.getvalue())
    with zipfile.ZipFile(io.BytesIO(_extract_cd_payload(str(path)))) as directory:
        entry = ZipEntry(str(path), member_name, directory.getinfo(member_name))

    class BoundedReads:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size):
            assert 0 < size <= 1024 * 1024
            return self.stream.read(size)

    output = tmp_path / "staged"
    with entry.open() as member:
        assert _stage_sysdiagnose(BoundedReads(member), output)
    assert (output / "Persist/example.tracev3").read_bytes() == trace
    assert not (tmp_path / "unsafe.tracev3").exists()


def test_airdrop_does_not_match_past_nul_and_keeps_full_message():
    messages = ["aIrDrOp Id\0tail", "prefix\0AirDrop ID", "ſtartSending"]
    with sqlite3.connect(":memory:") as db:
        expected = [message for message in messages if db.execute(
            "SELECT ? LIKE '%AirDrop ID%' OR ? LIKE '%startSending%'", (message, message)
        ).fetchone()[0]]
        count = extract_airdrop(({"message": message} for message in messages), db, "capture")
        actual = [row[0] for row in db.execute("SELECT message FROM unified_log_airdrop")]
    assert count == 1
    assert actual == expected


def test_loose_trace_files_stream_to_decoder(monkeypatch):
    files = {
        "data/db/diagnostics/Persist/example.tracev3": b"synthetic trace",
        "data/db/diagnostics/timesync/boot.timesync": b"synthetic timesync",
    }
    staged = {
        "Persist/example.tracev3": next(iter(files)),
        "timesync/boot.timesync": "data/db/diagnostics/timesync/boot.timesync",
    }

    def decode(binary, folder, workers):
        for relative, original in staged.items():
            assert (folder / relative).read_bytes() == files[original]
        yield {"message": "AirDrop ID", "evidence": "Persist/example.tracev3"}

    monkeypatch.setattr(unified_log_case, "iter_logarchive", decode)
    with sqlite3.connect(":memory:") as db:
        assert unified_log_case._scan(
            db, "decoder", "capture", "data/db", staged,
            lambda name: io.BytesIO(files[name]),
        )
        assert db.execute("SELECT message, evidence FROM unified_log_airdrop").fetchall() == [
            ("AirDrop ID", "Persist/example.tracev3"),
        ]
