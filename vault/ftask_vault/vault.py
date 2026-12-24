"""Any secret, not only site logins: API keys, tokens and generated keys that agents must use but never read.

Store: one file per secret in the `values` folder inside the logins folder (folder 0700, files 0600, owned by the current
user; anything else is refused). It is always encrypted with the logins store's key, which is sealed in this machine's
security chip (`ftask-vault encrypt-store` makes it), under its own sub-keys. The name, the note, the date and where the
value came from stay readable so that listing needs no key; the seal covers them, so editing them breaks the record.

Names: lower-case words, optionally `project/name` (up to three parts), e.g. `acme/api-key`.

A value leaves the store through exactly one place: `_load_value`, used by `run` (the `exec` command), by `to_ssm`
(`secret to-aws`, which hands it to the aws command for AWS Parameter Store) and by nothing else. Every other
function returns metadata only. No exception, log line or return value of this module carries a value.

What `exec` does and does not protect: it puts the value in one environment variable of the command it starts and
replaces the value (also base64, URL-encoded and hex forms of it) in that command's output. That keeps a value out of an
agent's transcript by accident. It does NOT stop a command written to disguise the value (reversing it, printing it one
character a line, writing it to a file). Without an operating-system boundary between the human and the agents (a second
user that owns the store) this is a guard rail against accidents and copy-pasted prompt injection, not a boundary against
a malicious program running as this user: it can import this module, ask the chip for the key, or read the value through
what `exec` runs. The store's threat model, in full, is in SECURITY.md.

CLI (reached through `ftask-vault`, see `main`): secret list | show | set | new | roll | rm | to-aws, and exec.
"""
from __future__ import annotations

import argparse
import base64
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path

from ftask import redact

from . import logins as lg
from . import osdep, settings

FOLDER = "values"
_SEG = r"[a-z0-9][a-z0-9._-]{0,40}"
NAME_RE = re.compile(rf"^{_SEG}(?:/{_SEG}){{0,2}}$")
FILE_RE = re.compile(rf"^{_SEG}(?:@{_SEG}){{0,2}}\.json$")
_BAD_VALUE_CHARS = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,80}$")
LIMITS = {"value": 8192, "note": 500}
ORIGINS = ("human", "generated")
KINDS = ("token", "hex", "base64", "password")
LOCK_WAIT = 10.0  # seconds a writer waits for the store's write lock before giving up with "store busy"
EXEC_ALARM_EXECS = 20  # more than this many execs of one secret ...
EXEC_ALARM_MINUTES = 10  # ... within this many minutes raises an alarm on the board (guessing a 6-character value takes a few hundred)
AUDIT_FILE = ".exec-audit.jsonl"
AUDIT_MAX = 512 * 1024
CHAIN_DEPTH = 8
PREV_SUFFIX = ".prev"
NONCE_LEN, TAG_LEN, BLOCK = 24, 32, 64
BYTES_RANGE = (16, 512)  # token, hex, base64: random bytes
LENGTH_RANGE = (20, 512)  # password: characters
DEFAULT_SIZE = {"token": 32, "hex": 32, "base64": 32, "password": 24}
MIN_SCRUB = 6  # a shorter value cannot be replaced in output without mangling ordinary text, so exec refuses it
# Variables that change how the started command itself is loaded or found. A secret has no business in them.
_ENV_REFUSED = re.compile(r"^(?:PATH|HOME|SHELL|IFS|ENV|BASH_ENV|PWD|USER|LOGNAME|LD_.*|DYLD_.*|PYTHON.*|NODE_OPTIONS|NODE_PATH|PERL5.*|RUBY.*|GIT_.*|PROMPT_COMMAND|PS4|SHELLOPTS|BASHOPTS|CDPATH|GCONV_PATH|JAVA_TOOL_OPTIONS|.*_PROXY|SSL_CERT_.*)$")


class VaultError(lg.LoginError):
    """Anything wrong with a stored secret or with using one. The message never contains a value."""


class Invalid(VaultError, lg.Invalid):
    pass


class NotFound(VaultError, lg.NotFound):
    pass


class Exists(VaultError, lg.Exists):
    pass


class Busy(VaultError, lg.Busy):
    pass


# --------------------------------------------------------------------------
# names, folder, key
# --------------------------------------------------------------------------

NAME_LOOKS_LIKE_A_KEY = ("that looks like a password, key or token, not a name: names are readable by agents. Use a short label such as "
                         "acme/api-key, and type the secret itself in the Value box")


def validate_name(name, *, choosing: bool = False) -> str:
    """The name's form. With `choosing` (a name is being made up: save of a new secret, create, a step's name) it must also not look
    like a credential. Lookups (exec, delete, undo, a replace of a stored secret) check the form only, so a record that is already
    stored can always be used and removed."""
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Invalid("a secret's name is lower-case letters, digits, dot, dash or underscore, optionally project/name "
                      "(up to three parts), for example acme/api-key")
    if choosing and redact.name_looks_like_credential(name):
        raise Invalid(NAME_LOOKS_LIKE_A_KEY)
    if osdep.reserved_name(name.replace("/", "@")):
        raise Invalid(f"Windows keeps the name {name!r} for a device; choose another one")
    return name


def _file(name: str) -> str:
    return validate_name(name).replace("/", "@") + ".json"


def _prev_file(name: str) -> str:
    return validate_name(name).replace("/", "@") + PREV_SUFFIX


def store_dir() -> Path:
    return lg.store_dir() / FOLDER


def _ensure_dir(create: bool) -> Path:
    d = store_dir()
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        if not create:
            return d
        lg._ensure_dir(True)
        try:
            osdep.make_private_dir(d)
        except FileExistsError:
            pass
        st = os.lstat(d)
    except OSError as e:
        raise lg.Unsafe(f"cannot use the secrets folder: {e.strerror}") from None
    if not stat.S_ISDIR(st.st_mode) or osdep.is_link(st):
        raise lg.Unsafe("refusing to use the secrets folder: it is not a plain folder (a link or a file)")
    lg._check_mode(st, "the secrets folder", d, "700")
    return d


def _master() -> bytes:
    """The logins store's sealed key. Secrets are never written unencrypted, so without a sealed key nothing is stored."""
    d = lg._ensure_dir(False)  # the folder is checked too, not only the key file in it
    if not lg.encrypted_store(d):
        raise lg.NoKey("the store has no sealed key yet, and secrets are only ever stored encrypted; run: ftask-vault encrypt-store")
    return lg._master_key(d)


def _keys(master: bytes) -> tuple:
    return lg._sub(master, b"vault enc"), lg._sub(master, b"vault mac")


# --------------------------------------------------------------------------
# the record on disk
# --------------------------------------------------------------------------

