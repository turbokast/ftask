"""The store's master key, sealed in the TPM with an authorisation value (a PIN) that is not kept anywhere on disk.

`logins._seal_new_key` seals with an empty authorisation: whatever can reach the chip and the two blob files can open it.
Here the key is sealed with an authorisation derived from the human's passphrase (scrypt, own salt), so the broker starts
locked and opens the key only when the human gives the passphrase, once per boot. A copy of the blobs, root, or a process in
the `tss` group cannot unseal it without that passphrase.

The authorisation is handed to the tpm2 tools in a file inside a private (0700) folder that is removed straight away, never on a
command line (those are readable by every user through /proc).

A PCR policy (tying the key to the boot state) is deliberately not used: a firmware or Secure Boot database update changes the
PCRs and would lock the key with no way back. See SECURITY.md.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
import tempfile
from pathlib import Path

from . import logins as lg

AUTH_SALT_LEN = 16
SCRYPT = dict(n=2 ** 17, r=8, p=1, maxmem=256 * 1024 * 1024, dklen=32)


def derive_auth(passphrase: str, salt: bytes) -> bytes:
    """32 bytes, a different scrypt salt from the one that checks the passphrase, so the stored check cannot open the chip."""
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=b"ftask-vault tpm auth\x00" + salt, **SCRYPT)


def _auth_file(tmp: str, auth: bytes) -> str:
    path = os.path.join(tmp, "auth")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(auth)
    return "file:" + path


def _private_tmp():
    """A 0700 folder for the chip's context files and the authorisation; on tmpfs when there is one."""
    given = (os.environ.get("RUNTIME_DIRECTORY") or "").split(":")[0]
    if given and not os.path.isdir(given):
        raise lg.NoKey("the broker's folder in memory is gone; restart ftask-vault.service")  # never fall back to a folder on disk
    base = given or os.environ.get("XDG_RUNTIME_DIR")
    if base and os.path.isdir(base):
        return tempfile.TemporaryDirectory(prefix="ftask-vault-tpm-", dir=base)
    return tempfile.TemporaryDirectory(prefix="ftask-vault-tpm-")


def seal_new_key(d: Path, auth: bytes) -> bytes:
    """Make a random 32-byte key, seal it with `auth`, write the blobs beside the store and prove they open again with `auth`
    before anything depends on them. Returns the key."""
    key = secrets.token_bytes(32)
    with _private_tmp() as tmp:
        os.chmod(tmp, 0o700)
        pub, priv = os.path.join(tmp, "k.pub"), os.path.join(tmp, "k.priv")
        lg._tpm(["tpm2_create", "-Q", "-C", lg._primary(tmp), "-i", "-", "-u", pub, "-r", priv, "-p", _auth_file(tmp, auth)], stdin=key)
        blobs = (Path(pub).read_bytes(), Path(priv).read_bytes())
    for fname, blob in zip((lg.KEY_PUB + ".new", lg.KEY_PRIV + ".new"), blobs):
        fd = os.open(d / fname, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
    try:
        if unseal(d, auth, lg.KEY_PUB + ".new", lg.KEY_PRIV + ".new") != key:
            raise lg.NoKey("the new key did not come back out of the security chip unchanged; nothing was changed")
    except BaseException:
        for fname in (lg.KEY_PUB + ".new", lg.KEY_PRIV + ".new"):
            try:
                os.unlink(d / fname)
            except OSError:
                pass
        raise
    os.replace(d / (lg.KEY_PRIV + ".new"), d / lg.KEY_PRIV)
    os.replace(d / (lg.KEY_PUB + ".new"), d / lg.KEY_PUB)
    return key


def unseal(d: Path, auth: bytes, pub_name: str = lg.KEY_PUB, priv_name: str = lg.KEY_PRIV) -> bytes:
    for fname in (pub_name, priv_name):
        try:
            st = os.lstat(d / fname)
        except OSError:
            raise lg.NoKey("the store's sealed key is missing") from None
        if not stat.S_ISREG(st.st_mode):
            raise lg.Unsafe("refusing to use the sealed key: not a regular file")
        lg._check_mode(st, "the sealed key file", d / fname, "600")
    with _private_tmp() as tmp:
        os.chmod(tmp, 0o700)
        obj = os.path.join(tmp, "obj.ctx")
        lg._tpm(["tpm2_load", "-Q", "-C", lg._primary(tmp), "-u", str(d / pub_name), "-r", str(d / priv_name), "-c", obj])
        key = lg._tpm(["tpm2_unseal", "-c", obj, "-p", _auth_file(tmp, auth)])
    if len(key) != 32:
        raise lg.NoKey("the sealed key has the wrong size")
    return key


def tries_left() -> int | None:
    """How many wrong authorisations the chip still takes before it locks (0 when it is locked); None when it does not say."""
    try:
        text = lg._tpm(["tpm2_getcap", "properties-variable"]).decode("utf-8", "replace")
    except lg.LoginError:
        return None
    if re.search(r"inLockout:\s*1", text):
        return 0
    n = {k: re.search(k + r":\s*(0x[0-9A-Fa-f]+|\d+)", text) for k in ("TPM2_PT_LOCKOUT_COUNTER", "TPM2_PT_MAX_AUTH_FAIL")}
    if not all(n.values()):
        return None
    used, most = (int(m.group(1), 0) for m in n.values())
    return max(0, most - used)
