"""Run Artifact Parsers: the parsers a case has are worked out once and kept
in casecache.db, so the dialog opens at once, also on a reopened case."""
import types

import artifact_viewer as av


class _Table:
    def __init__(self, path, n):
        self.path, self.n_files = path, n


class _Names(set):
    def __init__(self, names, path='files-abc.ffsfiles'):
        super().__init__(names)
        self.table = _Table(path, len(names))


def _fake(monkeypatch, calls):
    import artifact_runner
    mods = [("sms_messages", types.SimpleNamespace(name="SMS")),
            ("whatsapp", types.SimpleNamespace(name="WhatsApp"))]
    monkeypatch.setattr(artifact_runner, "load_artifacts", lambda platform: (mods, []))

    def matched(platform, zip_names, adapter, guid):
        calls.append(1)
        return [mods[0]], []
    import artifact_run                 # parsers_for_case_saved looks it up here (split step 3b)
    monkeypatch.setattr(artifact_run, "parsers_for_case", matched)
    return mods


def test_the_list_is_worked_out_once_and_read_back(tmp_path, monkeypatch):
    calls = []
    mods = _fake(monkeypatch, calls)
    names = _Names({"a", "b"})
    adapter = types.SimpleNamespace(format="cellebrite", user_prefix="", sys_prefix="", old_layout=False)
    first = av.parsers_for_case_saved(str(tmp_path), "ios", names, adapter, {})
    again = av.parsers_for_case_saved(str(tmp_path), "ios", names, adapter, {})
    assert first[0] == again[0] == [mods[0]]
    assert len(calls) == 1


def test_a_different_file_list_or_script_works_it_out_again(tmp_path, monkeypatch):
    import artifact_runner
    calls = []
    _fake(monkeypatch, calls)
    adapter = types.SimpleNamespace(format="cellebrite", user_prefix="", sys_prefix="", old_layout=False)
    av.parsers_for_case_saved(str(tmp_path), "ios", _Names({"a"}), adapter, {})
    av.parsers_for_case_saved(str(tmp_path), "ios", _Names({"a"}, path='files-new.ffsfiles'), adapter, {})
    assert len(calls) == 2
    monkeypatch.setattr(artifact_runner, "_scripts_signature", lambda platform: (("x.py", 1, 2),))
    av.parsers_for_case_saved(str(tmp_path), "ios", _Names({"a"}, path='files-new.ffsfiles'), adapter, {})
    assert len(calls) == 3


def test_no_file_table_saves_nothing(tmp_path, monkeypatch):
    calls = []
    _fake(monkeypatch, calls)
    for _ in range(2):
        av.parsers_for_case_saved(str(tmp_path), "ios", {"a"}, None, {})
    assert len(calls) == 2


def test_a_menu_click_while_it_is_on_its_way_shows_the_dialog_when_it_arrives(monkeypatch):
    import off_window
    runs = []
    monkeypatch.setattr(off_window, "run", lambda key, fn, *a, done, failed, still_valid: runs.append(done))
    shown, messages = [], []
    host = types.SimpleNamespace(
        zip_path="x.zip", _case_dir="/case", zip_names={"a"}, guid_to_bundle={}, _adapter=None,
        _is_android_archive=lambda: False,
        status_bar=types.SimpleNamespace(showMessage=messages.append, clearMessage=lambda: None),
        _show_artifact_runner=lambda is_android, matched: shown.append(matched))
    find = av.ArtifactViewerMixin._art_find_runner_parsers
    find(host, show=False)           # case opened: started, nothing shown
    find(host, show=True)            # menu click while it runs: no second run
    assert len(runs) == 1 and shown == []
    runs[0]((["sms"], []))
    assert shown == [(["sms"], [])]
    find(host, show=True)            # later clicks: from what was kept
    assert len(runs) == 1 and len(shown) == 2


def test_a_background_find_alone_never_opens_the_dialog(monkeypatch):
    import off_window
    runs = []
    monkeypatch.setattr(off_window, "run", lambda key, fn, *a, done, failed, still_valid: runs.append(done))
    shown = []
    host = types.SimpleNamespace(
        zip_path="x.zip", _case_dir="/case", zip_names={"a"}, guid_to_bundle={}, _adapter=None,
        _is_android_archive=lambda: False,
        status_bar=types.SimpleNamespace(showMessage=lambda m: None, clearMessage=lambda: None),
        _show_artifact_runner=lambda is_android, matched: shown.append(matched))
    av.ArtifactViewerMixin._art_find_runner_parsers(host, show=False)
    runs[0]((["sms"], []))
    assert shown == []
