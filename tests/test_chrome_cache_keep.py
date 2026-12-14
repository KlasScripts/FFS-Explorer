"""Chrome Cache - Media and - Pages (2026-12-13, speed only): one parse of
the cache per run (paths['_run_shared']), and each report writes only its
own files (keep=), with the same rows as writing both."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'app'), ROOT]

import chrome_cache as cc

PAGE = b"<html><head><title>T</title></head><body>" + b"x" * 200 + b"<img src='a.png'></body></html>"


class _Ad:
    def resolve(self, p):
        return p


def _fake_parse(calls):
    def parsed(paths, ui_prefix, phys_prefix):
        shared = paths.get("_run_shared")
        key = ("chrome_cache_parsed", phys_prefix)
        if shared is not None and key in shared:
            return shared.pop(key)
        calls.append(1)
        page = {"url": "https://s/p", "content_type": "text/html", "body": PAGE,
                "headers": {}, "_ui_path": ui_prefix + "p_0"}
        img = {"url": "https://s/a.png", "content_type": "image/png", "body": b"\x89PNG..",
               "headers": {}, "_ui_path": ui_prefix + "a_0"}
        idx = {e["url"]: e for e in (page, img)}
        refs = {id(page): cc.find_referenced_urls(PAGE, page["url"])}
        out = ([page, img], idx, refs, {page["url"]: "T"}, {page["url"]: ["https://s/a.png"]},
               {"https://s/a.png": [page["url"]]})
        if shared is not None:
            shared[key] = out
        return out
    return parsed


def _paths(tmp_path, name, shared):
    d = tmp_path / name
    d.mkdir()
    return {"_zip_names": ["x"], "_read_zip_bytes": lambda n: None, "_app_base_ui_path": "data/data/c",
            "_parser_files_dir": str(d), "_adapter": _Ad(), "_run_shared": shared}, d


def test_each_report_writes_its_own_files_and_rows_match(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(cc, "_parsed_cache", _fake_parse(calls))
    shared = {}
    pm, dm = _paths(tmp_path, "media", shared)
    pp, dp = _paths(tmp_path, "pages", shared)
    media = cc.parse_all_entries(pm, keep="media")
    pages = cc.parse_all_entries(pp, keep="pages")
    assert len(calls) == 1 and not shared            # parsed once, then let go
    assert not any(n.endswith(".mhtml") for n in os.listdir(dm))
    assert not any(n.endswith(".png") for n in os.listdir(dp))
    pb, db = _paths(tmp_path, "both", {})
    both = cc.parse_all_entries(pb, keep=None)
    m = {r["url"]: r for r in media}["https://s/a.png"]
    b = {r["url"]: r for r in both}["https://s/a.png"]
    assert os.path.basename(m["decoded_media_path"]) == os.path.basename(b["decoded_media_path"])
    p = {r["url"]: r for r in pages}["https://s/p"]
    q = {r["url"]: r for r in both}["https://s/p"]
    for k in ("references_found", "references_resolved", "render_note", "child_asset_urls", "title"):
        assert p[k] == q[k], k
    assert os.path.basename(p["reconstructed_mhtml_path"]) == os.path.basename(q["reconstructed_mhtml_path"])


def test_an_unreadable_reference_is_skipped_not_fatal():
    """2026-12-13: one malformed reference ("//[^/]*.(", a script's regular
    expression, on the iOS 16.5 image) made urljoin raise and stopped both
    Safari cache reports; it can't name a cached file, so it is skipped."""
    assert cc._join("https://a.com/x", "//[^/]*.(") is None
    assert cc._join("https://a.com/x", "/img/b.png") == "https://a.com/img/b.png"
    html = b'<img src="//[bad"><img src="/ok.png">'
    assert cc.find_referenced_urls(html, "https://a.com/p") == ["https://a.com/ok.png"]
    import safari_cache
    assert safari_cache._urls_in_html(b'<img srcset="//[x 1x, /y.png 2x">', "https://a.com/p") >= {"https://a.com/y.png"}
    assert safari_cache._urls_in_text(b'var r = "/[^/]*"; f("/api.json")', "https://a.com/p") >= {"https://a.com/api.json"}


def test_extract_candidate_finds_the_first_present_name(tmp_path):
    import zipfile
    from artifact_runner import _extract_candidate
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("data/b.db", b"B")
    dest = tmp_path / "out.db"
    with zipfile.ZipFile(z) as zf:
        assert not _extract_candidate(["data/none.db"], str(z), str(dest), zf)
        assert _extract_candidate(["data/none.db", "data/b.db"], str(z), str(dest), zf)
    assert dest.read_bytes() == b"B"
