"""What differs between Windows and Linux, in one place. Safe to import on both; the Windows half uses ctypes only, no extra package.

Windows, in short:
  * The store's key is sealed with the Data Protection API (DPAPI, CryptProtectData) for this Windows account. Never with the
    machine-wide flag, which every account on the computer could open.
  * The store is in this account's Local AppData folder, as Windows names it (a changed LOCALAPPDATA is not followed). Its folder is made with an
    access list that names this user, SYSTEM and the administrators and inherits nothing. The list of the folder and of each file is
    read back before use, as the owner and mode bits are on Linux.
  * A symbolic link, a junction or any other reparse point in place of a file is refused, on the opened handle.
"""
from __future__ import annotations

import errno
import getpass
import os
import re
import stat
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

WINDOWS = os.name == "nt"
SEALED = "sealed by Windows for your account" if WINDOWS else "sealed in this machine's security chip"
_CTRL = re.compile("[\x00-\x1f\x7f]")

if WINDOWS:
    import ctypes
    import msvcrt
    from ctypes import wintypes as w

    _k = ctypes.WinDLL("kernel32", use_last_error=True)
    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    _P, _pP = ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)

    class _Blob(ctypes.Structure):
        _fields_ = [("n", w.DWORD), ("p", _P)]

    class _SecAttr(ctypes.Structure):
        _fields_ = [("n", w.DWORD), ("sd", _P), ("inherit", w.BOOL)]

    class _AclSize(ctypes.Structure):
        _fields_ = [("count", w.DWORD), ("used", w.DWORD), ("free", w.DWORD)]

    class _Ace(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("size", w.WORD), ("mask", w.DWORD)]

    class _Proc(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t), ("module", w.DWORD),
                    ("threads", w.DWORD), ("ppid", w.DWORD), ("prio", w.LONG), ("flags", w.DWORD), ("exe", w.WCHAR * 260)]

    class _Thread(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("tid", w.DWORD), ("pid", w.DWORD), ("base", w.LONG), ("delta", w.LONG),
                    ("flags", w.DWORD)]

    class _JobLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("t1", ctypes.c_int64), ("t2", ctypes.c_int64), ("flags", w.DWORD), ("wmin", ctypes.c_size_t),
                    ("wmax", ctypes.c_size_t), ("procs", w.DWORD), ("affinity", ctypes.c_size_t), ("prio", w.DWORD),
                    ("sched", w.DWORD), ("io", ctypes.c_uint64 * 6), ("mem", ctypes.c_size_t * 4)]

    def _sig(dll, name, res, *args):
        f = getattr(dll, name)
        f.restype, f.argtypes = res, list(args)
        return f

    _CloseHandle = _sig(_k, "CloseHandle", w.BOOL, w.HANDLE)
    _LocalFree = _sig(_k, "LocalFree", _P, _P)
    _GetCurrentProcess = _sig(_k, "GetCurrentProcess", w.HANDLE)
    _GetConsoleMode = _sig(_k, "GetConsoleMode", w.BOOL, w.HANDLE, ctypes.POINTER(w.DWORD))
    _CreateFile = _sig(_k, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, _P, w.DWORD, w.DWORD, w.HANDLE)
    _CreateDirectory = _sig(_k, "CreateDirectoryW", w.BOOL, w.LPCWSTR, _P)
    _PeekNamedPipe = _sig(_k, "PeekNamedPipe", w.BOOL, w.HANDLE, _P, w.DWORD, _P, ctypes.POINTER(w.DWORD), _P)
    _Snapshot = _sig(_k, "CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
    _First = _sig(_k, "Process32FirstW", w.BOOL, w.HANDLE, ctypes.POINTER(_Proc))
    _Next = _sig(_k, "Process32NextW", w.BOOL, w.HANDLE, ctypes.POINTER(_Proc))
    _FirstThread = _sig(_k, "Thread32First", w.BOOL, w.HANDLE, ctypes.POINTER(_Thread))
    _NextThread = _sig(_k, "Thread32Next", w.BOOL, w.HANDLE, ctypes.POINTER(_Thread))
    _OpenThread = _sig(_k, "OpenThread", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    _ResumeThread = _sig(_k, "ResumeThread", w.DWORD, w.HANDLE)
    _CreateJob = _sig(_k, "CreateJobObjectW", w.HANDLE, _P, w.LPCWSTR)
    _SetJob = _sig(_k, "SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, _P, w.DWORD)
    _AssignJob = _sig(_k, "AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
    _TerminateJob = _sig(_k, "TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
    _OpenToken = _sig(_adv, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE))
    _TokenInfo = _sig(_adv, "GetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int, _P, w.DWORD, ctypes.POINTER(w.DWORD))
    _SidToText = _sig(_adv, "ConvertSidToStringSidW", w.BOOL, _P, _pP)
    _TextToSd = _sig(_adv, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL, w.LPCWSTR, w.DWORD, _pP, _P)
    _SecByName = _sig(_adv, "GetNamedSecurityInfoW", w.DWORD, w.LPCWSTR, ctypes.c_int, w.DWORD, _pP, _P, _pP, _P, _pP)
    _SecByHandle = _sig(_adv, "GetSecurityInfo", w.DWORD, w.HANDLE, ctypes.c_int, w.DWORD, _pP, _P, _pP, _P, _pP)
    _AclInfo = _sig(_adv, "GetAclInformation", w.BOOL, _P, _P, w.DWORD, ctypes.c_int)
    _GetAce = _sig(_adv, "GetAce", w.BOOL, _P, w.DWORD, _pP)
    _Protect = _sig(_crypt, "CryptProtectData", w.BOOL, ctypes.POINTER(_Blob), w.LPCWSTR, ctypes.POINTER(_Blob), _P, _P, w.DWORD,
                    ctypes.POINTER(_Blob))
    _Unprotect = _sig(_crypt, "CryptUnprotectData", w.BOOL, ctypes.POINTER(_Blob), _P, ctypes.POINTER(_Blob), _P, _P, w.DWORD,
                      ctypes.POINTER(_Blob))
    _INVALID = w.HANDLE(-1).value
    _SYSTEM, _ADMINS = "S-1-5-18", "S-1-5-32-544"

    def _oserror(what: str, code: int | None = None) -> OSError:
        code = ctypes.get_last_error() if code is None else code
        return OSError(errno.EACCES, f"{what} (Windows error {code & 0xffffffff:#x})")


# --------------------------------------------------------------------------
# the key: DPAPI, for this Windows account
# --------------------------------------------------------------------------

_ENTROPY = b"ftask-vault store key v1"  # not a secret: it only keeps this blob from being opened by mistake as something else's
_UI_FORBIDDEN = 0x1                     # never a dialog. CRYPTPROTECT_LOCAL_MACHINE (0x4) must never be added


def _dpapi(fn, data: bytes, descr) -> bytes:
    src, ent = ctypes.create_string_buffer(data, len(data)), ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    a, e, out = _Blob(len(data), ctypes.addressof(src)), _Blob(len(_ENTROPY), ctypes.addressof(ent)), _Blob()
    ok = fn(ctypes.byref(a), descr, ctypes.byref(e), None, None, _UI_FORBIDDEN, ctypes.byref(out))
    code = ctypes.get_last_error()
    ctypes.memset(src, 0, len(data))
    if not ok:
        raise _oserror("Windows refused", code)
    try:
        return ctypes.string_at(out.p, out.n)
    finally:
        ctypes.memset(out.p, 0, out.n)
        _LocalFree(out.p)


def seal(key: bytes) -> bytes:
    return _dpapi(_Protect, key, "ftask-vault")


def unseal(blob: bytes) -> bytes:
    return _dpapi(_Unprotect, blob, None)


# --------------------------------------------------------------------------
# whose file it is
# --------------------------------------------------------------------------

def _sid_text(sid) -> str:
    out = ctypes.c_void_p()
    if not _SidToText(sid, ctypes.byref(out)):
        raise _oserror("cannot read an account id")
    try:
        return ctypes.wstring_at(out.value)
    finally:
        _LocalFree(out)


def _my_sid() -> str:
    tok = w.HANDLE()
    if not _OpenToken(_GetCurrentProcess(), 0x8, ctypes.byref(tok)):  # TOKEN_QUERY
        raise _oserror("cannot read this account's id")
    try:
        need = w.DWORD()
        _TokenInfo(tok, 1, None, 0, ctypes.byref(need))  # TokenUser
        buf = ctypes.create_string_buffer(need.value)
        if not _TokenInfo(tok, 1, buf, need, ctypes.byref(need)):
            raise _oserror("cannot read this account's id")
        return _sid_text(ctypes.c_void_p.from_buffer(buf).value)
    finally:
        _CloseHandle(tok)


def others_with_access(path, fd: int | None = None) -> str:
    """'' when only this user, SYSTEM and the administrators can use the file or folder; otherwise what is wrong with it."""
    owner, dacl, sd = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p()
    refs = (ctypes.byref(owner), None, ctypes.byref(dacl), None, ctypes.byref(sd))
    if fd is None:
        rc = _SecByName(str(path), 1, 0x5, *refs)  # SE_FILE_OBJECT; owner and access list
    else:
        rc = _SecByHandle(msvcrt.get_osfhandle(fd), 1, 0x5, *refs)
    if rc:
        raise _oserror("cannot read who may use it", rc)
    try:
        mine = {_my_sid(), _SYSTEM, _ADMINS}
        if not owner.value or _sid_text(owner) not in mine:
            return "it belongs to another account"
        if not dacl.value:
            return "every account can use it"
        size = _AclSize()
        if not _AclInfo(dacl, ctypes.byref(size), ctypes.sizeof(size), 2):
            raise _oserror("cannot read who may use it")
        for i in range(size.count):
            p = ctypes.c_void_p()
            if not _GetAce(dacl, i, ctypes.byref(p)):
                raise _oserror("cannot read who may use it")
            ace = _Ace.from_address(p.value)
            if ace.type == 1:  # denies something
                continue
            if ace.type != 0:
                return "it has an access rule this tool does not know"
            who = _sid_text(p.value + ctypes.sizeof(_Ace))
            if who in mine or not ace.mask or who == "S-1-3-4":  # S-1-3-4: the owner, checked above
                continue
            if who == "S-1-3-0" and ace.flags & 0x8:  # "whoever creates a file in here", on the folder itself without effect
                continue
            return f"another account can use it ({who})"
        return ""
    finally:
        _LocalFree(sd)


def is_link(st) -> bool:
    """A symbolic link, or on Windows any reparse point (os.lstat calls a junction a plain directory)."""
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def make_private_dir(path) -> None:
    """One folder only this user can open. FileExistsError when something is there."""
    if not WINDOWS:
        os.mkdir(path, 0o700)
        return
    me, sd = _my_sid(), ctypes.c_void_p()
    text = f"O:{me}D:P(A;OICI;FA;;;{me})(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"  # P: nothing comes from the folder above
    if not _TextToSd(text, 1, ctypes.byref(sd), None):
        raise _oserror("cannot make a private folder")
    try:
        sa = _SecAttr(ctypes.sizeof(_SecAttr), sd, False)
        if not _CreateDirectory(str(path), ctypes.byref(sa)):
            code = ctypes.get_last_error()
            if code == 183:
                raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
            raise _oserror(f"cannot make the folder {path}", code)
    finally:
        _LocalFree(sd)


def _known_folder(guid: str) -> Path:
    import uuid
    fid, out = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le), ctypes.c_void_p()
    get = _sig(ctypes.WinDLL("shell32"), "SHGetKnownFolderPath", ctypes.c_long, _P, w.DWORD, w.HANDLE, _pP)
    free = _sig(ctypes.WinDLL("ole32"), "CoTaskMemFree", None, _P)
    rc = get(ctypes.byref(fid), 0, None, ctypes.byref(out))
    try:
        if rc:
            raise _oserror("Windows did not say where this account's folder is", rc)
        return Path(ctypes.wstring_at(out.value))
    finally:
        free(out)


def windows_base() -> Path:
    """Local AppData, which stays on this computer (Roaming can be copied to a company server)."""
    return _known_folder("F1B32785-6FBA-4FCF-9D55-7B8E7F157091") / "ftask"


# --------------------------------------------------------------------------
# files
# --------------------------------------------------------------------------

_LINUX_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)  # a FIFO must not block the open


def _win_open(path, access: int, create: int, crt: int) -> int:
    # share read, write and delete, so a reader never stops another process from replacing the file; a link is opened itself
    h = _CreateFile(str(path), access, 0x7, None, create, 0x80 | 0x200000, None)
    if h is None or h == _INVALID:
        code = ctypes.get_last_error()
        if code in (2, 3):
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), str(path))
        raise _oserror("cannot open the file", code)
    try:
        fd = msvcrt.open_osfhandle(h, crt | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        _CloseHandle(h)
        raise
    try:
        if is_link(os.fstat(fd)):
            raise OSError(errno.ELOOP, "it is a link")
    except BaseException:
        os.close(fd)
        raise
    return fd


def open_read(path) -> int:
    """A descriptor for reading; a link at `path` is refused."""
    if WINDOWS:
        return _win_open(path, 0x80000000, 3, os.O_RDONLY)  # GENERIC_READ, OPEN_EXISTING
    return os.open(path, os.O_RDONLY | _LINUX_FLAGS)


def open_append(path) -> int:
    if WINDOWS:  # FILE_APPEND_DATA without FILE_WRITE_DATA: Windows itself puts each write at the end
        return _win_open(path, 0x4 | 0x80 | 0x20000 | 0x100000, 4, os.O_WRONLY | os.O_APPEND)
    return os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | _LINUX_FLAGS, 0o600)


def open_new(path) -> int:
    """A new private file for writing; whatever is already there is never opened."""
    return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0), 0o600)