def _header(name: str, rec: dict) -> bytes:
    """Everything readable in the file that the seal must cover."""
    head = {"vault": 1, "name": name, "note": rec["note"], "saved": rec["saved"], "origin": rec["origin"], "kind": rec["kind"]}
    if "size" in rec:  # records made since the size was added carry it; dropping or editing it breaks the seal
        head["size"] = rec["size"]
    return json.dumps(head, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _seal(master: bytes, name: str, value: str, note: str, origin: str, kind: str, saved: str, size: int = 0) -> dict:
    out = {"vault": 1, "name": name, "note": note, "saved": saved, "origin": origin, "kind": kind, "size": size}
    plain = json.dumps({"value": value}, ensure_ascii=False).encode("utf-8")
    plain += b" " * (-len(plain) % BLOCK)  # hide the length to within 64 bytes
    k_enc, k_mac = _keys(master)
    nonce = secrets.token_bytes(NONCE_LEN)
    ct = bytes(a ^ b for a, b in zip(plain, lg._stream(k_enc, nonce, len(plain))))
    tag = hmac.new(k_mac, _header(name, out) + b"\x00" + nonce + ct, hashlib.sha256).digest()
    out["enc"] = {"alg": "hmac-sha256-ctr+hmac-sha256", "nonce": base64.b64encode(nonce).decode(),
                  "ct": base64.b64encode(ct).decode(), "tag": base64.b64encode(tag).decode()}
    return out


def _read_record(name: str, prev: bool = False) -> dict:
    """The record as it is on disk, value still sealed. `prev`: the one generation kept from before the last replace."""
    fname = _prev_file(name) if prev else _file(name)
    d = _ensure_dir(False)
    try:
        fd = osdep.open_read(d / fname)
    except FileNotFoundError:
        raise NotFound(f"no {'previous version of the ' if prev else 'stored '}secret called {name!r}"
                       + ("" if prev else "; `ftask-vault secret list` shows what exists")) from None
    except OSError:
        raise lg.Unsafe(f"cannot open the stored secret {name!r}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise lg.Unsafe(f"refusing to use the stored secret {name!r}: not a regular file")
        lg._check_mode(st, "the stored secret file", Path(fname), "600", fd)
        with os.fdopen(fd, "rb", closefd=False) as f:
            raw = f.read(65536)
    finally:
        os.close(fd)
    damaged = VaultError(f"the stored secret {name!r} is damaged; it has to be saved again")
    try:
        rec = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise damaged from None
    if (not isinstance(rec, dict) or rec.get("vault") != 1 or rec.get("name") != name or not isinstance(rec.get("enc"), dict)
            or not all(isinstance(rec.get(k), str) for k in ("note", "saved", "origin", "kind"))
            or (("size" in rec) and (isinstance(rec["size"], bool) or not isinstance(rec["size"], int)))):
        raise damaged
    return rec


def _opened(name: str, rec: dict, k_mac: bytes) -> tuple:
    """(nonce, ciphertext) of a record whose seal checks out; anything else is 'damaged'. The nonce, tag and ciphertext
    must have exactly the lengths this tool writes: the seal covers nonce||ciphertext, so a record with a nonce one byte
    longer and a ciphertext one byte shorter would otherwise carry the same tag."""
    damaged = VaultError(f"the stored secret {name!r} was changed outside this tool or is damaged, so it cannot be opened; "
                         "it has to be saved again")
    try:
        enc = rec["enc"]
        nonce, ct, tag = (base64.b64decode(enc[k], validate=True) for k in ("nonce", "ct", "tag"))
    except (KeyError, TypeError, ValueError):
        raise damaged from None
    if len(nonce) != NONCE_LEN or len(tag) != TAG_LEN or not ct or len(ct) % BLOCK:
        raise damaged
    want = hmac.new(k_mac, _header(name, rec) + b"\x00" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(want, tag):
        raise damaged
    return nonce, ct


def _load_value(name: str) -> str:
    """The stored value. Only `run`, `to_ssm` (to AWS Parameter Store) and the tests call this."""
    rec = _read_record(name)
    damaged = VaultError(f"the stored secret {name!r} was changed outside this tool or is damaged, so it cannot be opened; "
                         "it has to be saved again")
    k_enc, k_mac = _keys(_master())
    nonce, ct = _opened(name, rec, k_mac)
    plain = bytes(a ^ b for a, b in zip(ct, lg._stream(k_enc, nonce, len(ct))))
    try:
        value = json.loads(plain.decode("utf-8"))["value"]
        if not isinstance(value, str):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise damaged from None
    return value


def describe(m: dict) -> str:
    """One line for the task history and the push to an agent: name, where the value came from, how to use it."""
    return (f"secret saved: {m['name']} ({'generated' if m['origin'] == 'generated' else 'typed by the human'}); "
            f"use it with: ftask-vault exec {m['name']} -- COMMAND (variable ${m['env']})")


def meta(name: str, rec: dict | None = None) -> dict:
    """What anyone may see about a stored secret. Never the value. The origin and date are what the file says; `list_meta`
    checks them against the seal where the key is available."""
    rec = rec if rec is not None else _read_record(name)
    return {"name": name, "note": rec["note"], "saved": rec["saved"], "origin": rec["origin"], "kind": rec["kind"],
            "env": default_env(name)}


def _prev_info(name: str, k_mac: bytes | None = None):
    """What the kept previous version is (date, who made it), or None. With the MAC key its seal is checked too, so the label an
    Undo button shows is not just what the file says. Nothing here opens a value."""
    try:
        rec = _read_record(name, prev=True)
        if k_mac is not None:
            _opened(name, rec, k_mac)
    except NotFound:
        return None
    except lg.LoginError as e:
        return {"problem": str(e)}
    return {"saved": rec["saved"], "origin": rec["origin"]}


def list_meta(verify: bool = False) -> list:
    """Every stored secret's metadata. Listing needs no key. With `verify` (`ftask-vault secret list` passes it) the
    key is fetched when needed, and each record's seal is checked: a record whose readable part (origin, date, note) was edited
    outside this tool is listed as a problem, so the 'typed by you' label cannot be forged by editing the file. Without `verify`
    the key is used only if this process already holds it; rows that were not checked carry `verified: false`."""
    d = _ensure_dir(False)
    if not d.exists():
        return []
    k_mac = None
    try:
        if verify or lg._key_cache.get(str(lg.store_dir())) is not None:
            k_mac = _keys(_master())[1]
    except lg.LoginError:
        k_mac = None
    audit = audit_summary()
    out = []
    for fname in sorted(os.listdir(d)):
        if not FILE_RE.fullmatch(fname):
            continue
        name = fname[:-5].replace("@", "/")
        try:
            rec = _read_record(name)
            m = meta(name, rec)
            if k_mac is not None:
                _opened(name, rec, k_mac)
            m["verified"] = k_mac is not None
            m["prev"] = _prev_info(name, k_mac)
            m.update(audit.get(name) or {"exec_count": 0, "execs": [], "alarm": False})
            m["alarm_limit"], m["alarm_minutes"] = EXEC_ALARM_EXECS, EXEC_ALARM_MINUTES
            out.append(m)
        except lg.LoginError as e:
            out.append({"name": name, "problem": str(e)})
    return out


def exists(name: str) -> bool:
    try:
        return os.path.lexists(store_dir() / _file(name))
    except lg.LoginError:
        return False


def replace_needs_the_name(name: str) -> bool:
    """True unless the stored record is one an agent made, which its seal proves. A step an agent wrote must not replace a value
    the human typed (or one that cannot be told apart from it) on a single click."""
    try:
        rec = _read_record(name)
        _opened(name, rec, _keys(_master())[1])
    except lg.LoginError:
        return True
    return rec["origin"] != "generated"


@contextmanager
def _locked(d: Path):
    """One writer at a time across processes: the human's save and an agent's roll must not interleave. Waits
    at most LOCK_WAIT seconds: a process that holds the lock and never lets go gives a 'store busy' error, not a command that hangs."""
    fd = osdep.open_lock(d / ".lock")
    try:
        deadline = time.monotonic() + LOCK_WAIT
        while not osdep.try_lock(fd):
            if time.monotonic() >= deadline:
                raise Busy("the secrets store is busy (another process holds its write lock); nothing was changed, try again in a moment")
            time.sleep(0.05)
        yield
    finally:
        os.close(fd)


def _fsync_dir(d: Path) -> None:
    osdep.fsync_dir(d)


SWAP_PREFIX = ".swap-"


def _housekeeping(d: Path) -> None:
    """With the write lock held, before anything else: finish an undo that was cut off between its two renames (the swap link
    is the only copy of the replaced record then), and remove temp files a killed save left behind. A temp file with a second
    link is a kept record in the middle of being moved, never rubbish, whatever its age."""
    try:
        names = os.listdir(d)
    except OSError:
        return
    for n in names:
        try:
            if n.startswith(SWAP_PREFIX) and n.endswith(PREV_SUFFIX):
                target = d / n[len(SWAP_PREFIX):]
                if os.path.lexists(target):
                    os.unlink(d / n)
                else:
                    osdep.replace(d / n, target)
            elif n.startswith(".tmp-") and n.endswith(".part"):
                st = os.lstat(d / n)
                if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and time.time() - st.st_mtime > 3600.0:
                    os.unlink(d / n)
        except OSError:
            pass


def _keep_previous(d: Path, name: str) -> None:
    """With the write lock held: the record about to be replaced becomes `<name>.prev` (one generation), so a replace can be undone."""
    cur = d / _file(name)
    tmp = d / f".tmp-prev-{secrets.token_hex(6)}.part"
    try:
        if not stat.S_ISREG(os.lstat(cur).st_mode):
            return
    except FileNotFoundError:
        return
    try:
        osdep.link(cur, tmp)
        osdep.replace(tmp, d / _prev_file(name))
    except OSError as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise VaultError(f"could not keep the present version of {name!r} for an undo ({e.strerror}); nothing was changed, try again") from None


def _write(name: str, value: str, note: str, origin: str, kind: str, exclusive: bool = False, guard=None, size: int = 0,
           master: bytes | None = None, saved: str | None = None) -> dict:
    """Seal and store. `exclusive`: never replace an existing file, even one that appeared since the caller looked.
    `guard`: called with the write lock held, right before the replace; it raises to stop the write."""
    stamp = lg.key_stamp(lg.store_dir())
    master = master or _master()  # before anything is created and before the lock: no key, no file, no chip call while holding it
    d = _ensure_dir(True)
    rec = _seal(master, name, value, note, origin, kind, saved or time.strftime("%Y-%m-%d"), size)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".part")
    try:
        osdep.private_file(fd)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(rec, f)
            f.flush()
            os.fsync(f.fileno())
        with _locked(d):
            if lg.key_stamp(lg.store_dir()) != stamp:
                raise Busy("the store got a new key at this moment; nothing was changed, try again")
            _housekeeping(d)
            if guard:
                guard()
            if exclusive:
                try:
                    os.link(tmp, d / _file(name))
                except FileExistsError:
                    raise Exists(f"a secret called {name!r} is already stored; replace it explicitly") from None
                os.unlink(tmp)
            else:
                _keep_previous(d, name)
                osdep.replace(tmp, d / _file(name))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _fsync_dir(d)
    return meta(name, rec)


def clean_note(note) -> str:
    note = lg._text("the note", note, LIMITS["note"]) if note else ""
    if redact.looks_like_credential(note, strict=True):
        raise Invalid("the note looks like a password, key or token. Agents read notes: write what the secret is for "
                      "(for example \"flyctl deploy token\") and type the secret itself in the Value box")
    return note


def save(name, value, *, note=None, replace=False) -> dict:
    """Store a value somebody typed in (the human, in their terminal or on the broker's secure page). Returns metadata only."""
    validate_name(name, choosing=not exists(name))
    value = value.strip() if isinstance(value, str) else value  # a pasted token often carries a newline or a space
    if not isinstance(value, str) or not value:
        raise Invalid("the value is required")
    if len(value) > LIMITS["value"] or _BAD_VALUE_CHARS.search(value):
        raise Invalid("the value is too long or contains an unsupported character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise Invalid("the value contains an unsupported character") from None
    old = None
    if exists(name):
        if not replace:
            raise Exists(f"a secret called {name!r} is already stored; replace it explicitly")
        try:
            old = _read_record(name)
        except lg.Unsafe:
            raise
        except lg.LoginError:
            old = None
    new_note = (old["note"] if old else "") if note is None else clean_note(note)
    if len(value) >= MIN_SCRUB and (value in new_note or value in name):
        raise Invalid("the value is in the name or the note, which agents can read: it is probably in the wrong box")
    return _write(name, value, new_note, "human", "typed", exclusive=not replace)


def default_size(kind: str) -> int:
    return DEFAULT_SIZE[kind]


def generate_value(kind: str = "token", size: int | None = None) -> str:
    """A fresh random value. `token`: URL-safe text; `hex`; `base64` (standard, padded: what most 'N-byte key' settings
    want): `size` is the number of random bytes. `password`: letters, digits and symbols: `size` is the number of CHARACTERS."""
    if kind not in KINDS:
        raise Invalid(f"the kind is one of: {', '.join(KINDS)}")
    size = DEFAULT_SIZE[kind] if size is None else size
    lo, hi = LENGTH_RANGE if kind == "password" else BYTES_RANGE
    if isinstance(size, bool) or not isinstance(size, int) or not lo <= size <= hi:
        raise Invalid(f"the size of a {kind} value is between {lo} and {hi} {'characters' if kind == 'password' else 'bytes'}")
    if kind == "hex":
        return secrets.token_hex(size)
    if kind == "base64":
        return base64.b64encode(secrets.token_bytes(size)).decode()
    if kind == "password":
        return lg.generate_password(size)
    return secrets.token_urlsafe(size)


def create(name, *, kind="token", size=None, note=None) -> dict:
    """Make and store a random value without ever returning it. Refuses a name that exists."""
    validate_name(name, choosing=True)
    if exists(name):
        raise Exists(f"a secret called {name!r} is already stored; `roll` replaces a generated one")
    size = default_size(kind) if size is None and kind in KINDS else size
    return _write(name, generate_value(kind, size), clean_note(note), "generated", kind, exclusive=True, size=size)


def roll(name, *, kind=None, size=None) -> dict:
    """Replace a GENERATED value with a new random one of the size it was made with (or the `size` given). A value somebody
    typed in is never rolled: the new value would not match whatever the other side holds, and only the human replaces
    what they stored."""
    master = _master()  # before the lock
    rec = _generated(name, master=master)
    kind = kind or rec["kind"]
    if size is None:
        size = rec.get("size") if kind == rec["kind"] and rec.get("size") else default_size(kind) if kind in KINDS else None
    return _write(name, generate_value(kind, size), rec["note"], "generated", kind, size=size, master=master,
                  guard=lambda: _generated(name, rec, master))


def _generated(name: str, same_as: dict | None = None, master: bytes | None = None) -> dict:
    """The record of a secret an agent made, with its seal checked (the origin is trusted only when it is). Raises for a
    typed-in secret, and, when `same_as` is given, for one that changed since it was read."""
    rec = _read_record(name)
    _opened(name, rec, _keys(master or _master())[1])
    if rec["origin"] != "generated":
        raise Invalid(f"{name!r} was typed in by the human, not made by an agent, so only they replace or remove it")
    if same_as is not None and rec["enc"] != same_as["enc"]:
        raise Invalid(f"{name!r} changed while it was being rolled; nothing was replaced")
    return rec


def _unlink_both(d: Path, name: str) -> bool:
    """With the write lock held: remove the record and its kept previous version, then sync the folder."""
    gone = True
    try:
        os.unlink(d / _file(name))
    except FileNotFoundError:
        gone = False
    try:
        os.unlink(d / _prev_file(name))
    except FileNotFoundError:
        pass
    _fsync_dir(d)
    return gone


def delete_generated(name: str) -> None:
    """Remove a secret an agent made. The seal and the origin are checked with the write lock held, so a value the human
    saved a moment ago is never removed."""
    master = _master()  # before the lock
    d = _ensure_dir(False)
    with _locked(d):
        _housekeeping(d)
        _generated(name, master=master)
        _unlink_both(d, name)


def delete(name: str) -> bool:
    """The human's delete: the record and its kept previous version go, under the write lock, and the folder is synced."""
    validate_name(name)
    d = _ensure_dir(False)
    if not d.exists():
        return False
    with _locked(d):
        _housekeeping(d)
        return _unlink_both(d, name)


def restore_previous(name: str) -> dict:
    """Undo the last replace: the kept previous version becomes the secret again and the replaced one becomes the new
    'previous', so undoing twice is a redo. The kept record's seal is checked first."""
    master = _master()  # before the lock
    d = _ensure_dir(False)
    if not d.exists():
        raise NotFound(f"no previous version of {name!r}")
    with _locked(d):
        _housekeeping(d)
        prev = _read_record(name, prev=True)
        _opened(name, prev, _keys(master)[1])
        cur, kept = d / _file(name), d / _prev_file(name)
        swap = d / (SWAP_PREFIX + _prev_file(name))
        try:
            if os.path.lexists(cur):
                if not stat.S_ISREG(os.lstat(cur).st_mode):
                    raise lg.Unsafe(f"refusing to use the stored secret {name!r}: not a regular file")
                osdep.link(cur, swap)   # the replaced record is never only a temp file: a cut-off undo is finished by the next write
            osdep.replace(kept, cur)
            if os.path.lexists(swap):
                osdep.replace(swap, kept)
        except OSError as e:
            raise VaultError(f"could not undo the last replace of {name!r} ({e.strerror}); nothing was lost, try again") from None
        _fsync_dir(d)
    return meta(name, prev)


# --------------------------------------------------------------------------
# the exec audit: who ran what with which secret
# --------------------------------------------------------------------------

def _proc_chain(pid: int, depth: int = CHAIN_DEPTH) -> list:
    """The names (never the arguments) of a process and its parents, nearest first."""
    return osdep.parents(pid, depth)


def _audit_path() -> Path:
    return store_dir() / AUDIT_FILE


def _open_audit(append: bool = False) -> int:
    """The audit log's descriptor; a link, a FIFO or any other non-file in its place is refused instead of followed or waited on."""
    fd = (osdep.open_append if append else osdep.open_read)(_audit_path())
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.EINVAL, "not a regular file")
    return fd


def _read_audit() -> list:
    try:
        fd = _open_audit()
        with os.fdopen(fd, "rb") as f:
            raw = f.read(AUDIT_MAX * 2)
    except OSError:
        return []
    rows = []
    for line in raw.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("name"), str) and isinstance(row.get("ts"), (int, float)):
            rows.append(row)
    return rows


def _append_audit(row: dict) -> None:
    d = _ensure_dir(True)
    path = d / AUDIT_FILE
    try:
        if os.stat(path).st_size > AUDIT_MAX:
            osdep.replace(path, str(path) + ".1", wait=0)  # one older generation is kept
    except OSError:
        pass
    fd = _open_audit(append=True)
    try:
        os.write(fd, json.dumps(row, separators=(",", ":")).encode("utf-8") + b"\n")  # one small write: appends do not interleave
    finally:
        os.close(fd)


def record_exec(name: str, argv0: str, now: float | None = None) -> None:
    """One audit line for one `exec` of one secret: the name, the time, the command's argv[0] and the names of the calling
    process's parents. When the secret has now been used more than EXEC_ALARM_EXECS times within EXEC_ALARM_MINUTES minutes
    the board gets an alarm (a task for the human and an event), once per window: a loop that guesses a value one
    character at a time through a comparison looks exactly like this. Raises when the line cannot be written: exec does not run unrecorded."""
    now = time.time() if now is None else now
    try:
        _append_audit({"ts": round(now, 3), "name": name, "argv0": _clean_argv0(argv0), "chain": _proc_chain(os.getppid())})
    except OSError as e:
        raise VaultError(f"could not record this use of {name!r} in the audit log, so exec will not run: {e.strerror}") from None
    rows = _read_audit()
    since = now - EXEC_ALARM_MINUTES * 60
    recent = [r for r in rows if r["name"] == name and r["ts"] >= since and not r.get("alarm")]
    if len(recent) <= EXEC_ALARM_EXECS or any(r["name"] == name and r.get("alarm") and r["ts"] >= since for r in rows):
        return
    try:
        _append_audit({"ts": round(now, 3), "name": name, "alarm": True, "count": len(recent)})
    except OSError:
        pass
    _board_alarm(name, len(recent))


def _clean_argv0(argv0) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "?", str(argv0))[:200]


