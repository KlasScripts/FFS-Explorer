import blackboxprotobuf

import segb_records
from artifact_runner import load_artifacts
from segb_schemas import get_schema


def _share(mod, data):
    """The asset UUID AirDrop's Photos.Share recipe gives for one record, or None."""
    decl = mod._SHARES[0]
    fields, _ = blackboxprotobuf.decode_message(data, get_schema(decl["biome_stream"])["typedef"])
    row = {col: segb_records._field(fields, path) for col, path in decl["biome_columns"].items()}
    if any(row.get(c) != v for c, v in decl["biome_where"].items()):
        return None
    return mod._uuid(row["_uuid"])


def test_airdrop_share_requires_the_airdrop_type_and_an_asset_uuid():
    mod = dict(load_artifacts("ios")[0])["airdrop_files"]
    uuid = "FA6707BA-893B-4770-88C9-205D95E2A62D"
    asset = b"\x0a\x24" + uuid.encode()
    assert _share(mod, asset + b"\x18\x05") == uuid
    assert _share(mod, asset + b"\x18\x01") is None
    assert _share(mod, b"\x18\x05") is None


def test_legacy_share_reads_the_identifier_from_the_metadata_list():
    fields = {"7": [{"1": b"_DKPhotosMetadataKey.other", "2": {"3": b"x"}},
                    {"1": b"_DKPhotosMetadataKey.identifier",
                     "2": {"3": b"fa6707ba-893b-4770-88c9-205d95e2a62d"}}]}
    mod = dict(load_artifacts("ios")[0])["airdrop_files"]
    path = mod._SHARES[1]["biome_columns"]["_uuid"]
    assert mod._uuid(segb_records._field(fields, path)) == "FA6707BA-893B-4770-88C9-205D95E2A62D"
