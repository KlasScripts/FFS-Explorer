"""sql_recipe.py — the SQLite recipe (owner, 2026-12-19): a report declares
its database and its query; this runs it and returns the rows. The query
stays in the report, word for word, so what a report reads is visible there;
this only runs it. A report declaring sql_query and no run() gets run() from
here (artifact_runner); with sql_table its rows get Record hex with no
record_source. The declarations (app/report_api.py):

    sql_file    the `files` key of the database ("_case_db": the case's own
                caseresults.db, for a report on what the case recorded)
    sql_archive_file  instead of sql_file: a database's path in the archive
                (artifact_runner.copy_archive_db copies it out with its
                -wal/-shm), or a list of paths, the first one there; a file
                the archive lacks is a run-log line and no rows
    sql_query   the SELECT (its column names are the report's columns), or a
                list of them tried in order, newest schema first: the first
                that runs is used and the run log says which
    sql_table   the main table, for Record hex (select `rowid AS raw_rowid`)
    sql_attach  {schema name: `files` key, or "_case_db" / "_case_cache" (the
                case's caseresults.db / casecache.db: e.g. device_info, the
                EXIF of media_metadata, header_types)}: another database of the report,
                attached read-only, so the query can join its tables as
                schema.table
    sql_labels  {column: (source column, {value: label})}: a readable column
                made from another; '*' in the labels is the text for any
                other value ('{}' is the value), else it is shown as stored
    sql_paths   {column: (source column, how)}: the archive file a stored path
                names (artifact_runner.archive_path_of: "base", "after_marker"
                or "device_path"; "present_only": False keeps a path to a
                file the extraction lacks), '' when none; made before the
                labels, so a label can read it
    sql_blob_files {column: (BLOB column, file name)}: the BLOB saved in the
                report's own folder (artifact_parser_files), named by the
                file name with {column} filled from the row; its path,
                '' when there is no BLOB
    sql_media_links {column: (BLOB column, table, database column, rowid
                column)}: the File Browser path of the image the
                embedded-media sweep extracts from that value
                (artifact_runner.embedded_media_path), '' when none

A made column (label or path) sits right after its source column.

A second query of a report is a module dict of the same declarations, run
with sql_report_rows(paths, that_dict); "sql_lookup": True marks one whose
columns only feed run() (lookups), not columns of the report, so the
deleted-records name check leaves it out; "sql_optional": True makes any
query error of that declaration a run-log note and no rows (a lookup the
report can do without). Within sql_session() (each report's run()) a
database is opened once for all its declarations.

When a query fails only because its table is not in the database, the run
log says so and the report has no rows (an app version without it).

A column whose name starts with '_' is a working value (a label's source):
it is dropped from the rows of a report with no run() of its own.

Qt-free.
"""
import contextlib
import re
import contextvars
import sqlite3


def apply_labels(row: dict, labels: dict) -> None:
    """Add each labelled column to *row* (shared with the Biome recipe)."""
    for col, (source, names) in (labels or {}).items():
        value = row.get(source)
        if value in names:
            row[col] = names[value]
        elif value is None:
            row[col] = None
        elif '*' in names:
            row[col] = names['*'].format(value)
        else:
            row[col] = str(value)


def _decl(decl, name, default=None):
    value = decl.get(name) if isinstance(decl, dict) else getattr(decl, name, None)
    return default if value is None else value


_SESSION = contextvars.ContextVar('sql_recipe_session', default=None)


@contextlib.contextmanager
def sql_session():
    """Within it, each database (with its attached ones) is opened once and
    its connection reused by every declaration of the report, then closed
    (artifact_runner runs each report's run() in one). Outside it, each
    sql_report_rows call opens and closes its own."""
    open_conns = {}
    token = _SESSION.set(open_conns)
    try:
        yield
    finally:
        _SESSION.reset(token)
        for conn in open_conns.values():
            if isinstance(conn, sqlite3.Connection):
                conn.close()


