"""What the board needs to tell a phone without any app on it: Web Push (RFC 8030), which every current phone browser has built in.

The phone's browser gives an address at its maker's alert service (Google, Apple, Mozilla or Microsoft: SERVICES). The board posts to that
address, with nothing in the message at all, and signs the request with a key of its own (VAPID, RFC 8292): the service takes a message for
that address only when it is signed with the key the phone was shown when it turned the alerts on. So whoever learns the address can do
nothing with it, and the service learns only that this board had news.

The signature is ECDSA on the curve P-256 with SHA-256 (ES256), done here with Python's own whole numbers, because the standard library
has no such signature and ftask needs nothing but the standard library. It is not written to hide how long it takes: the key signs one
short line twice a day at most, on the board's own computer, and all it can do is send "there is something on your board" to phones that
were connected to this board. The number used once in each signature is made from the key and the text as RFC 6979 says, never by chance.
"""
from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import json
import re
import secrets
import urllib.request
from urllib.parse import urlsplit

from . import __version__

# The only places an alert is sent to. The address comes from a browser by way of a web page, and the board must not be a way to reach
# anything else from this computer.
SERVICES = re.compile(r"fcm\.googleapis\.com|([a-z0-9-]+\.)*push\.services\.mozilla\.com|([a-z0-9-]+\.)*push\.apple\.com|([a-z0-9-]+\.)+notify\.windows\.com")
KEEP = 86400                                        # seconds the service holds an alert for a phone that is off
SIGNED_FOR, SIGN_AGAIN = 20 * 3600, 12 * 3600       # a signature may be good for a day at most
ABOUT = "https://ftask.dev/phone/"                  # whom the service may ask about these messages: the page that explains them

# P-256 (FIPS 186-4, D.1.2.3): y^2 = x^3 - 3x + B over the whole numbers below P; G is its starting point, N how many points it reaches
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_G = (0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296, 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5)


def b64(data) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64(text) -> bytes:
    """The bytes of text as b64 wrote it; ValueError for anything else."""
    if not isinstance(text, str) or not re.fullmatch(r"[-_A-Za-z0-9]*", text) or len(text) % 4 == 1:
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _add(p, q):
    """The sum of two points of the curve; None is the point at infinity."""
    if p is None or q is None:
        return q if p is None else p
    (x1, y1), (x2, y2) = p, q
    if x1 == x2:
        if (y1 + y2) % _P == 0:
            return None
        m = (3 * x1 * x1 - 3) * pow(2 * y1, -1, _P) % _P
    else:
        m = (y2 - y1) * pow(x2 - x1, -1, _P) % _P
    x3 = (m * m - x1 - x2) % _P
    return x3, (m * (x1 - x3) - y1) % _P


def _times(k, p):
    out = None
    while k:
        if k & 1:
            out = _add(out, p)
        p = _add(p, p)
        k >>= 1
    return out


def _on_curve(x, y) -> bool:
    return 0 <= x < _P and 0 <= y < _P and (y * y - (x * x * x - 3 * x + _B)) % _P == 0


def new_key() -> str:
    """A signing key of this board's own: a number below N, by chance, as text."""
    return b64((secrets.randbelow(_N - 1) + 1).to_bytes(32, "big"))


def _number(key) -> int:
    d = int.from_bytes(unb64(key), "big") if isinstance(key, str) and len(key) == 43 else 0
    if not 0 < d < _N:
        raise ValueError("not a signing key")
    return d


def sound(key) -> bool:
    try:
        return bool(_number(key))
    except ValueError:
        return False


@functools.lru_cache(maxsize=8)
def public(key) -> str:
    """The half of the key a browser is shown, as browsers take it: 65 bytes, 04 and the point's two numbers."""
    x, y = _times(_number(key), _G)
    return b64(b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big"))


def _once(d, digest) -> int:
    """The number used once in a signature, made from the key and what is signed (RFC 6979, 3.2, with SHA-256)."""
    seed = d.to_bytes(32, "big") + (int.from_bytes(digest, "big") % _N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    for sep in (b"\x00", b"\x01"):
        k = hmac.new(k, v + sep + seed, hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        n = int.from_bytes(v, "big")
        if 0 < n < _N:
            return n
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign(key, data) -> bytes:
    """The ES256 signature of these bytes: two 32-byte numbers, as a JWT carries them."""
    d, digest = _number(key), hashlib.sha256(data).digest()
    k = _once(d, digest)
    r = _times(k, _G)[0] % _N
    s = pow(k, -1, _N) * (int.from_bytes(digest, "big") + r * d) % _N
    if not r or not s:              # one key and text in 2^256: nothing to sign with
        raise ValueError("cannot sign this")
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def verify(shown, data, signature) -> bool:
    """Whether the signature is that of the key whose public half is shown. For the tests, and for whoever wants to check sign."""
    try:
        raw = unb64(shown)
    except ValueError:
        return False
    if len(raw) != 65 or raw[0] != 4 or len(signature) != 64:
        return False
    x, y = int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big")
    r, s = int.from_bytes(signature[:32], "big"), int.from_bytes(signature[32:], "big")
    if not _on_curve(x, y) or not (0 < r < _N and 0 < s < _N):
        return False
    w = pow(s, -1, _N)
    p = _add(_times(int.from_bytes(hashlib.sha256(data).digest(), "big") * w % _N, _G), _times(r * w % _N, (x, y)))
    return p is not None and p[0] % _N == r


def service(endpoint):
    """The alert service of an address a browser gave, or None when it is not one the board sends to: https, one of SERVICES, and
    nothing odd about it."""
    try:
        u = urlsplit(endpoint) if isinstance(endpoint, str) and len(endpoint) <= 1500 and re.fullmatch(r"[!-~]+", endpoint) else None
    except ValueError:              # "https://[x"
        return None
    return u.netloc if u and u.scheme == "https" and SERVICES.fullmatch(u.netloc) and not u.fragment else None


def authorization(key, host, now) -> str:
    """What says to the service that this board sends the message: good for SIGNED_FOR seconds, for this one service."""
    claims = {"aud": "https://" + host, "exp": int(now) + SIGNED_FOR, "sub": ABOUT}
    text = ".".join(b64(json.dumps(x, separators=(",", ":")).encode()) for x in ({"typ": "JWT", "alg": "ES256"}, claims))
    return f"vapid t={text}.{b64(sign(key, text.encode()))}, k={public(key)}"


def request(endpoint, signed) -> urllib.request.Request:
    """The message itself: empty. Topic: a newer one takes the place of one the phone has not fetched yet."""
    return urllib.request.Request(endpoint, data=b"", method="POST", headers={
        "Authorization": signed, "TTL": str(KEEP), "Urgency": "high", "Topic": "ftask", "Content-Length": "0",
        "User-Agent": "ftask/" + __version__})
