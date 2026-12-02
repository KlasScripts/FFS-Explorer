"""Export PASX bookmarks joined to UFDR file records as an Excel workbook."""

import argparse
import json
import mmap
import re
import struct
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from ufdr import REPORT_XML, _file_row, _unique_members

_TAGS = "TagInstances.json"
_MAX_PASX_JSON = 64 * 1024 * 1024
_HEADERS = (
    "Status", "Bookmark GUID", "Entity GUID", "Tags", "Bookmark Created",
    "Bookmark Modified", "Description", "File Name", "File Path", "Extraction ID",
    "UFDR Member", "Reported Size", "SHA-256", "MD5", "Bookmark Type",
)
_EXCEL_ROWS = 1_048_576


def _guid(value):
    return value.strip().casefold() if isinstance(value, str) else ""


def _read_tags(pasx_path):
    with ZipFile(pasx_path) as archive:
        entry = _unique_members(archive).get(_TAGS)
        if entry is None or entry.file_size > _MAX_PASX_JSON:
            raise ValueError("PASX requires a unique TagInstances.json within the size limit")
        data = json.loads(archive.read(entry))
    tags = data.get("TagInstances") if isinstance(data, dict) else None
    if not isinstance(tags, list) or any(not isinstance(tag, dict) for tag in tags):
        raise ValueError("Invalid PASX TagInstances list")
    return tags


class _AllBookmarksFound(Exception):
    pass


def _scan_files(archive, members, wanted, *, verify_unique=False):
    report = members.get(REPORT_XML)
    if report is None:
        raise ValueError("UFDR requires a unique report.xml")
    if not wanted and not verify_unique:
        return {}, 0
    found = {}
    parsed_files = 0
    depth = 0
    key = ""
    builder = None
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True

    def reject_doctype(*_args):
        raise ValueError("UFDR report XML contains a document type declaration")

    def root(name, _attrs):
        if name.rsplit("}", 1)[-1] != "project":
            raise ValueError("Unexpected UFDR report XML root")
        parser.StartElementHandler = scan

    def scan(name, attrs):
        nonlocal parsed_files, key, builder, depth
        if name != "file" and not name.endswith("}file"):
            return
        parsed_files += 1
        entity_id = attrs.get("id")
        if not entity_id:
            return
        key = entity_id.strip().casefold()
        if key not in wanted:
            return
        if key in found:
            found[key] = None
            return
        builder = ET.TreeBuilder()
        builder.start("file", attrs)
        depth = 1
        parser.StartElementHandler = capture
        parser.EndElementHandler = end_capture
        parser.CharacterDataHandler = builder.data

    def capture(name, attrs):
        nonlocal depth
        builder.start(name.rsplit("}", 1)[-1], attrs)
        depth += 1

    def end_capture(name):
        nonlocal depth, builder
        builder.end(name.rsplit("}", 1)[-1])
        depth -= 1
        if not depth:
            found[key] = _file_row(builder.close(), members, include_record=False)
            if not verify_unique and len(found) == len(wanted):
                raise _AllBookmarksFound
            builder = None
            parser.StartElementHandler = scan
            parser.EndElementHandler = None
            parser.CharacterDataHandler = None

    parser.StartDoctypeDeclHandler = reject_doctype
    parser.StartElementHandler = root
    with archive.open(report) as stream:
        try:
            while chunk := stream.read(1024 * 1024):
                parser.Parse(chunk, False)
            parser.Parse(b"", True)
        except _AllBookmarksFound:
            pass
    return found, parsed_files