def open_lock(path) -> int:
    if WINDOWS:
        return _win_open(path, 0x80000000 | 0x40000000, 4, os.O_RDWR)
    return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)


def try_lock(fd: int) -> bool:
    """The write lock on an open lock file, without waiting. It goes when the descriptor is closed or the process ends."""
    if WINDOWS:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    import fcntl
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def private_file(fd: int) -> None:
    if not WINDOWS:  # there the file takes the folder's access list
        os.fchmod(fd, 0o600)


def link(src, dst) -> None:
    os.link(src, dst) if WINDOWS else os.link(src, dst, follow_symlinks=False)


def replace(src, dst, wait: float = 2.0) -> None:
    """os.replace. A virus scanner or an indexer can hold a file open for a moment on Windows, so it is tried again there."""
    end = time.monotonic() + wait
    while True:
        try:
            return os.replace(src, dst)
        except PermissionError:
            if not WINDOWS or time.monotonic() >= end:
                raise
            time.sleep(0.02)


def fsync_dir(d) -> None:
    if WINDOWS:  # NTFS journals the rename; there is no call for it
        return
    try:
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except OSError:
        pass


_RESERVED = re.compile(r"(?:con|prn|aux|nul|conin\$|conout\$|com[0-9]|lpt[0-9])(?:\..*)?", re.I)


