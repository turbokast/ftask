"""What differs between Windows and the other systems, in one place. Everything here is safe to import anywhere.

On Windows a file's privacy comes from the folder it is in: everything ftask keeps is under the user's own profile, whose
access list lets in that user, the administrators and the system, and new files inherit it. The 0600 modes used elsewhere
mean nothing there. A database kept outside the profile (FTASK_DB) has whatever access its own folder gives.
"""
from __future__ import annotations

import errno
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

WINDOWS = os.name == "nt"
O_BINARY = getattr(os, "O_BINARY", 0)          # without it Windows rewrites every line ending in a file opened with os.open
O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
BREAKAWAY = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
_CMD_SPECIAL = set('&|<>^%!"\r\n')


# ---------------------------------------------------------------- Windows calls

def _kernel32():
    import ctypes
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    k.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
    return ctypes, w, k


def _started(ctypes, w, k, h) -> str:
    made, a, b, c = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
    ok = k.GetProcessTimes(h, ctypes.byref(made), ctypes.byref(a), ctypes.byref(b), ctypes.byref(c))
    return str((made.dwHighDateTime << 32) | made.dwLowDateTime) if ok else ""


def _win_process(pid):
    """(alive, start time as text or '') of a process. Never os.kill(pid, 0): on Windows signal 0 is Ctrl+C."""
    ctypes, w, k = _kernel32()
    try:
        h = k.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
    except (ctypes.ArgumentError, ValueError, OverflowError):
        return False, ""
    if not h:
        return ctypes.get_last_error() == 5, ""            # access denied: it is there, and somebody else's
    try:
        code = w.DWORD()
        if k.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:      # 259: still running
            return False, ""
        return True, _started(ctypes, w, k, h)
    finally:
        k.CloseHandle(h)


def end_process(pid, start: str, wait=10.0) -> bool:
    """Windows: end the process `pid` that started at `start`; True when it is gone. One handle is held from the check to the end, so
    the number cannot pass to another process in between."""
    ctypes, w, k = _kernel32()
    k.TerminateProcess.argtypes, k.WaitForSingleObject.argtypes = [w.HANDLE, w.UINT], [w.HANDLE, w.DWORD]
    k.WaitForSingleObject.restype = w.DWORD
    h = k.OpenProcess(0x1000 | 0x0001 | 0x100000, False, int(pid))         # query, terminate, wait
    if not h:
        return not pid_alive(pid, start)
    try:
        if _started(ctypes, w, k, h) != start:
            return True
        k.TerminateProcess(h, 1)
        return k.WaitForSingleObject(h, int(wait * 1000)) == 0
    finally:
        k.CloseHandle(h)


class Removal:
    """Windows: a file held so that nobody else has it open or can open it, until `finish` deletes it or `close` lets it go unchanged.
    Raises OSError when it is in use (tried for a second: a virus scanner looks at new files) or read-only."""

    def __init__(self, path, wait=1.0):
        ctypes, w, k = _kernel32()
        if os.lstat(path).st_file_attributes & 1:
            raise PermissionError(13, "read-only", str(path))
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        k.CreateFileW.restype = w.HANDLE
        k.SetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        end = time.monotonic() + wait
        while True:                                        # DELETE; shared with nobody; must exist; a link itself, not its target
            h = k.CreateFileW(str(path), 0x10000, 0, None, 3, 0x200000, None)
            if h != ctypes.c_void_p(-1).value:
                break
            code = ctypes.get_last_error()
            if code != 32 or time.monotonic() >= end:      # 32: somebody has it open
                raise ctypes.WinError(code)
            time.sleep(0.02)
        self._k, self._h, self._yes = k, h, ctypes.c_ubyte(1)
        self._ref = ctypes.byref(self._yes)

    def finish(self) -> bool:
        ok = bool(self._k.SetFileInformationByHandle(self._h, 4, self._ref, 1))     # FileDispositionInfo: gone when closed
        self.close()
        return ok

    def close(self) -> None:
        h, self._h = self._h, None
        if h:
            self._k.CloseHandle(h)


_job = None


