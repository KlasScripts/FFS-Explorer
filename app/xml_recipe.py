"""xml_recipe.py — the XML recipe (owner, 2026-12-20): a report declares its
XML file (text or Android ABX), which elements are its rows and which of
their attributes are its columns; this reads it (xml_spans, so each row
keeps its element's bytes in the file for Record hex). The declarations
(app/report_api.py):

    xml_file     the `files` key of the XML file
    xml_rows     an ElementTree path from the root: each element it finds is
                 a row (".//snoozed-notifications/*",
                 ".//setting[@name='android_id']")
    xml_columns  {column: what}: "@name" an attribute ('' when absent),
                 "@name:int" its whole-number value ('' when not one),
                 "tag()" the element's name, "text()" its text,
                 "other(@a,@b)" every other attribute as "name=value; ..."

Every row also gets raw_ui_path (the file, for Record hex) and raw_offset /
raw_length (the element's bytes). A file that does not parse is a run-log
line and no rows. A report declaring xml_rows and no run() gets run() from
here (artifact_runner). Qt-free.
"""
import re


def _value(elem, what: str):
    if what == 'tag()':
        return elem.tag
    if what == 'text()':
        return (elem.text or '').strip()
    other = re.fullmatch(r'other\((.*)\)', what)
    if other:
        skip = {a.strip().lstrip('@') for a in other.group(1).split(',') if a.strip()}
        return "; ".join(f"{name}={value}" for name, value in sorted(elem.attrib.items())
                         if name not in skip)
    m = re.fullmatch(r'@([^:]+)(?::(int))?', what)
    if not m:
        raise ValueError(f"xml_columns: {what!r} is not @name, @name:int, tag(), text() or other(...)")
    value = elem.get(m.group(1), '')
    if m.group(2) == 'int':
        try:
            return int(value)
        except (TypeError, ValueError):
            return ''
    return value


def xml_report_rows(paths, decl, missing=()) -> list:
    """The rows of a report declaring the XML recipe (*decl*: the report
    module, its globals(), or a dict of the same declarations). A file that
    does not parse gives *missing*: [] unless the caller passes e.g. None
    to tell "not readable" from "no rows"."""
    missing = [] if missing == () else missing
    from artifact_runner import log_note
    from xml_spans import parse_with_spans, span_fields

    get = (lambda k, d=None: decl.get(k, d)) if isinstance(decl, dict) else \
          (lambda k, d=None: getattr(decl, k, d))
    key = get('xml_file')
    path = paths[key]
    with open(path, 'rb') as handle:
        raw = handle.read()
    try:
        root, spans = parse_with_spans(raw)
    except Exception as exc:
        log_note(f"{path} could not be parsed ({exc}); nothing read from it")
        return missing
    ui_path = f"{paths['_app_base_ui_path']}/{_file_name(get, key)}"
    columns = get('xml_columns') or {}
    rows = []
    for elem in root.iterfind(get('xml_rows')):
        row = {col: _value(elem, what) for col, what in columns.items()}
        row['raw_ui_path'] = ui_path
        row.update(span_fields(spans, elem))
        rows.append(row)
    return rows


def _file_name(get, key):
    """The declared files entry of *key* (its path below the app folder)."""
    files = dict(get('optional_files') or {})
    files.update(get('files') or {})
    return files[key].lstrip('/')
