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
    joined_twice = "SELECT u.url AS url, fu.url AS from_url FROM visits v LEFT JOIN urls u ON u.id = v.url LEFT JOIN urls fu ON fu.id = v.x"
    assert sql_recipe.select_columns(joined_twice) == {('urls', 'url'): 'url'}


def _declarations(mod):
    """The report's query declarations: its own, and any second one it keeps
    in a module dict (a second database or table), each with its sql_file;
    not a lookup (sql_lookup: its columns feed run(), they are not shown)."""
    found = []
    if getattr(mod, 'sql_query', None):
        found.append((mod.sql_file, mod.sql_query))
    for value in vars(mod).values():
        if (isinstance(value, dict) and 'sql_query' in value and 'sql_file' in value
                and not value.get('sql_lookup')):
            found.append((value['sql_file'], value['sql_query']))
    return found


@pytest.mark.parametrize('platform', ['ios', 'android'])
def test_deleted_reports_name_columns_as_the_main_report(platform):
    """Where a report's query and one of its deleted-records tables (in the
    same database) show the same database column, both use the same name
    and time unit, so a deleted row and a live one line up."""
    bad = []
    for name, mod in load_artifacts(platform)[0]:
        if not getattr(mod, 'deleted_tables', None):
            continue
        main = {}                                   # (file, table, column) -> name
        for file_key, queries in _declarations(mod):
            for q in ([queries] if isinstance(queries, str) else queries):
                for (table, col), cname in sql_recipe.select_columns(q).items():
                    main.setdefault((file_key, table, col), cname)
        units = getattr(mod, 'timestamp_fields', None) or {}
        for entry in mod.deleted_tables:
            for col, dname in (entry.get('fields') or {}).items():
                if dname == 'row_id':
                    continue        # the deleted report's own rowid column (Record hex reads it)
                mname = main.get((entry.get('file_key'), entry['table'], col))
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


def test_select_columns_reads_the_query_own_from():
    """A subquery in the column list or as the table does not hide the
    query's own FROM (an attached table is named without its schema); COALESCE of two columns is computed, not a column."""
    q = """SELECT COALESCE((SELECT u.name FROM users u WHERE u.id = m.uid), '?') AS who,
                  m.time AS timestamp, COALESCE(m.a, m.b) AS ab, COALESCE(m.c, '') AS c
           FROM messages m LEFT JOIN chats c2 ON c2.id = m.chat ORDER BY m.time"""
    assert sql_recipe.select_columns(q) == {('messages', 'time'): 'timestamp', ('messages', 'c'): 'c'}
    q = """SELECT m.id AS raw_id, b.phone AS phone
           FROM (SELECT d.*, (SELECT 1 FROM x) AS k FROM DbMessage d) m
           LEFT JOIN other.Burner b ON b.id = m.bid"""
    assert sql_recipe.select_columns(q) == {('DbMessage', 'id'): 'raw_id', ('Burner', 'phone'): 'phone'}


def test_session_opens_each_database_once_and_optional_lookups(tmp_path, monkeypatch):
    import artifact_runner
    p = tmp_path / 'p.db'
    c = sqlite3.connect(p)
    c.execute('CREATE TABLE t (a INT)')
    c.execute('INSERT INTO t VALUES (1)')
    c.commit(); c.close()
    opened = []
    real = artifact_runner.open_db_readonly
    monkeypatch.setattr(artifact_runner, 'open_db_readonly', lambda path: opened.append(path) or real(path))
    paths = {'db': str(p)}
    one = {'sql_file': 'db', 'sql_query': 'SELECT a FROM t'}
    gone = {'sql_file': 'db', 'sql_query': 'SELECT b FROM t', 'sql_optional': True}
    with sql_recipe.sql_session():
        assert sql_recipe.sql_report_rows(paths, one) == [{'a': 1}]
        assert sql_recipe.sql_report_rows(paths, gone) == []      # a column it lacks: no rows
        assert sql_recipe.sql_report_rows(paths, one) == [{'a': 1}]
    assert len(opened) == 1
    with pytest.raises(sqlite3.OperationalError):
        sql_recipe.sql_report_rows(paths, {**gone, 'sql_optional': False})


def _schema_db(tmp_path, sql):
    p = tmp_path / 's.db'
    c = sqlite3.connect(p)
    c.executescript(sql)
    c.commit()
    return c


def test_markers_pick_tables_and_columns_this_version_has(tmp_path):
    c = _schema_db(tmp_path, """
        CREATE TABLE ZGENERICASSET (Z_PK INTEGER PRIMARY KEY, ZUUID TEXT);
        CREATE TABLE ZEXTRA (Z_PK INTEGER, ZASSETFORFACE INT, ZAGE INT);
        CREATE TABLE Z_26ASSETS (Z_26ALBUMS INT, Z_3ASSETS INT, Z_FOK_3ASSETS INT);
        CREATE TABLE Z_27ASSETS (Z_27KEYWORDS INT, Z_3ASSETS INT);
    """)
    q, empty = sql_recipe.resolve_markers(c, """
        SELECT a.Z_PK, OPTIONAL(a.ZUUID) AS u, OPTIONAL(a.ZHIDDEN) AS h, x.{ZASSET|ZASSETFORFACE} AS f,
               j.{Z_[0-9]*ALBUMS} AS album, OPTIONAL(m.ZWHATEVER) AS gone
        FROM {ZASSET|ZGENERICASSET} a
        LEFT JOIN {ZEXTRA?} x ON x.{ZASSET|ZASSETFORFACE} = a.Z_PK
        LEFT JOIN {ZMISSING?} m ON m.ZASSET = a.Z_PK
        LEFT JOIN {Z_[0-9]*ASSETS} j ON j.{Z_[0-9]*ASSETS} = a.Z_PK""")
    assert 'ZMISSING' not in q and '"ZGENERICASSET" a' in q and '"Z_26ASSETS" j' in q
    assert 'x."ZASSETFORFACE"' in q and 'j."Z_3ASSETS"' in q and 'j."Z_26ALBUMS"' in q
    assert empty == ['a.ZHIDDEN', 'm.ZWHATEVER']
    c.execute(q)                                         # runs as SQL