def _board_alarm(name: str, count: int) -> None:
    from . import boardtasks  # never raises: the audit line is already written, and the alarm must not stop the command
    boardtasks.exec_alarm(name, count, EXEC_ALARM_MINUTES)


def audit_summary(window_rows: int = 5) -> dict:
    """name -> {exec_count (in the kept log), execs (the last few: time, argv[0], calling chain), alarm}"""
    out = {}
    for r in _read_audit():
        o = out.setdefault(r["name"], {"exec_count": 0, "execs": [], "alarm": False})
        if r.get("alarm"):
            o["alarm"] = True
            continue
        o["exec_count"] += 1
        o["execs"].append({"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"])), "argv0": r.get("argv0", ""),
                           "chain": [c for c in r.get("chain", []) if isinstance(c, str)]})
    for o in out.values():
        o["execs"] = o["execs"][-window_rows:]
    return out


# --------------------------------------------------------------------------
# using a value without seeing it
# --------------------------------------------------------------------------

def default_env(name: str) -> str:
    """acme/api-key -> ACME_API_KEY"""
    v = re.sub(r"[^A-Za-z0-9]", "_", name).upper()
    return v if not v[0].isdigit() else "_" + v


def _check_env(var: str) -> str:
    if not isinstance(var, str) or not ENV_RE.fullmatch(var):
        raise Invalid(f"{var!r} is not a usable environment variable name")
    if _ENV_REFUSED.fullmatch(var.upper()) or (osdep.WINDOWS and osdep.ENV_REFUSED.fullmatch(var.upper())):
        raise Invalid(f"refusing to put a secret in {var}: that variable changes how the command itself runs")
    return var


