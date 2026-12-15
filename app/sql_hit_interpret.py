"""sql_hit_interpret.py — which database record a keyword-search hit is in.

One call handles one file and any number of hit offsets in it. The file is
read once, its page map is loaded once (cached in casecache.db
`evidence_page_map`), and a report's rows are looked up once per report
column, so interpreting every hit in a database costs about the same as one.
Each offset gets the same answer it got from the former one-hit worker:

  report       the row is in a report: script, report name, row, report rowid
  live         a live table row no report covers: table, rowid, row, column
  wal_row      a row in a WAL frame (current, superseded or deleted; the
               WAL alone cannot say which), never matched to a report
  unresolved   not a table row; `structure` names what it is (index, schema,
               freelist, header, ...) when that can be told
  not_sqlite   the file is not a SQLite database or WAL
  error        what went wrong, in words

Qt-free. Used by the Keyword Search tab (keyword_search.py) when a hit or a
database is selected.
"""

from __future__ import annotations

import struct
from contextlib import closing

import sqlite_carve
from db_utils import (_open_cache_db, _open_results_db,
                      load_evidence_page_map, save_evidence_page_map)

_WAL_MAGIC = (b'\x37\x7f\x06\x82', b'\x37\x7f\x06\x83')
_SQLITE_MAGIC = b'SQLite format 3\x00'


def interpret_offsets(raw, offsets, *, read_base=None, hit_ui_path=None,
                      is_wal_path=False, case_dir=None, report_index=None,
                      cancel=lambda: False, on_result=None) -> dict:
    """{offset: result} for every offset in *offsets* within file bytes *raw*.

    *read_base*() returns the sibling base database's bytes, needed for a WAL
    file (a WAL has no schema of its own). *hit_ui_path* is the file's
    ui_path in the main archive (None for a nested-archive file); it keys
    the page-map cache and the report lookup. *report_index* is a
    ReportIndex for that file, or None to skip report matching. Stops early
    when *cancel*() is true; offsets not reached are left out of the result.
    *on_result*(offset, result), when given, is called as each one is done.
    """
    out = _Results(on_result)
    if raw is None:
        return out.every(offsets, {'kind': 'error', 'message': 'Could not read this file'})
    if raw[:4] in _WAL_MAGIC:
        return _interpret_wal(raw, offsets, read_base, hit_ui_path, is_wal_path, case_dir, cancel, out)
    if raw[:16] != _SQLITE_MAGIC:
        return out.every(offsets, {'kind': 'not_sqlite'})
    page_map = _page_map(raw, hit_ui_path, case_dir)
    for offset in offsets:
        if cancel():
            break
        out[offset] = _interpret_one(raw, offset, page_map, report_index)
    return out


def _interpret_one(raw, offset, page_map, report_index):
    loc = sqlite_carve.locate_offset(raw, offset, page_map=page_map)
    if loc is None:
        # Not a live table row. identify_structure names the on-disk
        # structure (an index, the schema table, the freelist, the header)
        # whenever it can tell, rather than a generic negative.
        return {'kind': 'unresolved',
                'structure': sqlite_carve.identify_structure(raw, offset, page_map=page_map)}
    table, rowid = loc['table'], loc['rowid']
    if report_index is not None:
        match = report_index.find(table, rowid)
        if match is not None:
            return match
    live = sqlite_carve.read_live_row(raw, table, rowid)
    if live is None:
        # locate_offset confirmed the rowid is live, so this is a narrower
        # failure (a value sqlite3 cannot decode), reported as such.
        return {'kind': 'error',
                'message': f'Found live row {table}.rowid={rowid} but could not read its values'}
    columns, values = live
    return {'kind': 'live', 'table': table, 'rowid': rowid,
            'row': dict(zip(columns, values)), 'column_name': loc.get('column_name')}


class _Results(dict):
    """{offset: result} that also reports each result as it is set."""

    def __init__(self, on_result):
        super().__init__()
        self._on_result = on_result

    def __setitem__(self, offset, result):
        super().__setitem__(offset, result)
        if self._on_result is not None:
            self._on_result(offset, result)

    def every(self, offsets, result):
        for o in offsets:
            self[o] = dict(result)
        return self


