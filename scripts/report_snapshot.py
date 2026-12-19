"""Run every report on a case, save its rows, and compare with an earlier run.

The safety net for shared code (owner, 2026-12-19): a change to a shared
reader or recipe can change every report built on it. Save a snapshot
before the change and compare after it: the compare lists exactly which
reports' rows changed, with examples, so nothing changes unseen.

    report_snapshot.py --zip EVIDENCE.zip --case CASE_COPY --out SNAP_DIR
    report_snapshot.py --zip EVIDENCE.zip --case CASE_COPY --out NEW_DIR --compare SNAP_DIR

CASE_COPY: a case folder already opened in FFS Explorer (its saved file list
is read). Use a copy: reports save the files they read under its
artifact_parser_files/. Nothing is written to the evidence zip or to
caseresults.db. Keep snapshots outside the repository (see
GROUND_TRUTH_CHECKPOINTS.md). Exit code: 0 same, 1 changed, 2 not run.
"""
import argparse
import collections
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]


def _open_case(zip_path, case_dir):
    """(adapter, guid map, zip view, platform) from the case folder alone."""
    from contextlib import closing
    from adapters.ffs import FfsAdapter
    from db_utils import _open_cache_db, load_guid_bundle_map
    from ffs_metadata import load_snapshot_from_case
    from zip_cd_cache import CachedZipView, load
    snap = load_snapshot_from_case(case_dir)
    if snap is None:
        sys.exit("No saved file list in that case folder: open it in FFS Explorer first.")
    fmt, user_pfx, sys_pfx, old_layout = snap['adapter']
    adapter = FfsAdapter(fmt, user_pfx, sys_pfx, bool(old_layout))
    with closing(_open_cache_db(case_dir)) as db:
        guid = load_guid_bundle_map(db)
    adapter.set_guid_map(guid, snap['folder_map'])
    platform = 'android' if adapter.is_android(snap['folder_map']) else 'ios'
    return adapter, guid, CachedZipView(zip_path, load(zip_path, case_dir)), platform


def _order(mods):
    """Reports another report needs come first; each main report is followed
    by its deleted-records reports (they read the files it extracted), as
    the app runs them."""
    by_name = dict(mods)
    needed = {getattr(m, 'requires_report', None) for _n, m in mods} - {None}
    deleted = {d.__name__ for _n, m in mods for d in (getattr(m, 'deleted_reports', None) or ())}
    mains = [n for n, _m in mods if n not in deleted]
    mains.sort(key=lambda n: (n not in needed, n))
    out = []
    for n in mains:
        out.append(n)
        out += [d.__name__ for d in (getattr(by_name[n], 'deleted_reports', None) or ())
                if d.__name__ in by_name]
    return out


def _norm(row, case_dir):
    text = json.dumps(row, sort_keys=True, default=str, ensure_ascii=False)
    return text.replace(case_dir, '<case>')


def snapshot(zip_path, case_dir, out_dir, only=None):
    from artifact_runner import load_artifacts, run_artifact, take_open_notes
    adapter, guid, zview, platform = _open_case(zip_path, case_dir)
    mods, errors = load_artifacts(platform)
    by_name = dict(mods)
    os.makedirs(out_dir, exist_ok=True)
    summary = {'_platform': platform, '_load_errors': errors}
    shared = {}
    for name in _order(mods):
        if only and name not in only:
            continue
        try:
            rows, err = run_artifact(name, by_name[name], zip_path, adapter, case_dir,
                                     zip_obj=zview, guid_to_bundle=guid, shared=shared)
        except Exception as exc:                       # a crash is a result too
            rows, err = [], f"{type(exc).__name__}: {exc}"
        take_open_notes()
        lines = sorted(_norm(r, case_dir) for r in rows or [])
        with open(os.path.join(out_dir, f"{name}.jsonl"), 'w', encoding='utf-8') as f:
            f.write('\n'.join(lines) + ('\n' if lines else ''))
        columns = list(dict.fromkeys(k for r in rows or [] for k in r))
        summary[name] = {'rows': len(lines), 'error': err or '', 'columns': columns,
                         'sha256': hashlib.sha256('\n'.join(lines).encode()).hexdigest()[:16]}
        print(f"{name:45s} {len(lines):7,d} rows {('ERROR ' + err[:60]) if err else ''}", flush=True)
    with open(os.path.join(out_dir, 'summary.json'), 'w', encoding='utf-8') as f:
        json.dump(summary, f, indent=1, sort_keys=True)
    return summary


def compare(old_dir, new_dir):
    """Print what changed; True if anything did."""
    old = json.load(open(os.path.join(old_dir, 'summary.json')))
    new = json.load(open(os.path.join(new_dir, 'summary.json')))
    changed = False
    names = sorted((set(old) | set(new)) - {'_platform', '_load_errors'})
    same = 0
    for name in names:
        o, n = old.get(name), new.get(name)
        if o is None or n is None:
            print(f"{name}: {'new report' if o is None else 'report gone'}")
            changed = True
            continue
        cols_moved = 'columns' in o and 'columns' in n and o['columns'] != n['columns']
        if o['sha256'] == n['sha256'] and o['error'] == n['error'] and not cols_moved:
            same += 1
            continue
        if cols_moved:
            print(f"{name}: column order {o['columns']} -> {n['columns']}")
            changed = True
            if o['sha256'] == n['sha256'] and o['error'] == n['error']:
                continue
        changed = True
        read = lambda d: collections.Counter(open(os.path.join(d, f"{name}.jsonl"), encoding='utf-8').read().splitlines())
        a, b = read(old_dir), read(new_dir)
        gone, added = a - b, b - a
        print(f"{name}: rows {o['rows']:,} -> {n['rows']:,}; {sum(gone.values()):,} gone, "
              f"{sum(added.values()):,} new" + (f"; error was {o['error']!r}, now {n['error']!r}"
                                                  if o['error'] != n['error'] else ''))
        for line in list(gone)[:2]:
            print(f"    gone: {line[:240]}")
        for line in list(added)[:2]:
            print(f"    new:  {line[:240]}")
    print(f"{same} of {len(names)} reports unchanged")
    return changed


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--zip', required=True)
    ap.add_argument('--case', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--compare', help='an earlier snapshot folder to compare with')
    ap.add_argument('--only', help='comma-separated report scripts (default: all)')
    a = ap.parse_args()
    only = set(a.only.split(',')) if a.only else None
    snapshot(os.path.abspath(a.zip), os.path.abspath(a.case), a.out, only)
    if a.compare:
        sys.exit(1 if compare(a.compare, a.out) else 0)


if __name__ == '__main__':
    main()