def children_end_with_me() -> bool:
    """Windows: everything this process starts from now on ends when it does, however that happens."""
    global _job
    ctypes, w, k = _kernel32()

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", w.LARGE_INTEGER), ("PerJobUserTimeLimit", w.LARGE_INTEGER), ("LimitFlags", w.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", w.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_ulonglong * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]
    k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [ctypes.c_void_p, w.LPCWSTR], w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.GetCurrentProcess.argtypes, k.GetCurrentProcess.restype = [], w.HANDLE
    job = k.CreateJobObjectW(None, None)
    if not job:
        return False
    want = Extended()
    want.Basic.LimitFlags = 0x2000                         # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (k.SetInformationJobObject(job, 9, ctypes.byref(want), ctypes.sizeof(want))
            and k.AssignProcessToJobObject(job, k.GetCurrentProcess())):
        k.CloseHandle(job)
        return False
    _job = job                                             # never closed by us: Windows closes it when this process ends
    return True


def only_one(path):
    """Windows: the open file that marks this process as the only one of its kind, or None when another has it. Windows lets go of it
    when the process ends."""
    import msvcrt
    f = open(path, "a+b")
    try:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        return f
    except OSError:
        f.close()
        return None


def _known_folder(guid: str) -> Path:
    """A folder of this account as Windows knows it, whatever the environment variables say."""
    import ctypes
    import uuid
    from ctypes import wintypes as w
    fid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
    out = ctypes.c_void_p()
    get = ctypes.WinDLL("shell32").SHGetKnownFolderPath
    get.argtypes, get.restype = [ctypes.c_void_p, w.DWORD, w.HANDLE, ctypes.POINTER(ctypes.c_void_p)], ctypes.c_long
    free = ctypes.WinDLL("ole32").CoTaskMemFree
    free.argtypes, free.restype = [ctypes.c_void_p], None
    rc = get(ctypes.byref(fid), 0, None, ctypes.byref(out))
    try:
        if rc != 0:
            raise OSError(f"Windows did not name this account's folder (code {rc & 0xffffffff:#x})")
        return Path(ctypes.wstring_at(out.value))
    finally:
        free(out)


def windows_config_base() -> Path:
    return _known_folder("3EB685DB-65F9-4CF6-A03A-E3EF65729F3D")       # Roaming AppData


def windows_time_zone() -> str:
    """The IANA name of this computer's zone, from the ICU library that is part of Windows (10 version 1903 and later); '' without it."""
    import ctypes
    try:
        get = ctypes.CDLL("icu.dll").ucal_getDefaultTimeZone
        get.argtypes, get.restype = [ctypes.c_wchar_p, ctypes.c_int32, ctypes.POINTER(ctypes.c_int)], ctypes.c_int32
        buf, err = ctypes.create_unicode_buffer(128), ctypes.c_int(0)
        n = get(buf, 128, ctypes.byref(err))
        return buf.value if err.value <= 0 and 0 < n < 128 else ""
    except (OSError, AttributeError):
        return ""


# ---------------------------------------------------------------- processes

def pid_start(pid) -> str:
    """When a process started (guards against a pid used again); '' when it cannot be told."""
    if WINDOWS:
        return _win_process(pid)[1]
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            data = f.read().decode("utf-8", "replace")
        return data.rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def pid_alive(pid, start="") -> bool:
    if WINDOWS:
        alive, now = _win_process(pid)
        return alive and not (start and now and now != start)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    if start:
        now = pid_start(pid)
        if now and now != start:
            return False
    return True


def own_group() -> dict:
    """Popen arguments for a child in a group of its own, that shows no window and does not get this terminal's Ctrl+C."""
    return {"creationflags": NO_WINDOW | NEW_GROUP} if WINDOWS else {"start_new_session": True}


def end_group(proc, grace=3.0) -> None:
    """End a child started with own_group(), and what it started."""
    if WINDOWS:
        taskkill(proc.pid)
        try:
            proc.kill()             # when taskkill could not
        except OSError:
            pass
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            pass
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
            end = time.monotonic() + grace
            proc.wait(timeout=grace)
            while time.monotonic() < end:           # it ended; what it started may take no notice, and would run on for ever
                os.killpg(proc.pid, 0)
                time.sleep(0.02)
        except (ProcessLookupError, PermissionError):       # nobody left (a Mac says "not allowed" of one that has just ended)
            proc.poll()
            break
        except subprocess.TimeoutExpired:
            continue


