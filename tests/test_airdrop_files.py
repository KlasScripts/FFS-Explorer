import os
from datetime import datetime, timezone

import pytest

from artifact_runner import load_artifacts
from timeline import to_unix_seconds


def _mod():
    return dict(load_artifacts("ios")[0])["airdrop_files"]


class _Adapter:
    def ui_path_from_physical(self, physical):
        marker = "filesystem1/private/var/"
        return physical.split(marker, 1)[-1] if marker in physical else physical


def test_airdrop_share_requires_the_airdrop_type_and_an_asset_uuid():
    mod = _mod()
    uuid = "FA6707BA-893B-4770-88C9-205D95E2A62D"
    asset = b"\x0a\x24" + uuid.encode()
    assert mod._share_uuid("Photos.Share", asset + b"\x18\x05") == uuid
    assert mod._share_uuid("Photos.Share", asset + b"\x18\x01") is None
    assert mod._share_uuid("Photos.Share", b"\x18\x05") is None


def test_type_5_share_points_at_biome_activity_and_legacy_does_not():
    mod = _mod()
    modern = mod._share_message("Photos.Share", "IMG_7863.JPG")
    legacy = mod._share_message("_DKEvent.Photos.Share.Airdrop", "IMG_0124.PNG")
    assert "Photos — Biome Activity" in modern
    assert "not a second event" in modern
    assert legacy == "AirDrop share recorded for IMG_0124.PNG"
    assert "Biome Activity" not in legacy


def test_kind_keeps_discoverability_apart_from_files_and_transfers():
    mod = _mod()
    assert mod._observation_kind("Photos", "Photos import attributed to sharingd") == "File"
    assert mod._observation_kind("OutgoingTemp", "Prepared send copy") == "File"
    assert mod._observation_kind("Biome", "AirDrop share recorded") == "Share record"
    assert mod._observation_kind("Unified Log", "Discoverability changed") == "Discoverability"
    assert mod._observation_kind("Unified Log", "Scan started") == "Discoverability"
    assert mod._observation_kind("Unified Log", "Upload finished") == "Transfer"
    assert mod._observation_kind("Unified Log", "Send ended") == "Transfer"
    assert mod._observation_kind("Unified Log", "Sharing daemon state snapshot") == "Context"


def test_outgoing_temp_lists_a_file_and_skips_the_empty_hickman_folder():
    mod = _mod()
    # Joshua Hickman iOS 17.3: PhotoData/OutgoingTemp is an empty directory.
    empty = ["filesystem1/private/var/mobile/Media/PhotoData/OutgoingTemp/"]
    assert mod._outgoing_temp_rows(empty, _Adapter()) == []
    names = [
        "filesystem1/private/var/mobile/Media/PhotoData/OutgoingTemp/IMG_7862.JPG",
        "filesystem1/private/var/mobile/Media/PhotoData/OutgoingTemp/IMG_7862 [capture 1 of 2].JPG",
        "filesystem1/private/var/mobile/Media/DCIM/100APPLE/IMG_0126.JPG",
    ]
    rows = mod._outgoing_temp_rows(names, _Adapter())
    assert [row["library_filename"] for row in rows] == ["IMG_7862.JPG"]
    assert rows[0]["source"] == "OutgoingTemp"
    assert rows[0]["timestamp"] is None
    assert "not a record that it was delivered" in rows[0]["message"]
    assert rows[0]["media_path"].endswith("PhotoData/OutgoingTemp/IMG_7862.JPG")


_JOSH_PHOTOS = os.path.expanduser(
    "~/script/case_data/IOS17JoshHickman/artifact_parser_files/AirDrop__File_Evidence/Photos.sqlite"
)


@pytest.mark.skipif(not os.path.isfile(_JOSH_PHOTOS), reason="Josh Hickman Photos.sqlite not available")
def test_josh_hickman_sharingd_import_is_the_one_received_picture():
    """Other Events, 2024-01-23 09:34 EST: one picture received via AirDrop."""
    assets = _mod()._assets(_JOSH_PHOTOS)
    sharingd = {uuid: asset for uuid, asset in assets.items() if asset[4] == "com.apple.sharingd"}
    assert list(sharingd) == ["9825A75A-9635-4BD8-9BB2-8CAB09ABDFF7"]
    directory, filename, added, original, importer = sharingd["9825A75A-9635-4BD8-9BB2-8CAB09ABDFF7"]
    assert (directory, filename, original, importer) == (
        "DCIM/100APPLE", "IMG_0126.JPG", "IMG_2577.JPG", "com.apple.sharingd",
    )
    stamp = datetime.fromtimestamp(to_unix_seconds(added, "cocoa_s"), timezone.utc)
    assert stamp.strftime("%Y-%m-%d %H:%M:%S") == "2024-01-23 14:34:10"
    screenshot = assets["DC5D9E94-A2AF-4B10-B73D-7057D6800249"]
    assert screenshot[1] == "IMG_0124.PNG"
    assert screenshot[4] == "com.apple.springboard"
