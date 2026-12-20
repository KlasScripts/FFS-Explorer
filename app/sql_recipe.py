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

When a query fails only because its table is not in the database, the run
log says so and the report has no rows (an app version without it).

A column whose name starts with '_' is a working value (a label's source):
it is dropped from the rows of a report with no run() of its own.

Qt-free.
"""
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


def sql_report_rows(paths, decl) -> list:
    """The rows of a report declaring the SQLite recipe (*decl*: the report
    module, or its globals())."""
    from artifact_runner import log_note, open_db_readonly
    key = _decl(decl, 'sql_file')
    queries = _decl(decl, 'sql_query')
    queries = [queries] if isinstance(queries, str) else list(queries)
    labels = _decl(decl, 'sql_labels', {})
    linked = _decl(decl, 'sql_paths', {})
    conn = open_db_readonly(paths[key])
    try:
        for schema, file_key in _decl(decl, 'sql_attach', {}).items():
            conn.execute(f"ATTACH DATABASE ? AS {schema}", (f"file:{paths[file_key]}?mode=ro",))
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
        raise sqlite3.OperationalError(f"no query of this report runs on this database: {last}")
    finally:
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


def select_columns(query: str) -> dict:
    """{(table, column): report name} for the plain columns a query selects
    (a column, or COALESCE(column, constant)), table aliases resolved; a
    computed value is not listed (it is not that column's value); a table
    joined twice (a row and its parent) keeps its first use. For the
    check that a deleted-records report names the same database column the
    way its main report does. Simple SELECTs only: {} when not parsed."""
    import re
    q = re.sub(r'\s+', ' ', query).strip()
    m = re.match(r'(?is)^select (.*?) from (.*)$', q)
    if not m:
        return {}
    select, rest = m.group(1), m.group(2)
    rest = re.split(r'(?i)\b(where|group by|order by|limit|union)\b', rest)[0]
    aliases, first = {}, None
    for tm in re.finditer(r'(?i)(?:^|\bjoin\b|,)\s*([A-Za-z_][\w]*)(?:\s+(?:as\s+)?(?!on\b|left\b|join\b|inner\b|where\b)([A-Za-z_]\w*))?', rest):
        table, alias = tm.group(1), tm.group(2) or tm.group(1)
        aliases[alias] = table
        first = first or table
    out = {}
    for item in _split_top(select):
        am = re.match(r'(?is)^(.*?)\s+as\s+([A-Za-z_]\w*)$', item)
        expr, name = (am.group(1).strip(), am.group(2)) if am else (item, None)
        cm = re.match(r'(?i)^(?:coalesce\(\s*)?(?:([A-Za-z_]\w*)\.)?([A-Za-z_]\w*)\s*(?:,\s*[^,()]+\))?$', expr)
        if not cm or cm.group(2).lower() in ('null',):
            continue
        tbl = aliases.get(cm.group(1), cm.group(1)) if cm.group(1) else first
        col = cm.group(2)
        name = name or col
        if not name.startswith('_'):
            out.setdefault((tbl, col), name)    # a table joined twice: its first use is the primary
    return out
