"""Who may be recorded as "founder".

The actor `founder` (the stored name for the human, kept from the pre-release builds) is the human's own: the web UI records it, after the human has proved who they are with a
passphrase only they know. The CLI refuses it (`reserved`), so the documented agent commands cannot write a human
answer, tick, note, upload or done.

What is stored: a scrypt hash of the passphrase in a 0600 file (never the passphrase, never a token). What a session
is: two tokens. The SESSION token is what may change things: the page keeps it in localStorage, so every tab of that
browser is signed in, also after a reload or when the board is opened again later (a deliberate trade: browsers write it to
disk, so a same-user process could read it there), and sends it in an `X-Ftask-Session` header. The LINK token is a
different value, made from the session token and never the other way round, only for reads a page cannot add a header to
(links, downloads, /x/ pages): the board's service worker adds it (links.py). It is no cookie: a cookie on `localhost` is sent to
every port of that name, so another local server the browser opens could get it and replay it. The link token is never accepted as the session token, and the form
token a plugin or Ask form needs is handed out only for the session token (server.py `/api/form-token`). Changing the
passphrase (or removing its file) ends every session: each one remembers which version of the file it was made under
(`generation`). Both expire after SESSION_TTL without use; each use of the session token extends them (a read by link does not).

The served board keeps its sessions in a 0600 file beside the database (`sessions_path`), so a restart signs nobody out. It
holds SHA-256 hashes of the tokens, which open nothing. Whoever can write that file could add a session of their own, as they
could already edit the database.

Sign-in failures are counted per client address (Sessions.begin_attempt), with a lock that doubles each time an
address reaches the limit again, so a guesser on another address cannot lock the human out (only a flood from
many addresses at once pauses sign-in for everyone, for one window). Behind a local reverse
proxy (for example `tailscale serve`) every request has the proxy's address, so all of them share one count.

Accepted (README, Known limits): while the board is stopped, another user of the computer can listen on its port. A page open or
opened then gives that program the session token, which a restart does not end, and a false page can ask for the passphrase itself. A
browser cannot tell who listens on a localhost port, so ending the sessions at a start would close only the first of the two. While
the board runs it holds both addresses of `localhost` (server.other_side).

What this does not stop, by design of the platform: a process running as the same user can still edit the database,
the auth file or the server's memory, or allocate a pseudo-terminal and run `ftask passphrase` before the human
sets one, or delete the auth file and do the same. Even without SQL, a few lines of Python importing this package can
record a human event. It closes the documented CLI and HTTP routes, so an agent (or a prompt-injected one) has to
attack the store on purpose instead of passing `--by founder` (or `--by human`).
"""
from __future__ import annotations

import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from . import osdep, paths

FOUNDER = "founder"
SESSION_TTL = 24 * 3600         # without use
SAVE_EVERY = 600                # a session's last use reaches the file at most this often
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}
MIN_LENGTH = 12
LOGIN_WINDOW = 300.0
LOGIN_MAX_FAILURES = 5          # per client address within LOGIN_WINDOW
LOGIN_MAX_LOCK = 3600.0         # the doubling lock of one address stops growing here
LOGIN_GLOBAL_FAILURES = 100     # all addresses together within LOGIN_WINDOW: a guess from many addresses at once


class AuthError(Exception):
    pass


RESERVED = (FOUNDER, "human")  # 'human' is how the docs name the person; neither may be claimed from the CLI


def is_reserved(actor) -> bool:
    return isinstance(actor, str) and "".join(ch for ch in actor if ch.isprintable()).strip().lower() in RESERVED


PATH_OVERRIDE: Path | None = None  # tests only; there is deliberately no environment variable for this


def auth_path() -> Path:
    """The account's own file: the home directory comes from the password database (from Windows itself there), not $HOME, so a process cannot
    point a board it starts at an auth file of its own with an environment variable."""
    if PATH_OVERRIDE is not None:
        return PATH_OVERRIDE
    if osdep.WINDOWS:
        return paths.app_dir_in(osdep.windows_config_base()) / "founder-auth.json"
    import pwd
    return paths.config_dir_at(Path(pwd.getpwuid(os.getuid()).pw_dir)) / "founder-auth.json"


def configured() -> bool:
    return auth_path().is_file()


