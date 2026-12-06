"""The .zcd is written streamed from the archive (zip_cd_cache.save, never
the whole central directory in memory, 2026-12-05) and holds exactly the
payload the in-memory version made, for a plain and a ZIP64 directory."""
import zipfile

import zip_cd_cache as zc


def _zip(path, n):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_STORED) as z:
        for k in range(n):
            z.writestr(f'd{k % 50}/f{k}.txt', b'x' * (k % 7))


def test_streamed_zcd_is_the_same_payload(tmp_path):
    for n in (300, 70_000):                 # 70,000 > 65,535: ZIP64 end records
        zp = tmp_path / f'a{n}.zip'
        _zip(zp, n)
        case = tmp_path / f'case{n}'
        case.mkdir()
        seen = []
        assert zc.save(str(zp), str(case), progress_cb=lambda d, t: seen.append((d, t)))
        with open(zc.cache_path(str(zp), str(case)), 'rb') as f:
            data = f.read()
        assert data == zc._MAGIC + zc._extract_cd_payload(str(zp))
        assert seen and seen[-1][0] == seen[-1][1]
        with zipfile.ZipFile(zp) as z:
            n_entries = len(z.infolist())
        assert len(zc.load(str(zp), str(case))) == n_entries


def test_not_a_zip_leaves_no_file(tmp_path):
    bad = tmp_path / 'bad.zip'
    bad.write_bytes(b'not a zip at all')
    case = tmp_path / 'case'
    case.mkdir()
    assert zc.save(str(bad), str(case)) is False
    assert not list(case.iterdir())


def test_offset_order_check_matches_the_loop():
    """_strictly_increasing gives the plain loop's answer at chunk edges."""
    from array import array
    import random
    rnd = random.Random(4)
    for n in (0, 1, 2, 5, 9, 10, 11, 30):
        base = sorted(rnd.sample(range(1000), n))
        cases = [base]
        if n > 1:
            for k in range(n - 1):
                bad = list(base)
                bad[k + 1] = bad[k]                     # equal neighbours
                cases.append(bad)
        for c in cases:
            offs = array('Q', c)
            want = not any(offs[k] >= offs[k + 1] for k in range(len(offs) - 1))
            for chunk in (1, 3, 10, 50_000):
                assert zc._strictly_increasing(offs, chunk) == want, (c, chunk)
