"""A Windows crash dump (minidump) when the app crashes natively: an
access violation or other unhandled exception in Qt, the C++ runtime or an
extension, or an abort. Qt-free.

Why: faulthandler's record (startup_log's native_crash.raw) holds Python
frames only. An access violation inside Qt shows as the Python line that
entered Qt (`dlg.exec()`), never which Qt object was touched (v0.50.152,
Preferences after a Process Case run, 2026-12-15). The dump's native
stacks name the Qt / C++ functions; `scripts/read_crash_dump.py` prints
them, standard library only.

Privacy (F-176, shareable logs hold code locations only): a dump holds the
raw stack memory of every thread, which can contain case text. It is
written only to the private log folder (beside native_crash.raw), never to
`shareable/`; the shareable crash log only names the file. No heap is
saved (MiniDumpNormal + thread info + unloaded modules).

Order on a crash: faulthandler (a vectored handler) writes the Python
stacks first; the exception then reaches the unhandled-exception filter set
here, which writes the dump and ends the process at once with the
exception's code (TerminateProcess: a normal exit can wait forever for a
lock the crashed thread holds, 2026-11-19). An abort goes through the
SIGABRT handler the same way, exit code 3. Nothing here runs unless the
process is already crashing. The handler is a ctypes callback, so it needs
Python's lock: if another thread held it forever the process would hang
instead of ending; faulthandler's record is written before that point.
"""
import glob
import os
import sys
import time

KEEP = 5                     # newest crash-*.dmp files kept in the log folder
_FLAGS = 0x0000 | 0x0020 | 0x1000   # Normal | WithUnloadedModules | WithThreadInfo

_installed = None            # (filter callback, abort callback, filter pointer): kept alive
_dump_path = None


def dump_name(stamp: str) -> str:
    return f'crash-{stamp}.dmp'


def run_stamp() -> str:
    """This run's id in file names (its start time, local, and process id)."""
    return time.strftime('%Y%m%d-%H%M%S') + f'-{os.getpid()}'


def prune(directory: str, keep: int = KEEP) -> None:
    """Delete all but the newest *keep* crash-*.dmp files in *directory*."""
    try:
        dumps = sorted(glob.glob(os.path.join(directory, 'crash-*.dmp')),
                       key=os.path.getmtime, reverse=True)
        for old in dumps[keep:]:
            os.remove(old)
    except OSError:
        pass


def install(directory: str, stamp: str) -> bool:
    """Windows only: write *directory*/crash-<stamp>.dmp on a native crash.
    Safe to call again (after Qt starts, in case a library replaced the
    filter). Returns whether the handlers are set."""
    global _installed, _dump_path
    if sys.platform != 'win32':
        return False
    try:
        import ctypes
        from ctypes import wintypes
        _dump_path = os.path.join(directory, dump_name(stamp))
        k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        dbghelp = ctypes.WinDLL('dbghelp')
        if _installed is None:
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                        wintypes.HANDLE)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.GetCurrentThreadId.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
            k32.TerminateProcess.restype = wintypes.BOOL
            k32.SetUnhandledExceptionFilter.restype = ctypes.c_void_p
            k32.SetUnhandledExceptionFilter.argtypes = (ctypes.c_void_p,)
            dbghelp.MiniDumpWriteDump.restype = wintypes.BOOL
            dbghelp.MiniDumpWriteDump.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.HANDLE,
                                                  ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                                  ctypes.c_void_p)

            class _ExceptionInfo(ctypes.Structure):     # MINIDUMP_EXCEPTION_INFORMATION
                _pack_ = 4
                _fields_ = [('ThreadId', wintypes.DWORD),
                            ('ExceptionPointers', ctypes.c_void_p),
                            ('ClientPointers', wintypes.BOOL)]
            GENERIC_WRITE, CREATE_ALWAYS = 0x40000000, 2
            invalid = wintypes.HANDLE(-1).value

            def write(pointers) -> None:
                h = k32.CreateFileW(_dump_path, GENERIC_WRITE, 0, None, CREATE_ALWAYS, 0, None)
                if not h or h == invalid:
                    return
                info = None
                if pointers:
                    info = _ExceptionInfo(k32.GetCurrentThreadId(), pointers, False)
                dbghelp.MiniDumpWriteDump(k32.GetCurrentProcess(), k32.GetCurrentProcessId(), h,
                                          _FLAGS, ctypes.byref(info) if info else None, None, None)
                k32.CloseHandle(h)

            def end(code: int) -> None:
                k32.TerminateProcess(k32.GetCurrentProcess(), code)

            def on_exception(pointers):
                code = 0xC0000005
                try:
                    # EXCEPTION_POINTERS -> EXCEPTION_RECORD -> ExceptionCode
                    record = ctypes.cast(pointers, ctypes.POINTER(ctypes.c_void_p))[0]
                    code = ctypes.cast(record, ctypes.POINTER(wintypes.DWORD))[0]
                    write(pointers)
                except Exception:
                    pass
                end(code)
                return 0             # EXCEPTION_CONTINUE_SEARCH, if still running

            def on_abort(_sig):
                try:
                    write(None)
                except Exception:
                    pass
                end(3)

            filter_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)
            abort_type = ctypes.CFUNCTYPE(None, ctypes.c_int)
            on_exc = filter_type(on_exception)
            on_ab = abort_type(on_abort)
            _installed = (on_exc, on_ab, ctypes.cast(on_exc, ctypes.c_void_p).value)
            try:
                # By API-set name, not 'ucrtbase': the frozen build ships its
                # own _internal/ucrtbase.dll, a second C runtime that Python
                # and Qt don't use, so a handler set there never ran (v0.50.35,
                # 2026-11-06). The API set resolves to the one they use.
                ucrt = ctypes.CDLL('api-ms-win-crt-runtime-l1-1-0')
                ucrt.signal.restype = ctypes.c_void_p
                ucrt.signal.argtypes = (ctypes.c_int, abort_type)
                ucrt.signal(22, on_ab)          # SIGABRT
            except Exception:
                pass
        k32.SetUnhandledExceptionFilter(_installed[2])
        return True
    except Exception:
        return False


def reinstall() -> None:
    """Set the filter again if install() set it (a library may replace it)."""
    if _installed is not None and sys.platform == 'win32':
        try:
            import ctypes
            ctypes.WinDLL('kernel32').SetUnhandledExceptionFilter.argtypes = (ctypes.c_void_p,)
            ctypes.WinDLL('kernel32').SetUnhandledExceptionFilter(_installed[2])
        except Exception:
            pass


def force_crash_for_test() -> None:
    """A real access violation (reading address 0 in C) for the tests;
    ctypes would catch one in its own call and raise OSError instead."""
    import faulthandler
    faulthandler._read_null()
