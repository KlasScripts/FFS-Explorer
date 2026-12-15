"""crash_dump: a real access violation and a real abort, each in a child
process, leave a minidump the reader script can read (Windows only)."""
import os
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='Windows crash dumps')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STAMP = '20261215-000000-1'


def _crash_child(tmp_path, how):
    code = (
        'import sys, os, faulthandler\n'
        f'sys.path.insert(0, {os.path.join(ROOT, "app")!r})\n'
        'import crash_dump\n'
        f'assert crash_dump.install({str(tmp_path)!r}, {STAMP!r})\n'
        f'faulthandler.enable(file=open({str(tmp_path / "raw.txt")!r}, "w"), all_threads=True)\n'
        + ('crash_dump.force_crash_for_test()\n' if how == 'crash' else 'os.abort()\n'))
    return subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=120)


def _read(dump):
    out = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'read_crash_dump.py'),
                          str(dump)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    return out.stdout


def test_an_access_violation_writes_a_dump_with_the_fault(tmp_path):
    result = _crash_child(tmp_path, 'crash')
    assert result.returncode & 0xFFFFFFFF == 0xC0000005
    dump = tmp_path / f'crash-{STAMP}.dmp'
    assert dump.read_bytes()[:4] == b'MDMP'
    # faulthandler still wrote the Python stacks first
    assert 'access violation' in (tmp_path / 'raw.txt').read_text(encoding='utf-8')
    text = _read(dump)
    assert 'Exception 0xc0000005 access violation' in text
    assert 'reading address 0x0' in text
    assert '<- crashed' in text


def test_an_abort_writes_a_dump(tmp_path):
    result = _crash_child(tmp_path, 'abort')
    assert result.returncode == 3
    dump = tmp_path / f'crash-{STAMP}.dmp'
    assert dump.read_bytes()[:4] == b'MDMP'
    assert 'Thread' in _read(dump)


def test_only_the_newest_dumps_are_kept(tmp_path):
    import time
    sys.path.insert(0, os.path.join(ROOT, 'app'))
    import crash_dump
    for i in range(7):
        p = tmp_path / f'crash-2026121{i}-000000-1.dmp'
        p.write_bytes(b'MDMP')
        os.utime(p, (time.time() - 100 + i, time.time() - 100 + i))
    (tmp_path / 'crash.dmp').write_bytes(b'MDMP')       # not ours: left alone
    crash_dump.prune(str(tmp_path), keep=5)
    left = sorted(p.name for p in tmp_path.glob('crash-*.dmp'))
    assert left == [f'crash-2026121{i}-000000-1.dmp' for i in range(2, 7)]
    assert (tmp_path / 'crash.dmp').exists()


def test_a_crash_inside_qts_event_loop_writes_a_dump(tmp_path):
    """As the app runs: handlers set, a window shown, the filter set again
    (startup_log.window_shown), then a crash in a slot Qt calls from exec()."""
    pytest.importorskip('PySide6')
    code = (
        'import sys, faulthandler\n'
        f'sys.path.insert(0, {os.path.join(ROOT, "app")!r})\n'
        'import crash_dump\n'
        f'crash_dump.install({str(tmp_path)!r}, {STAMP!r})\n'
        'faulthandler.enable()\n'
        'from PySide6.QtCore import QTimer\n'
        'from PySide6.QtWidgets import QApplication, QDialog\n'
        'app = QApplication([])\n'
        'crash_dump.reinstall()\n'
        'dlg = QDialog()\n'
        'QTimer.singleShot(200, crash_dump.force_crash_for_test)\n'
        'QTimer.singleShot(10000, app.quit)\n'
        'dlg.exec()\n')
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, timeout=120)
    assert result.returncode & 0xFFFFFFFF == 0xC0000005
    text = _read(tmp_path / f'crash-{STAMP}.dmp')
    assert 'access violation' in text
    assert 'Qt6' in text          # the crashed thread's stack runs through Qt's event loop