def parse_bindings(specs) -> list:
    """['acme/api-key', 'x/y=TOKEN'] -> [(name, env var)]"""
    out, seen = [], set()
    for spec in specs:
        name, _, var = spec.partition("=")
        validate_name(name)
        var = _check_env(var or default_env(name))
        key = var.upper() if osdep.WINDOWS else var  # Windows does not tell TOKEN from token
        if key in seen:
            raise Invalid(f"two secrets would use the variable {var}")
        seen.add(key)
        out.append((name, var))
    if not out:
        raise Invalid("name at least one secret")
    return out


def _shifted_base64(raw: bytes) -> set:
    """The part of a base64 text that is the same wherever the value sits inside a larger text: HTTP Basic auth
    (`user:value`) is base64 of the whole, and the value's own characters change with its offset modulo 3. Characters
    that depend on the bytes before or after the value are cut off."""
    out = set()
    for pad, skip in ((0, 0), (1, 2), (2, 3)):
        enc = base64.b64encode(b"\0" * pad + raw).decode().rstrip("=")
        if (pad + len(raw)) % 3:
            enc = enc[:-1]
        enc = enc[skip:]
        for form in (enc, enc.replace("+", "-").replace("/", "_")):
            if len(form) >= MIN_SCRUB:
                out.add(form.encode())
    return out


