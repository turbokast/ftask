"""Site logins: a private store the human fills in (from their own terminal) and a tool that types them into the agent browser, so a
password never has to appear in an agent's transcript.

Store: one JSON file per site in the `vault` folder of ftask's config folder (folder 0700, files 0600, both owned by the current
user; anything else is refused). Fields: url, username, password, totp (authenticator setup key, optional), note, hosts (extra
exact host names fill may type into), saved (date).

Secrets leave the store through exactly one place: `_load_full`, used by `fill` and `code` here and by `save` to keep a field
the human left blank. Every other function returns metadata only (see `meta`). No exception, log line or return value of this
module carries a password or a setup key.

`fill` talks to the browser's debugging port (127.0.0.1) and refuses to type unless the page it would type into is on the
stored site (same host or a subdomain of it, or one of `hosts`) and is served over https (http only for loopback). A sign-in
form inside a frame is used only when the page itself has no such box, the frame's own address is exactly the stored host or
one of `hosts` (`frame_ok`), and every page around it is on the site.

CLI (`ftask-vault`, see `main`).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shlex
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from ftask import paths

from . import osdep

ENV_DIR = "FTASK_VAULT_DIR"  # tests only: point the store somewhere else
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,60}$")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
LIMITS = {"url": 2000, "username": 300, "password": 1024, "totp": 400, "note": 500, "hosts": 10}
# control characters (C0, DEL, C1), bidirectional overrides and invisible characters: none belongs in an address, a
# username or a note, and the bidi ones can make a stored address read as another site
_CTRL = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]")

USER_SEL = ("input[type=email], input[autocomplete=username], input[autocomplete=email], input[name*=user i], input[id*=user i], "
            "input[name*=email i], input[id*=email i], input[name*=login i], input[type=text], input:not([type])")
PASS_SEL = "input[type=password]"
CODE_SEL = ("input[autocomplete=one-time-code], input[name*=otp i], input[id*=otp i], input[name*=code i], "
            "input[id*=code i], input[inputmode=numeric], "
            # some sites' verification boxes are six type=tel boxes with only this class
            "input.form-security-code-input")


class LoginError(Exception):
    """Base error. Messages are written for the human and never contain a password or setup key."""
    status = 400
    code = "login"


class Invalid(LoginError):
    code = "invalid"


class CodeTimeout(LoginError):
    """The human did not send a one-time code in time (ftask-vault exits 124, like timeout(1))."""
    code = "code-timeout"


class NotFound(LoginError):
    status = 404
    code = "not-found"


class Exists(LoginError):
    status = 409
    code = "exists"


class Unsafe(LoginError):
    status = 500
    code = "unsafe-store"


class Busy(LoginError):
    status = 503
    code = "store-busy"


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------

def validate_name(name) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise Invalid("name must be 1-61 characters: lowercase letters, digits, dot, dash or underscore, starting with a letter or digit")
    if osdep.reserved_name(name):
        raise Invalid(f"Windows keeps the name {name!r} for a device; choose another one")
    return name


def _is_ip(host: str):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS


def _clean_host(host: str, what: str) -> str:
    """A lowercase ASCII host name (IDN converted), or Invalid."""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        raise Invalid(f"{what} has no host name")
    if _is_loopback(host):
        return host
    if _is_ip(host) is not None:
        raise Invalid(f"{what}: use the site's name, not an IP address")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise Invalid(f"{what}: that host name is not valid") from None
    if not HOST_RE.fullmatch(host):
        raise Invalid(f"{what}: that host name is not valid")
    if "." not in (host[4:] if host.startswith("www.") else host):  # "www.publiccontracts" is a cut-off paste too
        raise Invalid(f"{what} looks cut off: a site address needs a dot, like www.example.com")
    if not re.search(r"[a-z]", host.rsplit(".", 1)[1]):
        raise Invalid(f"{what}: that host name is not valid")
    return host


def normalize_url(url) -> str:
    """The login page address to store. https only (http is allowed for localhost), no user:password@ part, and the host
    must look complete (it contains a dot), so a cut-off paste such as `https://www.publiccontracts` is refused."""
    if not isinstance(url, str) or not url.strip():
        raise Invalid("the site address is required")
    u = url.strip()
    if len(u) > LIMITS["url"] or _CTRL.search(u) or re.search(r"\s", u):
        raise Invalid("the site address must be one line without spaces")
    if "://" not in u:
        u = "https://" + u
    try:
        parts = urlsplit(u)
        port = parts.port
        host = parts.hostname or ""
    except ValueError:
        raise Invalid("the site address is not valid") from None
    scheme = parts.scheme.lower()
    if scheme not in ("https", "http"):
        raise Invalid("the site address must start with https://")
    if "@" in parts.netloc:
        raise Invalid("the site address must not contain a user name or password; enter those in their own boxes")
    host = _clean_host(host, "the site address")
    if scheme == "http" and not _is_loopback(host):
        raise Invalid("the site address must start with https:// (plain http is only allowed for localhost)")
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    return f"{scheme}://{netloc}{parts.path or '/'}" + (f"?{parts.query}" if parts.query else "")


def normalize_hosts(hosts) -> list:
    if hosts is None or hosts == "" or hosts == []:
        return []
    if isinstance(hosts, str):
        hosts = [h for h in re.split(r"[\s,]+", hosts) if h]
    if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
        raise Invalid("hosts must be a list of host names")
    if len(hosts) > LIMITS["hosts"]:
        raise Invalid(f"at most {LIMITS['hosts']} extra hosts")
    out = []
    for h in hosts:
        h = h.strip()
        if "://" in h:
            h = urlsplit(h).hostname or ""
        h = _clean_host(h, "an extra host")
        if h not in out:
            out.append(h)
    return out


def _text(name, v, limit, required=False):
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise Invalid(f"{name} must be text")
    v = v.strip()
    if _CTRL.search(v):
        raise Invalid(f"{name} must be one line of plain text")
    if len(v) > limit:
        raise Invalid(f"{name} is too long (max {limit} characters)")
    if required and not v:
        raise Invalid(f"{name} is required")
    return v


def normalize_totp(value) -> str:
    """The authenticator setup key (base32), also accepted as an otpauth:// link. Returns the cleaned base32 secret.
    Raises Invalid without echoing the value."""
    if not isinstance(value, str):
        raise Invalid("the authenticator key must be text")
    v = value.strip()
    if len(v) > LIMITS["totp"]:
        raise Invalid("the authenticator key is too long")
    if v.lower().startswith("otpauth://"):
        try:
            q = parse_qs(urlsplit(v).query)
        except ValueError:
            raise Invalid("that otpauth link is not valid") from None
        secret = (q.get("secret") or [""])[0]
        for k, default in (("algorithm", "SHA1"), ("digits", "6"), ("period", "30")):
            if (q.get(k) or [default])[0].upper() != default:
                raise Invalid(f"only standard authenticators are supported (SHA1, 6 digits, 30 seconds); this key uses another {k}")
        v = secret
    v = re.sub(r"[\s-]", "", v).upper().rstrip("=")
    if len(v) < 16 or not re.fullmatch(r"[A-Z2-7]+", v) or len(v) % 8 in (1, 3, 6):  # those lengths are not base32
        raise Invalid("that is not a valid authenticator setup key (the 16 or more letters and digits shown under the QR code)")
    try:
        base64.b32decode(v + "=" * (-len(v) % 8))
    except ValueError:
        raise Invalid("that is not a valid authenticator setup key (the 16 or more letters and digits shown under the QR code)") from None
    return v


# --------------------------------------------------------------------------
# TOTP (RFC 6238, HMAC-SHA1, 6 digits, 30 s)
# --------------------------------------------------------------------------

def totp(secret: str, now=None) -> str:
    s = re.sub(r"[\s-]", "", secret).upper().rstrip("=")
    try:
        key = base64.b32decode(s + "=" * (-len(s) % 8))
    except ValueError:  # a key stored before the length check existed
        raise LoginError("the stored authenticator key is not valid; the human can save it again") from None
    digest = hmac.new(key, struct.pack(">Q", int((time.time() if now is None else now) // 30)), hashlib.sha1).digest()
    o = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1000000:06d}"


# --------------------------------------------------------------------------
# host matching
# --------------------------------------------------------------------------

# No public-suffix list ships with the standard library, so these two short lists cover the cases that matter here (review L4).
# REGISTRY_SUFFIXES: second-level registries nobody runs a site on; a login stored for one would match every site under it,
# so it is refused. SHARED_HOSTS: domains whose subdomains belong to unrelated customers; a login stored for the bare domain
# is typed only into that exact host (never a subdomain) and saving it carries a warning. A full name under one of them
# (mysite.pages.dev) is an ordinary site: it and its own subdomains match as usual.
REGISTRY_SUFFIXES = frozenset("""
co.uk org.uk me.uk ltd.uk plc.uk net.uk sch.uk ac.uk gov.uk nhs.uk police.uk mod.uk gov.scot gov.wales
com.au net.au org.au edu.au gov.au co.nz org.nz net.nz govt.nz ac.nz co.za org.za co.in net.in org.in gov.in ac.in
co.jp ne.jp or.jp ac.jp go.jp com.br net.br org.br gov.br com.cn net.cn org.cn gov.cn com.mx org.mx com.ar com.tr
com.sg com.hk com.my com.ph com.tw com.vn co.kr or.kr co.id co.il co.th com.ua com.pl com.es com.pt co.at or.at
com.ng com.eg co.ke com.sa com.pk gov.ie eu.org
""".split())
SHARED_HOSTS = frozenset("""
github.io gitlab.io bitbucket.io pages.dev workers.dev r2.dev herokuapp.com netlify.app vercel.app now.sh web.app
firebaseapp.com appspot.com azurewebsites.net azurestaticapps.net cloudapp.net cloudfront.net amazonaws.com
elasticbeanstalk.com awsapps.com onrender.com fly.dev railway.app up.railway.app glitch.me repl.co replit.app replit.dev
ngrok.io ngrok.app ngrok-free.app trycloudflare.com surge.sh deno.dev supabase.co
blogspot.com blogspot.co.uk wordpress.com wixsite.com weebly.com squarespace.com webflow.io carrd.co godaddysites.com
business.site myshopify.com notion.site tumblr.com substack.com medium.com github.dev githubusercontent.com
atlassian.net zendesk.com freshdesk.com sharepoint.com onmicrosoft.com typeform.com my.salesforce.com force.com
""".split())


def shared_host(host: str) -> bool:
    """Is this bare host one whose subdomains belong to unrelated sites (so only the exact host may match)?"""
    h = (host or "").lower().rstrip(".")
    h = h[4:] if h.startswith("www.") else h
    return h in SHARED_HOSTS or h in REGISTRY_SUFFIXES


def _refuse_registry(host: str, what: str) -> None:
    h = host[4:] if host.startswith("www.") else host
    if h in REGISTRY_SUFFIXES:
        raise Invalid(f"{what}: {h} is not one site, it is the ending of many unrelated sites; give the site's full name")


def shared_warning(url: str, hosts=()) -> str:
    """A sentence for the human when a stored host is a shared one, else ''."""
    bad = [h for h in dict.fromkeys([host_of(url), *hosts]) if h in SHARED_HOSTS]
    if not bad:
        return ""
    return (f"{', '.join(bad)} hosts many unrelated sites. This login is typed only into that exact address, never into a "
            f"site under it; if you sign in on your own site there, store its full name (like yoursite.{bad[0]})")


def host_of(url: str) -> str:
    """Host of an address, lowercase, without a leading www. (the form used to compare sites)."""
    try:
        h = (urlsplit(url if "//" in url else "https://" + url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def same_site(page_host: str, stored_host: str, extras=()) -> bool:
    """True when the page is the stored site (same host, or a subdomain of it) or one of the extra exact hosts.
    A look-alike such as evil-example.com never matches example.com. IP addresses match exactly."""
    p = (page_host or "").lower().rstrip(".")
    if not p or not stored_host:
        return False
    if p in {e.lower() for e in extras}:
        return True
    p_bare = p[4:] if p.startswith("www.") else p
    if p_bare == stored_host:
        return True
    if _is_ip(stored_host) is not None or _is_ip(p_bare) is not None:
        return False
    if shared_host(stored_host):  # github.io, pages.dev, co.uk: the sites under it belong to other people
        return False
    return p_bare.endswith("." + stored_host)


def page_ok(page_url: str, rec_url: str, extras=()) -> bool:
    """May credentials for the stored site be typed into a page at page_url?"""
    try:
        parts = urlsplit(page_url)
        host = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme == "http" and not _is_loopback(host):
        return False
    if parts.scheme not in ("https", "http"):
        return False
    return same_site(host, host_of(rec_url), extras)


def frame_ok(frame_url: str, rec_url: str, extras=()) -> bool:
    """May credentials for the stored site be typed into a FRAME whose own document is at frame_url? Stricter than
    `page_ok`: the frame's host must be exactly the stored host (www. ignored) or exactly one of the extra hosts the human
    listed; a subdomain of the stored site is not enough. (The page around the frame is checked separately.)"""
    try:
        parts = urlsplit(frame_url)
        host = (parts.hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if parts.scheme not in ("https", "http") or not host:
        return False
    if parts.scheme == "http" and not _is_loopback(host):
        return False
    if host in {e.lower() for e in extras}:
        return True
    stored = host_of(rec_url)
    return bool(stored) and (host[4:] if host.startswith("www.") else host) == stored


def _exact_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


# --------------------------------------------------------------------------
# the store
# --------------------------------------------------------------------------

def store_dir() -> Path:
    env = os.environ.get(ENV_DIR)
    if env:
        return Path(env).expanduser()
    if osdep.WINDOWS:
        return osdep.windows_base() / "vault"
    import pwd
    return paths.config_dir_at(Path(pwd.getpwuid(os.getuid()).pw_dir)) / "vault"


def _check_mode(st: os.stat_result, what: str, path: Path, want: str, fd: int | None = None):
    """Refuses a file or folder that somebody else owns or can use. `fd`: the opened file, which is what Windows is then asked about."""
    if osdep.WINDOWS:
        try:
            wrong = osdep.others_with_access(path, fd)
        except OSError as e:
            raise Unsafe(f"refusing to use {what} {path}: {e.strerror}") from None
        if wrong:
            raise Unsafe(f"refusing to use {what} {path}: {wrong}. Only you, SYSTEM and the administrators may be in its access list")
        return
    if st.st_uid != os.getuid():
        raise Unsafe(f"refusing to use {what} {path}: it is not owned by this user")
    if st.st_mode & 0o077:
        raise Unsafe(f"refusing to use {what} {path}: other users can access it (mode {stat.S_IMODE(st.st_mode):o}); run: chmod {want} {path}")


def _ensure_dir(create: bool) -> Path:
    d = store_dir()
    try:
        st = os.lstat(d)
    except FileNotFoundError:
        if not create:
            return d
        missing = []
        p = d
        while not p.exists() and p != p.parent:
            missing.append(p)
            p = p.parent
        for q in reversed(missing):
            try:
                osdep.make_private_dir(q)
            except FileExistsError:
                pass  # another process was a moment sooner; what is there is checked below
        st = os.lstat(d)
    except OSError as e:
        raise Unsafe(f"cannot use the logins folder {d}: {e.strerror}") from None
    if not stat.S_ISDIR(st.st_mode) or osdep.is_link(st):
        raise Unsafe(f"refusing to use {d}: it is not a plain folder (a link or a file)")
    _check_mode(st, "the logins folder", d, "700")
    return d


LOCK_FILE, LOCK_WAIT = ".lock", 10.0
_lock_here, _lock_depth = threading.RLock(), {}


@contextmanager
def _locked(d: Path):
    """One process at a time makes the key, replaces it or writes a login. Taken again inside itself it does nothing."""
    deadline, busy = time.monotonic() + LOCK_WAIT, "the logins store is busy (another process is writing to it); nothing was changed, try again in a moment"
    if not _lock_here.acquire(timeout=LOCK_WAIT):
        raise Busy(busy)
    try:
        key = str(d)
        if _lock_depth.get(key):
            yield
            return
        try:
            fd = osdep.open_lock(d / LOCK_FILE)
        except OSError as e:
            raise Unsafe(f"cannot use the lock in the logins folder: {e.strerror}") from None
        try:
            while not osdep.try_lock(fd):
                if time.monotonic() >= deadline:
                    raise Busy(busy)
                time.sleep(0.05)
            _lock_depth[key] = 1
            try:
                yield
            finally:
                _lock_depth.pop(key, None)
        finally:
            os.close(fd)
    finally:
        _lock_here.release()


def _path(name: str) -> Path:
    return store_dir() / f"{validate_name(name)}.json"


def _read_record(name: str) -> dict:
    """The record as it is on disk: for an encrypted record the password and setup key are still sealed (see `_load_full`)."""
    validate_name(name)
    d = _ensure_dir(False)
    p = d / f"{name}.json"
    try:
        fd = osdep.open_read(p)
    except FileNotFoundError:
        raise NotFound(f"no stored login called {name!r}; `ftask-vault list` shows what exists. The human adds one with: ftask-vault add {name}") from None
    except OSError:
        raise Unsafe(f"cannot open the stored login {name!r}") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Unsafe(f"refusing to use the stored login {name!r}: not a regular file")
        _check_mode(st, "the stored login file", p, "600", fd)
        with os.fdopen(fd, "rb", closefd=False) as f:
            raw = f.read(65536)
    finally:
        os.close(fd)
    try:
        rec = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise LoginError(f"the stored login {name!r} is damaged (not valid JSON); the human can save it again") from None
    if not isinstance(rec, dict) or not all(isinstance(rec.get(k, ""), str) for k in ("url", "username", "password", "totp", "note", "saved")):
        raise LoginError(f"the stored login {name!r} is damaged; the human can save it again")
    hosts = rec.get("hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
        raise LoginError(f"the stored login {name!r} is damaged; the human can save it again")
    for k in ("url", "username", "password", "totp", "note", "saved"):
        rec.setdefault(k, "")
    rec.setdefault("hosts", [])
    if rec.get("v") == 2 and not isinstance(rec.get("enc"), dict):
        raise LoginError(f"the stored login {name!r} is damaged; the human can save it again")
    return rec


def _load_full(name: str) -> dict:
    """The stored record INCLUDING password and setup key. Only `fill`/`code`/`tabs` and the merge in `save` call this.
    An encrypted record is opened with the key sealed in this machine's security chip; nothing else can open it."""
    rec = _read_record(name)
    d = store_dir()
    if rec.get("v") == 2:
        lost = _stale(d)
        if name in lost.get("logins", []) and _still_lost(d, name, rec):
            raise LoginError(f"the stored login {name!r} was saved under the key that was lost "
                             f"({lost.get('since', '?')}), so it cannot be opened; the human saves it again "
                             f"with: ftask-vault add {name}")
        secret = _open_secrets(_master_key(d), name, rec)
        out = {k: rec[k] for k in ("url", "username", "note", "saved")}
        out["hosts"] = list(rec["hosts"])
        out["password"], out["totp"] = secret["password"], secret["totp"]
        return out
    if encrypted_store(d):
        # Once the store is encrypted a plain file is never trusted: it could have been dropped in to get a password typed
        # into another site, which the seal on the address is there to prevent.
        raise LoginError(f"the stored login {name!r} is not encrypted although the store is; run: ftask-vault encrypt-store")
    rec.pop("v", None)
    rec.pop("enc", None)
    return rec


