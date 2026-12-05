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
