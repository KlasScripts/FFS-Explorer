"""The Biome recipe (segb_records.biome_report_rows): reports declare their
stream and fields; the shared code reads and decodes, and every row says
where it came from, so Record hex needs no declaration (owner, 2026-12-19:
reports follow the recipe, never hand-coded)."""
import ast
import glob
import io
import os
import zipfile

import segb_records
from adapters.ffs import FfsAdapter
from test_biome_photos import _segment

ROOT = os.path.join(os.path.dirname(__file__), '..')
_DECODERS = {'blackboxprotobuf', 'ccl_segb', 'ccl_segb.ccl_segb', 'ccl_segb.ccl_segb_common'}
_READERS = {'read_biome_rows', 'read_segb_stream', 'read_segb_file'}


def test_no_report_decodes_biome_itself():
    """A report reads Biome only through the recipe: no protobuf decoder or
    SEGB reader imported in a report script."""
    bad = []
    for path in sorted(glob.glob(os.path.join(ROOT, 'artifacts', '*', '*.py'))):
        for node in ast.walk(ast.parse(open(path, encoding='utf-8').read())):
            if isinstance(node, ast.Import):
                bad += [(path, a.name) for a in node.names if a.name in _DECODERS]
            elif isinstance(node, ast.ImportFrom):
                if node.module in _DECODERS:
                    bad.append((path, node.module))
                bad += [(path, a.name) for a in node.names if a.name in _READERS]
    assert not bad, [(os.path.relpath(p, ROOT), n) for p, n in bad]


def _paths(z, adapter):
    names = z.namelist()
    return {'_zip_names': names, '_read_zip_bytes': z.read, '_adapter': adapter}


def test_recipe_rows_have_declared_and_standard_columns(tmp_path):
    from artifact_runner import take_open_notes
    take_open_notes()
    prefix = "filesystem2/mobile/Library/Biome/streams/restricted/_DKEvent.Carplay.IsConnected/local/"
    import struct
    record = (b"\x11" + struct.pack("<d", 737601648.0) + b"\x19" + struct.pack("<d", 741748032.0)
              + b"\x22\x02\x20\x01")                               # 2, 3 doubles; 4.4 = 1
    archive = tmp_path / "c.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "100", _segment(record))
        z.writestr(prefix + "tombstone/200", _segment(record))
    decl = {"biome_stream": "_DKEvent.Carplay.IsConnected",
            "biome_columns": {"start": "2", "end": "3", "value": "4.4"},
            "biome_labels": {"state": ("value", {1: "Connected"})},
            "biome_where": {"value": 1}}
    with zipfile.ZipFile(archive) as z:
        rows = segb_records.biome_report_rows(_paths(z, FfsAdapter.detect(z)), decl)
    assert len(rows) == 1                                           # the tombstone segment is not read
    row = rows[0]
    assert (row["start"], row["end"], row["value"], row["state"]) == (737601648.0, 741748032.0, 1, "Connected")
    assert set(segb_records.STANDARD_COLUMNS) <= set(row)
    assert row["source_path"].endswith("_DKEvent.Carplay.IsConnected/local/100")
    assert row["raw_offset"] == 32 and row["raw_length"] == len(record)
    assert row["segment"] == "local" and row["record_state"] == "Written"
    notes = take_open_notes()
    assert any("1 record(s) in deleted (tombstone) segments" in n for n in notes), notes


def test_where_and_label_fallback(tmp_path):
    import struct
    prefix = "filesystem2/mobile/Library/Biome/streams/restricted/_DKEvent.Carplay.IsConnected/local/"
    record = b"\x11" + struct.pack("<d", 1.0) + b"\x22\x02\x20\x02"  # value 2: no label
    archive = tmp_path / "d.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(prefix + "1", _segment(record))
    with zipfile.ZipFile(archive) as z:
        paths = _paths(z, FfsAdapter.detect(z))
        rows = segb_records.biome_report_rows(paths, {
            "biome_stream": "_DKEvent.Carplay.IsConnected", "biome_columns": {"value": "4.4"},
            "biome_labels": {"state": ("value", {1: "Connected"})}})
        assert rows[0]["state"] == "2"                               # shown as stored
        assert segb_records.biome_report_rows(paths, {
            "biome_stream": "_DKEvent.Carplay.IsConnected", "biome_columns": {"value": "4.4"},
            "biome_where": {"value": 1}}) == []


def test_metadata_list_path():
    fields = {"7": [{"1": b"k.other", "2": {"3": b"x"}}, {"1": b"k.id", "2": {"3": b"wanted"}}]}
    assert segb_records._field(fields, "7[k.id].2.3") == "wanted"
    assert segb_records._field(fields, "7[k.missing].2.3") is None
