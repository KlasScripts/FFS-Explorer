"""Run the test suite, each test file in a process of its own.

    venv/bin/python scripts/run_tests.py [-j 4] [--timeout 180] [files...]

A file that crashes the interpreter (Qt, a decoder) or hangs then fails on
its own instead of ending the whole run. Exit code 0 only when every file
passed. GitHub runs the same command (.github/workflows/checks.yml).

tests/known_failures.txt lists tests that fail for a known reason, one
pytest id a line with the reason after '#': they are run and reported, and
only they may fail. One that passes is named, so the line can be taken out."""
import argparse
import glob
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KNOWN = os.path.join(ROOT, 'tests', 'known_failures.txt')
RESULT = re.compile(r'^(FAILED|ERROR|PASSED) (tests/\S+?\.py(?:::[^\n]*?)?)(?: - .*)?$', re.M)


def known_failures() -> set:
    """The ids for this platform: 'win32: tests/…' limits a line to one."""
    known = set()
    if os.path.exists(KNOWN):
        with open(KNOWN, encoding='utf-8') as f:
            for line in f:
                line = line.split('#')[0].strip()
                platform, sep, rest = line.partition(': ')
                if sep:
                    line = rest if platform == sys.platform else ''
                if line:
                    known.add(line)
    return known


def run_file(path: str, timeout: float) -> tuple:
    """(path, seconds, exit code or None when it hung, output)"""
    started = time.monotonic()
    env = dict(os.environ, QT_QPA_PLATFORM=os.environ.get('QT_QPA_PLATFORM', 'offscreen'),
               PYTHONUTF8='1')
    cmd = [sys.executable, '-m', 'pytest', '-q', '-rfEp', '-p', 'no:cacheprovider',
           # a hang: every thread's stack in the output, before the file is ended
           '-o', f'faulthandler_timeout={max(timeout - 10, 1):.0f}', path]
    try:
        done = subprocess.run(cmd, cwd=ROOT, env=env, timeout=timeout, text=True,
                              encoding='utf-8', errors='replace', check=False,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return path, time.monotonic() - started, done.returncode, done.stdout
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ''
        if isinstance(out, bytes):
            out = out.decode('utf-8', 'replace')
        return path, time.monotonic() - started, None, out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('files', nargs='*')
    ap.add_argument('-j', type=int, default=min(4, os.cpu_count() or 1))
    ap.add_argument('--timeout', type=float, default=180)
    args = ap.parse_args()
    files = [f.replace(os.sep, '/') for f in args.files] or sorted(
        os.path.relpath(p, ROOT).replace(os.sep, '/')
        for p in glob.glob(os.path.join(ROOT, 'tests', 'test_*.py')))
    known, passed, bad, excused, fixed = known_failures(), 0, [], [], []
    with ThreadPoolExecutor(args.j) as pool:
        for path, secs, code, out in pool.map(lambda f: run_file(f, args.timeout), files):
            found = RESULT.findall(out)
            passed += sum(kind == 'PASSED' for kind, _ in found)
            fixed += [t for kind, t in found if kind == 'PASSED' and t in known]
            failed = [t for kind, t in found if kind != 'PASSED']
            if code is None:
                failed.append(path)
                out += f'\n{path}: no end after {args.timeout:.0f} s\n'
            elif code not in (0, 1, 5) or (code == 1 and not failed):
                failed.append(path)          # the process itself died
                out += f'\n{path}: exit code {code}\n'
            new = [t for t in failed if t not in known]
            excused += [t for t in failed if t in known]
            bad += new
            if new:
                print(f'\n===== {path} ({secs:.0f} s)\n{out}', flush=True)
    print(f'\n{len(files)} files, {passed} tests passed, {len(bad)} failed, '
          f'{len(excused)} known failure(s)')
    for t in excused:
        print('  known :', t)
    for t in fixed:
        print('  passes now, take it out of known_failures.txt:', t)
    for t in bad:
        print('  FAILED:', t)
    return 1 if bad or not passed else 0


if __name__ == '__main__':
    sys.exit(main())