def reserved_name(filename: str) -> bool:
    """Names Windows keeps for devices, whatever comes after the first dot: con, nul.txt, com1.json."""
    return WINDOWS and _RESERVED.fullmatch(filename) is not None


# --------------------------------------------------------------------------
# the terminal
# --------------------------------------------------------------------------

OWN_TERMINAL = "your own terminal" + (" (a PowerShell or Command Prompt window)" if WINDOWS else "")


def at_terminal() -> bool:
    """Whether a person can type here. On Windows isatty() also says yes to the NUL device, so the console itself is asked."""
    try:
        if not sys.stdin.isatty():
            return False
        return not WINDOWS or bool(_GetConsoleMode(msvcrt.get_osfhandle(sys.stdin.fileno()), ctypes.byref(w.DWORD())))
    except (AttributeError, ValueError, OSError):
        return False


def ask_hidden(prompt: str) -> str:
    """getpass. In some Windows consoles Ctrl+V does not paste but types a control character, which would be saved as the password."""
    text = getpass.getpass(prompt)
    if WINDOWS:
        if _CTRL.search(text):
            raise ValueError("a control character was typed instead of the text (Ctrl+V does not paste in this window); nothing was saved. "
                             "Try again and paste with a right click")
        text = text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")  # the console hands over an emoji in two halves
    return text