def _db_path(paths, decl):
    """The file a declaration reads, or None when the archive has none."""
    archive_file = _decl(decl, 'sql_archive_file')
    if archive_file:
        from artifact_runner import copy_archive_db
        candidates = [archive_file] if isinstance(archive_file, str) else list(archive_file)
        session = _SESSION.get()
        key = ('archive', tuple(candidates))
        if session is not None and key in session:
            return session[key]
        path = next((p for p in (copy_archive_db(paths, c) for c in candidates) if p), None)
        if session is not None:
            session[key] = path
        return path
    key = _decl(decl, 'sql_file')
    if key == '_case_db' and key not in paths:          # the case's own caseresults.db
        import os
        return os.path.join(_case_dir(paths), 'caseresults.db')
    return paths[key]


def archive_db_path(paths, decl) -> str | None:
    """The copied-out file of a declaration's sql_archive_file (for a reader
    that needs the file itself, e.g. carving), or None when the archive has
    none."""
    return _db_path(paths, decl)


_CASE_FILES = {'_case_db': 'caseresults.db', '_case_cache': 'casecache.db'}


def _attach_path(paths, key):
    """The file an sql_attach entry names: a `files` key, or '_case_db' /
    '_case_cache' (the case's own caseresults.db / casecache.db); None for
    an optional file the archive lacks (not attached: a query naming it
    fails and the next query of the list is tried)."""
    import os
    if key in paths:
        return paths[key]
    case_dir = _case_dir(paths)
    if key in _CASE_FILES and case_dir:
        path = os.path.join(case_dir, _CASE_FILES[key])
        return path if os.path.exists(path) else None
    return None


def _case_dir(paths):
    """The case folder: an app report's paths['_case_dir'], a device-wide
    report's CaseContext."""
    ctx = paths.get('_case_context')
    return paths.get('_case_dir') or (getattr(ctx, 'case_dir', None) if ctx is not None else None)


def _connection(paths, decl):
    """(connection, close it after use?) for a declaration's database;
    (None, False) when the archive has no such file."""
    from artifact_runner import open_db_readonly
    db_path = _db_path(paths, decl)
    if db_path is None:
        return None, False
    attach = {schema: _attach_path(paths, k) for schema, k in _decl(decl, 'sql_attach', {}).items()}
    attach = {schema: path for schema, path in attach.items() if path}
    cache_key = (db_path, tuple(sorted(attach.items())))
    session = _SESSION.get()
    if session is not None and cache_key in session:
        return session[cache_key], False
    conn = open_db_readonly(db_path)
    try:
        for schema, path in attach.items():
            conn.execute(f"ATTACH DATABASE ? AS {schema}", (f"file:{path}?mode=ro",))
    except Exception:
        conn.close()
        raise
    if session is not None:
        session[cache_key] = conn
        return conn, False
    return conn, True


# ── Schema markers (owner, 2026-12-20) ──────────────────────────────────────
# For an app whose schema changes every version (Photos.sqlite), a query
# names its alternatives and the recipe picks what this database has:
#   FROM {ZASSET|ZGENERICASSET} a   the first table that exists; a name may
#                                   be a pattern ({ZCLOUD*}): the first
#                                   such table, by name, whose column
#                                   markers below all resolve
#   JOIN {ZEXTENDEDATTRIBUTES?} e   optional: the join is left out when the
#                                   table, or a column its ON clause names,
#                                   is not there (its columns are then NULL)
#   a.{ZASSET|ZASSETFORFACE}        the first column that exists (a pattern
#                                   must match exactly one column)
#   OPTIONAL(a.ZHIDDEN)             the column, or NULL when it is not there
#   {Z_<Album>ASSETS}, j.{Z_<Asset|GenericAsset>ASSETS}
#                                   a Core Data entity's number, read by its
#                                   name from Z_PRIMARYKEY (Core Data names
#                                   join tables and their columns after
#                                   entity numbers, which shift between
#                                   versions as entities are added); the
#                                   names are tried in order
# Each alias names one table in the whole query (CTEs included). Names are
# compared without case. A required table with no match is "no such
# table"; the run log lists the columns shown empty.

