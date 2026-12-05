"""selection_state: the ticked files keep their folders counted through every
change, and the scope and half ticks made from those folders are exactly
what the file-by-file versions made (FastZipBrowser before 2026-12-05)."""
import random

import selection_state as ss


def _parent(p):
    return p.rsplit('/', 1)[0] if '/' in p else ''


def _top_scope_paths(scope):
    # same result as ffs-explorer._top_scope_paths
    if '' in scope:
        return ['']
    out = []
    for p in scope:
        cur, covered = p, False
        while '/' in cur:
            cur = cur.rsplit('/', 1)[0]
            if cur in scope:
                covered = True
                break
        if not covered:
            out.append(p)
    return out


def _old_scope(folders, files):
    scope = set(folders)
    for path in files:
        scope.add(_parent(path))
    return scope


def _old_partial(checked, files):
    partial = set()
    for p in list(_top_scope_paths(checked)) + list(files):
        cur = p
        while True:
            cur = _parent(cur)
            if cur in checked or cur in partial:
                break
            partial.add(cur)
            if cur == '':
                break
    return partial


def _paths(rnd, n):
    out = []
    for _ in range(n):
        depth = rnd.randrange(1, 5)
        out.append('/'.join(f'd{rnd.randrange(3)}' for _ in range(depth - 1)) +
                   ('/' if depth > 1 else '') + f'f{rnd.randrange(40)}')
    return out


def test_parents_stay_right_through_every_change():
    rnd = random.Random(7)
    sel = ss.FileSelection(_paths(rnd, 30))
    plain = set(sel)
    ops = ['add', 'discard', 'update', 'difference_update', 'clear', 'ior', 'isub',
           'iand', 'ixor', 'intersection_update', 'pop', 'remove']
    for _ in range(600):
        op = rnd.choice(ops)
        batch = _paths(rnd, rnd.randrange(0, 15))
        if op == 'add':
            sel.add(batch[0] if batch else 'x'); plain.add(batch[0] if batch else 'x')
        elif op == 'discard':
            p = rnd.choice(sorted(plain)) if plain and rnd.random() < .7 else 'nope'
            sel.discard(p); plain.discard(p)
        elif op == 'remove' and plain:
            p = rnd.choice(sorted(plain)); sel.remove(p); plain.remove(p)
        elif op == 'pop' and plain:
            plain.discard(sel.pop())
        elif op == 'update':
            sel.update(batch, iter(batch[:2])); plain.update(batch)
        elif op == 'difference_update':
            gone = batch + sorted(plain)[:3]
            sel.difference_update(gone); plain.difference_update(gone)
        elif op == 'clear' and rnd.random() < .05:
            sel.clear(); plain.clear()
        elif op == 'ior':
            sel |= set(batch); plain |= set(batch)
        elif op == 'isub':
            sel -= set(sorted(plain)[:4]); plain -= set(sorted(plain)[:4])
        elif op == 'iand':
            keep = set(sorted(plain)[::2]) | set(batch)
            sel &= keep; plain &= keep
        elif op == 'ixor':
            sel ^= set(batch); plain ^= set(batch)
        elif op == 'intersection_update':
            keep = set(sorted(plain)[1::2])
            sel.intersection_update(keep); plain.intersection_update(keep)
        assert set(sel) == plain and isinstance(sel, ss.FileSelection)
        want = {}
        for p in plain:
            want[_parent(p)] = want.get(_parent(p), 0) + 1
        assert dict(sel.parents) == want


def test_scope_and_half_ticks_match_the_file_by_file_versions():
    rnd = random.Random(11)
    for _ in range(300):
        files = ss.FileSelection(_paths(rnd, rnd.randrange(0, 25)))
        folders = set()
        for p in _paths(rnd, rnd.randrange(0, 6)):
            folders.add(_parent(p))
            if rnd.random() < .1:
                folders.add('')
        assert ss.scope_of(folders, files) == _old_scope(folders, files)
        assert ss.partial_folders_of(folders, files, _top_scope_paths(folders)) == \
            _old_partial(folders, files)


def test_new_sets_from_operators_are_plain():
    sel = ss.FileSelection(['a/b', 'a/c'])
    assert type(sel | {'x'}) is set and type(sel.copy()) is set
    import pickle
    back = pickle.loads(pickle.dumps(sel))
    assert back == sel and dict(back.parents) == {'a': 2}
