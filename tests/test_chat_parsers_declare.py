"""The chat parsers' chat_groups declarations (what Chat Groups and the red
flags read through chat_messages.load_chat_messages), and the loader itself.
The parser checks were in the AI chat summary tests until those features
were removed (2026-12-05)."""
import os
import sqlite3

import chat_messages

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_chats_are_grouped_named_and_ordered(tmp_path):
    db = sqlite3.connect(tmp_path / 'caseresults.db')
    db.execute('CREATE TABLE artifact_chat (chat TEXT, contact TEXT, direction TEXT, '
               'message TEXT, sender TEXT, ts INTEGER, event TEXT, media TEXT)')
    rows = [('a', 'Alex', 'Incoming', 'hi', 'Alex (1@s.whatsapp.net)', 2000, '', ''),
            ('a', 'Alex', 'Sent', 'hello', '', 1000, '', ''),
            ('b', 'Bo', 'Incoming', '', 'Bo', 1500, 'Call', 'x.jpg'),
            ('', None, 'System', 'joined', '', None, '', '')]
    db.executemany('INSERT INTO artifact_chat VALUES (?,?,?,?,?,?,?,?)', rows)
    db.commit()
    db.close()
    decl = {'key': 'chat', 'name': 'contact', 'participants': 'sender', 'message': 'message',
            'time': 'ts', 'media': 'media', 'system': ('System',)}
    chats = chat_messages.load_chat_messages(str(tmp_path), 'chat', decl, {'ts': 'ms'})
    assert set(chats) == {'a', 'b', ''}
    a = chats['a']
    assert a['name'] == 'Alex'
    assert [m['speaker'] for m in a['messages']] == ['Me', 'Alex']        # oldest first
    assert a['messages'][0]['text'] == 'hello'                             # control char gone
    assert a['messages'][0]['time'] == '1970-01-01 00:00:01 UTC'
    b = chats['b']['messages'][0]
    assert b['media'] and b['event'] == 'Call'
    assert chats['']['messages'][0]['speaker'] == 'System'
    only = chat_messages.load_chat_messages(str(tmp_path), 'chat', decl, {'ts': 'ms'}, only_key='b')
    assert set(only) == {'b'}


def test_chat_parsers_keep_their_own_words_out_of_the_message():
    """Every chat parser that counts calls reads a separate column, and none
    finds media by a prefix the parser wrote into the text."""
    import importlib.util
    for platform, name in (("android", "whatsapp"), ("android", "groupme"), ("android", "burner"),
                           ("android", "line"), ("android", "viber")):
        path = os.path.join(ROOT, "artifacts", platform, f"{name}.py")
        spec = importlib.util.spec_from_file_location(f"{platform}_{name}_decl", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        decl = mod.chat_groups
        assert decl.get("call_field") == "event", name
        assert not decl.get("media_prefixes"), name


def test_chat_parsers_with_system_rows_declare_a_system_direction():
    """App events (WhatsApp group lines, LINE type 33, iOS WhatsApp type 6)
    are Direction System, so Chat Groups and the red flags never count them as sent."""
    import importlib.util
    for platform, name in (("android", "whatsapp"), ("android", "line"),
                           ("android", "groupme"), ("ios", "whatsapp")):
        path = os.path.join(ROOT, "artifacts", platform, f"{name}.py")
        spec = importlib.util.spec_from_file_location(f"{platform}_{name}_sys", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert "System" in mod.chat_groups.get("system", ()), (platform, name)