def utf8_output() -> None:
    """Windows: what this tool prints into a pipe is UTF-8, as on Linux, not an old code page that cannot hold every name."""
    if WINDOWS and not os.environ.get("PYTHONIOENCODING"):
        for f in (sys.stdout, sys.stderr):
            try:
                if not f.isatty():
                    f.reconfigure(encoding="utf-8")
            except (AttributeError, ValueError, OSError):
                pass


# --------------------------------------------------------------------------
# running a command
# --------------------------------------------------------------------------

# more variables that change how a command is loaded or found, on Windows only
ENV_REFUSED = re.compile(r"COMSPEC|SYSTEMROOT|SYSTEMDRIVE|WINDIR|PATHEXT|TEMP|TMP|(?:LOCAL)?APPDATA|USERPROFILE|USERNAME|HOMEDRIVE|HOMEPATH|"
                         r"PROGRAM(?:FILES|DATA|W6432).*|COMMONPROGRAM.*|PSMODULEPATH|PSEXECUTIONPOLICYPREFERENCE|__PSLOCKDOWNPOLICY|"
                         r"COR_.*|CORECLR_.*|DOTNET_.*|COMPLUS_.*|__COMPAT_LAYER")
_BATCH_SPECIAL = set('&|<>^%!"\r\n')


