"""B-86: the window reads bookmarks and seen files as one row, not one row
at a time (each step gives up Python's lock), with the same results."""
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]


def test_same_results_in_one_row(tmp_path):
    import db_utils as d
    conn = d._open_results_db(str(tmp_path))
    odd = ["a/it's \"quoted\" \\ back.jpg", 'a/\u00e6\u00f8\u00e5 \U0001F600.png', 'b/new\nline.jpg']
    paths = [f'm/p{i}.jpg' for i in range(500)] + odd
    g1 = d.save_bookmark_group(conn, 'one', color='#111111')
    g2 = d.save_bookmark_group(conn, 'two', color='#222222')
    d.save_bookmark_entries(conn, g2, [(p, p) for p in paths])
    d.save_bookmark_entries(conn, g1, [(p, p) for p in paths[:10]])
    d.mark_media_seen(conn, paths)
    conn.execute("UPDATE bookmark_entries SET bookmarked_at='2020-01-01 00:00:00' "
                 "WHERE ui_path='m/p7.jpg'")
    conn.commit()
    steps = []
    real = conn

    class Count:                      # rows handed over one by one
        def execute(self, *a):
            rows = real.execute(*a).fetchall()
            steps.append(len(rows))
            return type('C', (), {'fetchone': lambda s: rows[0], 'fetchall': lambda s: rows,
                                  '__iter__': lambda s: iter(rows)})()
    c = Count()
    assert d.load_all_bookmarked_paths(c) == set(paths) == d.load_seen_media_paths(c)
    assert d.load_bookmark_colors(c)['m/p1.jpg'] == '#111111'
    assert d.load_bookmark_colors_multi(c)['m/p1.jpg'] == ['#111111', '#222222']
    assert d.load_bookmark_colors(c)[odd[1]] == '#222222'
    entries = d.load_bookmark_entries(c, g2)
    assert {e['ui_path'] for e in entries} == set(paths) and entries[0]['ui_path'] == 'm/p7.jpg'
    assert steps and max(steps) == 1
    conn.close()