def _json_forms(value: str) -> set:
    """JSON-escaped text as the common encoders write it: Python's, Go's (`<`, `>`, `&` as \\u003c ...), PHP's (`/` as \\/)."""
    out = set()
    for ascii_only in (True, False):
        base = json.dumps(value, ensure_ascii=ascii_only)[1:-1]
        go = base.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        out |= {base, go, base.replace("/", "\\/"), go.replace("/", "\\/")}
    return {f.encode("utf-8") for f in out}


def _text_forms(value: str) -> set:
    raw = value.encode("utf-8")
    forms = _shifted_base64(raw) | _json_forms(value) | {
        raw, base64.b64encode(raw), base64.b64encode(raw).rstrip(b"="), base64.urlsafe_b64encode(raw),
        base64.urlsafe_b64encode(raw).rstrip(b"="), urllib.parse.quote(value, safe="").encode(),
        urllib.parse.quote_plus(value).encode(), raw.hex().encode(), raw.hex().upper().encode()}
    return forms | osdep.wide_forms(value, forms) if osdep.WINDOWS else forms


def _forms(value: str) -> list:
    """The value and the encodings a tool is likely to echo it in, longest first."""
    forms = _text_forms(value)
    if "\n" in value or "\r" in value:  # a program that reads it as text, prints it as text (Windows), or both, changes the line ends
        pairs = value.replace("\r\n", "\n")
        read = pairs.replace("\r", "\n")
        for text in {pairs, read, value.replace("\n", "\r\n"), pairs.replace("\n", "\r\n"), read.replace("\n", "\r\n")}:
            forms |= _text_forms(text)
    return sorted((f for f in forms if f), key=len, reverse=True)


def _mark(name: str) -> bytes:
    return f"[secret {name}]".encode()