def find_program(name: str, path: str | None = None) -> str | None:
    """Windows: the file that `name` runs, trying the usual endings (.exe, .cmd). A bare name is looked up on PATH only, never in the
    current folder, where Windows itself looks first."""
    exts = [e for e in (os.environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e.startswith(".")]
    known = os.path.splitext(name)[1].lower() in [e.lower() for e in exts]
    names = [name] if known else [name + e for e in exts] + [name]
    if os.path.dirname(name) or os.path.splitdrive(name)[0]:
        places = [""]
    else:
        places = [d for d in (p.strip('"') for p in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep)) if os.path.isabs(d)]
    for d in places:
        for n in names:
            full = os.path.abspath(os.path.join(d, n))
            if os.path.lexists(full) and not os.path.isdir(full):  # lexists: a program from the Microsoft Store is a kind of link
                return full
    return None


def batch_problem(argv: list) -> bool:
    """A .cmd or .bat gets its arguments through cmd.exe, which would run or change parts of them."""
    return str(argv[0]).lower().endswith((".cmd", ".bat")) and any(_BATCH_SPECIAL & set(str(a)) for a in argv[1:])


def wide_forms(value: str, forms) -> set:
    """What Windows programs print besides UTF-8: every form in UTF-16, and the value in this computer's two code pages."""
    out = {f.decode("utf-8").encode("utf-16-le") for f in forms}
    for enc in ("mbcs", "oem"):
        try:
            out.add(value.encode(enc))
        except UnicodeEncodeError:
            for how in ("replace", "backslashreplace"):  # what a program prints for a character its code page does not have
                f = value.encode(enc, how)
                if sum(c not in b"?" for c in f) >= 6:  # a row of question marks would match ordinary text
                    out.add(f)
    return out


def wait_readable(fd: int, seconds: float) -> bool:
    """Whether a read of this pipe would return at once (data, or the end of it), waiting up to `seconds`."""
    if not WINDOWS:
        import select
        poller = select.poll()  # not select(): that fails for descriptor numbers of 1024 and up
        poller.register(fd, select.POLLIN | select.POLLHUP)
        return bool(poller.poll(int(seconds * 1000)))
    end, n, pause = time.monotonic() + seconds, w.DWORD(), 0.001
    while True:
        if not _PeekNamedPipe(msvcrt.get_osfhandle(fd), None, 0, None, ctypes.byref(n), None) or n.value:
            return True  # an error is the closed other end: the read says so
        if time.monotonic() >= end:
            return False
        time.sleep(pause)
        pause = min(0.02, pause * 2)


