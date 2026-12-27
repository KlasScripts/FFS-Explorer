"""The mark of a reduced test image (scripts/reduce_image.py): the zip's
own comment, so it stays with the file whatever it is renamed to. The app
shows it in red over an open one. Qt-free."""
MARK = b'FFS Explorer REDUCED TEST IMAGE - NOT EVIDENCE: most files were removed'
SHORT = 'REDUCED TEST IMAGE - not evidence'
FULL = ('This is a reduced copy of a test image, made by scripts/reduce_image.py: the system, '
        'the app programs, most pictures, videos and logs were removed. It is not a complete '
        'extraction. Never use it for casework: a file missing here says nothing about the phone.')


def is_reduced(path: str) -> bool:
    """Whether the zip at *path* carries the mark. Never raises."""
    try:
        with open(path, 'rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 1024))
            return MARK in f.read()
    except OSError:
        return False