def generation():
    """Which version of the passphrase file this is; None when there is none. store_passphrase always puts a new file in place."""
    try:
        s = auth_path().stat()
    except OSError:
        return None
    return s.st_ino, s.st_mtime_ns, s.st_size


def no_scrypt() -> str:
    """Why this Python cannot keep or check a passphrase; '' when it can. The Python 3.9 that Apple ships with its developer tools has no scrypt."""
    if getattr(hashlib, "scrypt", None):
        return ""
    return (f"this Python ({sys.executable}, {sys.version.split()[0]}) cannot check a passphrase: it was built without scrypt, as Apple's own is. "
            "Install ftask with another one: `uv tool install --force --python 3.13 ftask` (uv fetches it if you have none), "
            "or pipx from Homebrew. Your tasks stay")


def _hash(passphrase: str, salt: bytes, params: dict) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=params["n"], r=params["r"], p=params["p"],
                          maxmem=128 * 1024 * 1024, dklen=32)


_VERIFY_LOCK = threading.Lock()


def verify(passphrase: str) -> bool:
    with _VERIFY_LOCK:  # one 32 MiB scrypt at a time
        return _verify(passphrase)


def _verify(passphrase: str) -> bool:
    try:
        data = json.loads(auth_path().read_text(encoding="utf-8"))
        salt = base64.b64decode(data["salt"])
        want = base64.b64decode(data["hash"])
        got = _hash(passphrase, salt, data["params"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return hmac.compare_digest(got, want)


def previous_path() -> Path:
    """The sign-in file the last change replaced: put it back under the old name and the old passphrase works again."""
    path = auth_path()
    return path.with_name(path.name + ".previous")


def _put(path: Path, data: bytes) -> None:
    """A new private file in place of `path`, whole or not at all."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".founder-auth-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        osdep.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def store_passphrase(passphrase: str, current: str | None = None) -> None:
    """Save a passphrase. A sign-in file that is already there is only replaced by whoever gives the passphrase it holds: a
    test or a trial board once saved its own over the human's (a changed $HOME does not move this file, see auth_path) and locked them out."""
    if len(passphrase) < MIN_LENGTH:
        raise AuthError(f"the passphrase must be at least {MIN_LENGTH} characters")
    path = auth_path()
    replaced = None
    if os.path.lexists(path):
        with _VERIFY_LOCK:
            known = current is not None and _verify(current)
        if not known:
            raise AuthError(f"{path} already holds a passphrase, and it is only replaced with the current one. A changed HOME does not "
                            "move this file. A test or trial needs a sign-in file of its own (auth.PATH_OVERRIDE). If the passphrase is lost, or "
                            "the file is damaged or a dead link, move it away first")
        replaced = path.read_bytes()
    salt = secrets.token_bytes(16)
    data = {"v": 1, "params": SCRYPT, "salt": base64.b64encode(salt).decode(),
            "hash": base64.b64encode(_hash(passphrase, salt, SCRYPT)).decode()}
    path.parent.mkdir(parents=True, exist_ok=True)
    if replaced is not None:
        _put(previous_path(), replaced)
    _put(path, json.dumps(data).encode("utf-8"))


def set_passphrase_interactive() -> int:
    """`ftask passphrase`: the human sets or changes the passphrase in their own terminal. A terminal is a cost, not
    a boundary: it stops a non-interactive agent run, not an agent that allocates a pseudo-terminal."""
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("ftask: refusing to set the human passphrase without a terminal; run this yourself in your own shell",
              file=sys.stderr)
        return 2
    if no_scrypt():                                # before they type anything
        print(f"ftask: {no_scrypt()}", file=sys.stderr)
        return 1
    current = None
    changing = configured()
    if changing:
        current = getpass.getpass("Current passphrase: ")
        if not verify(current):
            print("ftask: wrong passphrase", file=sys.stderr)
            return 1
    first = getpass.getpass(f"New passphrase ({MIN_LENGTH} characters or more; nothing shows while you type): ")
    if len(first) < MIN_LENGTH:                    # said before they type it a second time
        print(f"ftask: the passphrase must be at least {MIN_LENGTH} characters", file=sys.stderr)
        return 2
    if first != getpass.getpass("Repeat it: "):
        print("ftask: the two passphrases differ", file=sys.stderr)
        return 1
    try:
        store_passphrase(first, current)
    except AuthError as e:
        print(f"ftask: {e}", file=sys.stderr)
        return 2
    if changing:
        print(f"ftask: new passphrase saved ({auth_path()}). Every tab and phone is signed out; sign in again when the board asks. No restart needed.")
    else:
        print(f"ftask: passphrase saved ({auth_path()}). Sign in with it on the board (`ftask serve`, http://localhost:4747).")
    return 0


def sessions_path(db_path, port, host="127.0.0.1") -> Path:
    """One file per served address: a second board on the same database (another port, or another address) keeps its own."""
    where = "" if host in ("127.0.0.1", "localhost") else "".join(c if c.isalnum() else "_" for c in host or "all") + "-"
    return Path(f"{db_path}.sessions-{where}{int(port)}.json")


def _sha(token) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def _plain(generation):
    """As it comes back from the file."""
    return json.loads(json.dumps(generation))


class Sessions:
    """Human sessions (a session token for changes and a separate link token for reads) plus a failure throttle for the
    login route, per client address. Kept in memory, and in `path` when there is one. Thread-safe."""

    def __init__(self, ttl=SESSION_TTL, max_failures=LOGIN_MAX_FAILURES, window=LOGIN_WINDOW, clock=None,
                 max_lock=LOGIN_MAX_LOCK, global_failures=LOGIN_GLOBAL_FAILURES, generation=lambda: None, path=None):
        self.generation = generation             # the passphrase's version now; a session made under another one is over
        self.path = Path(path) if path else None
        self.ttl, self.max_failures, self.window = ttl, max_failures, window
        self.clock = clock or (time.time if path else time.monotonic)     # a time in the file must mean the same after a restart
        self.tick = clock or time.monotonic      # for the sign-in locks: a computer clock that jumps must not lengthen one
        self.max_lock, self.global_failures = max_lock, global_failures
        self._rows: dict[str, dict] = {}         # hash of a session token -> {"link": hash, "until": expiry, "under": version}
        self._saved: dict[str, float] = {}       # hash of a session token -> the expiry the file has
        self._failures: dict[str, list] = {}     # address -> times of attempts not yet cleared by a success
        self._locked: dict[str, tuple] = {}      # address -> (locked until, lock length)
        self._lock = threading.Lock()
        if self.path:
            self._load()

    def _load(self) -> None:
        """What the file says; a missing or damaged one only means signing in again."""
        now = self.clock()
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            for k, r in data["sessions"].items():
                until = min(float(r["until"]), now + self.ttl)       # a clock that was put back lengthens nothing
                # a session saved by 0.7 or older has the hash of its cookie instead: it stays signed in, its cookie opens nothing
                # any more, and it gets its link token at the page's next request (valid)
                if until > now and isinstance(r.get("link", ""), str):
                    self._rows[k] = {"link": r.get("link", ""), "until": until, "under": r["under"]}
        except FileNotFoundError:
            return
        except Exception as e:      # whatever is in it, the board starts
            self._rows = {}
            print(f"ftask: the saved sign-ins could not be read, sign in again ({type(e).__name__})", file=sys.stderr, flush=True)
        self._saved = {k: r["until"] for k, r in self._rows.items()}

    def _save(self, ended=False) -> None:
        """Call with the lock held. A disk that refuses costs a sign-in after the next restart, never the sign-in of now. `ended`: a
        session is over, and a file that cannot be written must not bring it back: it goes, and with it the other sign-ins at a restart."""
        if not self.path:
            return
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".sessions-")      # 0600
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"v": 1, "sessions": self._rows}, f)
            osdep.replace(tmp, self.path)
        except OSError as e:
            print(f"ftask: the sign-ins could not be saved ({type(e).__name__})", file=sys.stderr, flush=True)
            for p in (tmp, self.path if ended else None):
                try:
                    if p:
                        os.unlink(p)
                except FileNotFoundError:
                    pass
                except OSError:             # a folder that lets nothing go: empty the file itself
                    try:
                        os.truncate(p, 0)
                    except OSError:
                        print(f"ftask: {p} could not be emptied: delete it, or a sign-out may not hold after a restart", file=sys.stderr, flush=True)
        self._saved = {k: r["until"] for k, r in self._rows.items()}       # also after a failure: the next try is in SAVE_EVERY, not at every click

    def begin_attempt(self, addr: str = "") -> bool:
        """Count a login attempt before the passphrase is checked, so parallel guesses cannot all slip under the
        limit. False while this address is locked, or while every address together has failed too often. An address
        that reaches the limit is locked for the window, then twice as long each time it reaches it again (up to
        max_lock). A successful login clears its address (`create`)."""
        with self._lock:
            now = self.tick()
            for a in list(self._failures):
                self._failures[a] = [t for t in self._failures[a] if now - t < self.window]
                if not self._failures[a]:
                    del self._failures[a]
            for a in [a for a, (u, _) in self._locked.items() if now >= u + self.max_lock]:
                del self._locked[a]           # quiet for max_lock after its lock ended: the address starts over
            until, length = self._locked.get(addr, (0.0, 0.0))
            if now < until:
                return False
            if sum(len(v) for v in self._failures.values()) >= self.global_failures:
                return False
            mine = self._failures.setdefault(addr, [])
            mine.append(now)
            if len(mine) > self.max_failures:
                length = min(self.max_lock, length * 2 if length else self.window)
                self._locked[addr] = (now + length, length)
                del mine[:-self.max_failures]     # kept until the window passes: they count towards the overall ceiling
                return False
            return True

    @staticmethod
    def _link(token) -> str:
        return hmac.new(token.encode("utf-8", "surrogatepass"), b"link", hashlib.sha256).hexdigest()

    def create(self, addr: str = "", under=...) -> str:
        """A new session; returns the session token (link_for gives its link token). `under` is the passphrase's generation read
        BEFORE it was checked, so a change in between ends this session too."""
        token = secrets.token_urlsafe(32)
        under = self.generation() if under is ... else under
        with self._lock:
            now = self.clock()
            for k in [k for k, r in self._rows.items() if r["until"] <= now]:
                del self._rows[k]
            self._rows[_sha(token)] = {"link": _sha(self._link(token)), "until": now + self.ttl, "under": _plain(under)}
            self._failures.pop(addr, None)
            self._locked.pop(addr, None)
            self._save()
        return token

    def _live(self, key) -> bool:
        """Not expired, and the passphrase is still the one it signed in with (call with the lock held)."""
        row = self._rows.get(key)
        if row is None:
            return False
        late = row["until"] <= self.clock()
        if late or row["under"] != _plain(self.generation()):
            del self._rows[key]
            self._save(ended=late)      # over for good, also if the clock goes back; an old passphrase's stays out by what its row says
            return False
        row["until"] = min(row["until"], self.clock() + self.ttl)       # a clock that was put back lengthens nothing
        return True

    def _by_link(self, link):
        h = _sha(link) if link else None
        return next((k for k, r in self._rows.items() if r["link"] == h), None) if h else None

    def valid(self, token: str) -> bool:
        """Is this a live SESSION token (never a link token)?"""
        if not token:
            return False
        key = _sha(token)
        with self._lock:
            if not self._live(key):
                return False
            until = self._rows[key]["until"] = self.clock() + self.ttl      # idle timeout: use keeps the session alive
            fresh = not self._rows[key]["link"]
            if fresh:
                self._rows[key]["link"] = _sha(self._link(token))
            if self.path and (fresh or until - self._saved.get(key, 0) > SAVE_EVERY):
                self._save()
            return True

    def valid_link(self, link: str) -> bool:
        """Is this the live LINK token of a session? Reads only, and a read by link does not extend the session (only the
        signed-in page, with the session token, keeps it alive)."""
        with self._lock:
            return self._live(self._by_link(link))

    def known(self, token: str, link: str = "", key: str = "") -> bool:
        """Does the session token, the link token or the key (key_for) belong to a live session? Only looks: unlike valid(), it never extends one."""
        with self._lock:
            return bool(token and self._live(_sha(token))) or self._live(self._by_link(link)) or self._live(key)

    def link_for(self, token: str) -> str:
        """The link token of a live session token, else ''."""
        return self._link(token) if self.valid(token) else ""

    def key_for(self, token: str) -> str:
        """The name a live session goes by inside this server (its hash, which opens nothing), else ''. Form tokens are made for it."""
        return _sha(token) if self.valid(token) else ""

    def keys(self) -> list:
        """The key of every live session (server._form_owner)."""
        with self._lock:
            return [k for k in list(self._rows) if self._live(k)]

    def revoke(self, token: str) -> None:
        with self._lock:
            if token and self._rows.pop(_sha(token), None) is not None:
                self._save(ended=True)
