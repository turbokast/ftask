"""Who may be recorded as "founder".

The actor `founder` (the stored name for the human, kept from the pre-release builds) is the human's own: the web UI records it, after the human has proved who they are with a
passphrase only they know. The CLI refuses it (`reserved`), so the documented agent commands cannot write a human
answer, tick, note, upload or done.

What is stored: a scrypt hash of the passphrase in a 0600 file (never the passphrase, never a token). What a session
is: two random tokens the server keeps in memory. The SESSION token is what may change things: the page keeps it in
sessionStorage, so a tab survives a reload (a deliberate trade: browsers write sessionStorage to disk, so a same-user
process could read it there), and sends it in an `X-Ftask-Session` header. The COOKIE token is a different value, only
for reads a page cannot add a header to (links, downloads, /x/ pages): a cookie on `localhost` is sent to every port of
that name, so another local server the browser opens could get it, and that must not let it write. The cookie token is
never accepted as the session token, and the form token a plugin or Ask form needs is handed out only for the session
token (server.py `/api/form-token`). Changing the passphrase (or removing its file) ends every session: each one remembers which
version of the file it was made under (`generation`). Both expire after SESSION_TTL without use; each use of the session token extends them (a read by cookie does not).

Sign-in failures are counted per client address (Sessions.begin_attempt), with a lock that doubles each time an
address reaches the limit again, so a guesser on another address cannot lock the human out (only a flood from
many addresses at once pauses sign-in for everyone, for one window). Behind a local reverse
proxy (for example `tailscale serve`) every request has the proxy's address, so all of them share one count.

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
import pwd
import secrets
import sys
import tempfile
import threading
import time
from pathlib import Path
from . import paths

FOUNDER = "founder"
SESSION_TTL = 8 * 3600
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
    """The account's own file: the home directory comes from the password database, not $HOME, so a process cannot
    point a board it starts at an auth file of its own with an environment variable."""
    if PATH_OVERRIDE is not None:
        return PATH_OVERRIDE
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


def store_passphrase(passphrase: str) -> None:
    if len(passphrase) < MIN_LENGTH:
        raise AuthError(f"the passphrase must be at least {MIN_LENGTH} characters")
    salt = secrets.token_bytes(16)
    data = {"v": 1, "params": SCRYPT, "salt": base64.b64encode(salt).decode(),
            "hash": base64.b64encode(_hash(passphrase, salt, SCRYPT)).decode()}
    path = auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".founder-auth-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_passphrase_interactive() -> int:
    """`ftask passphrase`: the human sets or changes the passphrase in their own terminal. A terminal is a cost, not
    a boundary: it stops a non-interactive agent run, not an agent that allocates a pseudo-terminal."""
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("ftask: refusing to set the human passphrase without a terminal; run this yourself in your own shell",
              file=sys.stderr)
        return 2
    changing = configured()
    if changing:
        if not verify(getpass.getpass("Current passphrase: ")):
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
        store_passphrase(first)
    except AuthError as e:
        print(f"ftask: {e}", file=sys.stderr)
        return 2
    if changing:
        print(f"ftask: new passphrase saved ({auth_path()}). Every tab and phone is signed out; sign in again when the board asks. No restart needed.")
    else:
        print(f"ftask: passphrase saved ({auth_path()}). Sign in with it on the board (`ftask serve`, http://localhost:4747).")
    return 0


class Sessions:
    """In-memory human sessions (a session token for changes and a separate cookie token for reads) plus a failure
    throttle for the login route, per client address. Thread-safe."""

    def __init__(self, ttl=SESSION_TTL, max_failures=LOGIN_MAX_FAILURES, window=LOGIN_WINDOW, clock=time.monotonic,
                 max_lock=LOGIN_MAX_LOCK, global_failures=LOGIN_GLOBAL_FAILURES, generation=lambda: None):
        self.generation = generation             # the passphrase's version now; a session made under another one is over
        self._made_under: dict[str, object] = {} # session token -> the version it signed in with
        self.ttl, self.max_failures, self.window, self.clock = ttl, max_failures, window, clock
        self.max_lock, self.global_failures = max_lock, global_failures
        self._tokens: dict[str, float] = {}      # session token -> expiry
        self._cookies: dict[str, str] = {}       # cookie token -> its session token
        self._cookie_of: dict[str, str] = {}     # session token -> its cookie token
        self._failures: dict[str, list] = {}     # address -> times of attempts not yet cleared by a success
        self._locked: dict[str, tuple] = {}      # address -> (locked until, lock length)
        self._lock = threading.Lock()

    def begin_attempt(self, addr: str = "") -> bool:
        """Count a login attempt before the passphrase is checked, so parallel guesses cannot all slip under the
        limit. False while this address is locked, or while every address together has failed too often. An address
        that reaches the limit is locked for the window, then twice as long each time it reaches it again (up to
        max_lock). A successful login clears its address (`create`)."""
        with self._lock:
            now = self.clock()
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

    def create(self, addr: str = "", under=...) -> str:
        """A new session; returns the session token (cookie_for gives its cookie token). `under` is the passphrase's generation read
        BEFORE it was checked, so a change in between ends this session too."""
        token, cookie = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        under = self.generation() if under is ... else under
        with self._lock:
            now = self.clock()
            self._prune(now)
            self._tokens[token] = now + self.ttl
            self._made_under[token] = under
            self._cookies[cookie], self._cookie_of[token] = token, cookie
            self._failures.pop(addr, None)
            self._locked.pop(addr, None)
        return token

    def _prune(self, now) -> None:
        for t in [t for t, exp in self._tokens.items() if exp <= now]:
            self._drop(t)

    def _live(self, token) -> bool:
        """Not expired, and the passphrase is still the one it signed in with (call with the lock held)."""
        exp = self._tokens.get(token) if token else None
        if exp is None or exp <= self.clock():
            return False
        if self._made_under.get(token) != self.generation():
            self._drop(token)
            return False
        return True

    def _drop(self, token) -> None:
        self._tokens.pop(token, None)
        self._made_under.pop(token, None)
        c = self._cookie_of.pop(token, None)
        if c is not None:
            self._cookies.pop(c, None)

    def valid(self, token: str) -> bool:
        """Is this a live SESSION token (never a cookie token)?"""
        if not token:
            return False
        with self._lock:
            if not self._live(token):
                return False
            self._tokens[token] = self.clock() + self.ttl              # idle timeout: use keeps the session alive
            return True

    def valid_cookie(self, cookie: str) -> bool:
        """Is this the live COOKIE token of a session? Reads only, and a read by cookie does not extend the session (only the
        signed-in page, with the session token, keeps it alive)."""
        with self._lock:
            return self._live(self._cookies.get(cookie) if cookie else None)

    def known(self, token: str, cookie: str = "") -> bool:
        """Does either token belong to a live session? Only looks: unlike valid(), it never extends one."""
        with self._lock:
            return self._live(token) or self._live(self._cookies.get(cookie))

    def cookie_for(self, token: str) -> str:
        """The cookie token of a live session token, else ''."""
        if not self.valid(token):
            return ""
        with self._lock:
            return self._cookie_of.get(token, "")

    def revoke(self, token: str) -> None:
        with self._lock:
            self._drop(token)
