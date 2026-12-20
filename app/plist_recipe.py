"""plist_recipe.py — the plist recipe (owner, 2026-12-20): a report declares
its plist file, where its rows are and which values are its columns; this
reads it (artifact_runner.decode_plist_blob: binary, XML or keyed archive).
The declarations (app/report_api.py):

    plist_file     the `files` key of the plist
    plist_rows     the key path ("A/B") of the rows: an array (each dict in
                   it a row) or a dict (each dict value a row); "" the root;
                   '*' steps into every value ("A/*/*": key(1), key(2) are
                   the keys passed); "children**" ends it with every node
                   down that key at any depth (tree_rows)
    plist_columns  {column: what}, read from each row:
                     "A/B"     the value at that key path (None if absent)
                     "A|B"     the first of these key paths that is there
                     "A||B"    the first of them with a value (not empty)
                     ":date"   a date as Unix seconds (None if not a date)
                     ":text"   bytes as UTF-8 text, else hex; '' if not text
                     ":count"  how many items a list has (0 if not a list)
                     ":int"    a whole number (None if not one)
                     ":json"   the value as JSON text
                     ":empty"  '' when the key is not there (else as stored)
                     "key()"   the row's key in a dict of rows ("key(n)":
                               the key passed at the n-th '*')
                     "ancestors(name)"  the name values of the nodes above
                               a "**" row, joined with " / "
                     "offset()" / "size()"  0 and the file's length (the
                               whole file, for Record hex)
                     "path()"  the plist's archive path (for Record hex)
                     "none()"  a column run() fills in (kept in its place)
A plist that does not decode, or whose rows are not an array or a dict, is
a run-log line and no rows (missing=None tells it from no rows). A report
declaring plist_rows and no run() gets run() from here (artifact_runner).
Qt-free.
"""
import datetime

_ABSENT = object()


def _at(node, path: str):
    for part in [p for p in path.split('/') if p]:
        if not isinstance(node, dict) or part not in node:
            return _ABSENT
        node = node[part]
    return node


def _convert(value, how):
    if how == 'date':
        if not isinstance(value, datetime.datetime):
            return None
        return (value if value.tzinfo else value.replace(tzinfo=datetime.timezone.utc)).timestamp()
    if how == 'text':
        if isinstance(value, (bytes, bytearray)):
            try:
                return bytes(value).decode('utf-8')
            except UnicodeDecodeError:
                return bytes(value).hex()
        return value if isinstance(value, str) else ''
    if how == 'count':
        return len(value) if isinstance(value, list) else 0
    if how == 'int':
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if how == 'json':
        import json
        return json.dumps(value, sort_keys=True)
    raise ValueError(f"columns: unknown conversion ':{how}'")


def _column(row, keys, what: str, ui_path: str, ancestors=(), size=None):
    if what == 'key()':
        return keys[-1] if keys else None
    if what.startswith('key(') and what.endswith(')'):
        n = int(what[4:-1])
        return keys[n - 1] if 0 < n <= len(keys) else None
    if what.startswith('ancestors(') and what.endswith(')'):
        field = what[len('ancestors('):-1]
        return " / ".join(str(a.get(field, '')) for a in ancestors)
    if what == 'path()':
        return ui_path
    if what == 'offset()':
        return 0
    if what == 'size()':
        return size
    if what == 'none()':
        return None
    spec, _, how = what.partition(':')
    empty = how == 'empty'
    if empty:
        how = ''
    if '||' in spec:
        value = next((v for v in (_at(row, p) for p in spec.split('||')) if v is not _ABSENT and v),
                     _ABSENT)
        if value is _ABSENT:                     # none has a value: the last one, as stored
            value = _at(row, spec.split('||')[-1])
    else:
        value = next((v for v in (_at(row, p) for p in spec.split('|')) if v is not _ABSENT), _ABSENT)
    if value is _ABSENT:
        value = '' if empty else None
    return _convert(value, how) if how else value


def tree_rows(data, where: str):
    """[(keys, row, ancestors)] of a decoded document (plist or JSON): *where*
    is a key path whose '*' parts step into every value of a dict or item of
    a list (their keys collected in order: key(1), key(2)...), and whose
    last part may end in '**' ("children**"): from the node reached so far,
    every node down that key, at any depth, with the nodes above it
    (ancestors). A row is a dict; None when the path does not lead to a
    collection."""
    parts = [p for p in where.split('/') if p]
    recurse = parts[-1][:-2] if parts and parts[-1].endswith('**') else None
    if recurse is not None:
        parts = parts[:-1]
    level = [((), data)]
    for part in parts:
        nxt = []
        for keys, node in level:
            if part == '*':
                items = (node.items() if isinstance(node, dict)
                         else enumerate(node) if isinstance(node, list) else ())
                nxt += [(keys + (k,), v) for k, v in items]
            elif isinstance(node, dict) and part in node:
                nxt.append((keys, node[part]))
        level = nxt
    if recurse is not None:
        out = []

        def walk(keys, node, above):
            if not isinstance(node, dict):
                return
            out.append((keys, node, above))
            for child in node.get(recurse) or ():
                walk(keys, child, above + (node,))
        for keys, node in level:
            walk(keys, node, ())
        return out
    if not parts or parts[-1] != '*':           # the path names a collection: its members are rows
        expanded = []
        for keys, node in level:
            if isinstance(node, list):
                expanded += [(keys, item, ()) for item in node]
            elif isinstance(node, dict):
                expanded += [(keys + (k,), v, ()) for k, v in node.items()]
            else:
                return None
        return [(k, r, a) for k, r, a in expanded if isinstance(r, dict)]
    return [(k, r, ()) for k, r in level if isinstance(r, dict)]


def plist_report_rows(paths, decl, missing=()) -> list:
    """The rows of a report declaring the plist recipe (*decl*: the report
    module, its globals(), or a dict of the same declarations)."""
    from artifact_runner import decode_plist_blob, log_note
    missing = [] if missing == () else missing
    get = (lambda k, d=None: decl.get(k, d)) if isinstance(decl, dict) else \
          (lambda k, d=None: getattr(decl, k, d))
    key = get('plist_file')
    path = paths.get(key)
    if not path:
        return missing
    with open(path, 'rb') as handle:
        data = decode_plist_blob(handle.read())
    where = get('plist_rows') or ''
    found = tree_rows(data, where) if data is not None else None
    if found is None:
        log_note(f"{path}: {'no plist' if data is None else repr(where) + ' is not an array or a dict'}; "
                 "nothing read from it")
        return missing
    return document_rows(paths, get, key, path, found, get('plist_columns') or {})


def document_rows(paths, get, key, path, found, columns) -> list:
    """The rows of tree_rows *found*, as the declared columns."""
    import os
    files = dict(get('optional_files') or {})
    files.update(get('files') or {})
    ui_path = f"{paths.get('_app_base_ui_path', '')}/{files.get(key, '').lstrip('/')}"
    size = os.path.getsize(path) if any(w == 'size()' for w in columns.values()) else None
    return [{col: _column(row, keys, what, ui_path, above, size) for col, what in columns.items()}
            for keys, row, above in found]