class Scrubber:
    """Replaces every form of the given values in a byte stream, including one cut across two reads. Matching is
    leftmost-longest, and only the end of the buffer that could still grow into a form is held back, so ordinary output
    (a prompt with no newline) is passed on at once and a short form never hides a longer one that is still arriving."""

    def __init__(self, values: dict, fixed_hold: bool = False):
        # fixed_hold (the broker): always hold back the last `hold` bytes, whatever they are. Holding back only a
        # possible start of a form makes the length of what is passed on depend on the secret: an agent that gets a command to echo its
        # guess at the end of a pipe read learns from the frame's length whether the guess is a prefix of the value, one character at a
        # time. With a fixed hold the lengths depend only on the read sizes, and no part of a form can be passed on (a form starting before
        # the cut has at least `hold + 1` bytes after it in the buffer, so it either matches whole here or is not a form there).
        # Broker commands get no input from the agent, so nothing waits on a held-back prompt.
        self.fixed_hold = fixed_hold
        marks = [_mark(name) for name in values]
        found = {}
        for name, value in values.items():
            for f in _forms(value):
                if not any(f in m for m in marks):  # a form that is part of a marker would be replaced inside the marker again
                    found.setdefault(f, _mark(name))
        self.forms = sorted(found, key=len, reverse=True)
        self.marks = found
        self.rx = re.compile(b"|".join(re.escape(f) for f in self.forms)) if self.forms else None
        self.firsts = {f[0] for f in self.forms}
        self.hold = max((len(f) for f in self.forms), default=1) - 1
        self.buf = b""

    def _tail(self, buf: bytes) -> int:
        """Where the held-back end of `buf` starts: the first place whose remaining text is a proper start of some form."""
        n = len(buf)
        view = memoryview(buf)
        for j in range(max(0, n - self.hold), n):
            if buf[j] in self.firsts:
                rest = view[j:]
                if any(len(f) > len(rest) and f.startswith(rest) for f in self.forms):
                    return j
        return n

    def feed(self, data: bytes) -> bytes:
        if self.rx is None:
            return data
        buf = self.buf + data
        tail = max(0, len(buf) - self.hold) if self.fixed_hold else self._tail(buf)
        out, pos = [], 0
        for m in self.rx.finditer(buf):
            if m.start() >= tail:
                break
            out += [buf[pos:m.start()], self.marks[m.group()]]
            pos = m.end()
        cut = max(pos, tail)
        out.append(buf[pos:cut])
        self.buf = buf[cut:]
        return b"".join(out)

    def end(self) -> bytes:
        buf, self.buf = self.buf, b""
        return buf if self.rx is None else self.rx.sub(lambda m: self.marks[m.group()], buf)


IDLE = 0.2  # seconds without output, after the command has exited, that end the wait for a leftover background process holding the pipe
AFTER_EXIT_MAX = 30.0  # the most output of a leftover background process that is still collected after the command has exited
CUT_NOTE = b"\n[ftask-vault: output after the command exited was cut off]\n"


def _write_out(dst, data: bytes) -> None:
    if data:
        dst.write(data)
        dst.flush()


def _pump(src, dst, scrubber: Scrubber, stop: threading.Event) -> None:
    """Copy a command's output through the scrubber. When the reader of `dst` goes away, `src` is closed so the command
    gets the broken pipe it would get in a shell pipeline, instead of filling a pipe nobody empties."""
    fd = src.fileno()
    until = None
    cut = False
    try:
        while True:
            if stop.is_set() and until is None:
                until = time.monotonic() + AFTER_EXIT_MAX
            if until is not None and time.monotonic() > until:
                cut = True
                break
            if not osdep.wait_readable(fd, IDLE):
                if stop.is_set():  # the command is gone and nothing more is coming
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            _write_out(dst, scrubber.feed(chunk))
        _write_out(dst, scrubber.end() + (CUT_NOTE if cut else b""))
    except (OSError, ValueError):
        try:
            src.close()
        except OSError:
            pass


def _stop_child(proc, wait: float = 5.0) -> int:
    proc.terminate()
    try:
        return proc.wait(wait)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.wait()


def _interrupted(proc, job) -> int:
    if osdep.WINDOWS:  # the console has sent Ctrl+C to the command too: give it a moment to stop by itself
        try:
            return proc.wait(5.0)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
        finally:
            job.kill()  # also what the command started and left behind: this was not a normal end
    return _stop_child(proc)


def _wait(proc) -> int:
    """proc.wait(). On Windows in short turns: a wait without an end there keeps Ctrl+C from being seen."""
    while osdep.WINDOWS:
        try:
            return proc.wait(0.2)
        except subprocess.TimeoutExpired:
            pass
    return proc.wait()


def _program(argv: list) -> list:
    """Windows: the command with its first word replaced by the file it runs."""
    exe = osdep.find_program(str(argv[0]))
    if exe is None:
        raise Invalid(f"command not found: {argv[0]} (a command that is built into the shell, such as echo, is not a program: "
                      "run it as powershell -Command \"...\")")
    argv = [exe, *argv[1:]]
    if osdep.batch_problem(argv):
        raise Invalid(f"{argv[0]} is a batch file, and Windows would change one of these arguments on the way "
                      "(it has one of & | < > ^ % ! \" or a new line in it). Put the arguments in a script and run that")
    return argv


def run(bindings: list, argv: list, *, stdout=None, stderr=None) -> int:
    """Run `argv` with each named secret in its environment variable; the command's output has the values replaced.
    Returns the command's exit code. The values are never returned, logged or put on a command line. Ctrl-C, SIGTERM
    and SIGHUP stop the command."""
    if not argv:
        raise Invalid("give the command to run after --")
    values = {}
    env = dict(os.environ)
    for name, var in bindings:
        value = _load_value(name)
        if len(value) < MIN_SCRUB:
            raise Invalid(f"{name!r} is too short to be hidden reliably in a command's output, so exec will not use it")
        values[name] = value
        if osdep.WINDOWS:
            env.pop(var.upper(), None)  # os.environ has every name in capitals there: never two entries for one variable
        env[_check_env(var)] = value
    marks = [_mark(n) for n in values]
    for name, value in values.items():
        if any(f in m for f in _forms(value) for m in marks):
            raise Invalid(f"{name!r} holds a value that cannot be hidden in output (a form of it is part of the marker text), so exec will not use it")
    if osdep.WINDOWS:
        argv = _program(argv)
    for name in values:
        record_exec(name, argv[0])
    stdout = stdout if stdout is not None else sys.stdout.buffer
    stderr = stderr if stderr is not None else sys.stderr.buffer
    old = {}
    asked = []
    proc = job = None
    interrupts = []
    waiting = False

    def on_interrupt(*_):  # Ctrl-C: before we wait for the command it is only noted
        interrupts.append(1)
        if waiting:
            raise KeyboardInterrupt

    def on_signal(*_):  # the first signal asks the command to stop, a second one kills it
        asked.append(1)
        if proc is not None:
            job.kill()  # Windows only: the command and what it started
            proc.kill() if len(asked) > 1 else proc.terminate()
    # before the command starts: a signal that came in between would end us and leave the command running with the value
    if threading.current_thread() is threading.main_thread():
        for sig in (getattr(signal, n) for n in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)):
            if signal.getsignal(sig) != signal.SIG_IGN:  # `nohup ftask-vault exec ..` keeps running through a hangup
                old[sig] = signal.signal(sig, on_signal)
        if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
            old[signal.SIGINT] = signal.signal(signal.SIGINT, on_interrupt)
    try:
        proc, job = osdep.start(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False)
    except FileNotFoundError:
        raise Invalid(f"command not found: {argv[0]}") from None
    except OSError as e:
        raise VaultError(f"could not start {argv[0]}: {e.strerror}") from None
    finally:
        env.clear()
        if proc is None:
            for sig, handler in old.items():
                signal.signal(sig, handler)
    if asked:
        job.kill()
        proc.terminate()
    stop = threading.Event()
    threads = [threading.Thread(target=_pump, args=(proc.stdout, stdout, Scrubber(values), stop), daemon=True),
               threading.Thread(target=_pump, args=(proc.stderr, stderr, Scrubber(values), stop), daemon=True)]
    for t in threads:
        t.start()
    try:
        try:
            waiting = True
            if interrupts:
                raise KeyboardInterrupt
            code = _wait(proc)
        except KeyboardInterrupt:
            code = _interrupted(proc, job)
    finally:
        if proc.poll() is None:
            job.kill()
            proc.kill()
            proc.wait()
        job.release()
        for sig, handler in old.items():
            signal.signal(sig, handler)
        stop.set()
        for t in threads:  # no timeout: a slow reader of our own output slows us down, as in any pipeline, and loses nothing
            t.join()
        proc.stdout.close()
        proc.stderr.close()
        values.clear()
    if osdep.WINDOWS:
        return code - 2 ** 32 if code >= 2 ** 31 else code  # sys.exit takes a signed number: Windows gets the same 32 bits back
    return code if code >= 0 else 128 - code  # killed by a signal: the shell's 128 + signal number


