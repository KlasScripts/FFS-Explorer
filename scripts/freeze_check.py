"""Release gate: open a test case in the app and fail on any window freeze.

    venv/Scripts/python scripts/freeze_check.py --zip <FFS zip> --case <case dir>
        [--exe <ffs-explorer.exe>] [--limit 0.25] [--settle 6] [--out result.json]

Without --exe the source app (ffs-explorer.py) is run with this Python.
The app is started with --freeze-check (app/freeze_check.py): it opens the
case, walks the main views, and writes every freeze over the limit with the
step and the window thread's stack. Exit code 0 = no freeze over the limit,
1 = freezes (listed), 2 = the run did not finish.

Use an existing, processed case of a public test image (a new case opens
Process Case, which the check closes). The run adds the zip to the app's
recent archives, as opening it by hand would.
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
    ap.add_argument('--settle', type=float, default=6)
    ap.add_argument('--out')
    ap.add_argument('--timeout', type=float, default=1800)
    a = ap.parse_args()
    out = a.out or os.path.join(tempfile.mkdtemp(prefix='freeze_check_'), 'result.json')
    plan_path = out + '.plan.json'
    with open(plan_path, 'w', encoding='utf-8') as f:
        json.dump({'zip': a.zip, 'case_dir': a.case, 'out': out,
                   'limit_s': a.limit, 'settle_s': a.settle}, f)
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
    print(f"version {r.get('version', '?')}, limit {r['limit_s']} s, "
          f"{round(time.monotonic() - t0)} s in all")
    for s in r['steps']:
        n = [f for f in r['freezes'] if f['step'] == s['step']]
        mark = f"  {len(n)} freeze(s), longest {max(f['seconds'] for f in n):.2f} s" if n else ''
        print(f"  {s['seconds']:7.1f} s  {s['step']}{mark}  [{s.get('shown', '')}]")
    for d in r['dialogs_closed']:
        print(f'  dialog closed: {d}')
    for n in r['notes']:
        print(f'  note: {n}')
    for f in sorted(r['freezes'], key=lambda f: -f['seconds']):
        print(f"\n[{f['step']}] {f['where']}")
    print(f"\n{'PASSED' if r['passed'] else 'FAILED'}: {len(r['freezes'])} freeze(s) "
          f"over {r['limit_s']} s, longest {r['longest_s']:.2f} s  (result: {out})")
    return 0 if r['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