# --------------------------------------------------------------------------
# encryption at rest: a key sealed in this machine's TPM
# --------------------------------------------------------------------------
# Threat covered: a stolen disk, a disk image or a copied backup. NOT covered: a program running as this user on this
# machine while it is on (it can ask the chip to unseal the key, exactly as this tool does). See SECURITY.md.
#
# Each record keeps its address, username, note and hosts readable (so listing needs no key) and seals the password and
# the 2FA setup key. The seal also covers the name, address, username and hosts, so editing the address in the file
# makes the record unreadable instead of pointing the password at another site.
#
# Cipher (Python standard library only, no third-party code): HMAC-SHA256 as a pseudo-random function in counter mode
# for the keystream, then HMAC-SHA256 over header, nonce and ciphertext (encrypt-then-MAC), separate sub-keys for each.

KEY_PUB, KEY_PRIV = ".sealed-key.pub", ".sealed-key.priv"  # the chip's two halves
KEY_WIN = ".sealed-key.dpapi"  # Windows: one file, sealed by Windows for this account (osdep.seal)
KEY_FILES = (KEY_WIN,) if osdep.WINDOWS else (KEY_PUB, KEY_PRIV)
_TPM_TCTI = "device:/dev/tpmrm0"  # unless TPM2TOOLS_TCTI names another chip (a software TPM in a test machine)
_key_cache: dict = {}
_key_stamps: dict = {}  # which key file each cached key came from