_JOIN_STOP = re.compile(r'(?i)\b(?:left|inner|cross|natural|join|where|group|order|limit|union)\b')
_TABLE_REF = re.compile(r'(?i)\b(from|join)\s+(\{[^{}]+\}|"?[A-Za-z_]\w*"?)(?:\s+(?:as\s+)?(?!on\b|left\b|join\b|inner\b|where\b|group\b|order\b)([A-Za-z_]\w*))?')
_COL_MARK = re.compile(r'\b([A-Za-z_]\w*)\.\{([^{}]+)\}')
_OPTIONAL = re.compile(r'(?i)\bOPTIONAL\(\s*([A-Za-z_]\w*)\.(\{[^{}]+\}|"?[A-Za-z_]\w*"?)\s*\)')
_PLAIN_COL = re.compile(r'\b([A-Za-z_]\w*)\.("?[A-Za-z_]\w*"?)')


def _split_alternatives(spec: str) -> list:
    """A marker's alternatives: split on '|' outside <Entity|Entity>."""
    out, cur, depth = [], '', 0
    for ch in spec:
        if ch == '<':
            depth += 1
        elif ch == '>':
            depth -= 1
        if ch == '|' and depth == 0:
            out.append(cur)
            cur = ''
        else:
            cur += ch
    return out + [cur]


def _has_markers(query: str) -> bool:
    return '{' in query or 'OPTIONAL(' in query.upper()


def _join_extent(query: str, start: int) -> int:
    """End of the join clause starting at *start* (before the next join,
    WHERE..., or the bracket that closes it)."""
    depth, i = 0, start
    first = True
    while i < len(query):
        ch = query[i]
        if ch == '(':
            depth += 1
        elif ch == ')':
            if depth == 0:
                return i
            depth -= 1
        elif depth == 0 and not first:
            m = _JOIN_STOP.match(query, i)
            if m and (i == 0 or not (query[i - 1].isalnum() or query[i - 1] == '_')):
                return i
        first = False
        i += 1
    return i


def resolve_markers(conn, query: str):
    """(*query* with its schema markers resolved against *conn*, [columns
    shown empty])."""
    import fnmatch
    if not _has_markers(query):
        return query, []
    tables = sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"))
    by_lower = {t.lower(): t for t in tables}
    cache = {}

    def columns(table):
        if table not in cache:
            try:
                cache[table] = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
            except sqlite3.Error:
                cache[table] = []
        return cache[table]

    entities = None

    def expand(name):
        """The literal names an <Entity> name stands for, in the listed order."""
        nonlocal entities
        m = re.search(r'<([^<>]+)>', name)
        if not m:
            return [name]
        if entities is None:
            try:
                entities = {}
                for ent, ent_name in conn.execute('SELECT Z_ENT, Z_NAME FROM Z_PRIMARYKEY'):
                    entities.setdefault(str(ent_name).lower(), []).append(ent)
            except sqlite3.Error:
                entities = {}
        out = []
        for ent_name in m.group(1).split('|'):
            for ent in entities.get(ent_name.strip().lower(), []):
                out += expand(name[:m.start()] + str(ent) + name[m.end():])
        return out

    def pick_column(table, spec):
        """The column of *table* for a column spec (alternatives, patterns), or None."""
        cols = columns(table)
        for alt in [x for a in _split_alternatives(spec) for x in expand(a.strip().strip('"'))]:
            if any(c in alt for c in '*?['):
                hits = [c for c in cols if fnmatch.fnmatchcase(c.upper(), alt.upper())]
                if len(hits) == 1:
                    return hits[0]
            else:
                hit = next((c for c in cols if c.lower() == alt.lower()), None)
                if hit:
                    return hit
        return None

    refs = []                                   # (match, keyword, spec, alias)
    for m in _TABLE_REF.finditer(query):
        refs.append((m, m.group(1).lower(), m.group(2), m.group(3) or m.group(2).strip('{}"')))
    alias_table = {}                            # alias -> actual table (None: left out)
    optional_joins = []
    for m, kw, spec, alias in refs:
        if not spec.startswith('{'):
            alias_table[alias] = by_lower.get(spec.strip('"').lower(), spec.strip('"'))
            continue
        body = spec[1:-1]
        optional = body.endswith('?')
        alts = [x for a in _split_alternatives(body.rstrip('?')) for x in expand(a.strip())]
        marks = [cm.group(2) for cm in _COL_MARK.finditer(query) if cm.group(1) == alias]
        chosen = None
        for alt in alts:
            names = ([t for t in tables if fnmatch.fnmatchcase(t.upper(), alt.upper())]
                     if any(c in alt for c in '*?[') else
                     [by_lower[alt.lower()]] if alt.lower() in by_lower else [])
            chosen = next((t for t in names if all(pick_column(t, mk) for mk in marks)), None)
            if chosen:
                break
        if chosen is None and not optional:
            raise sqlite3.OperationalError(f"no such table: {body.rstrip('?')}")
        alias_table[alias] = chosen
        if optional:
            optional_joins.append((m, alias))

    # An optional join whose ON clause names a missing table or column is left out.
    drop = []
    for m, alias in optional_joins:
        start = m.start()
        lead = re.search(r'(?i)\b(left|inner|cross)\s+(outer\s+)?$', query[:start])
        start = lead.start() if lead else start
        end = _join_extent(query, m.end())
        clause = query[m.end():end]
        ok = alias_table.get(alias) is not None
        if ok:
            for cm in _COL_MARK.finditer(clause):
                t = alias_table.get(cm.group(1))
                if t is None or (cm.group(1) in alias_table and not pick_column(t, cm.group(2))):
                    ok = False
            for pm in _PLAIN_COL.finditer(clause):
                a, col = pm.group(1), pm.group(2).strip('"')
                if a not in alias_table:
                    continue
                t = alias_table[a]
                if t is None or (t in tables and not pick_column(t, col)):    # a WITH table is not checked
                    ok = False
        if not ok:
            alias_table[alias] = None
            drop.append((start, end))
    for start, end in sorted(drop, reverse=True):
        query = query[:start] + ' ' + query[end:]

    empty = []

    def optional_col(m):
        alias, spec = m.group(1), m.group(2).strip('{}"')
        t = alias_table.get(alias, '')
        if t and t not in tables:               # a WITH table: as written
            return f'{alias}."{spec}"'
        col = pick_column(t, spec) if t else None
        if col is None:
            if alias in alias_table:
                empty.append(f"{alias}.{spec}")
                return 'NULL'
            return f'{alias}."{spec}"'
        return f'{alias}."{col}"'
    query = _OPTIONAL.sub(optional_col, query)

    def column_mark(m):
        alias, spec = m.group(1), m.group(2)
        t = alias_table.get(alias)
        col = pick_column(t, spec) if t else None
        return f'{alias}."{col or _split_alternatives(spec)[0].strip()}"'
    query = _COL_MARK.sub(column_mark, query)

    def table_mark(m):
        kw, spec, alias = m.group(1), m.group(2), m.group(3)
        if not spec.startswith('{'):
            return m.group(0)
        name = alias_table.get(alias or spec.strip('{}'))
        return f'{kw} "{name}"' + (f' {alias}' if alias else '')
    query = _TABLE_REF.sub(table_mark, query)
    return query, empty


