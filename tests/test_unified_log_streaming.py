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

    def decode(binary, folder, workers, rule):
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


def test_multiple_rule_labels_are_stored_on_one_row():
    with sqlite3.connect(":memory:") as db:
        extract_airdrop(iter([{"message": "AirDrop ID", "labels": ["First", "Second"], "stages": ["completed"]}]),
                        db, "capture", prefiltered=True)
        assert db.execute("SELECT labels, stages FROM unified_log_airdrop").fetchall() == [
            ('["First", "Second"]', '["completed"]'),
        ]


def test_parent_scan_retains_airdrop_rows_for_read_only_child(tmp_path, monkeypatch):
    helper = tmp_path / "decoder"
    helper.write_bytes(b"fixture")
    monkeypatch.setattr(unified_log_case, "_helper", lambda: helper)
    trace = "data/db/diagnostics/Persist/example.tracev3"

    class Adapter:
        def ui_path_from_physical(self, path):
            return path

    scans = []
    inbound = 'Received ASK request\n    SenderComputerName = Sample Mac;\n    SenderID = f0d17cdfe123;'

    def decode(binary, folder, workers, rule, index_path):
        scans.append(rule)
        index_path.write_text('{"Persist/example.tracev3": [10, 20]}')
        yield {"message": "ordinary selected event", "evidence": "Persist/example.tracev3"}
        yield {
            "message": "AirDrop ID",
            "evidence": "Persist/example.tracev3",
            "labels": ["AirDrop identifier"],
        }
        yield {"message": inbound, "evidence": "Persist/example.tracev3",
               "process": "/usr/libexec/sharingd", "subsystem": "com.apple.sharing",
               "category": "AirDrop"}
        yield {"message": launch, "evidence": "Persist/example.tracev3", "process": "SpringBoard",
               "subsystem": "com.apple.SpringBoard", "category": "Workspace",
               "labels": ["App launches: Received trusted open application request"]}

    launch = 'Received trusted open application request for "com.apple.mobileslideshow" from <FBProcess>.'
    monkeypatch.setattr(unified_log_case, "iter_logarchive", decode)
    paths = {
        "_adapter": Adapter(), "_case_dir": tmp_path, "_zip_names": [trace],
        "_open_zip_entry": lambda _: io.BytesIO(b"fixture"),
    }
    with pytest.raises(RuntimeError, match="Run Unified Logs"):
        unified_log_case.report_rows(paths, "airdrop")
    parent = unified_log_case.report_rows(paths, "shared")
    child = unified_log_case.report_rows(paths, "airdrop")
    assert scans == ["shared"]
    capture = unified_log_case._shared_capture(unified_log_case.sha256(helper.read_bytes()).hexdigest(),
                                               "data/db")
    assert unified_log_case._excluded_traces(tmp_path, capture, 21, 30) == ["Persist/example.tracev3"]
    assert unified_log_case._excluded_traces(tmp_path, capture, 20, 30) == []
    assert [row["message"] for row in parent] == ["ordinary selected event", "AirDrop ID", inbound, launch]
    launches = unified_log_case.report_rows(paths, "app_launches")
    assert [(row["observation"], row["app_bundle"]) for row in launches] == [
        ("SpringBoard received an app open request", "com.apple.mobileslideshow"),
    ]
    assert unified_log_case.report_rows(paths, "link_opens") == []
    assert [(row["raw_message"], row["source_path"], row["rule_labels"]) for row in child] == [
        ("AirDrop ID", trace, "AirDrop identifier"),
        (inbound, trace, "Peer details recorded"),
    ]
    assert child[1]["peer_device_name"] == "Sample Mac"
    assert child[1]["peer_airdrop_id"] == "f0d17cdfe123"
    assert "Sender device name: Sample Mac" in child[1]["message"]

@pytest.mark.parametrize("rule", ["airdrop", "app_launches", "link_opens", "shared"])
def test_no_capture_says_so_instead_of_run_selected_records_first(tmp_path, rule):
    paths = {"_adapter": None, "_case_dir": tmp_path,
             "_zip_names": ["data/mobile/Library/Biome/streams/restricted/App.InFocus/local/1"],
             "_open_zip_entry": lambda _: io.BytesIO()}
    with pytest.raises(ValueError, match="No Unified Log capture in this extraction"):
        unified_log_case.report_rows(paths, rule)


def test_airdrop_interprets_only_scoped_milestones():
    from airdrop_log_summary import summarize_airdrop

    process = "/usr/libexec/sharingd"

    def summarize(message, category="AirDrop", subsystem="com.apple.sharing"):
        return summarize_airdrop(process, subsystem, category, message, [])

    assert summarize("Discoverable mode changed from Contacts Only to Everyone, posting notification") == (
        "AirDrop discoverability changed to Everyone", "Discoverability changed",
    )
    assert summarize("Everyone mode expired - setting to Off", category="Daemon") == (
        "AirDrop Everyone mode expired. New setting: Receiving Off", "Everyone mode expired",
    )
    assert summarize("AirDrop server transaction end (0)")[1] == "Server transaction completed"
    assert summarize("AirDrop server transaction end (1)")[1] == "Server transaction ended"
    assert summarize("AirDrop server transaction end (0)\0failure") is None
    assert summarize("Transfer with id 123 changed") is None
    assert summarize("Sending UPLOAD request 123", subsystem="com.example.unrelated") is None