def test_marker_optional_join_left_out_when_its_on_column_is_missing(tmp_path):
    c = _schema_db(tmp_path, """
        CREATE TABLE A (Z_PK INTEGER PRIMARY KEY, ZT INT);
        CREATE TABLE T (Z_PK INTEGER PRIMARY KEY, ZTIME REAL);
        CREATE TABLE S (Z_PK INTEGER PRIMARY KEY, ZNAME TEXT);
    """)
    q, empty = sql_recipe.resolve_markers(c, """
        SELECT OPTIONAL(t.ZTIME) AS time, OPTIONAL(s.ZNAME) AS name
        FROM A a LEFT JOIN {T?} t ON t.Z_PK = a.ZT LEFT JOIN {S?} s ON s.Z_PK = t.ZCONTEXT
        WHERE a.Z_PK > 0""")
    assert '"T" t' in q and '"S"' not in q and 'ZCONTEXT' not in q
    assert empty == ['s.ZNAME'] and 'WHERE a.Z_PK > 0' in q
    c.execute(q)
    with pytest.raises(sqlite3.OperationalError, match='no such table'):
        sql_recipe.resolve_markers(c, "SELECT 1 FROM {ZASSET|ZGENERICASSET} a")


def test_entity_marker_reads_core_data_numbers_by_name(tmp_path):
    """Core Data names join tables after entity numbers, which shift between
    versions: iOS 11 joins albums to GenericAsset (Z_20ASSETS: Z_20ALBUMS,
    Z_27ASSETS), iOS 14 and later to Asset (Z_26ASSETS: Z_26ALBUMS, Z_3ASSETS)."""
    for album, generic, asset in ((20, 27, 28), (26, 25, 3)):
        p = tmp_path / f'{album}.db'
        c = sqlite3.connect(p)
        join_asset = generic if album == 20 else asset
        c.executescript(f"""
            CREATE TABLE Z_PRIMARYKEY (Z_ENT INT, Z_NAME TEXT);
            INSERT INTO Z_PRIMARYKEY VALUES ({album}, 'Album'), ({generic}, 'GenericAsset'), ({asset}, 'Asset');
            CREATE TABLE Z_{album}ASSETS (Z_{album}ALBUMS INT, Z_{join_asset}ASSETS INT, Z_FOK_{join_asset}ASSETS INT);
            CREATE TABLE Z_1ASSETS (Z_1KEYWORDS INT, Z_{join_asset}ASSETS INT);
            INSERT INTO Z_{album}ASSETS VALUES (7, 9, 0);
        """)
        c.commit()
        q, _ = sql_recipe.resolve_markers(c, """
            SELECT j.{Z_<Album>ALBUMS} AS album, j.{Z_<Asset|GenericAsset>ASSETS} AS asset
            FROM {Z_<Album>ASSETS} j""")
        assert c.execute(q).fetchall() == [(7, 9)]
        assert f'"Z_{album}ASSETS" j' in q and f'j."Z_{join_asset}ASSETS"' in q


def test_unmarked_missing_column_names_itself(tmp_path):
    p = tmp_path / 'p.db'
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE ZGENERICASSET (Z_PK INTEGER PRIMARY KEY);")
    c.commit(); c.close()
    with pytest.raises(sqlite3.OperationalError, match='not marked OPTIONAL'):
        sql_recipe.sql_report_rows({'db': str(p)}, {
            'sql_file': 'db', 'sql_query': 'SELECT a.ZUUID FROM {ZASSET|ZGENERICASSET} a'})


def test_blob_files_are_saved_and_named_from_the_row(tmp_path):
    p = tmp_path / 'b.db'
    c = sqlite3.connect(p)
    c.execute('CREATE TABLE icons (id INTEGER PRIMARY KEY, data BLOB)')
    c.executemany('INSERT INTO icons VALUES (?, ?)', [(1, b'\x89PNG'), (2, None)])
    c.commit(); c.close()
    out = tmp_path / 'files'
    rows = sql_recipe.sql_report_rows({'db': str(p), '_parser_files_dir': str(out)}, {
        'sql_file': 'db', 'sql_query': 'SELECT id AS _id, NULL AS image, data AS _data FROM icons ORDER BY id',
        'sql_blob_files': {'image': ('_data', 'icon_{_id}.png')}})
    assert rows[0]['image'] == str(out / 'icon_1.png') and (out / 'icon_1.png').read_bytes() == b'\x89PNG'
    assert rows[1]['image'] == '' and list(rows[0]) == ['_id', 'image', '_data']


def test_missing_tells_unreadable_from_empty(tmp_path):
    p = tmp_path / 'e.db'
    sqlite3.connect(p).close()
    decl = {'sql_file': 'db', 'sql_query': 'SELECT x FROM gone'}
    assert sql_recipe.sql_report_rows({'db': str(p)}, decl) == []
    assert sql_recipe.sql_report_rows({'db': str(p)}, decl, missing=None) is None
