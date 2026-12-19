"""B-106 (2026-12-19): reports located by app_bundle_id.

- A deleted-records report takes its main report's app_bundle_id
  (Instagram's and Life360's deleted reports never ran without it).
- One bundle id can name an app's program container and its data container
  in the GUID map; the data container that is in the archive is used,
  whatever the map's order (the Josh Hickman iOS 17 image: Instagram's
  program GUID came first and the report found nothing).

Checked on that image: Instagram 42 live messages (as before), its deleted
report 1 message, "Here is your bad message. Trash it.", 17:20:27 UTC,
which Josh Hickman's notes say was sent 13:20 US Eastern on 2024-04-22 and
unsent at 13:25; Life360's deleted report the same 35 rows as before.
"""
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "app"), ROOT]

import artifact_runner  # noqa: E402

PROGRAM, DATA = "58AB835F-73D6-4A71-83B5-EEEB624C0FEB", "85267F43-3214-45F3-A528-8DBC1AB49FE8"


class _Adapter:
    def user_candidates(self, ui_path):
        return ["filesystem1/private/var/" + ui_path]


def test_the_data_container_in_the_archive_is_used_whatever_the_order():
    names = {f"filesystem1/private/var/mobile/Containers/Data/Application/{DATA}/"
             ".com.apple.mobile_container_manager.metadata.plist"}
    for order in ([PROGRAM, DATA], [DATA, PROGRAM]):
        guids = {g: "com.burbn.instagram" for g in order}
        base = artifact_runner._resolve_app_bundle_base("com.burbn.instagram", guids, _Adapter(), names)
        assert base == f"mobile/Containers/Data/Application/{DATA}"
    # nothing to check against: the first, as before
    guids = {PROGRAM: "com.burbn.instagram", DATA: "com.burbn.instagram"}
    assert artifact_runner._resolve_app_bundle_base("com.burbn.instagram", guids).endswith(PROGRAM)
    assert artifact_runner._resolve_app_bundle_base("other", guids) is None


def test_a_deleted_report_takes_the_bundle_id_of_its_main_report():
    main = SimpleNamespace(app_bundle_id="com.burbn.instagram", files={"direct_db": "x/*.db"},
                           optional_files={}, name="Instagram Direct Messages")
    deleted = SimpleNamespace(deleted_of="instagram",
                              recovered_records=[{"file_key": "direct_db", "table": "messages"}])
    assert artifact_runner._take_from_main_report(deleted, main) is None
    assert deleted.app_bundle_id == "com.burbn.instagram"
    assert deleted.files == {"direct_db": "x/*.db"}