def _quick_scan(archive_path, members, wanted):
    """Try the observed Cellebrite layout in the stored XML member."""
    entry = members.get(REPORT_XML)
    if entry is None or entry.compress_type != ZIP_STORED or entry.flag_bits & 1:
        return {}, "report.xml is not a unique, readable stored ZIP member"
    if len(wanted) > 1024 or any(not re.fullmatch(r"[a-z0-9-]{1,64}", key) for key in wanted):
        return {}, "bookmark IDs are outside the byte-search fast path"

    found = {}
    # Treat constructs that can hide a literal opening tag as a reason to
    # fall back. The XML declaration is skipped by starting at <project>.
    alternatives = b"|".join(key.encode("ascii") for key in sorted(wanted))
    pattern = re.compile(rb"""<!|<\?|id\s*=\s*["']((?i:""" + alternatives + rb"""))["'](?=[\s/>])""")
    with open(archive_path, "rb") as raw, mmap.mmap(raw.fileno(), 0, access=mmap.ACCESS_READ) as data:
        offset = entry.header_offset
        header = data[offset:offset + 30]
        if len(header) != 30 or not header.startswith(b"PK\x03\x04"):
            return {}, "could not locate the local ZIP header"
        name_size, extra_size = struct.unpack_from("<HH", header, 26)
        name_start = offset + 30
        start = name_start + name_size + extra_size
        stop = start + entry.file_size
        if (data[name_start:name_start + name_size] != b"report.xml"
                or entry.compress_size != entry.file_size or stop > len(data)):
            return {}, "could not bound the report.xml bytes"
        root = re.match(rb'(?:\xef\xbb\xbf)?\s*(?:<\?xml\s+[^?]*\?>\s*)?<project(?=[\s>])',
                        data[start:min(stop, start + 4096)])
        if not root:
            return {}, "XML header differs from the supported byte-search layout"
        declaration = root[0].lower()
        if b"encoding" in declaration and not re.search(rb"""encoding\s*=\s*['"]utf-8['"]""", declaration):
            return {}, "XML encoding differs from UTF-8"
        cursor = start + root.end()
        while match := pattern.search(data, cursor, stop):
            cursor = match.end()
            if match[1] is None:
                opening = data[match.start():match.start() + 9]
                if opening.startswith(b"<!--"):
                    terminator = b"-->"
                elif opening.startswith(b"<![CDATA["):
                    terminator = b"]]>"
                else:
                    return found, "an XML declaration or processing instruction requires XML parsing"
                end = data.find(terminator, cursor, stop)
                if end < 0:
                    return found, "an XML comment or CDATA section had no ending"
                cursor = end + len(terminator)
                continue
            if data[match.start() - 1:match.start()] not in (b" ", b"\t", b"\r", b"\n"):
                continue
            begin = data.rfind(b"<", max(start, match.start() - 65536), match.start())
            if (begin < 0 or not re.match(rb"<file\s", data[begin:begin + 6])
                    or data.find(b">", begin, match.start()) >= 0):
                continue
            key = match[1].decode("ascii").casefold()
            if key in found:
                return found, "a requested file GUID appeared more than once"
            # Limit the slice and XML work even for a damaged record.
            end = data.find(b"</file>", match.end(), min(stop, begin + 1024 * 1024))
            if end < 0:
                return found, "a matched file did not have the expected record ending"
            record = data[begin:end + len(b"</file>")]
            if b"<!DOCTYPE" in record:
                return found, "a matched file contains a document type declaration"
            try:
                element = ET.fromstring(record)
            except ET.ParseError:
                return found, "a matched file could not be parsed in isolation"
            if element.tag != "file" or _guid(element.get("id")) != key:
                return found, "a byte match did not identify the expected file"
            found[key] = _file_row(element, members, include_record=False)
            if len(found) == len(wanted):
                return found, None
    return found, "the byte search did not resolve every requested GUID"


def _values(tag, found):
    item_id = tag.get("ItemId")
    key = _guid(item_id)
    row = found.get(key)
    if row is None:
        status = "Ambiguous file GUID" if key in found else "File GUID absent from report"
        row = {}
    else:
        status = "Media packaged" if row["archive_member"] else "File record only"
    names = [t.get("Name") for t in tag.get("Tags") or () if isinstance(t, dict)]
    return (
        status, tag.get("Id"), item_id, ", ".join(n for n in names if isinstance(n, str)),
        tag.get("CreationDate"), tag.get("LastModifiedDate"), tag.get("Descriptions"),
        row.get("name"), row.get("source_path"), row.get("source_extraction"),
        row.get("archive_member"), row.get("reported_size"),
        ", ".join(filter(None, row.get("reported_sha256", ()))),
        ", ".join(filter(None, row.get("reported_md5", ()))), tag.get("NodeType") or tag.get("Type"),
    )


_SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_CONTENT_PREFIX = "application/vnd.openxmlformats-officedocument.spreadsheetml"


def _excel_text(value):
    # Excel uses these sequences for XML-illegal characters. Escape a literal
    # sequence first so Excel displays the evidence text unchanged.
    text = str(value)
    if len(text.encode("utf-16-le", errors="surrogatepass")) > 65534:
        raise ValueError("A bookmark field exceeds Excel's cell text limit")
    text = re.sub(r"_(?=x[0-9a-fA-F]{4}_)", "_x005F_", text)
    text = re.sub(r"[\x00-\x08\x0b-\x0d\x0e-\x1f\ud800-\udfff\ufffe\uffff]",
                  lambda match: f"_x{ord(match[0]):04X}_", text)
    return escape(text)


