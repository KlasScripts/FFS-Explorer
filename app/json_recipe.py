"""json_recipe.py — the JSON recipe (owner, 2026-12-20): a report declares
its JSON file, where its rows are and which values are its columns; this
reads it. The declarations (app/report_api.py) are the plist recipe's, read
the same way (plist_recipe.tree_rows / document_rows):

    json_file     the `files` key of the JSON file
    json_rows     the key path of the rows ('*' every value, "children**"
                  every node down a key at any depth)
    json_where    {key: value} a row must have (e.g. {"type": "url"})
    json_columns  {column: what}: the plist recipe's ("A/B", "A|B", ":int",
                  ":json", "key(n)", "ancestors(name)", "path()",
                  "offset()", "size()", ...)

A file that is not JSON is a run-log line and no rows. A report declaring
json_rows and no run() gets run() from here (artifact_runner). Qt-free.
"""


def json_report_rows(paths, decl, missing=()) -> list:
    import json

    from artifact_runner import log_note
    from plist_recipe import document_rows, tree_rows
    missing = [] if missing == () else missing
    get = (lambda k, d=None: decl.get(k, d)) if isinstance(decl, dict) else \
          (lambda k, d=None: getattr(decl, k, d))
    key = get('json_file')
    path = paths.get(key)
    if not path:
        return missing
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        log_note(f"{path} is not JSON ({exc}); nothing read from it")
        return missing
    found = tree_rows(data, get('json_rows') or '')
    if found is None:
        log_note(f"{path}: {get('json_rows')!r} is not an array or a dict; nothing read from it")
        return missing
    where = get('json_where') or {}
    found = [f for f in found if all(f[1].get(k) == v for k, v in where.items())]
    return document_rows(paths, get, key, path, found, get('json_columns') or {})
