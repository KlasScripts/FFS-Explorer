"""file_preview.py — FilePreviewMixin (inherited by FastZipBrowser): what a selection shows in the preview panel — routing a file, a virtual (LevelDB) entry, an embedded-media item or a nested-archive entry to the right viewer tab, text rendering, clearing and resyncing the previews. Moved verbatim from ffs-explorer.py (step 2j)."""
from segb_viewer import is_segb
from sqlite_viewer import _SQLITE_MAGIC
from zip_reader import read_nested_entry
import gzip
import json
import os
import startup_log
import xml.dom.minidom


_TEXT_RENDERABLE_EXTENSIONS = frozenset({
    'json', 'xml', 'plist', 'html', 'htm', 'xhtml',
    'txt', 'log', 'csv', 'md', 'yaml', 'yml', 'ini', 'conf', 'cfg',
    'js', 'ts', 'css', 'py', 'java', 'kt', 'swift', 'm', 'h', 'c', 'cpp',
})


class FilePreviewMixin:
    def _render_as_text(self, data: bytes, name: str) -> str | None:
        """Return a (possibly pretty-printed) string for *data*, or None if binary."""
        # A web cache record (any app) shows its own information.
        import chrome_cache
        if chrome_cache.looks_like_record(data):
            return chrome_cache.format_record_text(data)
        import webkit_cache
        import firefox_cache
        text = webkit_cache.format_record_text(data) or firefox_cache.format_entry_text(data)
        if text:
            return text
        if data[:6] == b'bplist':
            # Binary plist — not text at all, but decodable structured data.
            # artifact_runner.decode_plist_blob is the project's one real
            # plist decoder (plistlib, transparently unarchiving an
            # NSKeyedArchiver payload via nska_deserialize when present,
            # falling back to a tolerant binary-plist reader for a file
            # with one out-of-range CFDate poisoning the whole parse — see
            # that function's own docstring for a real example recovered
            # from this project's own test data) — reused here rather
            # than a second plist parser, same as every other caller.
            # json.dumps(default=str) covers whatever decode_plist_blob
            # hands back that isn't natively JSON-serializable (a
            # datetime.datetime from a CFDate field, raw bytes from an
            # NSData field) — stress-tested against 5,000+ real binary
            # plists from this project's own IOS17 JoshHickman archive
            # with zero json.dumps failures. A file decode_plist_blob
            # can't recover at all (rare — genuine corruption) falls
            # through to hex-only, same as before this existed.
            from artifact_runner import decode_plist_blob
            content = decode_plist_blob(data)
            if content is None:
                return None
            try:
                return json.dumps(content, indent=2, ensure_ascii=False, default=str)
            except Exception:
                return None

        if data[:4] == b'ABX\x00':
            # Android Binary XML — same idea as bplist above: not text,
            # but decodable structured data, via the vendored ccl_abx.py
            # (app/ccl_abx.py — see its own module docstring for two real
            # correctness fixes applied on top of the vendored original,
            # found and verified against ~500 real ABX files across this
            # project's own three Android test archives before this was
            # ever wired in here). Decoded to a plain xml.etree Element,
            # then serialized to ordinary XML bytes and REROUTED through
            # the exact same is_xml_content/minidom pretty-printer below
            # rather than a second pretty-printer — the decoded content
            # is real XML at that point, no different in shape from a
            # file that was never ABX-encoded to begin with. A file
            # ccl_abx can't decode at all (genuine corruption, past what
            # its own tolerant multi_root retry recovers) falls through
            # to hex-only, same degrade-gracefully shape as bplist above.
            from ccl_abx import abx_bytes_to_xml_root
            import xml.etree.ElementTree as _ET
            try:
                root = abx_bytes_to_xml_root(data)
                data = _ET.tostring(root, encoding='utf-8')
            except Exception:
                return None

        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        stripped = data.lstrip()
        is_json_content = stripped[:1] in (b'{', b'[')
        is_xml_content  = stripped[:1] == b'<'

        if ext not in _TEXT_RENDERABLE_EXTENSIONS and not is_json_content and not is_xml_content:
            return None

        try:
            text = data.decode('utf-8', errors='strict')
        except UnicodeDecodeError:
            if ext not in _TEXT_RENDERABLE_EXTENSIONS:
                return None
            text = data.decode('utf-8', errors='replace')

        if ext == 'json' or (ext not in _TEXT_RENDERABLE_EXTENSIONS and is_json_content):
            try:
                text = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
            except Exception:
                pass
        elif ext in ('xml', 'plist', 'html', 'htm', 'xhtml') or (
                ext not in _TEXT_RENDERABLE_EXTENSIONS and is_xml_content):
            try:
                dom = xml.dom.minidom.parseString(data)
                pretty = dom.toprettyxml(indent='  ')
                lines = pretty.splitlines()
                if lines and lines[0].startswith('<?xml') and not stripped.startswith(b'<?xml'):
                    pretty = '\n'.join(lines[1:]).lstrip('\n')
                text = pretty
            except Exception:
                pass

        return text

    def _load_file_preview(self, ui_path: str) -> None:
        """Load a file for preview — text/JSON/XML in text tab + hex tab; others hex only."""
        self._fb_last_preview_path = ui_path
        raw = self._read_zip_bytes(ui_path)
        if raw is None:
            self._clear_text_preview()
            self._load_hex_preview(ui_path)
            return

        data = raw
        if raw[:2] == b'\x1f\x8b':
            try:
                data = gzip.decompress(raw)
            except Exception:
                pass

        name = os.path.basename(ui_path)
        text = self._render_as_text(data, name)

        self._load_hex_preview(ui_path)
        if text is not None:
            self._load_text_preview(text, ui_path)
        else:
            self._clear_text_preview()
        self._maybe_load_structured_preview(ui_path, data)

    def _clear_all_previews(self) -> None:
        """Empty every tab of the preview panel (Hex, Text, Database, SEGB)
        and stop their background readers; the tab shown stays as it is.
        Called when another case is opened, so nothing from the previous
        case stays on screen or open (the Database tab's connection and
        temporary copy included)."""
        for clear in (self._clear_hex_preview, self._clear_sqlite_preview,
                      self._clear_segb_preview):
            try:
                clear()
            except Exception as exc:     # said, never a reason to stop the open
                startup_log.message('warning', f"clearing the preview ({clear.__name__}): {exc}")
        self._fb_last_preview_path = None

    def _maybe_load_structured_preview(self, ui_path: str, data: bytes,
                                       segb_sidecar_reader=None) -> None:
        """Route a selected file to the Database or SEGB preview based on its
        header (not its extension); clear both otherwise so nothing stale is
        left on screen."""
        if data[:16] == _SQLITE_MAGIC:
            self._clear_segb_preview()
            self._load_sqlite_preview(
                ui_path, raw=data,
                sidecar_reader=lambda suffix: self._read_zip_bytes(ui_path + suffix))
            self.preview_tabs.setCurrentIndex(self._sql_tab_index)
        elif is_segb(data):
            self._clear_sqlite_preview()
            self._load_segb_preview(ui_path, data)
            self.preview_tabs.setCurrentIndex(self._segb_tab_index)
        else:
            self._clear_sqlite_preview()
            self._clear_segb_preview()

    def _display_preview_bytes(self, ui_path: str, data: bytes, name: str,
                               sidecar_reader=None) -> None:
        """Render already-in-memory *data* into the shared bottom preview
        panel (Text/Hex, plus the structured Database/SEGB tabs on a
        magic-byte match) — the common tail every "I already have this
        entry's bytes, not a direct archive read" preview source shares.
        Factored out 2026-09-19 when a second real source of such bytes
        (a LevelDB record's own value — see leveldb_viewer.py) needed the
        exact same rendering, not just nested-archive entries; verified
        this refactor changes nothing for the existing nested-archive
        caller by keeping its own behavior (including the WAL/SHM
        sidecar_reader it passes for a SQLite entry) unchanged, just
        moved here.

        *sidecar_reader(suffix)* — like `_load_file_preview`'s own
        equivalent, an optional callable returning a `-wal`/`-shm`
        sidecar's bytes for a SQLite entry; a plain byte value with no
        such concept of its own (a LevelDB record) passes None, same as
        `_load_sqlite_preview`'s own default already handles."""
        self._fb_last_preview_path = ui_path
        text = self._render_as_text(data, name)
        self._load_hex_preview_from_bytes(data, ui_path)
        if text is not None:
            self._load_text_preview(text, ui_path)
        else:
            self._clear_text_preview()
        if data[:16] == _SQLITE_MAGIC:
            self._clear_segb_preview()
            self._load_sqlite_preview(ui_path, raw=data, sidecar_reader=sidecar_reader)
            self.preview_tabs.setCurrentIndex(self._sql_tab_index)
        elif is_segb(data):
            self._clear_sqlite_preview()
            self._load_segb_preview(ui_path, data)
            self.preview_tabs.setCurrentIndex(self._segb_tab_index)
        else:
            self._clear_sqlite_preview()
            self._clear_segb_preview()

    def _load_virtual_entry_preview(self, ui_path: str) -> None:
        """Dispatch a virtual-leaf path (member of _nested_virtual_paths)
        to whichever real reader its own full_metadata marker names —
        a nested-archive entry (_archive_path, the original, still the
        common case), a LevelDB record's own value (_leveldb_folder —
        see leveldb_viewer.py), or an embedded-media hit's own extracted
        file (_embedded_media_source — see embedded_media_scan.py /
        _inject_embedded_media). One shared set, three real sources now,
        so every OTHER _nested_virtual_paths check (double-click routing
        here, display-name/file-type classification elsewhere) needed no
        change at all — only the spots that actually READ an entry's
        bytes needed to learn each new source."""
        meta = self.full_metadata.get(ui_path, {})
        if meta.get('_leveldb_folder'):
            self._load_leveldb_record_preview(ui_path)
        elif meta.get('_embedded_media_source'):
            self._load_embedded_media_entry_preview(ui_path)
        else:
            self._load_nested_entry_preview(ui_path)

    def _load_embedded_media_entry_preview(self, ui_path: str) -> None:
        """Read an embedded-media hit's own extracted file straight off
        disk and display it — no archive/adapter resolution involved,
        since _embedded_media_source is already a real local absolute
        path (see extract_media_bytes). No sidecar_reader either — a
        confirmed image/video file has no WAL/SHM-style sidecar concept."""
        meta = self.full_metadata.get(ui_path, {})
        source_path = meta.get('_embedded_media_source')
        if not source_path:
            return
        try:
            with open(source_path, 'rb') as f:
                data = f.read()
        except OSError:
            return
        name = meta.get('_display_name') or ui_path.rsplit('/', 1)[-1]
        self._display_preview_bytes(ui_path, data, name)
        if meta.get('_cache_record'):
            # The media's own bytes have no text form; say where it came
            # from instead, and that its times are the record's.
            rebuilt = ("Rebuilt from the byte ranges cached in a sparse cache file — "
                       "see that file's Text tab for how much was cached.\n\n"
                       if meta['_cache_record'].endswith('_s') else "")
            self._load_text_preview(
                f"Media extracted from a web cache record\n\n{rebuilt}"
                f"Record:     {meta['_cache_record']}\n"
                f"Source URL: {meta.get('source_url') or '(not recorded)'}\n\n"
                "Its Created/Changed/Modified/Accessed times are those of the "
                "cache record file that contains it (a record holds exactly one "
                "cached download), passed through as the archive records them.",
                ui_path)
        elif meta.get('_em_container'):
            # Where a database/plist hit came from, and for a deleted one how
            # it was recovered: whole, or a PARTIAL prefix and why it stops.
            loc = meta.get('_em_location') or ''
            lines = [f"Media found inside: {meta['_em_container']}", ""]
            if meta.get('_em_kind') == 'plist':
                lines.append(f"Plist field: {loc}")
            elif not meta.get('_em_recovered'):
                lines.append(f"Live database value: {loc}")
            else:
                lines.append(f"Recovered from deleted data: {loc}")
                if meta.get('_em_partial') or 'PARTIAL' in loc:
                    lines += ["", "PARTIAL: only the start of the original survives. "
                              "The rest was overwritten by SQLite or reused for other "
                              "data, so the file is cut off where it stops."]
                # older sweep locations say 'overflow chain' / 'wal_frame';
                # sqlite_recovery's (2026-11-19) '; overflow;' / '; wal offset'
                elif (('overflow chain' in loc or '; overflow;' in loc)
                      and ('wal_frame' in loc or '; wal offset' in loc)):
                    lines += ["", "Recovered whole from the database's -wal history: "
                              "the page versions saved there for that transaction give "
                              "exactly the length its record declares, ending correctly."]
                elif 'overflow chain' in loc or '; overflow;' in loc:
                    lines += ["", "Recovered whole: its overflow pages were all still "
                              "free and gave exactly the length its record declares, "
                              "ending correctly."]
            if meta.get('notes'):
                lines += ["", f"Notes: {meta['notes']}"]
            self._load_text_preview("\n".join(lines), ui_path)

    def _load_nested_entry_preview(self, ui_path: str) -> None:
        """Read an entry from an extracted nested archive and display it."""
        meta      = self.full_metadata.get(ui_path, {})
        arch_path = meta.get('_archive_path')
        arch      = self._nested_archive_map.get(arch_path) if arch_path else None
        if not arch:
            return
        entry_path = ui_path[len(arch_path) + 1:]
        data = read_nested_entry(arch['stored_path'], entry_path)
        if data is None:
            return

        name = meta.get('_display_name') or ui_path.rsplit('/', 1)[-1]
        stored = arch['stored_path']
        self._display_preview_bytes(
            ui_path, data, name,
            sidecar_reader=lambda suffix: read_nested_entry(stored, entry_path + suffix))

    def _resync_file_browser_preview(self) -> None:
        """Reload File Browser's own last-previewed file (_fb_last_preview_path)
        into the shared bottom panel. Called on switching back to this tab
        — see "Per-tab state on switching" in CLAUDE.md — since another
        tab (Keyword Search, Artifact Viewer) may have written its own
        content into that same panel while this tab was inactive. If
        nothing has ever been previewed here yet, clears the panel instead
        of leaving the other tab's content showing under this one — an
        unused tab should look unused, not borrow whatever was last shown
        elsewhere."""
        path = self._fb_last_preview_path
        if not path:
            self._clear_hex_preview()
            return
        if path in self._nested_virtual_paths:
            self._load_virtual_entry_preview(path)
        elif self._in_zip(path):
            self._load_file_preview(path)
