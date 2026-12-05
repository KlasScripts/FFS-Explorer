"""B-99: the parser scripts' first load runs on a background thread at
startup, and loads never overlap (each records parser versions)."""
import threading
import time

import artifact_runner


def test_preload_loads_every_platform_in_the_background(monkeypatch):
    seen = []
    done = threading.Event()

    def fake(platform):
        seen.append((platform, threading.current_thread().name))
        if len(seen) == 2:
            done.set()
        return [], []
    monkeypatch.setattr(artifact_runner, '_load_artifacts', fake)
    monkeypatch.setattr(artifact_runner, '_LOADED', {})
    artifact_runner.preload_in_background()
    assert done.wait(5)
    assert [p for p, _t in seen] == ['ios', 'android']
    assert all(t == 'ffs-parser-preload' for _p, t in seen)


def test_loads_never_overlap(monkeypatch):
    running, most = [0], [0]

    def fake(platform):
        running[0] += 1
        most[0] = max(most[0], running[0])
        time.sleep(0.05)
        running[0] -= 1
        return [], []
    monkeypatch.setattr(artifact_runner, '_load_artifacts', fake)
    monkeypatch.setattr(artifact_runner, '_LOADED', {})
    ts = [threading.Thread(target=artifact_runner.load_artifacts, args=('ios',)) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(5)
    assert most[0] == 1


def test_real_list_is_the_same_after_preload():
    first = [sn for sn, _m in artifact_runner.list_artifacts('ios')]
    artifact_runner.preload_in_background(('ios',))
    time.sleep(0.5)
    assert [sn for sn, _m in artifact_runner.list_artifacts('ios')] == first


def test_list_is_kept_until_a_script_changes(monkeypatch, tmp_path):
    """Loaded once and kept (each load runs every script again, and the
    window asked for the list on every report click); a script added,
    edited or removed loads it again."""
    import os
    plat = tmp_path / 'ios'
    plat.mkdir()
    (plat / 'a.py').write_text("name = 'A'" + chr(10), encoding='utf-8')
    monkeypatch.setattr(artifact_runner, '_ARTIFACTS_DIR', str(tmp_path))
    monkeypatch.setattr(artifact_runner, '_LOADED', {})
    import parser_versions
    monkeypatch.setattr(parser_versions, 'check_version', lambda *a, **k: None)
    calls = []
    real = artifact_runner._load_artifacts
    monkeypatch.setattr(artifact_runner, '_load_artifacts',
                        lambda p: calls.append(p) or real(p))
    first = artifact_runner.list_artifacts('ios')
    again = artifact_runner.list_artifacts('ios')
    assert len(calls) == 1 and [m for _s, m in again] == [m for _s, m in first]
    (plat / 'b.py').write_text("name = 'B'" + chr(10), encoding='utf-8')
    assert [s for s, _m in artifact_runner.list_artifacts('ios')] == ['a', 'b']
    st = os.stat(plat / 'a.py')
    (plat / 'a.py').write_text("name = 'A2'" + chr(10), encoding='utf-8')
    os.utime(plat / 'a.py', ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    mods = dict(artifact_runner.list_artifacts('ios'))
    assert mods['a'].name == 'A2' and len(calls) == 3
    (plat / 'b.py').unlink()
    assert [s for s, _m in artifact_runner.list_artifacts('ios')] == ['a']