def key_stamp(d: Path):
    """Changes when the sealed key is replaced (`new-key` in another process)."""
    try:
        st = os.lstat(d / KEY_FILES[0])
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


class NoKey(LoginError):
    """The sealed key cannot be opened here (wrong machine, chip cleared, tools or permission missing)."""


def encrypted_store(d: Path | None = None) -> bool:
    d = d or store_dir()
    return any(os.path.lexists(d / f) for f in KEY_FILES)


def _tpm(args: list, stdin: bytes | None = None) -> bytes:
    """Run one tpm2-tools command. Falls back to `sg tss` when this process was started before the user joined the tss group."""
    env = dict(os.environ)
    env.setdefault("TPM2TOOLS_TCTI", _TPM_TCTI)
    try:
        r = subprocess.run(args, input=stdin, capture_output=True, env=env, timeout=30)
    except FileNotFoundError:
        raise NoKey("the TPM tools are not installed (run: sudo apt install -y tpm2-tools)") from None
    except subprocess.TimeoutExpired:
        raise NoKey("the security chip did not answer in time") from None
    if r.returncode != 0 and b"ermission denied" in r.stderr + r.stdout:
        try:
            r = subprocess.run(["sg", "tss", "-c", shlex.join(args)], input=stdin, capture_output=True, env=env, timeout=30)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
    if r.returncode != 0:
        if b"ermission denied" in r.stderr + r.stdout:
            raise NoKey("this user may not use the security chip yet (run: sudo usermod -aG tss $USER, then log out and in again)")
        raise NoKey(f"the security chip refused ({args[0]} exit {r.returncode}); on another machine or after the chip is cleared "
                    "the stored logins cannot be opened and have to be saved again")
    return r.stdout


def _primary(tmp: str) -> str:
    ctx = os.path.join(tmp, "primary.ctx")
    _tpm(["tpm2_createprimary", "-Q", "-C", "o", "-G", "ecc", "-c", ctx])
    return ctx


def _write_blob(path: Path, blob: bytes) -> None:
    with os.fdopen(osdep.open_new(path), "wb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())


def _seal_new_key_windows(d: Path) -> bytes:
    """Make a random 32-byte key, have Windows seal it for this account, and prove it opens again before anything depends on it."""
    key, new = secrets.token_bytes(32), d / (KEY_WIN + ".new")
    try:
        os.unlink(new)  # left by a run that was cut off: no record was ever sealed with it
    except FileNotFoundError:
        pass
    try:
        _write_blob(new, osdep.seal(key))
        if _unseal_windows(d, new.name) != key:
            raise NoKey("the new key did not come back from Windows unchanged; nothing was changed")
        os.rename(new, d / KEY_WIN)  # on Windows this fails when there is a key already: one is never replaced
    except BaseException as e:
        try:
            os.unlink(new)
        except OSError:
            pass
        if isinstance(e, OSError):
            raise NoKey(f"Windows could not seal a key for your account: {e.strerror}; nothing was changed") from None
        raise
    _key_cache[str(d)] = key
    return key


def _unseal_windows(d: Path, name: str = KEY_WIN) -> bytes:
    try:
        fd = osdep.open_read(d / name)
    except FileNotFoundError:
        raise NoKey("the store's sealed key is missing; the stored logins cannot be opened and have to be saved again") from None
    except OSError as e:
        raise Unsafe(f"refusing to use the sealed key: {e.strerror}") from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Unsafe("refusing to use the sealed key: not a regular file")
        _check_mode(st, "the sealed key file", d / name, "600", fd)
        blob = f.read(65536)
    try:
        key = osdep.unseal(blob)
    except OSError as e:
        raise NoKey(f"Windows would not open the store's key: {e.strerror}. Only your account on this computer can open it, signed in "
                    "with your password or PIN; it can stay closed in a remote session. If somebody else reset your Windows password, or these "
                    "files came from another computer, and signing in again does not help, run: ftask-vault new-key") from None
    if len(key) != 32:
        raise NoKey("the sealed key has the wrong size")
    return key


def _seal_new_key(d: Path) -> bytes:
    if osdep.WINDOWS:
        return _seal_new_key_windows(d)
    return _seal_new_key_tpm(d)


def _seal_new_key_tpm(d: Path) -> bytes:
    """Make a random 32-byte key, seal it in the TPM (owner hierarchy, no PCR policy so firmware updates do not lock it),
    write the two sealed blobs beside the logins and prove it can be opened again before anything depends on it."""
    key = secrets.token_bytes(32)
    with tempfile.TemporaryDirectory(prefix="ftask-vault-") as tmp:
        os.chmod(tmp, 0o700)
        pub, priv = os.path.join(tmp, "k.pub"), os.path.join(tmp, "k.priv")
        _tpm(["tpm2_create", "-Q", "-C", _primary(tmp), "-i", "-", "-u", pub, "-r", priv], stdin=key)
        blobs = (Path(pub).read_bytes(), Path(priv).read_bytes())
    for fname in (KEY_PUB + ".new", KEY_PRIV + ".new"):  # left by a run that was cut off: no record was ever sealed with it
        if os.path.lexists(d / fname):
            os.unlink(d / fname)
    for fname, blob in zip((KEY_PUB + ".new", KEY_PRIV + ".new"), blobs):
        _write_blob(d / fname, blob)
    try:
        if _unseal(d, KEY_PUB + ".new", KEY_PRIV + ".new") != key:
            raise NoKey("the new key did not come back out of the security chip unchanged; nothing was changed")
    except BaseException:
        for fname in (KEY_PUB + ".new", KEY_PRIV + ".new"):
            try:
                os.unlink(d / fname)
            except OSError:
                pass
        raise
    os.replace(d / (KEY_PRIV + ".new"), d / KEY_PRIV)
    os.replace(d / (KEY_PUB + ".new"), d / KEY_PUB)
    _key_cache[str(d)] = key
    return key


def _unseal(d: Path, pub_name: str = KEY_PUB, priv_name: str = KEY_PRIV) -> bytes:
    if osdep.WINDOWS:
        return _unseal_windows(d)
    for fname in (pub_name, priv_name):
        try:
            st = os.lstat(d / fname)
        except OSError:
            raise NoKey("the store's sealed key is missing; the stored logins cannot be opened and have to be saved again") from None
        if not stat.S_ISREG(st.st_mode):
            raise Unsafe("refusing to use the sealed key: not a regular file")
        _check_mode(st, "the sealed key file", d / fname, "600")
    with tempfile.TemporaryDirectory(prefix="ftask-vault-") as tmp:
        os.chmod(tmp, 0o700)
        obj = os.path.join(tmp, "obj.ctx")
        _tpm(["tpm2_load", "-Q", "-C", _primary(tmp), "-u", str(d / pub_name), "-r", str(d / priv_name), "-c", obj])
        key = _tpm(["tpm2_unseal", "-c", obj])
    if len(key) != 32:
        raise NoKey("the sealed key has the wrong size")
    return key


def _master_key(d: Path) -> bytes:
    k, stamp = _key_cache.get(str(d)), key_stamp(d)
    if k is None or _key_stamps.setdefault(str(d), stamp) != stamp:
        k = _key_cache[str(d)] = _unseal(d)
        _key_stamps[str(d)] = stamp
    return k


def _sub(master: bytes, label: bytes) -> bytes:
    return hmac.new(master, b"ftask-vault v2 " + label, hashlib.sha256).digest()


def _stream(k_enc: bytes, nonce: bytes, n: int) -> bytes:
    out = bytearray()
    i = 0
    while len(out) < n:
        out += hmac.new(k_enc, nonce + i.to_bytes(8, "big"), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])


