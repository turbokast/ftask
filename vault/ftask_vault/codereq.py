"""One-time sign-in codes typed by the human on the board for an agent that is waiting on a 2FA prompt.

When ftask-vault reaches a code box for a login with no authenticator key stored, `ftask-vault code NAME --fill` (or `--ask`) waits for
a code: the process that asks opens a Unix socket of its own in the user's runtime folder, puts a task on the board, and the board's
Logins page (boardpage.py) lists the waiting requests with a box for the code. What the human types goes over that socket to the
process that asked, which types it into the page.

  * the code lives in memory only: never in the database, history, events, hooks, logs or a reply
  * single use: the socket closes with the first good code, and it carries a random id, so a code typed for one request can
    never reach a later one of the same name
  * a request expires after at most 3 minutes (MAX_WAIT)
  * the folder is 0700 and the sockets 0600, and both ends check the other's user id (SO_PEERCRED): only processes of one local user
    can ask, list or answer. Processes of the human's own user are trusted here, as they are for the logins store itself
  * one waiting request per login name, and the page shows which process asked

Windows has no such sockets in Python. There the asking process listens on a loopback port and writes the port and a fresh random key into
a file in a folder only this user can open. Each end proves that it knows the key before the other says anything (HMAC over two random
numbers), so another account on the computer can neither read a request, answer one, nor pass itself off as the agent and be given a code.

Wire protocol (one JSON object per line, one exchange per connection; the asking process is the server):
  {"op": "info"}                         -> {"name", "id", "expires_in"}
  {"op": "code", "id": .., "code": ..}   -> {"ok": true} or {"error": ".."}
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import select
import socket
import stat
import struct
import time
from pathlib import Path

from . import osdep
from .logins import NAME_RE, validate_name

MAX_WAIT = 180          # seconds: a request never outlives 3 minutes
MAX_PENDING = 8         # requests listed at once
CODE_MIN, CODE_MAX = 4, 10
ENV_DIR = "FTASK_VAULT_CODES"  # tests only: another folder for the sockets
LINE_MAX = 1024
PEER_WAIT = 2.0         # seconds one connection may take
ANSWER_WAIT = 10.0      # seconds the board waits when it hands over a code: the agent may be busy with other connections first
LOOPBACK = osdep.WINDOWS  # a loopback port and a key file instead of a Unix socket (the tests turn it on elsewhere too)


class CodeError(Exception):
    pass


class Expired(CodeError):
    pass


class Late(CodeError):
    pass


def normalize_code(code) -> str:
    if not isinstance(code, str):
        raise CodeError("the code must be text")
    c = "".join(code.split())
    if not c.isdigit() or not (CODE_MIN <= len(c) <= CODE_MAX) or not c.isascii():
        raise CodeError(f"the code must be {CODE_MIN} to {CODE_MAX} digits")
    return c


def folder(create: bool = False) -> Path:
    env = os.environ.get(ENV_DIR)
    if osdep.WINDOWS:
        return _folder_windows(Path(env) if env else osdep.windows_base() / "vault-codes", create)
    d = Path(env) if env else Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "ftask-vault-codes"
    if create:
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
        except OSError as e:
            raise CodeError(f"no runtime folder for a code request ({e.strerror})") from None
    try:
        st = os.lstat(d)
    except OSError:
        raise CodeError("no code request is waiting") from None
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise CodeError(f"refusing to use {d}: it must be a folder of yours that nobody else can open")
    return d


def _folder_windows(d: Path, create: bool) -> Path:
    try:
        if create and not os.path.lexists(d):
            d.parent.mkdir(parents=True, exist_ok=True)
            try:
                osdep.make_private_dir(d)
            except FileExistsError:
                pass
        st = os.lstat(d)
        wrong = "it is not a plain folder" if osdep.is_link(st) or not stat.S_ISDIR(st.st_mode) else osdep.others_with_access(d)
    except FileNotFoundError:
        raise CodeError("no code request is waiting") from None
    except OSError as e:
        raise CodeError(f"no private folder for a code request ({e.strerror})") from None
    if wrong:
        raise CodeError(f"refusing to use {d}: {wrong}")
    return d


def _suffix() -> str:
    return ".port" if LOOPBACK else ".sock"


def _peer(conn) -> tuple:
    """(pid, uid) of the process at the other end, from the kernel."""
    pid, uid, _gid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return pid, uid


def who(pid: int) -> str:
    """'pid 1234: ftask-vault code': the program, and the sub-command only for our own tools (any other program's first
    argument could carry something private)."""
    try:   # the program from the kernel: a process can write anything into its own command line
        words = [os.path.basename(os.readlink(f"/proc/{pid}/exe")).removesuffix(" (deleted)")]
        argv = [os.path.basename(a.decode("utf-8", "replace")) for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:3]]
    except OSError:
        return f"pid {pid}"
    python = re.compile(r"python[0-9.]*")
    if python.fullmatch(words[0]):
        words = ["python"]
        if len(argv) > 1 and python.fullmatch(argv[0]):
            if argv[1] in ("ftask-vault", "ftask"):
                words = [argv[1]] + [a for a in argv[2:] if re.fullmatch(r"[a-z][a-z-]{0,30}", a)]
            elif re.fullmatch(r"[A-Za-z0-9_-]{1,40}\.py", argv[1]):
                words = [argv[1]]
    return f"pid {pid}: " + " ".join(words)[:80]


def _line(conn, limit: float) -> dict:
    """One JSON object, with a deadline for the whole line."""
    end, buf = time.monotonic() + limit, b""
    while b"\n" not in buf:
        left = end - time.monotonic()
        if len(buf) > LINE_MAX:
            raise CodeError("bad request")
        if left <= 0:
            raise Late("bad request")
        conn.settimeout(left)
        try:
            chunk = conn.recv(256)
        except TimeoutError:
            raise Late("bad request") from None
        if not chunk:
            break
        buf += chunk
    try:
        data = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    except ValueError:
        raise CodeError("bad request") from None
    if not isinstance(data, dict):
        raise CodeError("bad request")
    return data


def _send(conn, obj: dict) -> None:
    conn.sendall((json.dumps(obj) + "\n").encode("utf-8"))


# --------------------------------------------------------------------------
# the asking side (ftask-vault code)
# --------------------------------------------------------------------------

def _bind(path: Path) -> socket.socket:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        srv.bind(str(path))
    except OSError as e:
        srv.close()
        raise CodeError(f"cannot take a code request ({e.strerror or e})") from None
    finally:
        os.umask(old)
    srv.listen(8)
    return srv


def _bind_loopback(path: Path) -> tuple:
    """(listening socket, key) with the port, the key and who asks in `path`. The file appears whole or not at all, and never replaces one."""
    srv, key, tmp = socket.socket(socket.AF_INET, socket.SOCK_STREAM), secrets.token_bytes(32), None
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # without it another program could listen on the same port on Windows
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        pid = os.getpid()
        rec = {"port": srv.getsockname()[1], "key": key.hex(), "pid": pid, "who": f"pid {pid}: ftask-vault code"}
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}")
        with os.fdopen(osdep.open_new(tmp), "w", encoding="utf-8") as f:
            json.dump(rec, f)
        osdep.link(tmp, path)
    except OSError as e:
        srv.close()
        raise CodeError(f"cannot take a code request ({e.strerror or e})") from None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return srv, key


def _proof(key: bytes, side: str, a: str, b: str) -> str:
    return hmac.new(key, json.dumps([side, a, b]).encode("utf-8"), "sha256").hexdigest()


def _same(got, want: str) -> bool:
    return isinstance(got, str) and hmac.compare_digest(got.encode("utf-8", "replace"), want.encode())


def ask(name: str, timeout: int = MAX_WAIT, on_waiting=None) -> str:
    """Wait for the human's one-time code for login `name`. Raises Expired when none came and CodeError when it cannot ask."""
    validate_name(name)
    timeout = min(MAX_WAIT, max(10, int(timeout)))
    path = folder(create=True) / (name + _suffix())
    if os.path.lexists(path):
        if _request(path, {"op": "info"}) is not None:
            raise CodeError(f"a code for {name} is already being asked for; wait for that one to finish")
        path.unlink(missing_ok=True)  # left behind by a process that was killed
    rid = secrets.token_urlsafe(12)
    srv, key = _bind_loopback(path) if LOOPBACK else (_bind(path), b"")
    ino = os.lstat(path).st_ino
    end = time.monotonic() + timeout
    try:
        if on_waiting:
            on_waiting({"expires_in": timeout})
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise Expired("no code arrived in time")
            if not select.select([srv], [], [], min(left, 0.5))[0]:  # in short turns: on Windows Ctrl+C is not seen inside select
                continue
            conn, _ = srv.accept()
            with conn:
                try:
                    code = _serve(conn, name, rid, end, key)
                except (OSError, CodeError):
                    continue
            if code is not None:
                return code
    finally:
        srv.close()
        try:
            if os.lstat(path).st_ino == ino:
                path.unlink()
        except OSError:
            pass


