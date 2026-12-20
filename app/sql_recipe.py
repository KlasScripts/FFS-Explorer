"""sql_recipe.py — the SQLite recipe (owner, 2026-12-19): a report declares
its database and its query; this runs it and returns the rows. The query
stays in the report, word for word, so what a report reads is visible there;
this only runs it. A report declaring sql_query and no run() gets run() from
here (artifact_runner); with sql_table its rows get Record hex with no
record_source. The declarations (app/report_api.py):

    sql_file    the `files` key of the database
    sql_query   the SELECT (its column names are the report's columns), or a
                list of them tried in order, newest schema first: the first
                that runs is used and the run log says which
    sql_table   the main table, for Record hex (select `rowid AS raw_rowid`)
    sql_attach  {schema name: `files` key}: another database of the report,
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
            conn.close()


def _connection(paths, decl):
    """(connection, close it after use?) for a declaration's database."""
    from artifact_runner import open_db_readonly
    attach = _decl(decl, 'sql_attach', {})
    cache_key = (paths[_decl(decl, 'sql_file')],
                 tuple(sorted((schema, paths[k]) for schema, k in attach.items())))
    session = _SESSION.get()
    if session is not None and cache_key in session:
        return session[cache_key], False
    conn = open_db_readonly(paths[_decl(decl, 'sql_file')])
    try:
        for schema, file_key in attach.items():
            conn.execute(f"ATTACH DATABASE ? AS {schema}", (f"file:{paths[file_key]}?mode=ro",))
    except Exception:
        conn.close()
        raise
    if session is not None:
        session[cache_key] = conn
        return conn, False
    return conn, True


def sql_report_rows(paths, decl) -> list:
    """The rows of a report declaring the SQLite recipe (*decl*: the report
    module, or its globals(), or a module dict of the same declarations)."""
    from artifact_runner import log_note
    key = _decl(decl, 'sql_file')
    queries = _decl(decl, 'sql_query')
    queries = [queries] if isinstance(queries, str) else list(queries)
    labels = _decl(decl, 'sql_labels', {})
    linked = _decl(decl, 'sql_paths', {})
    conn, close = _connection(paths, decl)
    try:
        last = None
        failed = []
        for i, query in enumerate(queries, 1):
            try:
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
            for row in rows:
                for col, (source, how) in linked.items():
                    row[col] = archive_path_of(paths, row.get(source), how)
                apply_labels(row, labels)
            order = column_order(cols, {**linked, **labels})
            return [{k: row[k] for k in order} for row in rows] if order != cols else rows
        if last is not None and 'no such table' in str(last):
            log_note(f"{key}: {last}; nothing read (an app version without that table)")
            return []
        if last is not None and _decl(decl, 'sql_optional'):
            log_note(f"{key}: {last}; nothing read (an optional lookup)")
            return []
        raise sqlite3.OperationalError(f"no query of this report runs on this database: {last}")
    finally:
        if close:
            conn.close()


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
        cm = re.match(r"(?i)^(?:coalesce\(\s*)?(?:([A-Za-z_]\w*)\.)?([A-Za-z_]\w*)\s*(?:,\s*(?:'[^']*'|-?\d+(?:\.\d+)?)\s*\))?$", expr)
        if not cm or cm.group(2).lower() in ('null',):
            continue
        tbl = aliases.get(cm.group(1), cm.group(1)) if cm.group(1) else first
        col = cm.group(2)
        name = name or col
        if not name.startswith('_'):
            out.setdefault((tbl, col), name)    # a table joined twice: its first use is the primary
    return out
