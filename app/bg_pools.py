"""The window's shared background thread pools: _BG_POOL (general jobs) and _CASE_OPEN_POOL (case-open jobs, one at a time). Moved from ffs-explorer.py."""
from concurrent.futures import ThreadPoolExecutor


# Shared pool for small fire-and-forget background jobs (cache DB writes,
# zip pre-opening) — replaces creating a throwaway ThreadPoolExecutor per call.
# All I/O-bound (zip/network reads, sqlite — each task opens its own
# connection, nothing shared across threads), so sized well above core
# count rather than for CPU parallelism. 4, not 2 (raised 2026-08-22): at
# case-load, _zip_open_future (zip reopen) and _start_case_meta_load's
# background load (header overrides + photo index + timezone detection,
# which also gates the proactive Timestamp Display dialog) can both be in
# flight within moments of each other, with folder-count precompute
# following shortly after — 2 workers meant the others queued behind
# whichever was already running, worst on a slow/network-hosted archive
# where the zip-reopen alone could occupy a slot for a long time.
_BG_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix='ffs-bg')


# The case-open jobs (archive index, header-scan counts, empty folders, file
# types and case results), one at a time. On _BG_POOL they ran together and
# beside the tree build: ~4 s of work took ~12 s on IOS17 and froze the window
# for up to 1.3 s at a time, all of them contending for the GIL (2026-11-03).
_CASE_OPEN_POOL = ThreadPoolExecutor(max_workers=1, thread_name_prefix='ffs-caseopen')
