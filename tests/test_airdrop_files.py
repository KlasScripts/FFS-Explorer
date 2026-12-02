from artifact_runner import load_artifacts


def test_airdrop_share_requires_the_airdrop_type_and_an_asset_uuid():
    mod = dict(load_artifacts("ios")[0])["airdrop_files"]
    uuid = "FA6707BA-893B-4770-88C9-205D95E2A62D"
    asset = b"\x0a\x24" + uuid.encode()
    assert mod._share_uuid("Photos.Share", asset + b"\x18\x05") == uuid
    assert mod._share_uuid("Photos.Share", asset + b"\x18\x01") is None
    assert mod._share_uuid("Photos.Share", b"\x18\x05") is None