def _check_compiles(conn, query):
    """SQLite compiles the resolved query without running it (EXPLAIN); a
    column it does not find was not marked OPTIONAL, and the error says so."""
    try:
        conn.execute('EXPLAIN ' + query)
    except sqlite3.OperationalError as error:
        if 'no such column' in str(error):
            raise sqlite3.OperationalError(f"{error} (not in this version and not marked OPTIONAL)") from error
        raise


def sql_report_rows(paths, decl, missing=()) -> list:
    """The rows of a report declaring the SQLite recipe (*decl*: the report
    module, or its globals(), or a module dict of the same declarations).
    When the query cannot run on this version (its table is not there, or
    an sql_optional query fails) the result is *missing*: [] unless the
    caller passes e.g. None to tell "not readable" from "no rows"."""
    missing = [] if missing == () else missing
    from artifact_runner import log_note
    key = _decl(decl, 'sql_file') or _decl(decl, 'sql_archive_file')
    if isinstance(key, (list, tuple)):
        key = key[0]
    queries = _decl(decl, 'sql_query')
    queries = [queries] if isinstance(queries, str) else list(queries)
    labels = _decl(decl, 'sql_labels', {})
    linked = _decl(decl, 'sql_paths', {})
    conn, close = _connection(paths, decl)
    if conn is None:
        log_note(f"{key}: not in this extraction; nothing read")
        return missing
    try:
        last = None
        failed = []
        for i, query in enumerate(queries, 1):
            try:
                marked = _has_markers(query)
                query, empty = resolve_markers(conn, query)
                if empty:
                    log_note(f"{key}: not in this version, shown empty: {', '.join(dict.fromkeys(empty))}")
                if marked:
                    _check_compiles(conn, query)
                cur = conn.execute(query)
            except sqlite3.OperationalError as error:   # a column or table this version lacks
                last = error
                failed.append(f"query {i}: {error}")
                continue
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, values)) for values in cur.fetchall()]
            if len(queries) > 1:
                log_note(f"{key}: used query {i} of {len(queries)}"
                         + (f" ({'; '.join(failed)})" if failed else ""))
            if linked:
                from artifact_runner import archive_path_of
            blob_files = _decl(decl, 'sql_blob_files', {})
            media_links = _decl(decl, 'sql_media_links', {})
            for row in rows:
                for col, (source, how) in linked.items():
                    row[col] = archive_path_of(paths, row.get(source), how)
                for col, (source, name) in blob_files.items():
                    row[col] = save_blob(paths, row.get(source), name.format(**row))
                for col, (source, table, column, rowid) in media_links.items():
                    from artifact_runner import embedded_media_path
                    row[col] = embedded_media_path(paths, key, table, column, row.get(rowid), row.get(source))
                apply_labels(row, labels)
            made = {**linked, **{c: (v[0],) for c, v in blob_files.items()},
                    **{c: (v[0],) for c, v in media_links.items()}, **labels}
            order = column_order(cols, made)
            return [{k: row[k] for k in order} for row in rows] if order != cols else rows
        if last is not None and 'no such table' in str(last):
            log_note(f"{key}: {last}; nothing read (an app version without that table)")
            return missing
        if last is not None and _decl(decl, 'sql_optional'):
            log_note(f"{key}: {last}; nothing read (an optional lookup)")
            return missing
        raise sqlite3.OperationalError(f"no query of this report runs on this database: {last}")
    finally:
        if close:
            conn.close()


