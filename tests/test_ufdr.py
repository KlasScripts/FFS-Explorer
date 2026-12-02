from zipfile import ZipFile

import pytest

from ufdr import read_report


def test_report_links_by_guid_and_preserves_unresolved_references(tmp_path):
    path = tmp_path / "example.ufdr"
    xml = rb'''<project xmlns="urn:report" name="Example">
      <taggedFiles>
        <file id="AAAA" name="photo" path="/root/private/var/photo" size="3">
          <metadata section="File"><item name="Local Path">files\Image\photo</item></metadata>
        </file>
        <file id="bbbb" name="unsafe">
          <metadata section="File"><item name="Local Path">files\..\settings.json</item></metadata>
        </file>
      </taggedFiles>
      <entityBookmarks>
        <entityBookmark id="one"><field name="BookmarkId"><value>1</value></field>
          <field name="EntityGuid"><value>aaaa</value></field>
          <multiField name="Tags"><value>Important</value><value>Review</value></multiField>
        </entityBookmark>
        <entityBookmark id="two"><field name="BookmarkId"><value>1</value></field>
          <field name="EntityGuid"><value>missing</value></field>
        </entityBookmark>
      </entityBookmarks>
      <decodedData><modelType type="Note"><model id="m1"/></modelType></decodedData>
    </project>'''
    with ZipFile(path, "w") as archive:
        archive.writestr("report.xml", xml)
        archive.writestr("files/Image/photo", b"abc")
        archive.writestr("DbData/database.db", b"PGDMP" + bytes(30))
        archive.writestr("DbData/database.json", '{"DatabaseVersion":"10.6"}')

    report = read_report(path)
    photo, unsafe = report["files"]
    one, two = report["bookmarks"]
    assert photo["archive_size"] == 3
    assert unsafe["archive_member"] is None
    assert one["archive_member"] == "files/Image/photo"
    assert one["source_path"] == "/root/private/var/photo"
    assert one["fields"]["Tags"] == ["Important", "Review"]
    assert two["archive_member"] is None
    assert report["sections"][0]["children"][0]["children"][0]["attributes"]["id"] == "m1"
    assert report["database"]["format"] == "postgresql-custom"
    assert report["database"]["metadata"]["DatabaseVersion"] == "10.6"


def test_rejects_xml_document_type(tmp_path):
    path = tmp_path / "bad.ufdr"
    with ZipFile(path, "w") as archive:
        archive.writestr("report.xml", '<!DOCTYPE project [<!ENTITY x "value">]><project>&x;</project>')
    with pytest.raises(ValueError, match="document type"):
        read_report(path)


def test_streamed_bookmark_export_preserves_order_and_marks_missing_media(tmp_path):
    import json

    from openpyxl import load_workbook
    from ufdr_bookmarks import export_bookmarks

    report = tmp_path / "sample.ufdr"
    session = tmp_path / "sample.pasx"
    output = tmp_path / "bookmarks.xlsx"
    xml = rb'''<project xmlns="urn:report"><taggedFiles>
      <file id="one" name="=1+1" path="/root/photo">
        <metadata section="File">
          <item name="Local Path">files\Image\photo</item>
          <item name="SHA256">abc</item>
        </metadata>
      </file>
      <file id="two" name="file only"/>
      <file id="duplicate"/><file id="DUPLICATE"/>
      <file id="unrequested" name="unrequested"/>
    </taggedFiles></project>'''
    with ZipFile(report, "w") as archive:
        archive.writestr("report.xml", xml)
        archive.writestr("files/Image/photo", b"photo")
    with ZipFile(session, "w") as archive:
        archive.writestr("TagInstances.json", json.dumps({
            "TagInstances": [
                {"ItemId": "TWO"}, {"ItemId": "missing"}, {"ItemId": "ONE"},
                {"ItemId": "duplicate"},
            ],
        }))
    assert export_bookmarks(report, session, output, verify_unique=True) == (5, 4)
    workbook = load_workbook(output, read_only=True)
    try:
        header, *rows = workbook.active.iter_rows()
        assert header[0].value == "Status"
        assert [row[0].value for row in rows] == [
            "File record only", "File GUID absent from report", "Media packaged",
            "Ambiguous file GUID",
        ]
        assert (rows[2][7].value, rows[2][7].data_type) == ("=1+1", "s")
        assert rows[2][10].value == "files/Image/photo"
        assert rows[2][12].value == "abc"
    finally:
        workbook.close()

    with ZipFile(session, "w") as archive:
        archive.writestr("TagInstances.json", '{"TagInstances":[{"ItemId":"one"}]}')
    assert export_bookmarks(report, session, tmp_path / "fast.xlsx") == (1, 1)


@pytest.mark.parametrize(("xml", "used_xml", "name"), [
    ('<project><file id="target" name="real"></file></project>', False, "real"),
    ('<project><!-- <file id="target" name="fake"></file> -->'
     '<file id="target" name="real"></file></project>', False, "real"),
    ('<project><file name="real" id="target"></file></project>', False, "real"),
    ('<project><file id="tar&#103;et" name="real"></file></project>', True, "real"),
])
def test_quick_search_falls_back_to_xml(tmp_path, xml, used_xml, name):
    from xml.etree import ElementTree as ET

    from ufdr_bookmarks import export_bookmarks

    report, session, output = [tmp_path / f"sample.{ext}" for ext in ("ufdr", "pasx", "xlsx")]
    with ZipFile(report, "w") as archive:
        archive.writestr("report.xml", xml)
        archive.writestr("other.xml", '<file id="target" name="wrong"></file>')
    with ZipFile(session, "w") as archive:
        archive.writestr("TagInstances.json", '{"TagInstances":[{"ItemId":"target"}]}')
    details = {}
    export_bookmarks(report, session, output, scan_report=details)
    assert details["xml_used"] == used_xml
    assert bool(details["fallback"]) == used_xml
    assert details["resolved"] == 1
    with ZipFile(output) as archive:
        tree = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    assert tree.findtext(".//{*}c[@r='H2']/{*}is/{*}t") == name