def _header(name: str, rec: dict) -> bytes:
    """Everything readable in the file that the seal must cover. Changing any of it breaks the seal."""
    return json.dumps({"name": name, "url": rec["url"], "username": rec["username"], "note": rec["note"],
                       "hosts": list(rec["hosts"]), "saved": rec["saved"], "has_password": bool(rec.get("has_password")),
                       "has_totp": bool(rec.get("has_totp"))}, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _seal_record(master: bytes, name: str, rec: dict) -> dict:
    """Plain record (with password and totp) -> the dict written to disk."""
    out = {"v": 2, "url": rec["url"], "username": rec["username"], "note": rec.get("note", ""),
           "hosts": list(rec.get("hosts", [])), "saved": rec.get("saved", ""),
           "has_password": bool(rec.get("password")), "has_totp": bool(rec.get("totp"))}
    plain = json.dumps({"password": rec.get("password", ""), "totp": rec.get("totp", "")}).encode("utf-8")
    plain += b" " * (-len(plain) % 64)  # hide the password length to within 64 bytes
    nonce = secrets.token_bytes(24)
    ct = bytes(a ^ b for a, b in zip(plain, _stream(_sub(master, b"enc"), nonce, len(plain))))
    tag = hmac.new(_sub(master, b"mac"), _header(name, out) + b"\x00" + nonce + ct, hashlib.sha256).digest()
    out["enc"] = {"alg": "hmac-sha256-ctr+hmac-sha256", "nonce": base64.b64encode(nonce).decode(),
                  "ct": base64.b64encode(ct).decode(), "tag": base64.b64encode(tag).decode()}
    return out


def _open_secrets(master: bytes, name: str, rec: dict) -> dict:
    damaged = LoginError(f"the stored login {name!r} was changed outside this tool or is damaged, so it cannot be opened; "
                         "the human can save it again")
    try:
        enc = rec["enc"]
        nonce, ct, tag = (base64.b64decode(enc[k], validate=True) for k in ("nonce", "ct", "tag"))
    except (KeyError, TypeError, ValueError):
        raise damaged from None
    if len(nonce) != 24 or len(tag) != 32 or not ct or len(ct) % 64:  # the seal covers nonce||ciphertext: the lengths fix where one ends
        raise damaged
    want = hmac.new(_sub(master, b"mac"), _header(name, rec) + b"\x00" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(want, tag):
        raise damaged
    plain = bytes(a ^ b for a, b in zip(ct, _stream(_sub(master, b"enc"), nonce, len(ct))))
    try:
        secret = json.loads(plain.decode("utf-8"))
        if not (isinstance(secret.get("password"), str) and isinstance(secret.get("totp"), str)):
            raise ValueError
    except (ValueError, AttributeError):
        raise damaged from None
    return secret


def encrypt_store() -> dict:
    """Turn encryption on (make and seal the key if there is none) and convert every plain record. Safe to run again."""
    d = _ensure_dir(True)
    with _locked(d):  # two first logins at once: the second one finds the key the first one made
        return _encrypt_store(d)


def _make_key(d: Path) -> bytes:
    _key_stamps.pop(str(d), None)
    return _seal_new_key(d)


def _encrypt_store(d: Path) -> dict:
    made = not encrypted_store(d)
    master = _make_key(d) if made else _master_key(d)
    done, already, problems = [], [], []
    for p in sorted(d.glob("*.json")):
        name = p.stem
        if not NAME_RE.fullmatch(name):
            continue
        try:
            rec = _read_record(name)
            if rec.get("v") == 2:
                _open_secrets(master, name, rec)
                already.append(name)
                continue
            rec.pop("v", None)
            rec.pop("enc", None)
            sealed = _seal_record(master, name, rec)
            back = _open_secrets(master, name, sealed)
            if back["password"] != rec["password"] or back["totp"] != rec["totp"]:
                raise LoginError("the encrypted copy did not read back the same")
            _atomic_write(d, name, rec)
            done.append(name)
        except LoginError as e:
            problems.append(f"{name}: {e}")
    return {"key_created": made, "encrypted": done, "already": already, "problems": problems}


# --------------------------------------------------------------------------
# a new key after the chip changed (a new processor replaces a firmware TPM, which lives in the processor), or, on Windows,
# after somebody else reset the account's password or the store was copied to another computer
# --------------------------------------------------------------------------
# There is no recovery copy of the key, by design, so when the chip that sealed
# it is gone the stored passwords are gone. `new-key` makes the store usable again: the old sealed key and the stored
# secrets (API keys) are moved aside, never deleted; the logins stay listed with their address and username, marked
# "needs saving again", until the human saves each one again.

STALE_FILE = ".needs-saving-again.json"
LOST_PREFIX = ".lost-key-"
AGENT_MADE = "Account created by an agent on "


def _stale(d: Path | None = None) -> dict:
    """What `new-key` left to be saved again: {"since", "logins": [names], "secrets": [{name, note, origin, kind}]}, or {}."""
    d = d or store_dir()
    try:
        fd = osdep.open_read(d / STALE_FILE)
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "rb") as f:
            data = json.loads(f.read(262144).decode("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("logins", []), list) or not isinstance(data.get("secrets", []), list):
        return {}
    return data


def _write_stale(d: Path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".part")
    try:
        osdep.private_file(fd)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        osdep.replace(tmp, d / STALE_FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _saved_again(d: Path, name: str) -> None:
    """A login was saved under the present key: it no longer needs saving again."""
    data = _stale(d)
    if name in data.get("logins", []):
        data["logins"] = [n for n in data["logins"] if n != name]
        _write_stale(d, data)


def needs_saving_again(name: str, d: Path | None = None) -> bool:
    d = d or store_dir()
    if name not in _stale(d).get("logins", []):
        return False
    try:
        return _still_lost(d, name, _read_record(name))
    except LoginError:
        return True


def _still_lost(d: Path, name: str, rec: dict) -> bool:
    """For a login on the needs-saving-again list: False (and the mark is cleared) when the record opens under the present
    key after all (it was saved again, but the list could not be updated)."""
    if rec.get("v") != 2:
        return False
    try:
        _open_secrets(_master_key(d), name, rec)
    except LoginError:
        return True
    _saved_again(d, name)
    return False


def _chip_answers() -> None:
    """Raises NoKey (with the reason) unless the security chip can be used at all: tools installed, permission, chip present.
    On Windows: unless Windows can seal and open for this account in this session."""
    if osdep.WINDOWS:
        probe = secrets.token_bytes(32)
        try:
            if osdep.unseal(osdep.seal(probe)) == probe:
                return
            reason = "it gave back something else"
        except OSError as e:
            reason = e.strerror
        raise NoKey(f"Windows cannot seal a key for your account in this session ({reason}); nothing was changed. Sign in to this computer "
                    "with your password or PIN and try again")
    with tempfile.TemporaryDirectory(prefix="ftask-vault-") as tmp:
        os.chmod(tmp, 0o700)
        _primary(tmp)


def new_key() -> dict:
    """Give the store a new sealed key when the old one can no longer be opened. Refuses while the old key still opens.
    Moves the old sealed key and every stored secret (API keys) into a `.lost-key-DATE` folder, keeps the logins listed and
    marks them as needing to be saved again. Nothing is deleted."""
    d = _ensure_dir(False)
    if not d.exists():
        raise LoginError("nothing is stored yet, so there is nothing to replace")
    with _locked(d):
        return _new_key(d)


def _lost_names(d: Path) -> list:
    names = []
    for p in sorted(d.glob("*.json")):
        if not NAME_RE.fullmatch(p.stem):
            continue
        try:
            if _read_record(p.stem).get("v") == 2:
                names.append(p.stem)
        except LoginError:
            names.append(p.stem)
    return names


def _lost_secrets(d: Path) -> list:
    from . import vault  # here, not at the top: vault imports this module
    vdir, gone = d / vault.FOLDER, []
    if vdir.is_dir() and not osdep.is_link(os.lstat(vdir)):
        for fname in sorted(os.listdir(vdir)):
            if not vault.FILE_RE.fullmatch(fname):
                continue
            sname = fname[:-5].replace("@", "/")
            try:
                m = vault.meta(sname)
                gone.append({"name": sname, "note": m["note"], "origin": m["origin"], "kind": m["kind"]})
            except LoginError:
                gone.append({"name": sname, "note": "", "origin": "", "kind": ""})
    return gone


def _new_key(d: Path) -> dict:
    """With the lock held. The list of what is lost is written first, marked unfinished, so a run that is cut off anywhere is completed
    by the next one."""
    from . import vault
    vault._ensure_dir(True)
    with vault._locked(d / vault.FOLDER):  # held to the end: a secret is saved before the change of key or after it, never across it
        return _new_key_locked(d, vault)


def _aside(lost: Path, fname: str) -> Path:
    """A free name in the lost-key folder: what is kept there is never overwritten, also not by half of a new key from a cut-off run."""
    to, n = lost / fname, 1
    while os.path.lexists(to):
        n += 1
        to = lost / f"{fname}.{n}"
    return to


def _new_key_locked(d: Path, vault) -> dict:
    before = _stale(d)
    resume = bool(before.get("unfinished"))
    if not encrypted_store(d) and not resume:
        raise LoginError("the store has no sealed key, so there is nothing to replace; run: ftask-vault encrypt-store")
    _chip_answers()
    _key_cache.pop(str(d), None)
    _key_stamps.pop(str(d), None)
    opens = False
    if encrypted_store(d):
        try:
            _unseal(d)
            opens = True
        except NoKey:
            pass
    if opens and not resume:
        raise LoginError("the present key still opens, so nothing was changed")
    if resume:
        data, lost = before, d / str(before["lost_folder"])
        if not os.path.lexists(lost):
            osdep.make_private_dir(lost)
    else:
        day = time.strftime("%Y-%m-%d")
        lost, n = d / (LOST_PREFIX + day), 1
        while os.path.lexists(lost):
            n += 1
            lost = d / f"{LOST_PREFIX}{day}-{n}"
        gone = _lost_secrets(d)
        data = {"since": day, "lost_folder": lost.name, "unfinished": True,
                "logins": sorted(set(_lost_names(d)) | set(before.get("logins", []))),
                "secrets": gone + [x for x in before.get("secrets", []) if isinstance(x, dict) and x.get("name") not in {g["name"] for g in gone}]}
        _write_stale(d, data)
        osdep.make_private_dir(lost)
    if not opens:
        moved = []
        try:
            for fname in KEY_FILES:
                if os.path.lexists(d / fname):
                    to = _aside(lost, fname)
                    os.rename(d / fname, to)
                    moved.append((fname, to))
            _make_key(d)
        except BaseException:
            for fname, to in moved:  # put the old blobs back: the store is exactly as it was
                try:
                    os.rename(to, d / fname)
                except OSError:
                    pass
            if not resume:
                try:
                    os.rmdir(lost)
                    _write_stale(d, before) if before else os.unlink(d / STALE_FILE)
                except OSError:
                    pass
            raise
    vdir, mac = d / vault.FOLDER, vault._keys(_master_key(d))[1]
    if not os.path.lexists(lost / vault.FOLDER):
        osdep.make_private_dir(lost / vault.FOLDER)
    for fname in sorted(os.listdir(vdir)):
        prev = fname.endswith(vault.PREV_SUFFIX)
        base = fname[:-len(vault.PREV_SUFFIX)] + ".json" if prev else fname
        if not vault.FILE_RE.fullmatch(base):
            continue
        sname = base[:-5].replace("@", "/")
        try:  # saved under the new key since a run that was cut off: it stays
            vault._opened(sname, vault._read_record(sname, prev=prev), mac)
        except LoginError:
            os.rename(vdir / fname, _aside(lost / vault.FOLDER, fname))
    data = {k: v for k, v in data.items() if k != "unfinished"}
    _write_stale(d, data)
    return data


def meta(name: str, rec: dict | None = None, stale: dict | None = None, ask_chip: bool = True) -> dict:
    """What anyone may see about a stored login. Never a password or setup key. With `ask_chip` off the key is never opened (the board's
    page): a login on the needs-saving-again list is then shown as such without trying it."""
    rec = rec if rec is not None else _read_record(name)
    url = rec.get("url", "")
    sealed = rec.get("v") == 2
    m = {"name": name, "url": url, "host": host_of(url), "username": rec.get("username", ""),
         "password_stored": bool(rec.get("has_password")) if sealed else bool(rec.get("password")),
         "totp_stored": bool(rec.get("has_totp")) if sealed else bool(rec.get("totp")),
         "encrypted": sealed,
         "note": rec.get("note", ""), "hosts": list(rec.get("hosts", [])), "saved": rec.get("saved", "")}
    stale = _stale() if stale is None else stale
    if sealed and name in stale.get("logins", []) and (not ask_chip or _still_lost(store_dir(), name, rec)):
        # sealed under the key that was lost: nothing in it can be opened until the human saves it again
        m["needs_saving_again"] = True
        m["had_totp"] = m["totp_stored"]
        m["password_stored"] = m["totp_stored"] = False
    try:
        normalize_url(url)
    except Invalid as e:  # e.g. an address saved cut off before this check existed
        m["url_problem"] = str(e)
    w = shared_warning(url, m["hosts"])
    if w:
        m["warning"] = w
    return m


def list_meta(ask_chip: bool = True) -> list:
    d = _ensure_dir(False)
    if not d.exists():
        return []
    out = []
    stale = _stale(d)
    for p in sorted(d.glob("*.json")):
        name = p.stem
        if not NAME_RE.fullmatch(name):
            continue
        try:
            out.append(meta(name, stale=stale, ask_chip=ask_chip))
        except LoginError as e:
            out.append({"name": name, "problem": str(e)})
    return out


def get_meta(name: str) -> dict:
    return meta(name)


def exists(name: str) -> bool:
    try:
        return os.path.lexists(_path(name))
    except LoginError:
        return False


def _sweep_parts(d: Path, older_than: float = 3600.0) -> None:
    """Remove temp files a killed save left behind (they can hold a password). Only our own `.tmp-*.part` names, only
    regular files, and only when old enough that no running save can own them."""
    try:
        names = [n for n in os.listdir(d) if n.startswith(".tmp-") and n.endswith(".part")]
    except OSError:
        return
    for n in names:
        try:
            st = os.lstat(d / n)
            if stat.S_ISREG(st.st_mode) and time.time() - st.st_mtime > older_than:
                os.unlink(d / n)
        except OSError:
            pass


def _atomic_write(d: Path, name: str, rec: dict) -> None:
    _sweep_parts(d)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".part")
    try:
        osdep.private_file(fd)
        on_disk = _seal_record(_master_key(d), name, rec) if encrypted_store(d) else rec
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(on_disk, f)
            f.flush()
            os.fsync(f.fileno())
        osdep.replace(tmp, d / f"{name}.json")
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    osdep.fsync_dir(d)  # make the rename itself durable


def save(name, *, url=None, username=None, password=None, totp_key=None, note=None, hosts=None,
         replace=False, clear_totp=False) -> dict:
    """Create or replace a login; returns metadata only. On replace, a blank url/username/password/key keeps what is
    stored (`clear_totp` removes the key); note and hosts are replaced when given (None keeps them)."""
    validate_name(name)
    d = _ensure_dir(True)
    with _locked(d):
        return _save(d, name, url, username, password, totp_key, note, hosts, replace, clear_totp)


def _save(d: Path, name, url, username, password, totp_key, note, hosts, replace, clear_totp) -> dict:
    old = {}
    if os.path.lexists(d / f"{name}.json"):
        if not replace:
            raise Exists(f"a login called {name!r} is already stored; replace it explicitly")
        try:
            old = _load_full(name)
        except (Unsafe, NoKey):
            raise
        except LoginError:
            # damaged or unopenable: nothing of it is kept, so the address, username and password must all be given again
            old = {}
    new_url = normalize_url(url) if (url or "").strip() else old.get("url", "")
    if not new_url:
        raise Invalid("the site address is required")
    new_user = _text("the username", username, LIMITS["username"]) or old.get("username", "")
    if not new_user:
        raise Invalid("the username or email is required")
    if password is not None and not isinstance(password, str):
        raise Invalid("the password must be text")
    if password:
        if len(password) > LIMITS["password"] or "\x00" in password:
            raise Invalid("the password is too long or contains an unsupported character")
        new_pw = password
    else:
        new_pw = old.get("password", "")
    if not new_pw:
        raise Invalid("the password is required")
    if clear_totp:
        new_tot = ""
    elif totp_key:
        new_tot = normalize_totp(totp_key)
    else:
        new_tot = old.get("totp", "")
    new_note = old.get("note", "") if note is None else _text("the note", note, LIMITS["note"])
    new_hosts = list(old.get("hosts", [])) if hosts is None else normalize_hosts(hosts)
    _refuse_registry(host_of(new_url), "the site address")
    for h in new_hosts:
        _refuse_registry(h, "an extra host")
    if old and not _stays_within(new_url, new_hosts, old):
        # Re-pointing a stored login at another site must not carry the stored secrets along: an agent can ask for a login
        # step with the name of an existing login and its own address, and a blank password on "replace" would keep both.
        if not password:
            raise Invalid("you are changing the site this login is typed into, so the password has to be entered again")
        if old.get("totp") and not totp_key and not clear_totp:
            raise Invalid("you are changing the site this login is typed into, so enter the authenticator key again or tick remove")
    rec = {"url": new_url, "username": new_user, "password": new_pw, "totp": new_tot, "note": new_note,
           "hosts": new_hosts, "saved": time.strftime("%Y-%m-%d")}
    _atomic_write(d, name, rec)
    _saved_again(d, name)
    m = meta(name, rec, stale={})
    m["encrypted"] = encrypted_store(d)
    return m


def _stays_within(new_url: str, new_hosts: list, old: dict) -> bool:
    """True when every site the new record would type into is one the stored record already covered."""
    old_host, old_extras = host_of(old.get("url", "")), old.get("hosts", [])
    return all(same_site(h, old_host, old_extras) for h in [host_of(new_url), *new_hosts])


def delete(name: str) -> bool:
    validate_name(name)
    d = _ensure_dir(False)
    try:
        os.unlink(d / f"{name}.json")
    except FileNotFoundError:
        return False
    return True


def describe(m: dict) -> str:
    """The one-line summary that goes into task history and logs (no secrets)."""
    return f"login saved: {m['name']} ({m['host']}, username {'set' if m['username'] else 'empty'}, 2FA {'yes' if m['totp_stored'] else 'no'})"


# --------------------------------------------------------------------------
# the browser side
# --------------------------------------------------------------------------

_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a proxy set for the system or in the environment is not asked


def _tabs(port: int) -> list:
    with _LOCAL.open(f"http://127.0.0.1:{port}/json/list", timeout=5) as r:
        return json.load(r)


def matching_tabs(port: int, rec: dict) -> list:
    """Open page tabs on the stored site (or its extra hosts), best match first."""
    try:
        pages = _tabs(port)
    except (OSError, ValueError) as e:
        raise LoginError(f"cannot reach the browser on port {port} ({getattr(e, 'reason', e)}). Start Chrome{' or Edge' if osdep.WINDOWS else ''} with "
                         f"--remote-debugging-port={port} and its own --user-data-dir; the README has the full command") from None
    hits = [t for t in pages if t.get("type") == "page" and page_ok(t.get("url", ""), rec["url"], rec.get("hosts", []))]

    def rank(t):  # the tab on exactly the stored origin first, then the one whose address starts like the stored URL
        u = t.get("url", "")
        return (urlsplit(u).netloc.lower() != urlsplit(rec["url"]).netloc.lower(), not u.startswith(rec["url"].rstrip("/")))
    hits.sort(key=rank)
    return hits


def _tab_line(t: dict) -> str:
    u = urlsplit(t.get("url", ""))
    return f"{t.get('id', '')[:8]}  {u.netloc}{u.path}"


def target(port: int, rec: dict, tab: str | None = None) -> dict:
    """The one tab to type into. With several tabs on the site and no --tab, refuse instead of guessing:
    two agents signing in to one site at once would type into each other's tabs."""
    stored_host = host_of(rec["url"])
    hits = matching_tabs(port, rec)
    if tab:
        want = tab.strip().lower()
        chosen = [t for t in hits if t.get("id", "").lower().startswith(want)]
        if len(chosen) == 1:
            return chosen[0]
        if not chosen:
            raise LoginError(f"no tab {tab!r} on {stored_host} (the tab must be on the stored site). Tabs there: "
                             + ("; ".join(_tab_line(t) for t in hits) or "none"))
        raise LoginError(f"--tab {tab!r} matches {len(chosen)} tabs; give more of the id: "
                         + "; ".join(_tab_line(t) for t in chosen))
    if not hits:
        raise LoginError(f"no open https tab on {stored_host} in the browser on port {port}: open the site's login page first "
                         "(the tool only types into the stored site)")
    if len(hits) > 1:
        raise LoginError(f"{len(hits)} tabs are open on {stored_host}, so another agent may be signing in there too. "
                         "Pass --tab ID for your own tab (ids: `ftask-vault tabs NAME`): "
                         + "; ".join(_tab_line(t) for t in hits))
    return hits[0]


MAX_FRAMES = 20  # frames on an allowed host looked into per field; a sign-in page has one or two
_WS_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def _few(frames: list) -> list:
    if len(frames) > MAX_FRAMES:  # not cut short: a form in a frame past the limit would make the choice a guess
        raise LoginError(f"refused: more than {MAX_FRAMES} frames on the page are on the login's hosts; reload the sign-in page")
    return frames


class Tab:
    def __init__(self, ws_url: str, port: int | None = None, target_id: str = ""):
        from . import wsclient
        self._ws_error = wsclient.WebSocketError
        self.port, self.id = port, target_id  # the tab's own browser target (its out-of-process frames point back to it)
        try:
            self.ws, self.n = wsclient.connect(ws_url, timeout=15), 0
        except (wsclient.WebSocketError, OSError) as e:
            raise LoginError(f"cannot connect to the browser tab: {str(e)[:100]}") from None

    def close(self):
        try:
            self.ws.close()
        except (self._ws_error, OSError):
            pass

    def call(self, method, **params):
        self.n += 1
        try:
            self.ws.send_text(json.dumps({"id": self.n, "method": method, "params": params}))
            while True:
                m = json.loads(self.ws.recv())
                if m.get("id") == self.n:
                    break
        except (self._ws_error, OSError, ValueError) as e:  # the tab or the browser went away mid-call
            raise LoginError(f"lost the connection to the browser during {method} ({type(e).__name__}); nothing more was typed") from None
        if "error" in m:
            raise LoginError(f"browser error on {method}: {str(m['error'].get('message'))[:100]}")
        return m.get("result", {})

    def js(self, expr):
        return self.call("Runtime.evaluate", expression=expr, returnByValue=True).get("result", {}).get("value")

    # Chooses the field. It runs in ONE document (the tab's top document, or one frame's document on the frame path, see
    # `find_field`), in a private script world (`_isolated`), so it never reaches into another frame. With mode "user"
    # (the default username selector) search boxes are skipped, a box in the form that holds the password field or one
    # marked as username/email wins, and several unmarked text boxes are not guessed between. No secret is in this script.
    # Open shadow roots (some branded sign-in pages put their boxes in one) are
    # searched too: they are part of the SAME document, so the host checks and the frame rules are unchanged. The
    # document's own boxes come first, then each open shadow root in document order (at most 500 roots, 12 levels deep);
    # closed shadow roots cannot be read and are not tried.
    _PICK_JS = r"""(function(sel, mode){
      const vis = e => e.offsetParent !== null && !e.disabled && !e.readOnly;
      const roots = [document];
      const walk = (root, depth) => {
        if (depth > 12) return;
        for (const el of root.querySelectorAll('*')) {
          if (roots.length >= 500) return;
          if (el.shadowRoot) { roots.push(el.shadowRoot); walk(el.shadowRoot, depth + 1); }
        }
      };
      let els;
      try { walk(document, 0); els = roots.flatMap(r => [...r.querySelectorAll(sel)]).filter(vis); } catch (e) { return null; }
      const pwIn = e => (e.form && e.form.querySelector('input[type=password]')) ||
        (e.getRootNode() !== document && e.getRootNode().querySelector('input[type=password]'));
      if (mode === 'user') {
        const searchy = e => e.type === 'search' || e.name === 'q' || !!e.closest('[role=search]') ||
          /search|query/i.test([e.name, e.id, e.placeholder, e.getAttribute('aria-label')].join(' '));
        const score = e => {
          const ac = (e.getAttribute('autocomplete') || '').toLowerCase();
          let s = 0;
          if (ac === 'username' || ac === 'email') s += 8;
          if (pwIn(e)) s += 6;
          if (e.type === 'email') s += 4;
          if (/user|email|login/i.test((e.name || '') + ' ' + (e.id || ''))) s += 4;
          return s;
        };
        els = els.filter(e => !searchy(e)).map((e, i) => [score(e), i, e]).sort((a, b) => b[0] - a[0] || a[1] - b[1]);
        if (els.length > 1 && els[0][0] === 0) return null;
        els = els.map(x => x[2]);
      }
      return els[0] || null;
    })"""
    # `ancestors`: the origins of the pages around the field's document, nearest first, the tab's top page last (empty for
    # the top document; null when the browser does not say).
    _INFO_JS = ("function(){const d=this.ownerDocument,w=d&&d.defaultView;let a=null;"
                "try{a=w&&w.location.ancestorOrigins?Array.from(w.location.ancestorOrigins):null}catch(e){}"
                "return {href:d?d.location.href:'',top:!!w&&w===w.top,"
                "connected:this.isConnected,tag:this.tagName||'',type:String(this.type||'').toLowerCase(),ancestors:a}}")
    # Sets the value on THIS element (the browser's own setter, then the events frameworks listen for). Nothing depends on
    # which element has the focus, so a frame that grabs the focus gets nothing. `f` says where the element must still be:
    # true = in a frame (the frame path), false/absent = in the top document.
    _SET_JS = ("function(v,f){const d=this.ownerDocument,w=d&&d.defaultView;if(!this.isConnected||!w||(f?w===w.top:w!==w.top))return 'gone';"
               "const P=this instanceof w.HTMLTextAreaElement?w.HTMLTextAreaElement:this instanceof w.HTMLInputElement?w.HTMLInputElement:null;"
               "if(!P)return 'not-a-field';try{this.focus()}catch(e){}"
               "Object.getOwnPropertyDescriptor(P.prototype,'value').set.call(this,v);"
               "this.dispatchEvent(new w.Event('input',{bubbles:true}));this.dispatchEvent(new w.Event('change',{bubbles:true}));return 'ok'}")

    def pick_field(self, selector, mode="", context_id=None):
        """The first visible, editable field matching `selector` in the document of the execution context `context_id`
        (`find_field` always passes a private world, see `_isolated`; without one: the tab's top document as its own
        scripts see it), as a browser object id, or None when there is none."""
        params = {"expression": f"{self._PICK_JS}({json.dumps(selector)},{json.dumps(mode)})", "returnByValue": False}
        if context_id is not None:
            params["contextId"] = context_id
        r = self.call("Runtime.evaluate", **params)
        obj = r.get("result", {})
        return obj.get("objectId") if obj.get("subtype") == "node" and not r.get("exceptionDetails") else None

    def _frame_tree(self) -> dict:
        """This connection's frames as the browser (not the page) reports them: the root frame and the frames in the same
        process below it."""
        return self.call("Page.getFrameTree").get("frameTree") or {}

    def _isolated(self, frame_id) -> int:
        """A private script world in that frame: the frame's DOM, but none of the page's own scripts,
        so a page cannot fake what the checks read (ownerDocument, location, isConnected) or catch the value through a
        patched built-in. It belongs to the frame's current document: after a navigation, calls with it fail."""
        ctx = self.call("Page.createIsolatedWorld", frameId=frame_id, worldName="ftask-vault").get("executionContextId")
        if not isinstance(ctx, int):
            raise LoginError("the browser gave no private script world for the page; nothing was typed")
        return ctx

    # ---- the frame path (some sites put the sign-in form in a frame from another of their hosts) ----

    def _local_frames(self, rec, tree) -> list:
        """Frames in this connection's own process (same site, e.g. id.example.com inside www.example.com) whose
        own address passes `frame_ok`, reached only through frames that are on the site themselves: [(frame id, url)].
        The caller (`find_field`) has checked the root of this same tree. Frames in another process are not in this tree
        (see `_frame_targets`)."""
        extras, out = rec.get("hosts", []), []

        def walk(node, depth):
            for ch in node.get("childFrames") or []:
                f = ch.get("frame") or {}
                url = f.get("url") or ""
                if f.get("id") and frame_ok(url, rec["url"], extras):
                    out.append((f["id"], url))
                if depth < 8 and page_ok(url, rec["url"], extras):  # never look below a frame from another site
                    walk(ch, depth + 1)

        walk(tree, 0)
        return _few(out)

    def _frame_targets(self, rec) -> list:
        """Out-of-process frames (browser targets of type "iframe") whose own address passes `frame_ok` and that belong to
        THIS tab: following parentId (the nearest browser target above, not necessarily the parent frame) must reach this
        tab's id, through frames that are on the site, and the tab itself must still be on the site in the same listing.
        A frame whose parent the browser does not name is not used (it could be in another agent's tab)."""
        if not self.port or not self.id:
            return []
        try:
            targets = _tabs(self.port)
        except (OSError, ValueError) as e:
            raise LoginError(f"cannot reach the browser on port {self.port}: {e}") from None
        by_id = {t.get("id"): t for t in targets if isinstance(t, dict)}
        extras, out = rec.get("hosts", []), []
        if not page_ok((by_id.get(self.id) or {}).get("url", ""), rec["url"], extras):
            return []
        for t in by_id.values():
            if t.get("type") != "iframe" or not frame_ok(t.get("url", ""), rec["url"], extras):
                continue
            parent, hops = t.get("parentId"), 0
            while parent and parent != self.id and hops < 8:
                up = by_id.get(parent)
                if not up or up.get("type") != "iframe" or not page_ok(up.get("url", ""), rec["url"], extras):
                    parent = None
                    break
                parent, hops = up.get("parentId"), hops + 1
            if parent == self.id:
                out.append(t)
        return _few(out)

    def _frame_session(self, t: dict) -> "Tab":
        ws = t.get("webSocketDebuggerUrl") or ""
        if not ws and _WS_ID.fullmatch(t.get("id", "")):  # the browser leaves it out while another client is attached
            ws = f"ws://127.0.0.1:{int(self.port)}/devtools/page/{t['id']}"
        return Tab(ws)

    def find_field(self, selector, mode, rec):
        """Where to type: (session, object id, frame host or None for the page itself), or None when there is no box.

        The tab's own top document first, as before the frame path existed (now read in a private world, `_isolated`, after
        the browser confirms the tab is still on the site). Only when it has no such box: the frames of THIS tab whose own
        address is the stored host or one of the login's other host names (`frame_ok`), with every page around them on the
        site. A separate-process frame is checked again on its own connection before anything is read in it. One frame with
        a box is used; boxes in several frames are refused, not guessed between. Nothing is typed here; `type_into` checks
        the chosen element's own document again before setting it."""
        extras, stored = rec.get("hosts", []), host_of(rec["url"])
        tree = self._frame_tree()
        root = tree.get("frame") or {}
        if not page_ok(root.get("url") or "", rec["url"], extras):
            raise LoginError(f"refused: the tab is now on {host_of(root.get('url') or '') or 'another site'}, not {stored}")
        oid = self.pick_field(selector, mode, self._isolated(root.get("id")))
        if oid:
            return self, oid, None
        found = []
        try:
            for fid, url in self._local_frames(rec, tree):
                oid = self.pick_field(selector, mode, self._isolated(fid))
                if oid:
                    found.append((self, oid, _exact_host(url)))
            for t in self._frame_targets(rec):
                sess = self._frame_session(t)
                try:
                    # the browser's list was read earlier: the frame may have moved since, so ask again on its own connection
                    f = sess._frame_tree().get("frame") or {}
                    url = f.get("url") or ""
                    oid = sess.pick_field(selector, mode, sess._isolated(f.get("id"))) if frame_ok(url, rec["url"], extras) else None
                except BaseException:
                    sess.close()
                    raise
                if oid:
                    found.append((sess, oid, _exact_host(url)))
                else:
                    sess.close()
        except BaseException:
            for sess, _, _ in found:
                if sess is not self:
                    sess.close()
            raise
        if len(found) > 1:
            for sess, _, _ in found:
                if sess is not self:
                    sess.close()
            raise LoginError(f"refused: {len(found)} frames on the page ({', '.join(h for _, _, h in found)}) have a box for it, "
                             "so it is not guessed which one; reload the sign-in page so only one form is open")
        return found[0] if found else None

    def _on(self, object_id, fn, *args):
        r = self.call("Runtime.callFunctionOn", objectId=object_id, functionDeclaration=fn,
                      arguments=[{"value": a} for a in args], returnByValue=True)
        if r.get("exceptionDetails"):  # never quote the browser's text here: it could repeat an argument
            raise LoginError("the page refused the field (it changed while typing); reload the login page and try again")
        return r.get("result", {}).get("value")

    def type_into(self, selector, text, what, rec, mode=""):
        hit = self.find_field(selector, mode, rec)
        if not hit:
            return False
        sess, oid, frame = hit
        extras, stored = rec.get("hosts", []), host_of(rec["url"])
        try:
            info = sess._on(oid, self._INFO_JS) or {}
            href = info.get("href") or ""
            if frame is None:
                if not page_ok(href, rec["url"], extras):  # checked on the document that holds the chosen field
                    raise LoginError(f"refused: the tab is now on {host_of(href) or 'another site'}, not {stored}")
                if not info.get("top") or not info.get("connected"):
                    raise LoginError("refused: the field is not on the page itself (it is in a frame or was removed)")
            else:
                # the frame path: the field's own document must be on an allowed host exactly, and so must be (by the
                # site rule) every page around it up to the tab's top page, as that document itself reports them
                if not frame_ok(href, rec["url"], extras):
                    raise LoginError(f"refused: the frame is now on {_exact_host(href) or 'another site'}, which is neither "
                                     f"{stored} nor one of the login's other host names")
                if info.get("top") or not info.get("connected"):
                    raise LoginError("refused: the field is no longer in the frame it was found in (it moved or was removed)")
                anc = info.get("ancestors")
                if (not isinstance(anc, list) or not anc
                        or not all(isinstance(o, str) and page_ok(o + "/", rec["url"], extras) for o in anc)):
                    raise LoginError(f"refused: the frame on {frame} is inside a page that is not on {stored} "
                                     "(or the browser does not say which page holds it)")
            if what == "password" and info.get("type") != "password":
                raise LoginError("refused: the password is only typed into a password box (input type=password); "
                                 "the box that was chosen is not one, so check --pass-selector")
            # The object id belongs to that document: after a navigation the call below fails instead of typing elsewhere.
            if sess._on(oid, self._SET_JS, text, frame is not None) != "ok":
                raise LoginError(f"could not type the {what}: the box is not a plain input box or it left the page")
        finally:
            if sess is not self:
                sess.close()
        print(f"typed the {what}" + (f" (in the frame on {frame})" if frame else ""))
        return True

    def enter(self):
        for t in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", type=t, key="Enter", code="Enter", windowsVirtualKeyCode=13,
                      nativeVirtualKeyCode=13, text="\r" if t == "keyDown" else "")


def open_tab(port: int, rec: dict, tab: str | None = None) -> Tab:
    t = target(port, rec, tab)
    tab = Tab(t["webSocketDebuggerUrl"], port, t.get("id", ""))
    try:
        href = tab.js("location.href") or ""
        if not page_ok(href, rec["url"], rec.get("hosts", [])):
            raise LoginError(f"refused: the tab is on {host_of(href) or 'another site'}, not {host_of(rec['url'])}")
    except BaseException:
        tab.close()
        raise
    return tab


def fill(name, port=9222, user_selector=None, pass_selector=None, submit=False, only=None, tab_id=None) -> None:
    rec = _load_full(name)
    tab = open_tab(port, rec, tab_id)
    try:
        did = []
        if only in (None, "user"):
            did.append(tab.type_into(user_selector or USER_SEL, rec["username"], "username", rec, "" if user_selector else "user"))
        if only in (None, "pass"):
            did.append(tab.type_into(pass_selector or PASS_SEL, rec["password"], "password", rec))
        if not any(did):
            raise LoginError("found no visible username or password field on the page that could be chosen safely (search boxes are skipped, "
                             "and several unmarked text boxes are not guessed between; the page may also show them one at a time: use --only user, "
                             "submit, then --only pass; or pass --user-selector / --pass-selector). A form inside a frame is used only when the "
                             f"frame's address is {host_of(rec['url'])} or one of the login's other host names"
                             + (f" ({', '.join(rec.get('hosts', []))})" if rec.get("hosts") else " (none stored)")
                             + "; the human adds a frame's host as one of the 'Other host names' (ftask-vault add)")
        if submit:
            tab.enter()
            print("pressed Enter")
    finally:
        tab.close()


def code(name, fill_it=False, port=9222, selector=None, tab_id=None, ask=False, timeout=180) -> str | None:
    """The current 2FA code: from the stored authenticator key, or (with --fill and no key stored, or --ask) typed by
    the human on the board ("Code needed" on the board's Logins page, codereq.py). A code from the human is only ever typed
    into the page, never printed or returned."""
    rec = _load_full(name)
    from_human = ask or not rec.get("totp")
    if from_human and not fill_it:
        if ask:
            raise LoginError("--ask needs --fill: a code from the human is typed into the page, never printed")
        raise LoginError(f"no authenticator key stored for {name}; the human adds it with: "
                         f"ftask-vault add {name}; or run `ftask-vault code {name} --fill` to ask them for a one-time code on the board")
    if not from_human:
        c = totp(rec["totp"])
        if not fill_it:
            return c
    tab = open_tab(port, rec, tab_id)  # the tab must be on the stored site before the human is asked
    try:
        if from_human:
            from . import codereq
            # only ask once there is a code box to type into: a code typed for nothing is a code wasted
            hit = tab.find_field(selector or CODE_SEL, "", rec)
            if not hit:
                raise LoginError("found no visible code field, so the human was not asked; pass --selector (a field inside "
                                 "a frame is used only when the frame's address is the stored host or one of the login's "
                                 "other host names)")
            if hit[0] is not tab:
                hit[0].close()
            from . import boardtasks

            def waiting(r):
                boardtasks.code_needed(name, r["expires_in"])
                print(f"asked the human for a code on the board (Logins page, 'Code needed: {name}'); waiting up to {r['expires_in']} s",
                      file=sys.stderr, flush=True)
            try:
                c = codereq.ask(name, timeout, on_waiting=waiting)
            except codereq.Expired:
                raise CodeTimeout("no code from the human in time; nothing was typed") from None
            except codereq.CodeError as e:
                raise LoginError(f"could not ask the human for a code: {e}") from None
            finally:
                boardtasks.code_done(name)
        if not tab.type_into(selector or CODE_SEL, c, "2FA code", rec):
            raise LoginError("found no visible code field; pass --selector (a field inside a frame is used only when the frame's "
                             "address is the stored host or one of the login's other host names)")
    finally:
        tab.close()
    return None


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------

def _sealed_first() -> None:
    """A password is never written in the clear: the first login makes the sealed key (and seals anything already stored).
    When it cannot be made nothing is saved, and the message says what is missing."""
    if not encrypted_store():
        r = encrypt_store()
        if r["problems"]:
            raise LoginError("nothing was saved, because the stored logins could not all be encrypted: " + "; ".join(r["problems"]))
        print(f"made a new key {osdep.SEALED}; everything stored is encrypted with it", file=sys.stderr)


def _hidden(prompt: str) -> str:
    try:
        return osdep.ask_hidden(prompt)
    except ValueError as e:
        raise LoginError(str(e)) from None


def cmd_add(a):
    if not osdep.at_terminal():
        raise LoginError(f"run this in {osdep.OWN_TERMINAL}: it asks for the password without showing it")
    if osdep.reserved_name(a.name):
        validate_name(a.name)
    _sealed_first()
    old = meta(a.name) if exists(a.name) else {}
    url = input(f"Login page URL [{old.get('url', '')}]: ").strip()
    user = input(f"Username or email [{old.get('username', '')}]: ").strip()
    pw = _hidden("Password (hidden; Enter keeps the stored one): ")
    tot = _hidden("2FA authenticator key, the letters under the QR code (hidden; Enter for none/keep): ").strip()
    note = input(f"Note for agents, e.g. what they may do here [{old.get('note', '')}]: ").strip()
    hosts = input("Other host names it signs in on, comma separated (optional) "
                  f"[{', '.join(old.get('hosts', []))}]: ").strip()
    if old.get("needs_saving_again"):  # nothing of the old record can be opened, so Enter means "the value shown in brackets"
        url, user, note = url or old.get("url", ""), user or old.get("username", ""), note or old.get("note", "")
        hosts = hosts or ", ".join(old.get("hosts", []))
    m = save(a.name, url=url or None, username=user or None, password=pw or None, totp_key=tot or None,
             note=note or None, hosts=hosts or None, replace=bool(old))
    print(f"saved {a.name} ({m['host']}, {m['username']}{', with 2FA' if m['totp_stored'] else ''})")
    if m.get("warning"):
        print("warning: " + m["warning"], file=sys.stderr)


def generate_password(length: int = 24) -> str:
    """A random password with a lower-case letter, an upper-case letter, a digit and a symbol (symbols most sign-up forms accept)."""
    sets = ("abcdefghijkmnopqrstuvwxyz", "ABCDEFGHJKLMNPQRSTUVWXYZ", "23456789", "!#%*+-=?@_")
    alphabet = "".join(sets)
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(max(16, length)))
        if all(any(c in grp for c in pw) for grp in sets):
            return pw


def cmd_create(a):
    """For an account an agent is creating for the human: make a random password,
    store it, never show it. Refuses a name that already exists, so it cannot change a login the human stored."""
    renew = False
    if exists(a.name):
        # One exception: a login an agent made whose password was lost with the old key (see new_key). Its password can be
        # opened by nobody, so a new generated one (set on the site by a password reset) replaces it. Never one the human typed.
        old = meta(a.name)
        renew = bool(old.get("needs_saving_again")) and old.get("note", "").startswith(AGENT_MADE)
        if not renew:
            raise Exists(f"a login called {a.name!r} is already stored; create only makes new ones (the human replaces a login with: ftask-vault add NAME)")
    _sealed_first()
    note = f"{AGENT_MADE}{time.strftime('%Y-%m-%d')} with a generated password." + (f" {a.note}" if a.note else "")
    m = save(a.name, url=a.url, username=a.username, password=generate_password(a.length), note=note,
             hosts=a.hosts or None, replace=renew)
    print(f"created {a.name} ({m['host']}, {m['username']}); the password was generated and stored, not shown. "
          f"Type it into the sign-up form with: ftask-vault fill {a.name} --only pass [--pass-selector CSS]")
    if m.get("warning"):
        print("warning: " + m["warning"], file=sys.stderr)


def cmd_encrypt_store(a):
    r = encrypt_store()
    print((f"made a new key {osdep.SEALED}; " if r["key_created"] else "the store already has a sealed key; ")
          + f"encrypted now: {', '.join(r['encrypted']) or 'none'}; already encrypted: {', '.join(r['already']) or 'none'}")
    for line in r["problems"]:
        print("PROBLEM " + line, file=sys.stderr)
    if r["problems"]:
        raise LoginError("some logins could not be encrypted (see above)")


def cmd_new_key(a):
    r = new_key()
    print(f"made a new key {osdep.SEALED}; the old one is kept in {r['lost_folder']} (it opens nothing here)")
    print(f"logins that need saving again ({len(r['logins'])}): {', '.join(r['logins']) or 'none'}")
    print(f"secrets moved aside, to be saved or made again ({len(r['secrets'])}): {', '.join(x['name'] for x in r['secrets']) or 'none'}")


def cmd_list(a):
    print("store: " + (f"encrypted, key {osdep.SEALED}" if encrypted_store() else "NOT encrypted (plain files)"))
    if _stale().get("unfinished"):
        print("the last new-key was cut off before it was done; run it again: ftask-vault new-key")
    rows = list_meta()
    if not rows:
        print("no stored logins yet")
    for m in rows:
        if "problem" in m:
            print(f"{m['name']}\tPROBLEM: {m['problem']}")
        elif m.get("needs_saving_again"):
            print(f"{m['name']}\t{m['url']}\t{m['username']}\tNEEDS SAVING AGAIN{' (had 2fa)' if m.get('had_totp') else ''}\t{m['note']}")
        else:
            print(f"{m['name']}\t{m['url']}\t{m['username']}\t{'2fa' if m['totp_stored'] else '-'}\t{m['note']}")
    from . import vault  # here, not at the top: vault imports this module
    gone = [x["name"] for x in _stale().get("secrets", []) if isinstance(x, dict) and isinstance(x.get("name"), str) and not vault.exists(x["name"])]
    if gone:
        print("secrets lost with the old key (save or make each again, then they leave this line): " + ", ".join(gone))


def cmd_show(a):
    m = get_meta(a.name)
    if not osdep.WINDOWS:  # there the file was only read because its access list names nobody else
        m["file_mode"] = oct(stat.S_IMODE(os.stat(_path(a.name)).st_mode))
    print(json.dumps(m, indent=1))


def cmd_rm(a):
    if not osdep.at_terminal():
        raise LoginError(f"run this in {osdep.OWN_TERMINAL}: a login can only be removed by the human who saved it")
    print(f"removed {a.name}" if delete(a.name) else "nothing to remove")


def cmd_board(a):
    from . import boardpage
    print(boardpage.switch(a.state == "on"))


def cmd_broker_setup(a):
    if osdep.WINDOWS:
        raise LoginError("the broker is for Linux only. On Windows a program running as you can get a stored value: read "
                         "https://github.com/turbokast/ftask/blob/main/vault/SECURITY.md")
    script = shlex.quote(str(Path(__file__).resolve().parent / "broker-setup.sh"))
    print(f"Read {script} first, then run:\n  sudo bash {script} --dry-run\n  sudo bash {script} --expect FINGERPRINT\n"
          "The fingerprint of each release is on its release page; --dry-run prints the one of the files you have.")


def cmd_fill(a):
    fill(a.name, a.port, a.user_selector, a.pass_selector, a.submit, a.only, a.tab)


def cmd_tabs(a):
    rec = _load_full(a.name)
    hits = matching_tabs(a.port, rec)
    if not hits:
        print(f"no open tab on {host_of(rec['url'])}")
    for t in hits:
        print(_tab_line(t))


def cmd_code(a):
    c = code(a.name, a.fill, a.port, a.selector, a.tab, a.ask, a.timeout)
    if c is not None:
        print(c)


HELP = """\
ftask-vault: site logins the human stores once so agents can sign in to the agent browser without them, and any other secret.

Store: the vault folder in ftask's folder, which only your account can open. The human adds logins with `ftask-vault add NAME`
in their own terminal. The password is typed into the page over the browser's debugging port, so it never appears in an
agent's transcript. `fill` refuses unless the tab is on the stored site.

  ftask-vault add NAME              human only, in their own terminal. The first one makes a key sealed by this computer (on
                                    Linux in its security chip, on Windows for your account); without it nothing is saved
  ftask-vault encrypt-store         make that key now, and encrypt anything stored before it
  ftask-vault create NAME --url URL --username U [--note ..] [--hosts a,b]
                                    for an account an agent is creating for the human: makes a random password,
                                    stores it and never shows it; refuses a name that already exists
  ftask-vault list                  names, addresses and usernames only (never passwords)
  ftask-vault show NAME             address, username, whether a password / 2FA key is stored
  ftask-vault fill NAME [--port 9222] [--tab ID] [--user-selector CSS] [--pass-selector CSS] [--submit] [--only user|pass]
  ftask-vault code NAME [--fill] [--tab ID] [--selector CSS] [--port 9222]   current 6-digit 2FA code (printed, or typed with --fill)
                                    With --fill and NO authenticator key stored (or with --ask --fill), the human gets a
                                    "Code needed: NAME" task and a box on the board's Logins page, types the code there, and
                                    it is typed into the page (never printed). Waits up to --timeout seconds (max 180); exit 124 if
                                    no code came, nothing typed.
  ftask-vault tabs NAME [--port 9222]   the open tabs on that site, with the ids --tab takes
                                    With more than one tab open on the site, fill and code refuse unless --tab names yours
                                    (another agent may be signing in there). The id is the browser's tab id (a prefix is
                                    enough): `ftask-vault tabs NAME`, or the "id" in http://127.0.0.1:PORT/json/list.
                                    Sign-in forms inside a frame: when the
                                    page itself has no such box, fill and code use the one frame of that tab whose address is
                                    exactly the stored host or one of the login's other host names, every page around it on
                                    the site; boxes in several such frames are refused. A frame on any other host gets nothing.
  ftask-vault rm NAME               human only, in their own terminal
  ftask-vault new-key               when the old key no longer opens (new processor, Windows password reset by somebody else): a new
                                    sealed key; logins stay listed as NEEDS SAVING AGAIN, secrets are moved aside
  ftask-vault secret ..             any other secret (API key, token, generated key): `ftask-vault secret --help`
  ftask-vault exec NAME -- COMMAND  run COMMAND with a stored secret in its environment, value hidden in the output
  ftask-vault board on|off          show the Logins page on the ftask board (names only, and the box for one-time codes)
  ftask-vault broker-setup          where the script is that puts secrets behind a separate system account (Linux, sudo)

Rules for agents: never read the files in the logins folder, never print a password, never paste one into a tool
call. Use `fill`. Not for banks, the main email or Google account, or anything that moves money.
"""


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not (sys.platform.startswith("linux") or osdep.WINDOWS):
        print("ftask-vault: this test release works on Linux and Windows only; macOS is next", file=sys.stderr)
        return 1
    osdep.utf8_output()
    if argv and argv[0] in ("secret", "exec"):  # any other secret (API keys, tokens): ftask_vault/vault.py
        from . import vault
        return vault.main(argv)
    ap = argparse.ArgumentParser(prog="ftask-vault", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("add", "show", "rm"):
        sub.add_parser(n).add_argument("name")
    sub.add_parser("list")
    sub.add_parser("encrypt-store")
    sub.add_parser("new-key")
    sub.add_parser("broker-setup")
    sub.add_parser("board").add_argument("state", choices=["on", "off"])
    f = sub.add_parser("fill")
    f.add_argument("name")
    f.add_argument("--port", type=int, default=9222)
    f.add_argument("--user-selector")
    f.add_argument("--pass-selector")
    f.add_argument("--submit", action="store_true")
    f.add_argument("--only", choices=["user", "pass"])
    f.add_argument("--tab", help="the browser tab id (or a unique prefix) to type into")
    tb = sub.add_parser("tabs")
    tb.add_argument("name")
    tb.add_argument("--port", type=int, default=9222)
    n = sub.add_parser("create")
    n.add_argument("name")
    n.add_argument("--url", required=True)
    n.add_argument("--username", required=True)
    n.add_argument("--note", default="")
    n.add_argument("--hosts", default="")
    n.add_argument("--length", type=int, default=24)
    c = sub.add_parser("code")
    c.add_argument("name")
    c.add_argument("--fill", action="store_true")
    c.add_argument("--selector")
    c.add_argument("--port", type=int, default=9222)
    c.add_argument("--tab", help="the browser tab id (or a unique prefix) to type into")
    c.add_argument("--ask", action="store_true", help="ask the human on the board even if an authenticator key is stored")
    c.add_argument("--timeout", type=int, default=180, help="seconds to wait for the human's code (10-180)")
    a = ap.parse_args(argv)
    try:
        {"add": cmd_add, "create": cmd_create, "encrypt-store": cmd_encrypt_store, "new-key": cmd_new_key, "list": cmd_list, "show": cmd_show, "rm": cmd_rm, "fill": cmd_fill, "board": cmd_board, "broker-setup": cmd_broker_setup, "code": cmd_code, "tabs": cmd_tabs}[a.cmd](a)
    except CodeTimeout as e:
        print(f"ftask-vault: {e}", file=sys.stderr)
        return 124
    except LoginError as e:
        print(f"ftask-vault: {e}", file=sys.stderr)
        return 1
    return 0


def cli():
    """The `ftask-vault` program: main, then the end of the process."""
    code = main()
    if osdep.WINDOWS:
        # With Python 3.10 there, 1 to 9 in 100 runs of `exec` (it varied by test machine) ended in 0xC0000005 during Python's own shutdown,
        # after the command had worked and everything was written, so the caller was told it had failed. Seen once too with plain threads
        # and none of our Windows calls; never with 3.9 or 3.11 to 3.13. Nothing here needs that shutdown: leave once everything is written.
        for f in (sys.stdout, sys.stderr):
            try:
                f.flush()
            except (OSError, ValueError, AttributeError):
                pass
        os._exit(code)
    sys.exit(code)
