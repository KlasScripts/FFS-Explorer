"""Generate synthetic UFDR/PASX fixtures and time the bookmark export."""

import argparse
import json
from pathlib import Path
import resource
import sys
from time import perf_counter
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from ufdr_bookmarks import export_bookmarks


def benchmark(folder, records, compression):
    report = folder / "synthetic.ufdr"
    session = folder / "synthetic.pasx"
    workbook = folder / "synthetic.xlsx"
    ids = (0, records // 2, records - 1, records)
    with ZipFile(session, "x", compression=ZIP_DEFLATED) as archive:
        archive.writestr("TagInstances.json", json.dumps({
            "TagInstances": [{"Id": f"bookmark-{i}", "ItemId": f"item-{i}"} for i in ids],
        }))
    with ZipFile(report, "x", compression=compression) as archive:
        with archive.open("report.xml", "w", force_zip64=True) as stream:
            stream.write(b'<project xmlns="http://pa.cellebrite.com/report/2.0"><taggedFiles>')
            for start in range(0, records, 4096):
                stream.write("".join(
                    f'<file id="item-{i}" name="photo-{i}.jpg" path="/root/private/var/mobile/photo-{i}.jpg" '
                    'size="3"><metadata section="File"><item name="SHA256">'
                    + "f" * 64 + "</item></metadata></file>"
                    for i in range(start, min(start + 4096, records))
                ).encode())
            stream.write(b"</taggedFiles></project>")
        xml_bytes = archive.getinfo("report.xml").file_size

    start = perf_counter()
    scanned, count = export_bookmarks(report, session, workbook)
    elapsed = perf_counter() - start
    with ZipFile(workbook) as archive:
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
        rows = sheet.findall(".//{*}row")[1:]
        assert (scanned, count) == (records, 4)
        assert [row.findtext(f"{{*}}c[@r='H{i}']/{{*}}is/{{*}}t")
                for i, row in enumerate(rows, 2)] == [
            f"photo-{i}.jpg" for i in ids[:3]
        ] + [None]
        assert rows[-1].findtext("{*}c[@r='A5']/{*}is/{*}t") == "File GUID absent from report"
    rss_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        rss_bytes *= 1024
    print(f"{records:,} records, {xml_bytes / 2**20:.1f} MiB XML, "
          f"{report.stat().st_size / 2**20:.1f} MiB UFDR, {elapsed:.2f} seconds, "
          f"{rss_bytes / 2**20:.1f} MiB peak RSS")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path, help="Existing scratch folder")
    cli.add_argument("--records", type=int, default=3_000_000)
    cli.add_argument("--deflate", action="store_true")
    args = cli.parse_args()
    if args.records < 3:
        cli.error("--records must be at least 3")
    benchmark(args.folder, args.records, ZIP_DEFLATED if args.deflate else ZIP_STORED)
