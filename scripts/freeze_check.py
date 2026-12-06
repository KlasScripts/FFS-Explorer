"""Release gate: open a test case in the app and fail on any window freeze.

    venv/Scripts/python scripts/freeze_check.py --zip <FFS zip> --case <case dir>
        [--exe <ffs-explorer.exe>] [--limit 0.25] [--processing-limit 1.0]
        [--settle 6] [--out result.json] [--search-term password]
        [--run-parsers safari_cache_pages,...] [--process-case]

Without --exe the source app (ffs-explorer.py) is run with this Python.
The app is started with --freeze-check (app/freeze_check.py): it opens the
case, walks the main views, and writes every freeze over --limit with the
step and the window thread's stack.

Two limits (owner, 2026-12-06): --limit for every step where the examiner
uses the window (no stutter at all), --processing-limit for the processing
steps they wait on (starting, opening the case and its background jobs): a
short stall there is acceptable, well short of a busy cursor. Exit code 0 =
no freeze over its step's limit, 1 = freezes (listed), 2 = the run did not
finish.

Use an existing, processed case of a public test image, or a new folder for
a first open (it opens Process Case, which the check closes, or with
--process-case runs with its default stages and waits for). The run adds
the zip to the app's recent archives, as opening it by hand would.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--zip', required=True)
    ap.add_argument('--case', required=True)
    ap.add_argument('--exe')
    ap.add_argument('--limit', type=float, default=0.25)
    ap.add_argument('--processing-limit', type=float, default=1.0)
    ap.add_argument('--settle', type=float, default=6)
    ap.add_argument('--out')
    ap.add_argument('--timeout', type=float, default=1800)
    ap.add_argument('--search-term', default='password')
    ap.add_argument('--run-parsers', default='', help='comma-separated script names')
    ap.add_argument('--process-case', action='store_true')
    a = ap.parse_args()
    out = a.out or os.path.join(tempfile.mkdtemp(prefix='freeze_check_'), 'result.json')
    plan_path = out + '.plan.json'
    with open(plan_path, 'w', encoding='utf-8') as f:
        json.dump({'zip': a.zip, 'case_dir': a.case, 'out': out,
                   'limit_s': a.limit, 'processing_limit_s': a.processing_limit,
                   'settle_s': a.settle, 'search_term': a.search_term,
                   'run_parsers': [p for p in a.run_parsers.split(',') if p],
                   'process_case': a.process_case}, f)
    if os.path.exists(out):
        os.remove(out)
    cmd = ([a.exe] if a.exe else [sys.executable, os.path.join(ROOT, 'ffs-explorer.py')])
    cmd += ['--freeze-check', plan_path]
    t0 = time.monotonic()
    try:
        subprocess.run(cmd, cwd=os.path.dirname(a.exe) if a.exe else ROOT, timeout=a.timeout)
    except subprocess.TimeoutExpired:
        print(f'FAILED: the app did not finish in {a.timeout:.0f} s')
        return 2
    if not os.path.exists(out):
        print('FAILED: no result written (the app crashed or was closed)')
        return 2
    with open(out, encoding='utf-8') as f:
        r = json.load(f)
    limit = r['limit_s']
    plimit = r.get('processing_limit_s', limit)
    processing = set(r.get('processing_steps', ()))
    print(f"version {r.get('version', '?')}, limit {limit} s using the window, "
          f"{plimit} s in processing steps, {round(time.monotonic() - t0)} s in all")
    for s in r['steps']:
        stalls = [f for f in r['freezes'] if f['step'] == s['step']]
        lim = plimit if s['step'] in processing else limit
        over = [f for f in stalls if f.get('over_limit', f['seconds'] >= lim)]
        mark = ''
        if stalls:
            mark = (f"  {len(over)} over {lim} s" if over else f"  within {lim} s")
            mark += (f" ({len(stalls)} stall(s) over {limit} s, longest "
                     f"{max(f['seconds'] for f in stalls):.2f} s)")
        kind = 'processing' if s['step'] in processing else 'using'
        print(f"  {s['seconds']:7.1f} s  {kind:10}  {s['step']}{mark}  [{s.get('shown', '')}]")
    for d in r['dialogs_closed']:
        print(f'  dialog closed: {d}')
    for n in r['notes']:
        print(f'  note: {n}')
    for f in sorted(r['freezes'], key=lambda f: -f['seconds']):
        tag = 'OVER LIMIT' if f.get('over_limit', True) else 'within its step limit'
        print(f"\n[{f['step']}] ({tag}) {f['where']}")
    n_over = sum(1 for f in r['freezes'] if f.get('over_limit', True))
    print(f"\n{'PASSED' if r['passed'] else 'FAILED'}: {n_over} freeze(s) over their step's "
          f"limit ({len(r['freezes'])} stall(s) over {limit} s in all, longest "
          f"{r['longest_s']:.2f} s)  (result: {out})")
    return 0 if r['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
