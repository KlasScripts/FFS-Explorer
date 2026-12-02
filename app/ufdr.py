"""Read a Cellebrite report package without modifying or restoring evidence."""

import argparse
import json
from pathlib import PurePosixPath
from xml.etree import ElementTree as ET
from zipfile import ZipFile

REPORT_XML = "report.xml"
DATABASE_DUMP = "DbData/database.db"
DATABASE_METADATA = "DbData/database.json"
MAX_XML_BYTES = 128 * 1024 * 1024


class _ReportTreeBuilder(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("UFDR report XML contains a document type declaration")


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def _element(element):
    return {
        "type": _local_name(element.tag),
        "attributes": dict(element.attrib),
        "text": element.text if element.text and element.text.strip() else None,
        "children": [_element(child) for child in element],
    }


def _member_path(value):
    path = value.replace("\\", "/")
    parts = path.split("/")
    if parts[0] != "files" or len(parts) < 2:
        return None
    if any(part in {"", ".", ".."} for part in parts):
        return None
    if PurePosixPath(path).as_posix() != path:
        return None
    return path


def _unique_members(archive):
    members = {}
    for entry in archive.infolist():
        if entry.filename in members:
            members[entry.filename] = None
        else:
            members[entry.filename] = entry
    return members


def _file_row(element, members, *, include_record=True):
    metadata = {}
    for section in element.findall("{*}metadata"):
        for item in section.findall("{*}item"):
            metadata.setdefault((section.get("section"), item.get("name")), []).append(item.text)
    local_paths = metadata.get(("File", "Local Path"), [])
    local_path = local_paths[0] if len(local_paths) == 1 else None
    member = _member_path(local_path) if local_path else None
    entry = members.get(member)
    row = {
        "entity_id": element.get("id"),
        "name": element.get("name"),
        "source_path": element.get("path"),
        "source_extraction": element.get("extractionId"),
        "reported_size": element.get("size"),
        "deleted_state": element.get("deleted"),
        "reported_local_paths": local_paths,
        "archive_member": member if entry and not entry.is_dir() else None,
        "archive_size": entry.file_size if entry and not entry.is_dir() else None,
        "reported_sha256": metadata.get(("File", "SHA256"), []),
        "reported_md5": metadata.get(("File", "MD5"), []),
    }
    if include_record:
        row["record"] = _element(element)
    return row


def _bookmark_row(element, by_entity):
    fields = {}
    for field in element:
        name = field.get("name")
        if name is not None:
            fields.setdefault(name, []).extend(v.text for v in field.findall("{*}value"))
    targets = fields.get("EntityGuid", [])
    entity_id = targets[0] if len(targets) == 1 else None
    matches = by_entity.get(entity_id.casefold(), []) if entity_id else []
    linked = matches[0] if len(matches) == 1 else None
    return {
        "id": element.get("id"),
        "entity_id": entity_id,
        "source_path": linked["source_path"] if linked else None,
        "archive_member": linked["archive_member"] if linked else None,
        "fields": fields,
        "record": _element(element),
    }


def _database(archive, members):
    entry = members.get(DATABASE_DUMP)
    if entry is None:
        return None
    with archive.open(entry) as stream:
        header = stream.read(16)
    if header.startswith(b"PGDMP"):
        format_name = "postgresql-custom"
    elif header == b"SQLite format 3\0":
        format_name = "sqlite"
    else:
        format_name = "unknown"
    metadata = members.get(DATABASE_METADATA)
    return {
        "archive_member": DATABASE_DUMP,
        "size": entry.file_size,
        "format": format_name,
        "metadata": json.loads(archive.read(metadata)) if metadata else None,
    }


def read_report(path, *, max_xml_bytes=MAX_XML_BYTES):
    """Return JSON-compatible report rows and archive references for a viewer."""
    with ZipFile(path) as archive:
        members = _unique_members(archive)
        report = members.get(REPORT_XML)
        if report is None:
            raise ValueError("UFDR archive requires a unique report.xml")
        if report.file_size > max_xml_bytes:
            raise ValueError("UFDR report.xml exceeds the configured size limit")
        parser = ET.XMLParser(target=_ReportTreeBuilder())
        with archive.open(report) as stream:
            root = ET.parse(stream, parser=parser).getroot()
        if _local_name(root.tag) != "project":
            raise ValueError("Unexpected UFDR report XML root")
        files = [_file_row(element, members) for section in ("taggedFiles", "carvedFiles", "infectedFiles")
                 for element in root.findall(f"{{*}}{section}/{{*}}file")]
        by_entity = {}
        for row in files:
            if row["entity_id"]:
                by_entity.setdefault(row["entity_id"].casefold(), []).append(row)
        bookmarks = [_bookmark_row(element, by_entity)
                     for element in root.findall("{*}entityBookmarks/{*}entityBookmark")]
        structured = {"taggedFiles", "carvedFiles", "infectedFiles", "entityBookmarks"}
        return {
            "project": dict(root.attrib),
            "files": files,
            "bookmarks": bookmarks,
            "sections": [_element(section) for section in root if _local_name(section.tag) not in structured],
            "database": _database(archive, members),
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ufdr")
    args = parser.parse_args()
    print(json.dumps(read_report(args.ufdr), indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