def _serve(conn, name: str, rid: str, end: float, key: bytes = b"") -> str | None:
    """Answer one connection; the code when it carried a good one for this request."""
    if LOOPBACK:
        theirs, mine = _line(conn, PEER_WAIT).get("hello"), secrets.token_hex(16)
        if not isinstance(theirs, str):
            return None
        _send(conn, {"nonce": mine, "proof": _proof(key, "asker", theirs, mine)})
        req = _line(conn, PEER_WAIT)
        if not _same(req.get("proof"), _proof(key, "board", theirs, mine)):
            return None
    else:
        if _peer(conn)[1] != os.getuid():
            return None
        req = _line(conn, PEER_WAIT)
    if req.get("op") == "info":
        _send(conn, {"name": name, "id": rid, "expires_in": max(0, int(end - time.monotonic()))})
        return None
    if req.get("op") != "code" or not isinstance(req.get("id"), str) or not hmac.compare_digest(req["id"].encode(), rid.encode()):
        _send(conn, {"error": "that code request has expired or was already answered. If the agent asks again, type the newest code; "
                                 "if it does not, tell it to sign in again"})
        return None
    try:
        code = normalize_code(req.get("code"))
    except CodeError as e:
        _send(conn, {"error": str(e)})
        return None
    try:
        _send(conn, {"ok": True})
    except OSError:
        pass  # the page went away after sending: the code is good all the same
    return code


