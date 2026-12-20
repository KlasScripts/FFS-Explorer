"""plist_recipe.py — the plist recipe (owner, 2026-12-20): a report declares
its plist file, where its rows are and which values are its columns; this
reads it (artifact_runner.decode_plist_blob: binary, XML or keyed archive).
The declarations (app/report_api.py):

    plist_file     the `files` key of the plist
    plist_rows     the key path ("A/B") of the rows: an array (each dict in
                   it a row) or a dict (each dict value a row); "" the root
    plist_columns  {column: what}, read from each row:
                     "A/B"     the value at that key path (None if absent)
                     "A|B"     the first of these key paths that is there
                     "A||B"    the first of them with a value (not empty)
                     ":date"   a date as Unix seconds (None if not a date)
                     ":text"   bytes as UTF-8 text, else hex; '' if not text
                     ":count"  how many items a list has (0 if not a list)
                     ":empty"  '' when the key is not there (else as stored)
                     "key()"   the row's key in a dict of rows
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
    raise ValueError(f"plist_columns: unknown conversion ':{how}'")


def _column(row, key, what: str, ui_path: str):
    if what == 'key()':
        return key
    if what == 'path()':
        return ui_path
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
    found = _at(data, where) if data is not None else _ABSENT
    if isinstance(found, list):
        items = [(None, item) for item in found]
    elif isinstance(found, dict):
        items = list(found.items())
    else:
        log_note(f"{path}: {'no plist' if data is None else repr(where) + ' is not an array or a dict'}; "
                 "nothing read from it")
        return missing
    files = dict(get('optional_files') or {})
    files.update(get('files') or {})
    ui_path = f"{paths.get('_app_base_ui_path', '')}/{files.get(key, '').lstrip('/')}"
    columns = get('plist_columns') or {}
    return [{col: _column(row, k, what, ui_path) for col, what in columns.items()}
            for k, row in items if isinstance(row, dict)]