def _interpret_wal(wal_raw, offsets, read_base, hit_ui_path, is_wal_path, case_dir, cancel, out):
    """A WAL hit is read against the sibling BASE database's schema and page
    map. Never matched to a report: a WAL row may be historical or deleted,
    and a report is built from the live database."""
    def every(result):
        return out.every(offsets, result)
    if not is_wal_path or read_base is None:
        return every({'kind': 'not_sqlite'})
    base_raw = read_base()
    if base_raw is None or base_raw[:16] != _SQLITE_MAGIC:
        return every({'kind': 'error', 'message': "Could not read this WAL file's sibling base database"})
    try:
        wal_page_size = struct.unpack('>I', wal_raw[8:12])[0]
    except Exception:
        return every({'kind': 'error', 'message': 'Malformed WAL header'})
    try:
        reserved_bytes = sqlite_carve.parse_db_header(base_raw).get('reserved_bytes', 0)
    except Exception:
        reserved_bytes = 0
    base_ui_path = hit_ui_path[:-len('-wal')] if hit_ui_path and hit_ui_path.endswith('-wal') else None
    base_page_map = _page_map(base_raw, base_ui_path, case_dir)
    if base_page_map is None:
        return every({'kind': 'error', 'message': "Could not read the base database's schema"})
    try:
        with sqlite_carve._readonly_connection(base_raw) as base_conn:
            for offset in offsets:
                if cancel():
                    break
                loc = sqlite_carve.locate_wal_offset(
                    wal_raw, offset, wal_page_size, base_page_map, base_conn,
                    reserved_bytes=reserved_bytes)
                if loc is None:
                    out[offset] = {'kind': 'unresolved', 'structure': sqlite_carve.identify_wal_structure(
                        wal_raw, offset, wal_page_size, base_page_map, base_conn=base_conn)}
                else:
                    out[offset] = {'kind': 'wal_row', 'table': loc['table'], 'rowid': loc['rowid'],
                                   'row': loc.get('row_values') or {},
                                   'column_name': loc.get('column_name'),
                                   'wal_frame_index': loc.get('wal_frame_index')}
    except Exception:
        for offset in offsets:
            if offset not in out:
                out[offset] = {'kind': 'error',
                               'message': "Could not open this WAL file's sibling base database"}
    return out


def _page_map(raw, ui_path, case_dir):
    """The page-ownership map locate_offset/identify_structure consult, from
    casecache.db when an earlier interpretation built it for this file,
    else built and saved. Not cached for a nested-archive file (no ui_path)."""
    if not ui_path or not case_dir:
        return sqlite_carve.build_page_map(raw)
    try:
        with closing(_open_cache_db(case_dir)) as conn:
            cached = load_evidence_page_map(conn, ui_path)
            if cached is not None:
                return cached
            page_map = sqlite_carve.build_page_map(raw)
            if page_map is not None:
                save_evidence_page_map(conn, ui_path, page_map)
            return page_map
    except Exception:
        return sqlite_carve.build_page_map(raw)


class ReportIndex:
    """Which completed report holds a given (table, rowid) of ONE database file.

    Same rule as before: the first loaded parser (in load order) whose
    record_source declares a FIXED `table` against this same file, and whose
    report has a row whose rowid field equals the rowid; within a report,
    the first such row. A per-row `table_field` entry is never used (there is
    no live row to read it from). Each report column is read once, on first
    use, so many hits cost one query per column.
    """

    def __init__(self, case_dir, hit_ui_path, platform, guid_to_bundle, adapter, zip_names):
        self._case_dir = case_dir
        self._cache: dict = {}
        self._candidates: dict = {}          # table -> [(script, report_name, field), ...] in order
        if not (case_dir and hit_ui_path):
            return
        from artifact_db import list_completed_artifacts
        from artifact_runner import list_artifacts, resolve_module_file_ui_path
        try:
            with closing(_open_results_db(case_dir)) as conn:
                completed = set(list_completed_artifacts(conn))
        except Exception:
            return
        for script_name, mod in list_artifacts(platform):
            if script_name not in completed:
                continue
            raw_rs = getattr(mod, 'record_source', None)
            for entry in (raw_rs if isinstance(raw_rs, list) else [raw_rs]) if raw_rs else []:
                table, file_key = entry.get('table'), entry.get('file_key')
                if not table or not file_key or not entry.get('rowid_fields'):
                    continue
                try:
                    ui_path = resolve_module_file_ui_path(
                        mod, file_key, guid_to_bundle, adapter=adapter, zip_names=zip_names)
                except Exception:
                    continue
                if ui_path != hit_ui_path:
                    continue
                for field in entry['rowid_fields']:
                    self._candidates.setdefault(table, []).append(
                        (script_name, getattr(mod, 'name', script_name), field))

    def find(self, table, rowid):
        for script_name, report_name, field in self._candidates.get(table, ()):
            hit = self._column(script_name, field).get(str(rowid))
            if hit is not None:
                report_rowid, row = hit
                return {'kind': 'report', 'script_name': script_name, 'report_name': report_name,
                        'row': dict(row), 'report_rowid': report_rowid}
        return None

    def _column(self, script_name, field):
        key = (script_name, field)
        if key not in self._cache:
            found = {}
            try:
                with closing(_open_results_db(self._case_dir)) as conn:
                    cur = conn.execute(
                        f'SELECT rowid AS "_report_rowid", * FROM "artifact_{script_name}" '
                        f'ORDER BY rowid')
                    cols = [d[0] for d in cur.description]
                    i = cols.index(field) if field in cols else None
                    if i is not None:
                        for r in cur:
                            row = dict(zip(cols, r))
                            report_rowid = row.pop('_report_rowid')
                            found.setdefault(str(r[i]), (report_rowid, row))
            except Exception:
                found = {}
            self._cache[key] = found
        return self._cache[key]