# --------------------------------------------------------------------------
# AWS Parameter Store, in the user's own account: keys that live apps read
# --------------------------------------------------------------------------
# Apps that run elsewhere can read their keys from AWS Systems Manager Parameter Store with a read-only key of their own.
# Agents copy a stored secret there with a profile that should only be able to write (SECURITY.md has the IAM policy): then
# nothing here can fetch a value back. Off until the profile, region and prefix are set in vault.json (settings.py). The value
# reaches the aws command in a JSON file that only this user can read, in memory (the runtime folder), removed when the
# command ends; never on a command line. The command's output is scrubbed like exec's.

SSM_REST = re.compile(r"[a-z0-9][a-z0-9._-]{0,60}(?:/[a-z0-9][a-z0-9._-]{0,60}){0,3}")
_AWS_ENV_DROPPED = ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE",
                    "AWS_REGION", "AWS_DEFAULT_REGION", "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_SSM", "AWS_CONFIG_FILE",
                    "AWS_SHARED_CREDENTIALS_FILE")


def validate_ssm_path(path) -> str:
    prefix = settings.aws()["prefix"]
    path = path if isinstance(path, str) else ""
    if not path.startswith(prefix) or not SSM_REST.fullmatch(path[len(prefix):]):
        raise Invalid(f"a Parameter Store name must look like {prefix}PROJECT/NAME (lower-case letters, digits, . _ -)")
    return path


def _aws_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in _AWS_ENV_DROPPED}
    env["AWS_PAGER"] = ""
    return env


def _not_on_windows() -> None:
    if osdep.WINDOWS:
        raise Invalid("copying to AWS does not work on Windows yet: the aws command would need the value in a file on the disk")