# --------------------------------------------------------------------------
# the board's side
# --------------------------------------------------------------------------

def _request(path: Path, req: dict, wait: float = PEER_WAIT) -> dict | None:
    """One exchange with the process behind `path`; None when nobody (of this user) answers there. Late when a code was sent and no answer came in time."""
    if LOOPBACK:
        return _request_loopback(path, req, wait)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(PEER_WAIT)
    try:
        s.connect(str(path))
        pid, uid = _peer(s)
        if uid != os.getuid():
            return None
        _send(s, req)
        return dict(_line(s, wait), pid=pid, who=who(pid))
    except Late:
        if req["op"] == "code":
            raise
        return None
    except (OSError, CodeError):
        return None
    finally:
        s.close()


def _request_loopback(path: Path, req: dict, wait: float = PEER_WAIT) -> dict | None:
    sent = False
    try:
        with os.fdopen(osdep.open_read(path), "rb") as f:
            if osdep.WINDOWS and osdep.others_with_access(path, f.fileno()):
                return None
            rec = json.loads(f.read(4096).decode("utf-8"))
        port, key, pid, by = int(rec["port"]), bytes.fromhex(rec["key"]), int(rec["pid"]), str(rec["who"])[:80]
        if len(key) != 32 or not 0 < port < 65536:
            return None
        with socket.create_connection(("127.0.0.1", port), timeout=PEER_WAIT) as s:
            mine = secrets.token_hex(16)
            _send(s, {"hello": mine})
            r = _line(s, wait)
            theirs = r.get("nonce")
            # the port may belong to another program by now: nothing more is said, and no code sent, before it has proved itself
            if not isinstance(theirs, str) or not _same(r.get("proof"), _proof(key, "asker", mine, theirs)):
                return None
            _send(s, dict(req, proof=_proof(key, "board", mine, theirs)))
            sent = True
            return dict(_line(s, wait), pid=pid, who=by)
    except Late:
        if req["op"] == "code":
            if sent:
                raise
            raise CodeError("the agent is busy and did not take the code. Try again in a moment") from None
        return None
    except (OSError, CodeError, ValueError, KeyError, TypeError):
        return None


def pending() -> list:
    """The waiting requests: name, id, seconds left and which process asks. Never a code."""
    try:
        d = folder()
    except CodeError:
        return []
    out = []
    for f in sorted(os.listdir(d))[:MAX_PENDING * 4]:
        name = f[:-5]
        if not f.endswith(_suffix()) or not NAME_RE.fullmatch(name) or len(out) >= MAX_PENDING:
            continue
        r = _request(d / f, {"op": "info"})
        if r and r.get("name") == name and isinstance(r.get("id"), str) and isinstance(r.get("expires_in"), int):
            out.append({"name": name, "id": r["id"][:64], "expires_in": r["expires_in"], "who": r["who"]})
    return out


def answer(name, rid, code) -> None:
    """Hand the human's code to the process that waits for it. CodeError (never with the code in it) when it did not get there."""
    c = normalize_code(code)
    if not isinstance(name, str) or not NAME_RE.fullmatch(name) or not isinstance(rid, str):
        raise CodeError("unknown request")
    try:
        r = _request(folder() / (name + _suffix()), {"op": "code", "id": rid, "code": c}, ANSWER_WAIT)
    except Late:
        raise Late("No answer came, so it is not certain that the agent has the code. See whether it goes on; if not, tell it to sign in again") from None
    if r is None:
        raise CodeError("the agent is no longer waiting for this code. Tell it to sign in again: the site then sends a new one")
    if r.get("ok") is not True:
        raise CodeError(str(r.get("error") or "the code was not taken")[:200])
