import sqlite3
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from uuid import UUID
from zipfile import ZipFile

from PIL import Image

from adapters.ffs import FfsAdapter
from artifact_runner import load_artifacts, run_artifact


def test_intent_images_link_exact_proxy_without_inferring_transfer(tmp_path):
    source = tmp_path / "interactionC.db"
    url = "intents-remote-image-proxy:?proxyIdentifier=Avatar%2Epng"
    with closing(sqlite3.connect(source)) as db, db:
        db.execute("CREATE TABLE ZCONTACTS (Z_PK INTEGER, ZDISPLAYIMAGEURL TEXT, ZDISPLAYNAME TEXT)")
        db.execute("INSERT INTO ZCONTACTS VALUES (1, ?, 'Example')", (url,))
        db.execute("CREATE TABLE ZINTERACTIONS (Z_PK INTEGER, ZCONTENTURL TEXT, ZBUNDLEID TEXT, ZDIRECTION INTEGER)")
        db.execute("INSERT INTO ZINTERACTIONS VALUES (2, ?, 'lab.example', 1)", (url,))
        db.execute("INSERT INTO ZINTERACTIONS VALUES (3, ?, 'lookalike', 0)", (url + '.bak',))
    png = BytesIO()
    Image.new("RGB", (150, 150), "red").save(png, format="PNG")
    content_name = UUID(hex=sha256(png.getvalue()).hexdigest()[:32])
    wrong_name = UUID(int=0)
    archive = tmp_path / "image.zip"
    with ZipFile(archive, "w") as z:
        z.write(source, "filesystem2/mobile/Library/CoreDuet/People/interactionC.db")
        z.writestr("filesystem2/mobile/Library/Intents/Images/avatar.png", png.getvalue())
        z.writestr("filesystem2/mobile/Library/Intents/Images/unlinked.png", png.getvalue())
        for cache_key in (content_name, wrong_name):
            z.writestr(f"filesystem2/mobile/Library/Intents/Images/{cache_key}.png", png.getvalue())
    mod = dict(load_artifacts("ios")[0])["intent_images"]
    with ZipFile(archive) as z:
        rows, error = run_artifact("intent_images", mod, str(archive), FfsAdapter.detect(z),
                                   str(tmp_path / "case"), zip_obj=z)
    assert not error
    contact, interaction = [row for row in rows if row.get("source_row_id")]
    by_file = {row["image_path"].rsplit("/", 1)[-1]: row for row in rows}
    unlinked = by_file["unlinked.png"]
    assert contact["reference_kind"] == "Contact display image"
    assert contact["interaction_direction"] is None
    assert interaction["bundle_id"] == "lab.example"
    assert interaction["interaction_direction"] == "Outgoing interaction"
    assert interaction["source_row_id"] == 2
    assert (unlinked["width"], unlinked["height"]) == (150, 150)
    assert "source_row_id" not in unlinked
    assert unlinked["filename_sha256_prefix_match"] is None
    assert by_file[f"{content_name}.png"]["filename_sha256_prefix_match"] is True
    assert by_file[f"{wrong_name}.png"]["filename_sha256_prefix_match"] is False