class Job:
    """Windows: holds the command and everything it starts. There is no signal to ask a program to stop there, so ending `ftask-vault`
    from outside gives it no chance to act: the job then ends the command too, instead of leaving it running with the secret. After a
    normal exit `release` lets go of anything the command left running, as on Linux."""

    def __init__(self, proc):
        self.h = _CreateJob(None, None) if WINDOWS else None
        if WINDOWS and not (self.h and self._limit(0x2000) and _AssignJob(self.h, int(proc._handle))):  # KILL_ON_JOB_CLOSE
            e = _oserror("Windows cannot keep hold of the command")
            if self.h:
                _CloseHandle(self.h)
                self.h = None
            raise e

    def _limit(self, flags: int) -> bool:
        lim = _JobLimits(flags=flags)
        return bool(_SetJob(self.h, 9, ctypes.byref(lim), ctypes.sizeof(lim)))

    def kill(self) -> None:
        if self.h:
            _TerminateJob(self.h, 1)

    def release(self) -> None:
        if self.h:
            self._limit(0)
            _CloseHandle(self.h)
            self.h = None


def start(argv: list, **kw) -> tuple:
    """(process, job). On Windows the command is started asleep and only woken once it is in the job: nothing it starts can be outside.
    (If this process is killed between those two calls, the command stays asleep and never runs.)"""
    if not WINDOWS:
        proc = subprocess.Popen(argv, **kw)
        return proc, Job(proc)
    proc = subprocess.Popen(argv, creationflags=0x4, **kw)  # CREATE_SUSPENDED
    job = None
    try:
        job = Job(proc)
        _wake(proc.pid)
        return proc, job
    except BaseException:
        proc.kill()
        proc.wait()
        if job:
            job.release()
        for f in (proc.stdout, proc.stderr):
            if f:
                f.close()
        raise


def _wake(pid: int) -> None:
    h, woken = _Snapshot(0x4, 0), 0  # every thread; a process that sleeps since its start has one
    if h is None or h == _INVALID:
        raise _oserror("Windows cannot start the command")
    try:
        t = _Thread(size=ctypes.sizeof(_Thread))
        ok = _FirstThread(h, ctypes.byref(t))
        while ok:
            if t.pid == pid:
                th = _OpenThread(0x2, False, t.tid)
                if th:
                    woken += _ResumeThread(th) != 0xffffffff
                    _CloseHandle(th)
            ok = _NextThread(h, ctypes.byref(t))
    finally:
        _CloseHandle(h)
    if not woken:
        raise _oserror("Windows cannot start the command")


@contextmanager
def _processes():
    h = _Snapshot(0x2, 0)
    if h is None or h == _INVALID:
        yield {}
        return
    try:
        table, e = {}, _Proc(size=ctypes.sizeof(_Proc))
        ok = _First(h, ctypes.byref(e))
        while ok:
            table[e.pid] = (e.ppid, e.exe)
            ok = _Next(h, ctypes.byref(e))
        yield table
    finally:
        _CloseHandle(h)


def parents(pid: int, depth: int) -> list:
    """The names (never the arguments) of a process and its parents, nearest first."""
    out = []
    if WINDOWS:
        with _processes() as table:
            while len(out) < depth and pid in table:
                ppid, exe = table.pop(pid)  # pop: a number used again must not make a circle
                out.append(exe[:40])
                pid = ppid
        return out
    for _ in range(depth):
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                data = f.read().decode("utf-8", "replace")
            comm = data[data.index("(") + 1:data.rindex(")")]
            ppid = int(data[data.rindex(")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            break
        out.append(comm[:40])
        if ppid <= 1:
            break
        pid = ppid
    return out
