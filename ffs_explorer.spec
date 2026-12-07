# ios_ffs_browser.spec
# -*- mode: python ; coding: utf-8 -*-

import os
import subprocess
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None

# Every app/ module and everything the dynamically loaded artifacts/ scripts
# import (scripts/frozen_imports.py): a module only a report imports is
# invisible to PyInstaller's analysis and was left out of the build
# ("No module named 'files_by_google_glide'", 2026-11-17).
sys.path.insert(0, os.path.join(os.path.abspath(SPECPATH), 'scripts'))
from frozen_imports import hidden_imports as _hidden_imports
_AUTO_HIDDEN = _hidden_imports(os.path.abspath(SPECPATH))

# Release version, e.g. 'v0.50.21': CI passes the tag it builds as FFS_VERSION
# (build-windows-exe.yml, which also puts it in the zip's name); a local build
# asks git. Shipped as _internal/version.txt, which app/version.py reads for
# the window title and the startup log line. The exe names stay fixed
# (ffs-explorer.exe), so shortcuts survive an update.
VERSION = os.environ.get('FFS_VERSION', '').strip()
if not VERSION:
    try:
        VERSION = subprocess.run(['git', 'describe', '--tags', '--dirty'], cwd=SPECPATH,
                                 capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        VERSION = ''
os.makedirs(os.path.join(SPECPATH, 'build'), exist_ok=True)
_VERSION_FILE = os.path.join(SPECPATH, 'build', 'version.txt')
with open(_VERSION_FILE, 'w', encoding='utf-8') as _f:
    _f.write(VERSION)

# app/media_viewer.py's video-thumbnail decoder (`av`/PyAV, since
# 2026-09-14). CI currently installs the plain prebuilt PyPI wheel (see
# build-windows-exe.yml's own comment for why the from-source-build
# detour was reverted, pending a real HEVC check against the Windows
# wheel specifically) — its DLLs are bundled inside the wheel itself
# (Windows wheels from 9.1.1+), which `pyinstaller-hooks-contrib`'s `av`
# hook is already tuned for, so no explicit `binaries=` entry is needed
# here for it, unlike the from-source-build case this project tried and
# reverted. If a from-source build comes back later, that DLL-bundling
# problem will need solving again then — see TODO.md item 17.

a = Analysis(
    ['ffs-explorer.py'],
    pathex=['app'],
    binaries=[
        ('native/unified_log/target/release/ffs-unified-log.exe', 'unified_log'),
    ] if sys.platform == 'win32' else [],
    datas=[
        ('native/unified_log/MANDIANT-LICENSE.txt', 'unified_log'),
        ('native/unified_log/ILEAPP-LICENSE.txt', 'unified_log'),
        # Bundle config JSON files under config/ next to the exe
        ('config/hardware_models.json', 'config'),
        ('config/photo_flags.json', 'config'),
        # app/scan_rules.py's store_path() reads these via sys._MEIPASS
        # + 'config' (same convention as hardware_models.json above,
        # re-derived there since that module has no Qt/ffs-explorer.py
        # dependency) — added 2026-10-12, a REAL confirmed packaging bug
        # found via direct report against a real frozen exe: "for the
        # user media was 0 and then i checked scanned folders in process
        # case there was nothing there" — load_rules() returns [] on a
        # missing file (a deliberately SAFE fallback for a corrupt file,
        # not for "never shipped" — see its own docstring), so every
        # real caller (scan_folders/scan_excludes/user_media_folders)
        # silently had NOTHING in scope in any frozen build before this,
        # not just a narrow edge case. Never caught in dev/venv runs
        # since _MEIPASS is only ever set in a real frozen process.
        ('config/scan_rules_ios.json', 'config'),
        ('config/scan_rules_android.json', 'config'),
        # app/artifact_categories.py reads this via sys._MEIPASS too.
        ('config/artifact_categories.json', 'config'),
        # The User Media ignore list is examiner-EDITABLE (read and saved
        # next to the exe), so this bundled copy is the curated starting
        # point (the "UI Graphics" wildcard entries), shipped as a seed
        # under _internal/config and merged into the editable list by
        # config_seed.merge_seed. Until 2026-10-24 it shipped with
        # dest='.', which PyInstaller 6 also puts under _internal/, where
        # the frozen build never read it, so the list started empty.
        ('config/user_media_ignore_list.json', 'config'),
        # file_browser_presets.py's own store_path() is the same
        # dest='.' convention — unlike the two above, its load() already
        # self-heals a missing file via default_presets() with
        # byte-identical content, so this isn't fixing a real gap, just
        # keeping the single source of truth in the committed JSON
        # rather than a second, possibly-drifting copy in Python code.
        ('config/file_browser_presets.json', '.'),
        # The embedded-media skip list: same seed arrangement as
        # user_media_ignore_list.json above (config_seed.py).
        ('config/embedded_media_skip_list_ios.json', 'config'),
        ('config/embedded_media_skip_list_android.json', 'config'),
        # Keyword lists (keyword_lists.py): the baseline is read in place from
        # here (_internal/config); the examiner's own terms and on/off choices
        # live in keyword_lists_user.json next to the exe. The dictionary
        # (Webster's 1934, public domain) stops real words counting as typos
        # in term_matcher.py.
        ('config/keyword_list_grooming.json', 'config'),
        ('config/keyword_list_drugs.json', 'config'),
        ('config/english_words.txt.gz', 'config'),
        # Built-in epoch formats for the Database tab (epoch_store.py), read
        # in place from _internal/config; the examiner's own choices live in
        # epoch_formats_user.json next to the exe.
        ('config/epoch_formats.json', 'config'),
        # Bundle the icons so resource_path() can find them at runtime
        ('resources', 'resources'),
        # The release version (see VERSION above) -> _internal/version.txt
        (_VERSION_FILE, '.'),
        # Artifact parser scripts — loaded dynamically so PyInstaller can't
        # detect them via import analysis; must be listed explicitly.
        ('artifacts', 'artifacts'),
    ] + collect_data_files('blackboxprotobuf')
      # zoneinfo has no system tz database to fall back to on Windows;
      # tzdata ships it as package data, never imported by name so PyInstaller's
      # static analysis can't discover it on its own (see device_timezone.py).
      + collect_data_files('tzdata'),
    hiddenimports=[
        # msgpack sometimes needs explicit nudging
        'msgpack',
        'msgpack.fallback',
        # PySide6 platform plugin — needed on Windows
        'PySide6.QtCore',
        'PySide6.QtGui',
        'PySide6.QtWidgets',
        # QtWebEngineWidgets (artifact_media.py's MediaFullViewDialog,
        # added 2026-09-01 to render Chrome Offline Pages .mhtml archives)
        # is only ever imported lazily inside a method, same pattern
        # QtMultimedia/QtMultimediaWidgets already use for video playback
        # a few lines down in that same file — those two work in this
        # frozen build today WITHOUT being listed here at all (PyInstaller's
        # own PySide6 hook auto-detects a function-body import the same as
        # a module-level one), so this entry is likely redundant in
        # practice, not required. Listed anyway out of caution: unlike
        # QtMultimedia, QtWebEngine bundles a genuinely separate helper
        # process (QtWebEngineProcess.exe) plus its own resource/locale
        # .pak files, a real, previously-reported class of PyInstaller
        # packaging gap for this specific Qt module — NOT verified against
        # an actual frozen Windows build as of this comment (dev-mode/venv
        # only). Check the next Windows CI run actually renders an .mhtml
        # archive, not just that the exe launches, before trusting this.
        'PySide6.QtWebEngineWidgets',
        'PySide6.QtWebEngineCore',
        # Artifact parser scripts (artifacts/) are loaded via importlib at
        # runtime, so PyInstaller's import analysis never sees their imports.
        # Any stdlib module used ONLY inside an artifact must be listed here or
        # the script fails to load and the parser silently never appears.
        # photos_metadata.py needs these:
        'unicodedata',
        'uuid',
        'struct',
        'plistlib',
        # app/chrome_cache.py and app/chrome_shared.py are themselves only
        # ever reached via a dynamic `import chrome_cache`/`import
        # chrome_shared` INSIDE a dynamically-loaded artifact script
        # (chrome_cache_media.py/chrome_cache_pages.py; chrome_login_data.py,
        # chrome_cookies.py, chrome_favicons.py, chrome_autofill.py, etc. for
        # chrome_shared) — never a static top-level import anywhere
        # PyInstaller's own analysis walks, so — same reason as every other
        # entry in this list — they're invisible to it and never get bundled
        # without being listed here explicitly. Confirmed the real failure
        # this causes when omitted: a frozen build's Chrome Cache/Favicons/
        # Login Data/etc. parsers fail at runtime with "No module named
        # 'chrome_cache'"/'chrome_shared', not just a theoretical risk.
        'chrome_cache',
        'chrome_shared',
        # app/ccl_leveldb.py and app/ccl_simplesnappy.py (vendored 2026-09-05
        # from iLEAPP, same CCL Forensics lineage as ccl_segb/ccl_abx) are
        # only ever reached via a dynamic `import ccl_leveldb` INSIDE
        # chrome_local_storage.py's run() — same invisible-to-PyInstaller
        # situation as chrome_cache/chrome_shared just above, and the exact
        # bug class already reported once for those ("No module named
        # 'chrome_cache'" in a frozen build). Listed here so it isn't
        # repeated for the new Local Storage parser.
        'ccl_leveldb',
        'ccl_simplesnappy',
        # app/ccl_chromium_pickle.py, app/ccl_chromium_snss.py, app/
        # chrome_page_state.py, and app/chrome_tabs.py (vendored/built
        # 2026-09-05 for the "tabs" work — Chrome Sessions/App Tabs) are
        # only ever reached via a dynamic `import chrome_tabs` (which
        # itself imports the other three) INSIDE
        # chrome_sessions.py/chrome_app_tabs.py — same invisible-to-
        # PyInstaller situation as every other entry in this list.
        'ccl_chromium_pickle',
        'ccl_chromium_snss',
        'chrome_page_state',
        'chrome_tabs',
        # app/ccl_chromium_indexeddb.py + its own three sibling files
        # (vendored 2026-09-19, real Chromium IndexedDB decoder — see
        # CLAUDE.md's own module-table entry) are only ever reached via a
        # dynamic `import ccl_chromium_indexeddb` INSIDE
        # leveldb_viewer.py's own _decode_indexeddb_folder method — same
        # invisible-to-PyInstaller situation as every other entry in this
        # list, closed here before it's ever hit in a frozen build rather
        # than after a reported crash.
        'ccl_chromium_indexeddb',
        'ccl_blink_value_deserializer',
        'ccl_v8_value_deserializer',
        'ccl_chromium_indexeddb_structures',
        # chrome_cache.py itself lazy-imports these two only inside
        # _decompress_body, for real 'br'/'zstd' Content-Encoding values
        # (confirmed common on real casework — see requirements.txt).
        'brotli',
        'zstandard',
        # nska_deserialize (NSKeyedArchiver plist decoding, artifact_runner.py's
        # decode_plist_blob helper) and its own biplist dependency — imported
        # at artifact_runner.py's module level, not inside a dynamically-loaded
        # artifact script, so static analysis should already catch these; listed
        # explicitly anyway to match this project's existing defensive pattern
        # for every other pip dependency here.
        'nska_deserialize',
        'biplist',
        # Report Notes pages (artifact_viewer._notes_markdown_html) import
        # markdown lazily, and its extensions load by name at runtime.
        'markdown', 'markdown.extensions.tables', 'markdown.extensions.toc',
        'markdown.extensions.sane_lists',
    ] + collect_submodules('blackboxprotobuf')
      + collect_submodules('ccl_segb')
      # sms_messages.py imports this lazily (attributedBody typedstream
      # fallback decode) — same "artifact scripts are invisible to static
      # analysis" reason as the stdlib modules above.
      + collect_submodules('typedstream')
      # MCP server (Tools → Enable AI Access) is lazy-imported; uvicorn loads
      # its event-loop/protocol modules dynamically, so both need collecting.
      # mcp.cli is excluded: it's the standalone `mcp` CLI tool (never used —
      # this app only imports mcp.server.fastmcp.FastMCP directly) and its
      # import requires the optional `typer` extra (`pip install mcp[cli]`),
      # which we don't install; collecting it crashes the PyInstaller build.
      + collect_submodules('mcp', filter=lambda name: not name.startswith('mcp.cli'))
      + collect_submodules('uvicorn')
      + ['google.protobuf', 'six']
      + _AUTO_HIDDEN,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # Trim things you definitely don't need. 'PIL' was removed from
        # this list 2026-09-14 — av.VideoFrame.to_image() (media_viewer.py's
        # video-thumbnail decoder) genuinely needs it now; a clean rebuild
        # with 'PIL' still excluded here silently produced a frozen build
        # where every video thumbnail would have raised ImportError at
        # runtime, confirmed directly via this project's own build log
        # ("excluded module named PIL - imported by av.video.frame
        # (delayed)") before this was caught.
        'matplotlib',
        'numpy',
        'scipy',
        'tkinter',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

_UPX_EXCLUDE = [
    # UPX-packing Qt, Python, and MSVC runtime DLLs is the classic source of
    # antivirus false positives and occasional broken Qt plugin loads, and
    # Defender re-scans the unpacked images on every launch.
    'Qt6*.dll',
    'PySide6*',
    'python*.dll',
    'vcruntime*.dll',
    'msvcp*.dll',
    'ucrtbase.dll',
]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,          # onedir mode — keeps Qt DLLs alongside exe
    name='ffs-explorer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,                       # compress binaries — set False if UPX causes AV flags
    upx_exclude=_UPX_EXCLUDE,
    console=False,                  # no console window (GUI app)
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='resources/icon.ico' if sys.platform == 'win32' else 'resources/icon.icns',
)

# Same program with a console window, sharing every file in the folder.
# Added 2026-10-23 for a Windows 11 PC where ffs-explorer.exe showed no
# window and wrote no log: run ffs-explorer-console.exe from a Command
# Prompt and any error during startup is printed there.
exe_console = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='ffs-explorer-console',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=_UPX_EXCLUDE,
    console=True,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='resources/icon.ico' if sys.platform == 'win32' else 'resources/icon.icns',
)

coll = COLLECT(
    exe,
    exe_console,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=_UPX_EXCLUDE,
    name='ffs-explorer',         # output folder name inside dist/
)