def save_blob(paths, blob, name: str) -> str:
    """*blob* written as *name* in the report's own folder; its path, ''
    when there is no BLOB, no folder or it cannot be written."""
    import os
    folder = paths.get('_parser_files_dir')
    if not folder or not blob or not isinstance(blob, (bytes, bytearray, str)):
        return ''
    data = blob.encode('utf-8') if isinstance(blob, str) else bytes(blob)
    dest = os.path.join(folder, os.path.basename(name))
    try:
        os.makedirs(folder, exist_ok=True)
        with open(dest, 'wb') as f:
            f.write(data)
    except OSError:
        return ''
    return dest


def column_order(cols: list, made: dict) -> list:
    """The query's columns with each made column ({column: (source, ...)},
    labels and paths) right after its source, or in its place when it has
    the source's name: a report's column order is the query's."""
    after: dict = {}
    for col, spec in made.items():
        if col not in cols:
            after.setdefault(spec[0], []).append(col)
    order = []
    def place(c):
        order.append(c)
        for m in after.pop(c, []):
            place(m)            # a column made from a made column follows it
    for c in cols:
        place(c)
    return order + [c for rest in after.values() for c in rest]


def lookup(file_key: str, query, attach: dict | None = None) -> dict:
    """The declaration of a lookup: a query of *file_key* whose columns feed
    run() (sql_lookup), that the report can do without (sql_optional: a
    table or column a version lacks is a run-log line and no rows);
    *attach* as sql_attach."""
    decl = {"sql_file": file_key, "sql_query": query, "sql_lookup": True, "sql_optional": True}
    if attach:
        decl["sql_attach"] = dict(attach)
    return decl


def without_working_columns(rows: list) -> list:
    """Drop the columns whose name starts with '_' (values a recipe used to
    make another column, e.g. a label's source): for a report with no
    run() of its own (artifact_runner)."""
    for row in rows:
        for key in [k for k in row if k.startswith('_')]:
            del row[key]
    return rows


def default_record_source(decl):
    """Record hex for a report declaring sql_table: its rows' raw_rowid in
    that table of its sql_file, named as the report."""
    return [{'label': _decl(decl, 'name') or _decl(decl, 'sql_table'), 'file_key': _decl(decl, 'sql_file'),
             'table': _decl(decl, 'sql_table'), 'rowid_fields': ['raw_rowid']}]


