"""archive_slice.py — _LazyZipSlice: a read/seek/tell/readline view of one stored entry's bytes inside the archive (or any file), read by direct seeks, holding one handle (or the worker thread's shared one, zip_reader.thread_handle). Used for EXIF / video metadata (media_metadata_scan) and video thumbnails (video_decode, thumb_decode). Moved verbatim from media_metadata_scan.py, which imports it back. Qt-free."""
from zip_reader import thread_handle


class _LazyZipSlice:
    """A read/seek/tell file-like VIEW of one zip entry's bytes
    (data_offset..data_offset+size within *zip_path*) — reads only what the
    caller (PyAV/Pillow) actually asks for, never materializes the whole
    entry up front. See this module's own docstring for the real, confirmed
    cost difference.

    Holds ONE file handle, opened on first read, for the slice's lifetime:
    PyAV/Pillow make many small reads per file, and opening the archive
    afresh for each one is a real cost on a network share. Use as a context
    manager (or call close()) so the handle is released promptly.
    """

    def __init__(self, zip_path: str, data_offset: int, size: int):
        self._zip_path = zip_path
        self._fh = None
        self._base = data_offset
        self._size = size
        self._pos = 0

    def read(self, n: int | None = -1) -> bytes:
        if n is None or n < 0:
            n = self._size - self._pos
        n = max(0, min(n, self._size - self._pos))
        if n == 0:
            return b''
        # A worker thread's shared handle (zip_reader.thread_handle) — one
        # open per thread instead of one per media file, which is what made
        # this stage slow on Windows. Seeks every read, so sharing is safe.
        fh = thread_handle(self._zip_path)
        if fh is None:
            if self._fh is None:
                self._fh = open(self._zip_path, 'rb')
            fh = self._fh
        fh.seek(self._base + self._pos)
        data = fh.read(n)
        self._pos += len(data)
        return data

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            self._pos = offset
        elif whence == 1:
            self._pos += offset
        elif whence == 2:
            self._pos = self._size + offset
        return self._pos

    def tell(self) -> int:
        return self._pos

    def readline(self, size: int | None = -1) -> bytes:
        """Up to and including the next b'\\n' (at most *size* bytes).
        Pillow's IM plugin, tried before TIFF unless the TIFF plugin is
        already loaded, calls readline: without it the AttributeError
        aborted Image.open and a TIFF got no metadata, depending on what
        the process had read before (B-77, 2026-11-26)."""
        limit = self._size - self._pos
        if size is not None and size >= 0:
            limit = min(limit, size)
        out = bytearray()
        while len(out) < limit:
            block = self.read(min(4096, limit - len(out)))
            if not block:
                break
            nl = block.find(b'\n')
            if nl >= 0:
                out += block[:nl + 1]
                self._pos -= len(block) - nl - 1
                break
            out += block
        return bytes(out)

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True