def test_airdrop_scanning_mode_preserves_recorded_value():
    from airdrop_log_summary import summarize_airdrop

    def summarize(message, category="AirDrop"):
        return summarize_airdrop("/usr/libexec/sharingd", "com.apple.sharing", category, message, [])

    assert summarize("Scanning mode: Continuous") == ("AirDrop scanning mode: Continuous", "Scanning mode")
    assert summarize("Scanning mode changed to 2") == ("AirDrop scanning mode: 2", "Scanning mode")
    assert summarize("Scanning mode is <private>") == ("AirDrop scanning mode unavailable in log", "Scanning mode")
    assert summarize("Scanning modeSomething") is None
    assert summarize("Scanning mode: Continuous", category="Other") is None


def test_peer_extraction_scopes_device_name_to_transfer_and_role():
    from airdrop_log_summary import airdrop_peer

    outbound = (
        'startSending, validated airdrop items. properties: {\n'
        '    ReceiverComputerName = "Sample iPhone";\n'
        '    ReceiverID = 0122aab707f0;\n}'
    )
    inbound = (
        'New incoming transfer X with items: {\n'
        '    SenderComputerName = Sample Mac;\n'
        '    SenderID = f0d17cdfe123;\n}'
    )

    def peer(text, category="AirDrop"):
        return airdrop_peer("/usr/libexec/sharingd", "com.apple.sharing", category, text)

    assert peer(outbound) == {
        "peer_role": "Receiver", "peer_device_name": "Sample iPhone", "peer_airdrop_id": "0122aab707f0",
    }
    assert peer(inbound)["peer_device_name"] == "Sample Mac"
    assert peer(inbound)["peer_role"] == "Sender"
    assert peer(outbound, "Other") == {}
    assert peer(inbound.replace("Sample Mac", "<private>")) == {}
    assert peer(inbound.replace("New incoming transfer X with items:", "Discovered device:")) == {}
    assert peer(inbound.replace("SenderID", "ReceiverID"))["peer_airdrop_id"] is None
    assert peer(outbound.replace("validated", "did NOT validate")) == {}



def test_two_searches_publish_one_complete_staged_capture(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ready = Barrier(2)

    def stage(source, entries, opener, folder, cancelled):
        ready.wait(timeout=3)
        (folder / "trace").write_text("complete")
        return True

    monkeypatch.setattr(unified_log_case, "_stage_capture", stage)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(unified_log_case._kept_capture, tmp_path, "capture", None,
                            None, lambda: False) for _ in range(2)]
        first, second = [job.result(timeout=5) for job in jobs]

    assert first == second
    assert (first / "trace").read_text() == "complete"
    assert list(first.parent.iterdir()) == [first]


def test_ios18_airdrop_outcomes_are_worded_with_their_cautions():
    """iOS 18.4 AirDrop lines (lab iPhone 12, 2026-12-08, checked against the
    owner's test sheet, 2026-12-19)."""
    import sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app"))
    from airdrop_log_summary import summarize_airdrop, row_kind
    sd = "/usr/libexec/sharingd"

    def say(message, process=sd, subsystem="com.apple.sharing", category="Metrics"):
        return summarize_airdrop(process, subsystem, category, message, [])

    done = say("MetricEvent 'com.apple.sharing.airdrop.send-finish' : { \"result\" : 0, \"failureSubType\" : "
               "\"none\", \"size\" : 4195808, \"transport\" : \"awdl\", \"type\" : \"airdrop\", }")
    assert done == ("Outgoing AirDrop completed · 4,195,808 bytes · transport awdl · type airdrop", "Send completed")
    refused = say("MetricEvent 'com.apple.sharing.airdrop.send-finish' : { \"failureSubType\" : "
                  "\"receiverDeclined\", \"result\" : 2, \"size\" : 0, \"type\" : \"airdrop\", }")
    assert "receiver declined or did not answer" in refused[0] and refused[1] == "Send not accepted"
    received = say("MetricEvent 'com.apple.sharing.AirDrop.TransferResult' : { \"legacy\" : false, \"sender\" : 0, "
                   "\"discoverabilityLevel\" : 2, \"totalBytesBucket\" : \"5M\", \"success\" : true, "
                   "\"fromShareSheet\" : 1, \"bundleID\" : \"\", }")
    assert received == ("Incoming AirDrop completed (transfer result) · size bucket 5M · this device's AirDrop "
                        "mode: Everyone", "Receive completed")
    assert "fromShareSheet" not in received[0]
    declined = say("User declined AirDrop", "/Applications/AirDropUI.app/AirDropUI",
                   "com.apple.sharing.airdropUI", "AirDropUIView")
    assert declined == ("Incoming AirDrop declined on this device (Decline tapped)", "Declined on this device")
    skipped = say("Receive StateMachine PostAccept SKIPPED. {preResults.response: <private>}", category="AirDrop.1")
    assert skipped[1] == "Not accepted" and "declined" not in skipped[0].split(".")[0]
    assert say("SDAirDropReceiveService.transfers ADD {id: <private>}", category="AirDropNW")[1] == "Incoming request"
    assert row_kind("Send completed") == row_kind("Declined on this device") == "Transfer"
    assert row_kind("Scan started") == row_kind("Discoverability changed") == row_kind(None) == "Background"
