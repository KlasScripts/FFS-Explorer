"""Share Sheet — Feedback Biome report: fields, attachments, Photos join."""
import plistlib
import sqlite3
import struct
import sys
import zipfile
import zlib
from contextlib import closing
from pathlib import Path

import blackboxprotobuf

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "app"), str(ROOT)]

from adapters.ffs import FfsAdapter  # noqa: E402
from artifact_runner import load_artifacts, run_artifact  # noqa: E402
from segb_schemas import SHARE_SHEET_FEEDBACK, get_schema  # noqa: E402


def _segment(payload):
    body = struct.pack("<Ii", zlib.crc32(payload), 0) + payload
    end = len(body)
    body += bytes(-end % 4)
    return (
        struct.pack("<4sid16s", b"SEGB", 1, 817937637.0, bytes(16))
        + body
        + struct.pack("<2id", end, 1, 817940709.136776)
    )


def _payload(*, photo_id="FA6707BA-893B-4770-88C9-205D95E2A62D"):
    atts = plistlib.dumps([
        {"UTI": "public.jpeg", "photoLocalIdentifier": photo_id},
        {"UTI": "public.url", "contentURL": {"NS.relative": "https://example.com/x"}},
    ], fmt=plistlib.FMT_BINARY)
    # Encode with bytes fields; the report's schema uses str and still decodes.
    encode_typedef = {
        key: ({"type": "bytes", "name": ""} if schema["type"] == "str" else schema)
        for key, schema in get_schema(SHARE_SHEET_FEEDBACK)["typedef"].items()
    }
    message = {
        "15": b"com.apple.mobileslideshow",
        "2": b"com.apple.UIKit.activity.CopyToPasteboard",
        "16": b"com.apple.UIKit.activity.CopyToPasteboard",
        "11": b"com.apple.UIKit.activity.CopyToPasteboard,com.apple.UIKit.activity.SaveImage",
        "20": 2,
        "21": (1 << 64) - 1,   # signed -1 as a 64-bit varint
        "17": 3.5,
        "3": b"abc123def456",
        "4": atts,
    }
    return bytes(blackboxprotobuf.encode_message(message, encode_typedef))


def test_sharesheet_feedback_report_shows_session_and_attachments(tmp_path):
    uuid = "FA6707BA-893B-4770-88C9-205D95E2A62D"
    photos = tmp_path / "Photos.sqlite"
    with closing(sqlite3.connect(photos)) as db, db:
        db.execute("CREATE TABLE ZASSET (ZUUID TEXT, ZFILENAME TEXT)")
        db.execute("INSERT INTO ZASSET VALUES (?, 'IMG_0008.JPG')", (uuid,))

    prefix = ("filesystem2/mobile/Library/Biome/streams/restricted/"
              "ShareSheet.Feedback/local/")
    archive = tmp_path / "capture.zip"
    mod = dict(load_artifacts("ios")[0])["biome_sharesheet_feedback"]
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "123", _segment(_payload(photo_id=uuid)))
        z.writestr(prefix + "tombstone/456", _segment(_payload(photo_id=uuid)))
        z.write(photos, "filesystem2/mobile/Media/PhotoData/Photos.sqlite")
    with zipfile.ZipFile(archive) as z:
        adapter = FfsAdapter.detect(z)
        rows, error = run_artifact(
            "biome_sharesheet_feedback", mod, str(archive), adapter,
            str(tmp_path / "case"), zip_obj=z)

    assert not error
    assert len(rows) == 1
    row = rows[0]
    assert row["source_bundle_id"] == "com.apple.mobileslideshow"
    assert row["target_bundle_id"] == "com.apple.UIKit.activity.CopyToPasteboard"
    assert row["transport_bundle_id"] == row["target_bundle_id"]
    assert "SaveImage" in (row["supported_bundle_ids"] or "")
    assert row["engagement_type"] == "EngagementWithNonSuggestion"
    assert row["engagement_type_raw"] == 2
    assert row["index_selected"] == -1
    assert row["visible_suggestions"] == 3.5
    assert row["extension_context_uuid"] == "abc123def456"
    assert row["attachment_count"] == 2
    assert "public.jpeg" in (row["attachment_utis"] or "")
    assert "https://example.com/x" in (row["attachment_urls"] or "")
    assert uuid in (row["attachment_photo_ids"] or "")
    assert row["matched_filenames"] == "IMG_0008.JPG"
    assert row["source_path"].endswith("ShareSheet.Feedback/local/123")
    assert row["offset"] == 32


def test_sharesheet_schema_is_registered_for_the_segb_viewer():
    schema = get_schema(SHARE_SHEET_FEEDBACK)
    assert schema["labels"]["15"] == "Source Bundle ID"
    assert schema["labels"]["20"] == "Engagement Type"
    assert "4" in schema["typedef"]
