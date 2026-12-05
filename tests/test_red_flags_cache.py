"""Red flags kept per report (chat_flags.fingerprint / cache_get / cache_put):
a kept result is used only while everything it depends on is unchanged, and
a chat key keeps its type through the saved JSON."""
import os
import sqlite3

import chat_flags


def _case(tmp_path, n):
    case = str(tmp_path)
    c = sqlite3.connect(os.path.join(case, 'caseresults.db'))
    c.execute('DROP TABLE IF EXISTS artifact_demo')
    c.execute('CREATE TABLE artifact_demo (raw_chat_id, message)')
    c.executemany('INSERT INTO artifact_demo VALUES (?,?)', [(i % 3, f'm{i}') for i in range(n)])
    c.commit()
    c.close()
    return case


def test_kept_flags_follow_the_report(tmp_path):
    case = _case(tmp_path, 10)
    fp = chat_flags.fingerprint(case, 'demo')
    assert chat_flags.cache_get(case, 'demo', fp) is None
    flags = {0: {'score': 3, 'name': 'Test Group'}, 'abc': {'score': 0, 'name': ''}}
    chat_flags.cache_put(case, 'demo', fp, flags)
    assert chat_flags.cache_get(case, 'demo', fp) == flags          # int key stays int
    assert chat_flags.fingerprint(case, 'demo') == fp     # nothing changed
    _case(tmp_path, 11)                                              # the report re-run
    fp2 = chat_flags.fingerprint(case, 'demo')
    assert fp2 != fp and chat_flags.cache_get(case, 'demo', fp2) is None


def test_flags_are_scored_from_the_report(tmp_path, monkeypatch):
    """compute_for_report: the report's chats (chat_messages) scored by the
    keyword lists, each with its chat name; no local AI involved."""
    import types
    import artifact_runner
    import keyword_lists
    case = str(tmp_path)
    c = sqlite3.connect(os.path.join(case, 'caseresults.db'))
    c.execute('CREATE TABLE artifact_chat (chat TEXT, contact TEXT, direction TEXT, message TEXT, ts INTEGER)')
    c.executemany('INSERT INTO artifact_chat VALUES (?,?,?,?,?)', [
        ('a', 'Alex', 'Incoming', 'how old are you', 1000),
        ('a', 'Alex', 'Incoming', 'send me a pic', 1060),
        ('a', 'Alex', 'Incoming', "don't tell your parents", 1120),
        ('b', 'Bo', 'Incoming', 'see you at practice', 2000)])
    c.commit()
    c.close()
    mod = types.SimpleNamespace(chat_groups={'key': 'chat', 'name': 'contact', 'message': 'message',
                                             'time': 'ts'}, timestamp_fields={'ts': 's'})
    monkeypatch.setattr(artifact_runner, 'list_artifacts', lambda platform: [('chat', mod)])
    monkeypatch.setattr(keyword_lists, 'enabled_terms', lambda: [
        {'term': 'how old are you', 'category': 'Age', 'list': 'grooming'},
        {'term': 'send me a pic', 'category': 'Pictures / camera', 'list': 'grooming'},
        {'term': "don't tell", 'category': 'Secrecy', 'list': 'grooming'}])
    flags = chat_flags.compute_for_report(case, 'chat', 'ios', {})
    assert set(flags) == {'a', 'b'}
    assert flags['a']['name'] == 'Alex' and flags['a']['score'] > 0
    assert not flags['b']['score']
    assert 'meaning' not in flags['a']