def _write_sheet(archive, filename, rows):
    with archive.open(filename, "w", force_zip64=True) as stream:
        stream.write((
            f'<worksheet xmlns="{_SHEET_NS}"><sheetViews><sheetView workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            '</sheetView></sheetViews><sheetData>'
        ).encode())
        for row_number, row in enumerate(rows, 1):
            cells = [
                f'<c r="{chr(65 + column)}{row_number}" t="inlineStr"><is>'
                f'<t xml:space="preserve">{_excel_text(value)}</t></is></c>'
                for column, value in enumerate(row) if value is not None
            ]
            stream.write(f'<row r="{row_number}">{"".join(cells)}</row>'.encode())
        stream.write(b"</sheetData></worksheet>")


def _write_workbook(stream, tags, found):
    from itertools import chain, islice

    per_sheet = _EXCEL_ROWS - 1
    sheet_ids = range(1, max(1, (len(tags) + per_sheet - 1) // per_sheet) + 1)
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", (
            f'<Types xmlns="{_TYPES_NS}">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_CONTENT_PREFIX}.sheet.main+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                      f'ContentType="{_CONTENT_PREFIX}.worksheet+xml"/>' for i in sheet_ids)
            + "</Types>"
        ))
        archive.writestr("_rels/.rels", (
            f'<Relationships xmlns="{_PKG_REL}"><Relationship Id="rId1" '
            f'Type="{_DOC_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
        ))
        archive.writestr("xl/workbook.xml", (
            f'<workbook xmlns="{_SHEET_NS}" xmlns:r="{_DOC_REL}">'
            '<bookViews><workbookView/></bookViews><sheets>'
            + "".join(f'<sheet name="Bookmarks {i}" sheetId="{i}" r:id="rId{i}"/>' for i in sheet_ids)
            + "</sheets></workbook>"
        ))
        archive.writestr("xl/_rels/workbook.xml.rels", (
            f'<Relationships xmlns="{_PKG_REL}">'
            + "".join(f'<Relationship Id="rId{i}" Type="{_DOC_REL}/worksheet" '
                      f'Target="worksheets/sheet{i}.xml"/>' for i in sheet_ids)
            + "</Relationships>"
        ))
        values = (_values(tag, found) for tag in tags)
        for i in sheet_ids:
            _write_sheet(archive, f"xl/worksheets/sheet{i}.xml",
                         chain((_HEADERS,), islice(values, per_sheet)))


def export_bookmarks(ufdr_path, pasx_path, output_path, *, verify_unique=False, scan_report=None):
    """Write an XLSX and return the XML file and PASX bookmark row counts."""
    output = Path(output_path)
    if output.suffix.lower() != ".xlsx":
        raise ValueError("Output must be an .xlsx file")
    tags = _read_tags(pasx_path)
    wanted = {_guid(tag.get("ItemId")) for tag in tags} - {""}
    with ZipFile(ufdr_path) as archive:
        members = _unique_members(archive)
        found, reason = {}, None
        if wanted and not verify_unique:
            try:
                found, reason = _quick_scan(ufdr_path, members, wanted)
            except (OSError, ValueError, OverflowError):
                reason = "direct byte access was unavailable"
        quick_count = len(found)
        used_xml = verify_unique or reason is not None or not wanted
        if used_xml:
            found, parsed_files = _scan_files(archive, members, wanted, verify_unique=verify_unique)
        else:
            parsed_files = quick_count
        if scan_report is not None:
            scan_report.update(quick=quick_count, requested=len(wanted), xml_used=used_xml,
                               fallback=reason, resolved=sum(row is not None for row in found.values()))

    with output.open("xb") as stream:
        try:
            _write_workbook(stream, tags, found)
        except Exception:
            stream.close()
            output.unlink()
            raise
    return parsed_files, len(tags)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("ufdr")
    cli.add_argument("pasx")
    cli.add_argument("output")
    cli.add_argument("--verify-unique", action="store_true",
                     help="Scan all XML and flag duplicate requested file GUIDs")
    args = cli.parse_args()
    report = {}
    files, bookmarks = export_bookmarks(
        args.ufdr, args.pasx, args.output, verify_unique=args.verify_unique, scan_report=report,
    )
    if report["fallback"]:
        print(f"Quick search resolved {report['quick']:,}/{report['requested']:,} GUIDs. "
              f"XML fallback used because {report['fallback']}.")
    elif not report["xml_used"]:
        print(f"Quick search resolved {report['quick']:,}/{report['requested']:,} GUIDs.")
    if report["xml_used"]:
        print(f"XML parser scanned {files:,} file records and resolved {report['resolved']:,} GUIDs.")
    print(f"Exported {bookmarks:,} PASX bookmarks to {args.output}.")


if __name__ == "__main__":
    main()
