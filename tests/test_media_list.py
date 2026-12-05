"""The Media Browser's active list, now made off the window
(media_viewer._media_list_compute, 2026-12-05), is exactly what the
window-thread version made: duplicates collapsed, seen files left out,
the kind filter and its stable sort, and the same three counts."""
import os
import random

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import media_viewer as mv  # noqa: E402

KIND_TYPES = {'graphics': frozenset({'Graphic'}), 'video': frozenset({'Video'}),
              'picture': frozenset({'Picture'})}


def _old(paths, hide_dups, dup_files, hide_seen, seen, kind, overrides, meta, key, desc):
    """The previous _recompute_media_all_paths, as it was (window thread)."""
    if hide_dups and dup_files:
        kept, deduped = set(), []
        for p in paths:
            info = dup_files.get(p)
            if info is not None:
                if info['md5'] in kept:
                    continue
                kept.add(info['md5'])
            deduped.append(p)
    else:
        deduped = list(paths)
    out = {'hidden_by_dup': len(paths) - len(deduped)}
    ps = [p for p in deduped if p not in seen] if hide_seen else deduped
    out['hidden_by_seen'] = len(deduped) - len(ps)
    if kind != 'all':
        before = len(ps)
        ps = [p for p in ps if mv._kind_of(p, overrides, KIND_TYPES) == kind]
        out['hidden_by_type'] = before - len(ps)
        ps.sort(key=lambda p: meta.get(p, {}).get(key) or 0, reverse=desc)
    else:
        out['hidden_by_type'] = 0
    out['paths'] = ps
    return out


def test_same_list_and_counts_as_before(monkeypatch):
    import off_window
    monkeypatch.setattr(off_window, 'CHUNK', 13)       # many chunks
    rnd = random.Random(5)
    exts = ['.jpg', '.heic', '.png', '.gif', '.mov', '.mp4', '']
    paths = [f'd{k % 9}/f{k}{rnd.choice(exts)}' for k in range(400)]
    overrides = {p: rnd.choice(['Picture', 'Video', 'Graphic']) for p in paths if '.' not in p[-5:]}
    meta = {p: {'mtime': rnd.randrange(20), 'size': rnd.randrange(5)} for p in paths}
    dup_files = {p: {'md5': f'm{rnd.randrange(60)}'} for p in paths if rnd.random() < 0.4}
    seen = {p for p in paths if rnd.random() < 0.2}
    for hide_dups in (False, True):
        for hide_seen in (False, True):
            for kind in ('all', 'picture', 'video', 'graphics'):
                for key, desc in (('mtime', True), ('size', True), ('size', False)):
                    spec = {'paths': paths, 'hide_dups': hide_dups, 'dup_files': dup_files,
                            'hide_seen': hide_seen, 'seen': seen, 'kind': kind,
                            'overrides': overrides, 'metadata': meta,
                            'kind_types': KIND_TYPES, 'sort_key': key, 'sort_desc': desc}
                    assert mv._media_list_compute(spec) == _old(
                        paths, hide_dups, dup_files, hide_seen, seen, kind, overrides,
                        meta, key, desc), (hide_dups, hide_seen, kind, key, desc)