def _put_ssm(path: str, value: str, *, label: str, description: str = "", runner=None) -> dict:
    """PutParameter (SecureString, overwrite) with the profile from vault.json. Returns {"parameter", "version", "region"}.
    `label` names the secret in errors; no message, return value or log line carries the value."""
    _not_on_windows()
    aws = settings.aws()
    path = validate_ssm_path(path)
    if len(value) < MIN_SCRUB:
        raise Invalid(f"{label!r} is too short to be hidden reliably in the aws command's output, so it is not copied")
    if len(value.encode("utf-8")) > 4096:
        raise Invalid(f"{label!r} is longer than the 4 KB a standard parameter holds, so it is not copied")
    body = {"Name": path, "Value": value, "Type": "SecureString", "Overwrite": True, "Tier": "Standard"}
    if description:
        body["Description"] = clean_note(description)[:200]
    # The aws command reads --cli-input-json only from a file (not from a pipe), so the JSON goes into a 0600 file inside a
    # fresh 0700 folder in the user's runtime folder (memory, not disk) and is removed as soon as the command ends.
    run_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    tmp = tempfile.mkdtemp(prefix="ftask-vault-ssm-", dir=run_dir if os.path.isdir(run_dir) else None)
    req = os.path.join(tmp, "put.json")
    runner = runner or subprocess.run
    try:
        fd = os.open(req, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(body, fh)
        body.clear()
        argv = ["aws", "ssm", "put-parameter", "--cli-input-json", "file://" + req, "--profile", aws["profile"],
                "--region", aws["region"], "--output", "json", "--no-cli-pager"]
        try:
            proc = runner(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=90, env=_aws_env(), shell=False)
        except FileNotFoundError:
            raise VaultError("the aws command is not installed") from None
        except subprocess.TimeoutExpired:
            raise VaultError(f"AWS did not answer within 90 s; {label!r} may or may not have been copied to {path}") from None
    finally:
        try:
            os.unlink(req)
        except OSError:
            pass
        os.rmdir(tmp)
    scrub = Scrubber({label: value})
    out = (scrub.feed(proc.stdout or b"") + scrub.end()).decode("utf-8", "replace")
    scrub = Scrubber({label: value})
    err = (scrub.feed(proc.stderr or b"") + scrub.end()).decode("utf-8", "replace")
    if proc.returncode != 0:
        raise VaultError(f"copying {label!r} to {path} failed (aws exit {proc.returncode}): {err.strip()[-400:]}")
    try:
        version = json.loads(out).get("Version")
    except ValueError:
        version = None
    return {"parameter": path, "version": version, "region": aws["region"]}


def to_ssm(name: str, path: str, *, runner=None) -> dict:
    """Copy the stored secret `name` to Parameter Store at `path`. The second (and last) way a value leaves the store
    besides `run`; it goes to AWS only, and the use is recorded in the exec audit like an exec."""
    _not_on_windows()
    name = validate_name(name)
    path = validate_ssm_path(path)
    value = _load_value(name)
    try:
        record_exec(name, "aws-ssm-put")
        res = _put_ssm(path, value, label=name, description=f"from ftask-vault secret {name}", runner=runner)
    finally:
        value = ""
    res["name"] = name
    return res


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

HELP = """\
ftask-vault secret / exec: any secret (API key, token, generated key) that agents use without reading it.

Always encrypted, with a key sealed by this computer (Linux: its security chip; Windows: your account). Names may be project/name, e.g. acme/api-key.

  ftask-vault secret list                     names, notes, dates (never values)
  ftask-vault secret show NAME
  ftask-vault secret set NAME [--note ..] [--replace]
                                              human only, in their own terminal: asks for the value without showing it
  ftask-vault secret new NAME [--kind token|hex|base64|password] [--bytes 32 | --length 24] [--note ..]
                                              makes a random value, stores it, never shows it; refuses an existing name.
                                              --bytes (16-512) is the number of random bytes of a token, hex or base64 value;
                                              --length (20-512) is the number of characters of a password
  ftask-vault secret roll NAME                a new random value for a GENERATED secret, of the size it was made with
                                              (typed-in ones are the human's)
  ftask-vault secret rm NAME                  removes a GENERATED secret (a typed-in one only in the human's own terminal)
  ftask-vault secret to-aws NAME /PREFIX/PROJECT/KEY
                                              Linux only: copies the value to Parameter Store in your own AWS account (SecureString), with the
                                              profile, region and prefix in vault.json, for apps that read it there;
                                              never on a command line. Run it again after a roll
  ftask-vault exec NAME[=VAR] [NAME2[=VAR2] ..] -- COMMAND [ARGS..]
                                              runs COMMAND with the value in the environment variable VAR (default: the
                                              name in capitals, acme/api-key -> ACME_API_KEY); the value is
                                              replaced by [secret NAME] in the command's output

Rules for agents: never read the files in the store, never write a command whose purpose is to reveal a value, never put
a value on a command line. Not for banks, the main email or Google password, or anything that moves money.
Every exec is recorded (secret, time, command name, calling processes) and shown on the board's Logins page; more than {n} execs of one
secret in {m} minutes raises an alarm there.
""".format(n=EXEC_ALARM_EXECS, m=EXEC_ALARM_MINUTES)


def cmd_list(a):
    rows = list_meta(verify=True)
    if not rows:
        print("no stored secrets yet")
    for m in rows:
        if "problem" in m:
            print(f"{m['name']}\tPROBLEM: {m['problem']}")
        else:
            print(f"{m['name']}\t{m['origin']}{'' if m['verified'] else ' (not verified)'}\t{m['saved']}\t${m['env']}\t"
                  f"{m['exec_count']} execs\t{m['note']}")


def cmd_show(a):
    m = meta(a.name)
    m["exec_count"] = audit_summary().get(a.name, {}).get("exec_count", 0)
    print(json.dumps(m, indent=1))


def cmd_set(a):
    if not osdep.at_terminal():
        raise VaultError(f"run this in {osdep.OWN_TERMINAL}: it asks for the value without showing it")
    had = exists(a.name)
    if had and not a.replace:
        raise Exists(f"a secret called {a.name!r} is already stored; add --replace to replace it")
    value = lg._hidden("Value (hidden): ")
    m = save(a.name, value, note=a.note if a.note else None, replace=had)
    print(f"{'replaced' if had else 'saved'} {m['name']}; use it with: ftask-vault exec {m['name']} -- COMMAND")


def _cli_size(kind: str, nbytes, length):
    """--bytes sizes a token, hex or base64 value (random bytes); --length sizes a password (characters). The wrong one is refused
    rather than silently read as the other unit."""
    if kind == "password":
        if nbytes is not None:
            raise Invalid("a password is sized in characters: use --length N, not --bytes")
        return length
    if length is not None:
        raise Invalid(f"a {kind} value is sized in random bytes: use --bytes N, not --length (--length is for passwords)")
    return nbytes


def cmd_new(a):
    m = create(a.name, kind=a.kind, size=_cli_size(a.kind, a.bytes, a.length), note=a.note)
    print(f"created {m['name']} ({m['kind']}); the value was generated and stored, not shown. "
          f"Use it with: ftask-vault exec {m['name']} -- COMMAND (variable ${m['env']})")


def cmd_roll(a):
    kind = a.kind or meta(a.name)["kind"]
    m = roll(a.name, kind=a.kind, size=_cli_size(kind, a.bytes, a.length))
    print(f"rolled {m['name']}: a new {m['kind']} value is stored, not shown. Whatever holds the old value must be updated.")


def cmd_rm(a):
    if not exists(a.name):
        print("nothing to remove")
        return
    if osdep.at_terminal() and _read_record(a.name)["origin"] != "generated":
        if input(f"{a.name} was typed in by you. Type its name to remove it: ").strip() != a.name:
            raise Invalid("not removed")
        delete(a.name)
        print(f"removed {a.name}")
        return
    try:
        delete_generated(a.name)
    except lg.Unsafe:
        raise
    except lg.LoginError:
        raise Invalid(f"{a.name!r} was typed in by the human (or cannot be verified), so only they remove it, in their own terminal") from None
    print(f"removed {a.name}")


def cmd_to_aws(a):
    r = to_ssm(a.name, a.parameter)
    print(f"copied {r['name']} to {r['parameter']} in {r['region']} (version {r['version']}); the value was not shown. "
          "After a roll, run this again.")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    from . import brokerclient
    if brokerclient.enabled():  # the store is behind the broker: this user cannot open it, so every command goes through it
        return brokerclient.main(argv)
    try:
        if argv and argv[0] == "exec":
            rest = argv[1:]
            if rest and rest[0] in ("-h", "--help"):
                print(HELP)
                return 0
            if "--" not in rest:
                raise Invalid("usage: ftask-vault exec NAME[=VAR] [..] -- COMMAND [ARGS..]")
            i = rest.index("--")
            return run(parse_bindings(rest[:i]), rest[i + 1:])
        ap = argparse.ArgumentParser(prog="ftask-vault secret", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
        sub = ap.add_subparsers(dest="cmd", required=True)
        sub.add_parser("list")
        for n in ("show", "rm"):
            sub.add_parser(n).add_argument("name")
        s = sub.add_parser("set")
        s.add_argument("name")
        s.add_argument("--note", default="")
        s.add_argument("--replace", action="store_true", help="replace a stored secret of this name")
        n = sub.add_parser("new")
        n.add_argument("name")
        n.add_argument("--kind", choices=KINDS, default="token")
        n.add_argument("--bytes", type=int, default=None)
        n.add_argument("--length", type=int, default=None)
        n.add_argument("--note", default="")
        r = sub.add_parser("roll")
        r.add_argument("name")
        r.add_argument("--kind", choices=KINDS)
        r.add_argument("--bytes", type=int, default=None)
        r.add_argument("--length", type=int, default=None)
        t = sub.add_parser("to-aws")
        t.add_argument("name")
        t.add_argument("parameter")
        a = ap.parse_args(argv[1:] if argv and argv[0] == "secret" else argv)
        {"list": cmd_list, "show": cmd_show, "set": cmd_set, "new": cmd_new, "roll": cmd_roll, "rm": cmd_rm,
         "to-aws": cmd_to_aws}[a.cmd](a)
    except lg.LoginError as e:
        print(f"ftask-vault: {e}", file=sys.stderr)
        return 1
    return 0