def _split_top(text: str, sep: str = ',') -> list:
    """Split on *sep* outside brackets and quotes."""
    out, cur, depth, quote = [], '', 0, None
    for ch in text:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        elif ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ''
        else:
            cur += ch
    out.append(cur)
    return [p.strip() for p in out if p.strip()]


def _flatten(text: str):
    """*text* with each top-level bracketed part replaced by __SUBn__, and
    the parts (outside quotes)."""
    out, parts, depth, quote, cur = '', [], 0, None, ''
    for ch in text:
        if quote:
            if depth:
                cur += ch
            else:
                out += ch
            if ch == quote:
                quote = None
            continue
        if ch in "'\"":
            quote = ch
        if ch == '(':
            depth += 1
            if depth == 1:
                cur = ''
                continue
        elif ch == ')':
            depth -= 1
            if depth == 0:
                out += f'__SUB{len(parts)}__'
                parts.append(cur)
                continue
        if depth:
            cur += ch
        else:
            out += ch
    return out, parts


def _select_parts(query: str):
    """(select list, FROM part with brackets flattened, the bracketed
    parts) of a SELECT, split at its own FROM; None when not parsed."""
    import re
    q = re.sub(r'\s+', ' ', query).strip()
    flat, parts = _flatten(q)
    m = re.match(r'(?is)^select (.*?) from (.*)$', flat)
    if not m:
        return None
    select = re.sub(r'__SUB(\d+)__', lambda x: f'({parts[int(x.group(1))]})', m.group(1))
    rest = re.split(r'(?i)\b(where|group by|order by|limit|union)\b', m.group(2))[0]
    return select, rest, parts


def _first_table(query: str):
    """The first table a SELECT reads (through a bracketed SELECT in its
    FROM), or None."""
    import re
    got = _select_parts(query)
    if not got:
        return None
    tm = re.match(r'\s*(?:__SUB(\d+)__|([A-Za-z_]\w*))', got[1])
    if not tm:
        return None
    return _first_table(got[2][int(tm.group(1))]) if tm.group(1) else tm.group(2)


def select_columns(query: str) -> dict:
    """{(table, column): report name} for the plain columns a query selects
    (a column, or COALESCE(column, a quoted or number constant)), table aliases resolved (a
    bracketed SELECT in the FROM stands for the table it reads); a
    computed value is not listed (it is not that column's value); a table
    joined twice (a row and its parent) keeps its first use. For the
    check that a deleted-records report names the same database column the
    way its main report does. Simple SELECTs only: {} when not parsed."""
    import re
    got = _select_parts(query)
    if not got:
        return {}
    select, rest, parts = got
    aliases, first = {}, None
    for tm in re.finditer(r'(?i)(?:^|\bjoin\b|,)\s*(?:[A-Za-z_]\w*\.)?(__SUB\d+__|[A-Za-z_][\w]*)(?:\s+(?:as\s+)?(?!on\b|left\b|join\b|inner\b|where\b)([A-Za-z_]\w*))?', rest):
        table, alias = tm.group(1), tm.group(2) or tm.group(1)
        sub = re.match(r'__SUB(\d+)__$', table)
        if sub:
            table = _first_table(parts[int(sub.group(1))])
            if table is None:
                continue
        aliases[alias] = table
        first = first or table
    out = {}
    for item in _split_top(select):
        am = re.match(r'(?is)^(.*?)\s+as\s+([A-Za-z_]\w*)$', item)
        expr, name = (am.group(1).strip(), am.group(2)) if am else (item, None)
        om = re.match(r'(?is)^optional\(\s*(.*?)\s*\)$', expr)     # a schema marker: still that column
        if om:
            expr = om.group(1)
        cm = re.match(r"(?i)^(?:coalesce\(\s*)?(?:([A-Za-z_]\w*)\.)?([A-Za-z_]\w*)\s*(?:,\s*(?:'[^']*'|-?\d+(?:\.\d+)?)\s*\))?$", expr)
        if not cm or cm.group(2).lower() in ('null',):
            continue
        tbl = aliases.get(cm.group(1), cm.group(1)) if cm.group(1) else first
        col = cm.group(2)
        name = name or col
        if not name.startswith('_'):
            out.setdefault((tbl, col), name)    # a table joined twice: its first use is the primary
    return out