def taskkill(pid) -> None:
    exe = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "taskkill.exe")
    try:
        subprocess.run([exe, "/T", "/F", "/PID", str(int(pid))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def find_program(name: str, path: str):
    """Windows: the full path of `name` on `path`, trying PATHEXT (claude.exe, claude.cmd). Never the current folder, where
    subprocess and shutil.which look first."""
    if os.path.dirname(name):
        return name
    exts = [e for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    names = [name] if os.path.splitext(name)[1].lower() in [e.lower() for e in exts] else [name + e for e in exts]
    for d in path.split(os.pathsep):
        d = d.strip('"')
        if os.path.isabs(d):
            for n in names:
                if os.path.isfile(os.path.join(d, n)):
                    return os.path.join(d, n)
    return None


def check_batch_args(argv) -> None:
    """A .cmd or .bat gets its arguments through cmd.exe, which would run parts of them as commands: refuse any it treats specially."""
    if WINDOWS and str(argv[0]).lower().endswith((".cmd", ".bat")) and any(_CMD_SPECIAL & set(str(a)) for a in argv):
        raise OSError("refusing to pass this text to a batch file")


# ---------------------------------------------------------------- files

def is_link(st) -> bool:
    """A symbolic link, or a Windows junction (which os.lstat calls a directory)."""
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in (0xA000000C, 0xA0000003)


def open_nofollow(path, flags, mode=0o600) -> int:
    """os.open that refuses a link at `path` and never changes line endings."""
    if WINDOWS and flags & os.O_EXCL:
        if os.path.lexists(path):                      # Windows would make the file a dangling link points to
            raise FileExistsError(errno.EEXIST, "File exists", str(path))
        return os.open(path, flags | O_BINARY, mode)
    if WINDOWS:
        before = os.lstat(path)
        if is_link(before):
            raise PermissionError(f"{path} is a link")
        fd = os.open(path, flags | O_BINARY, mode)
        if not os.path.samestat(before, os.fstat(fd)):
            os.close(fd)
            raise PermissionError(f"{path} was changed while it was opened")
        return fd
    return os.open(path, flags | O_BINARY | O_NOFOLLOW, mode)


def replace(src, dst, wait=2.0) -> None:
    """os.replace. Windows refuses while anybody has `dst` open, if only for a moment to read it, so it is tried for a while there."""
    end = time.monotonic() + wait
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not WINDOWS or time.monotonic() >= end:
                raise
            time.sleep(0.02)


def set_aside(path, aside) -> None:
    """A second hold on the bytes at `path`, called `aside`; `path` itself is there at every moment. A second name where the disk can give
    a file two, else a copy. Always a copy on Windows, where a second name cannot be removed while a program has the file open."""
    if not WINDOWS:
        try:
            return os.link(path, aside)
        except OSError:                                    # exFAT and some network disks
            pass
    shutil.copyfile(path, aside)
    if not WINDOWS:
        shutil.copymode(path, aside)


def only_ours(folder: Path) -> bool:
    """Whether nobody else can write in `folder`. Windows: whether it is inside this user's own profile."""
    if WINDOWS:
        home = _known_folder("5E6C858F-0E22-4760-9AFE-EA3317B67173")
        real = Path(os.path.realpath(folder))
        return Path(os.path.realpath(home)) in real.parents
    st = folder.stat()
    return st.st_uid == os.getuid() and not st.st_mode & 0o022


def read_text(path) -> str:
    """A file a person wrote. Notepad and PowerShell put a mark in front, or write UTF-16."""
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def utf8_streams() -> None:
    """Windows: read and write UTF-8 through pipes, as everywhere else (the default there is an old code page)."""
    if not WINDOWS or os.environ.get("PYTHONIOENCODING"):
        return
    for f, enc in ((sys.stdin, "utf-8-sig"), (sys.stdout, "utf-8"), (sys.stderr, "utf-8")):
        try:
            if f is not None and not f.isatty():
                f.reconfigure(encoding=enc)
        except (AttributeError, ValueError, OSError):
            pass
