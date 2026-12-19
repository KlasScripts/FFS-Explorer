"""The SQLite recipe (app/sql_recipe.py): declared query, labels, working
columns, Record hex default, and the agreement between a main report and its
deleted-records reports (owner, 2026-12-19)."""
import sqlite3

import pytest

import sql_recipe
from artifact_runner import load_artifacts, take_open_notes


def _db(tmp_path):
    p = tmp_path / 'x.db'
    c = sqlite3.connect(p)
    c.execute('CREATE TABLE t (a INTEGER, b TEXT, s INTEGER)')
    c.executemany('INSERT INTO t VALUES (?,?,?)', [(1, None, 0), (2, 'y', 7)])
    c.commit(); c.close()
    return {'db': str(p)}


def test_query_labels_and_working_columns(tmp_path):
    rows = sql_recipe.sql_report_rows(_db(tmp_path), {
        'sql_file': 'db',
        'sql_query': "SELECT a, COALESCE(b, '') AS b, s AS _s, rowid AS raw_rowid FROM t ORDER BY a",
        'sql_labels': {'state': ('_s', {0: 'off', '*': '[unknown: {}]'})}})
    assert [r['state'] for r in rows] == ['off', '[unknown: 7]']
    assert rows[0]['b'] == '' and rows[1]['raw_rowid'] == 2
    sql_recipe.without_working_columns(rows)
    assert '_s' not in rows[0]


def test_queries_are_tried_in_order_and_the_log_says_which(tmp_path):
    take_open_notes()
    rows = sql_recipe.sql_report_rows(_db(tmp_path), {
        'sql_file': 'db', 'sql_query': ["SELECT a, newer_column FROM t", "SELECT a FROM t"]})
    assert [r['a'] for r in rows] == [1, 2]
    assert any('used query 2 of 2 (query 1:' in n and 'newer_column' in n for n in take_open_notes())
    with pytest.raises(sqlite3.OperationalError):
        sql_recipe.sql_report_rows(_db(tmp_path), {'sql_file': 'db', 'sql_query': "SELECT nope FROM t"})


def test_select_columns():
    q = """SELECT m.ZDATE AS timestamp, COALESCE(m.ZTEXT, '') AS message, length(m.ZBLOB) AS n,
                  c.ZNAME, s AS _s FROM ZMESSAGE m LEFT JOIN ZCHAT c ON c.Z_PK = m.ZCHAT"""
    assert sql_recipe.select_columns(q) == {
        ('ZMESSAGE', 'ZDATE'): 'timestamp', ('ZMESSAGE', 'ZTEXT'): 'message', ('ZCHAT', 'ZNAME'): 'ZNAME'}


@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_deleted_reports_name_columns_as_the_main_report(platform):
    """Where a main report declaring sql_query and its deleted-records report
    show the same database column, both use the same name and time unit, so
    a deleted row and a live one line up."""
    bad = []
    for name, mod in load_artifacts(platform)[0]:
        queries = getattr(mod, 'sql_query', None)
        if not queries or not getattr(mod, 'deleted_tables', None):
            continue
        main = {}
        for q in ([queries] if isinstance(queries, str) else queries):
            main.update(sql_recipe.select_columns(q))
        units = getattr(mod, 'timestamp_fields', None) or {}
        for entry in mod.deleted_tables:
            for col, dname in (entry.get('fields') or {}).items():
                mname = main.get((entry['table'], col))
                if mname and mname != dname:
                    bad.append(f"{entry['script']}: {entry['table']}.{col} is {dname!r}, main report {mname!r}")
                d_unit = (entry.get('timestamp_fields') or {}).get(dname)
                if mname and d_unit and units.get(mname) and d_unit != units[mname]:
                    bad.append(f"{entry['script']}: {dname} unit {d_unit}, main report {units[mname]}")
    assert not bad, bad


def test_recipe_reports_get_run_and_record_hex():
    mods = dict(load_artifacts('android')[0])
    m = mods['chrome_cookies']
    assert callable(m.run)
    assert m.record_source == [{'label': m.name, 'file_key': 'cookies_db', 'table': 'cookies',
                                'rowid_fields': ['raw_rowid']}]


def test_paths_and_missing_table(tmp_path, monkeypatch):
    import artifact_runner
    monkeypatch.setattr(artifact_runner, 'archive_has', lambda paths, ui: ui.endswith('there.jpg'))
    p = tmp_path / 'p.db'
    c = sqlite3.connect(p)
    c.execute('CREATE TABLE f (path TEXT)')
    c.executemany('INSERT INTO f VALUES (?)', [('media/there.jpg',), ('media/gone.jpg',), (None,)])
    c.commit(); c.close()
    paths = {'db': str(p)}
    rows = sql_recipe.sql_report_rows(paths, {
        'sql_file': 'db', 'sql_query': 'SELECT path FROM f ORDER BY rowid',
        'sql_paths': {'link': ('path', {'base': 'data/app'}),
                      'kept': ('path', {'base': 'data/app', 'present_only': False})}})
    assert [r['link'] for r in rows] == ['data/app/media/there.jpg', '', '']
    assert [r['kept'] for r in rows] == ['data/app/media/there.jpg', 'data/app/media/gone.jpg', '']
    take_open_notes()
    assert sql_recipe.sql_report_rows(paths, {'sql_file': 'db', 'sql_query': 'SELECT x FROM nope'}) == []
    assert any('no such table' in n for n in take_open_notes())


def test_made_columns_sit_after_their_source():
    assert sql_recipe.column_order(['a', '_s', 'b', 'p'], {
        's_label': ('_s', {}), 'link': ('p', {}), 'link_ok': ('link', {}), 'a': ('a', {})}) == \
        ['a', '_s', 's_label', 'b', 'p', 'link', 'link_ok']
