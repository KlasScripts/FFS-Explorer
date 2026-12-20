"""source_version.py — a module's logic version: a short content hash of its
own source file, used as the staleness key of something it made and the case
keeps (the LevelDB search index, the embedded-media sweep's processing
registry, App Intelligence's cached scan). Never hand-authored, so it cannot
drift from what is on disk: any change to the module makes its earlier
results look out of date. Qt-free."""
import hashlib


def source_version(path: str) -> str:
    """blake2b (8 bytes, hex) of the file at *path*; 'unknown' if unreadable."""
    try:
        with open(path, 'rb') as f:
            return hashlib.blake2b(f.read(), digest_size=8).hexdigest()
    except OSError:
        return 'unknown'
