"""A small, bounded multipart/form-data reader for plugin form posts that carry pictures (ftask/plugins.py).

Standard library only (the `cgi` module is gone from Python 3.13, and its parser keeps everything in memory anyway).
What it guarantees:

  * it never reads past the request's Content-Length, and it holds at most the limits below in memory;
  * the FIRST part must be the form token field (`_ftoken`) and the token is checked before any other part is read, so a
    request without a good token never gets as far as its files;
  * a file is accepted only when its own first bytes say JPEG, PNG, WebP or GIF (the browser's Content-Type and the file's
    name are never trusted; the name is not even kept), at most MAX_FILES files, MAX_FILE_BYTES each, MAX_TOTAL_BYTES in all;
  * anything malformed is refused with a plain message (UploadRefused), never a traceback;
  * a caller that passes `refused=[]` gets the text fields and
    the good files even when a file breaks a limit: that file's bytes are read and dropped (memory stays bounded), and the list
    gets one entry per refused file ({"index", "name", "why", "bytes", "kind"}). The name is the browser's, cleaned, for showing
    only; it is never used as a path. A bad token or a malformed form is still refused outright.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX_FILES = 6
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_TOTAL_BYTES = 24 * 1024 * 1024
MAX_TEXT_BYTES = 512 * 1024          # all the text fields together (the same limit as an ordinary plugin form)
MAX_PARTS = 200
MAX_HEADER_BYTES = 8 * 1024
MAX_PART_HEADER_OVERHEAD = 256 * 1024    # what the part headers and boundaries of a whole post may add to the limits above
MAX_LENIENT_BYTES = 96 * 1024 * 1024     # a post read with `refused=[]`: files over the limits are read and dropped, never kept
CHUNK = 64 * 1024
FIRST_FIELD = "_ftoken"
BOUNDARY_RE = re.compile(r"[0-9A-Za-z'()+_,./:=?-][0-9A-Za-z'()+_,./:=? -]{0,68}[0-9A-Za-z'()+_,./:=?-]|[0-9A-Za-z'()+_,./:=?-]")
KIND_MIME = {"jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp", "gif": "image/gif"}
KIND_LABEL = "a JPEG, PNG, WebP or GIF picture"


class UploadRefused(Exception):
    """A request that is refused. `status` is the HTTP status, `message` is plain words for the human."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class UploadedFile:
    field: str          # the form field's name
    kind: str           # jpeg, png, webp or gif, from the file's own first bytes
    data: bytes
    name: str = ""      # the browser's file name, only where the limits keep it (Limits.keep_name); still untrusted


@dataclass
class Limits:
    """What one form may carry. The defaults are the plugin pages' picture posts; the Ask page takes any file (ask.py)."""
    files: int = MAX_FILES
    file_bytes: int = MAX_FILE_BYTES
    total_bytes: int = MAX_TOTAL_BYTES
    pictures_only: bool = True
    keep_name: bool = False

    @property
    def body(self) -> int:
        return MAX_TEXT_BYTES + self.total_bytes + MAX_PART_HEADER_OVERHEAD

    @property
    def noun(self) -> str:
        return "picture" if self.pictures_only else "file"


def lenient_body(lim: Limits) -> int:
    """The largest post read with `refused=[]`: room for files over the limits, which are read and dropped."""
    return max(MAX_LENIENT_BYTES, 2 * lim.body)


def sniff_image(head: bytes) -> str | None:
    """The picture type named by the first bytes of a file, or None."""
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def boundary_of(content_type: str) -> str | None:
    m = re.search(r'boundary=(?:"([^"]{1,70})"|([^;\s]{1,70}))', content_type or "", re.I)
    b = (m.group(1) or m.group(2)) if m else None
    return b if b and BOUNDARY_RE.fullmatch(b) else None


class _Stream:
    """The request body, read in pieces and never beyond its declared length."""

    def __init__(self, read, length: int):
        self._read, self.left, self.buf = read, length, bytearray()

    def fill(self) -> bool:
        """Read one more piece into the buffer. False when the body is used up."""
        if self.left <= 0:
            return False
        chunk = self._read(min(CHUNK, self.left))
        if not chunk:
            raise UploadRefused(400, "The upload stopped part way. Try again.")
        self.left -= len(chunk)
        self.buf += chunk
        return True


_DISP_NAME = re.compile(r';\s*name=(?:"((?:[^"\\]|\\.)*)"|([^;\s]+))', re.I)
_DISP_FILE = re.compile(r';\s*filename\*?=', re.I)
_DISP_FNAME = re.compile(r';\s*filename="((?:[^"\\]|\\.)*)"', re.I)


def _file_name(h: dict) -> str:
    """The file name a browser sent (UTF-8 in the header, which was read as latin-1). Cleaned again by whoever stores it."""
    m = _DISP_FNAME.search(h.get("content-disposition", ""))
    raw = m.group(1).replace('\\"', '"').replace("%22", '"') if m else ""
    try:
        return raw.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return raw


def _headers(raw: bytes) -> dict:
    out = {}
    for line in raw.decode("latin-1").split("\r\n"):
        k, sep, v = line.partition(":")
        if not sep or not k.strip() or " " in k.strip():
            raise UploadRefused(400, "The form could not be read.")
        out[k.strip().lower()] = v.strip()
    return out


def _part_info(h: dict) -> tuple[str, bool]:
    """(field name, is a file)"""
    disp = h.get("content-disposition", "")
    if not disp.lower().startswith("form-data"):
        raise UploadRefused(400, "The form could not be read.")
    enc = h.get("content-transfer-encoding", "").lower()
    if enc not in ("", "7bit", "8bit", "binary"):
        raise UploadRefused(400, "The form could not be read.")
    m = _DISP_NAME.search(disp)
    name = (m.group(1) if m and m.group(1) is not None else (m.group(2) if m else "")) or ""
    name = name.replace('\\"', '"').replace("%22", '"')
    if not name or len(name) > 100 or any(ord(c) < 32 for c in name):
        raise UploadRefused(400, "The form could not be read.")
    return name, bool(_DISP_FILE.search(disp))


_DISP_FILENAME = re.compile(r';\s*filename=(?:"((?:[^"\\]|\\.)*)"|([^;\s]+))', re.I)


def display_name(h: dict) -> str:
    """The browser's file name, for showing in a message only: the last path part, printable characters, at most 80."""
    m = _DISP_FILENAME.search(h.get("content-disposition", ""))
    raw = (m.group(1) if m and m.group(1) is not None else (m.group(2) if m else "")) or ""
    try:
        raw = raw.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    raw = re.split(r"[\\/]", raw)[-1]
    return "".join(c for c in raw if c.isprintable() and c not in '<>"')[:80].strip()


def parse(read, length: int, boundary: str, check_token, limits: Limits | None = None, refused: list | None = None, sized: bool = False) -> tuple[dict, list[UploadedFile], int]:
    """Read a whole multipart body. `read(n)` is the socket's read; `length` the Content-Length; `check_token(value)` says
    whether the first field's value is the right form token. Returns (text fields as {name: [values]}, files, bytes left unread
    after the closing boundary). Raises UploadRefused. With `refused` (a list), a file over a limit or of the wrong type is
    dropped and described in that list, and the rest of the form is still returned. `sized`: `check_token` itself refuses a body over
    the limit, once it knows who is asking."""
    lim, lenient = limits or Limits(), refused is not None
    if length < 0 or not sized and length > (lenient_body(lim) if lenient else lim.body):
        raise UploadRefused(413, "That is too large for one form.")
    s = _Stream(read, length)
    s.buf += b"\r\n"                       # so that the first boundary matches like every other one
    delim = b"\r\n--" + boundary.encode("ascii")
    # preamble: up to the first boundary
    while True:
        i = s.buf.find(delim)
        if i >= 0:
            del s.buf[:i + len(delim)]
            break
        if len(s.buf) > MAX_HEADER_BYTES:
            raise UploadRefused(400, "The form could not be read.")
        if not s.fill():
            raise UploadRefused(400, "The form could not be read.")
    fields: dict[str, list[str]] = {}
    files: list[UploadedFile] = []
    text_used = total_files = parts = file_no = 0
    token_seen = False
    while True:
        while len(s.buf) < 2:
            if not s.fill():
                raise UploadRefused(400, "The form could not be read.")
        if s.buf[:2] == b"--":             # closing boundary
            if not token_seen:
                raise UploadRefused(403, "The form was too old or not from this board. Open the page again and retry.")
            return fields, files, s.left
        # the rest of the boundary line (a browser sends CRLF; tolerate padding spaces)
        while b"\r\n" not in s.buf[:MAX_HEADER_BYTES]:
            if len(s.buf) > MAX_HEADER_BYTES or not s.fill():
                raise UploadRefused(400, "The form could not be read.")
        j = s.buf.find(b"\r\n")
        if s.buf[:j].strip(b" \t"):
            raise UploadRefused(400, "The form could not be read.")
        del s.buf[:j + 2]
        parts += 1
        if parts > MAX_PARTS:
            raise UploadRefused(400, "That form has too many parts.")
        # part headers
        while True:
            k = s.buf.find(b"\r\n\r\n")
            if k >= 0:
                break
            if len(s.buf) > MAX_HEADER_BYTES or not s.fill():
                raise UploadRefused(400, "The form could not be read.")
        if k > MAX_HEADER_BYTES:
            raise UploadRefused(400, "The form could not be read.")
        hdr = _headers(bytes(s.buf[:k]))
        del s.buf[:k + 4]
        name, is_file = _part_info(hdr)
        if parts == 1:
            if name != FIRST_FIELD or is_file:
                raise UploadRefused(403, "The form was too old or not from this board. Open the page again and retry.")
        elif name == FIRST_FIELD:
            raise UploadRefused(400, "The form could not be read.")
        body = bytearray()
        kind = None
        why = ""                           # lenient only: why this file is refused; its bytes are then read and dropped
        size = 0
        while True:                        # the part's body, up to the next boundary
            i = s.buf.find(delim)
            if i >= 0:
                piece = bytes(s.buf[:i])
                del s.buf[:i + len(delim)]
                last = True
            else:
                keep = len(delim) + 3
                piece = bytes(s.buf[:len(s.buf) - keep]) if len(s.buf) > keep else b""
                if piece:
                    del s.buf[:len(piece)]
                last = False
            size += len(piece)
            if not why:
                body += piece
            if is_file and not why:
                problem = None
                if len(body) > lim.file_bytes:
                    problem = (413, "too_big", "A %s is bigger than %d MB. Make it smaller and try again." % (lim.noun, lim.file_bytes // (1024 * 1024)))
                elif lim.pictures_only and kind is None and (len(body) >= 12 or (last and body)):
                    kind = sniff_image(bytes(body[:12]))
                    if kind is None:
                        problem = (415, "not_picture", "Only %s can be added. That file is none of those." % KIND_LABEL)
                if problem is None and total_files + len(body) > lim.total_bytes:
                    problem = (413, "total", "The %ss together are bigger than %d MB. Add fewer, or smaller ones." % (lim.noun, lim.total_bytes // (1024 * 1024)))
                if problem:
                    if not lenient:
                        raise UploadRefused(problem[0], problem[2])
                    why, body = problem[1], bytearray()
            elif not is_file:
                if parts == 1 and len(body) > 200:
                    raise UploadRefused(403, "The form was too old or not from this board. Open the page again and retry.")
                if text_used + len(body) > MAX_TEXT_BYTES:
                    raise UploadRefused(413, "That is too large for one form (the limit is %d KB)." % (MAX_TEXT_BYTES // 1024))
            if last:
                break
            if not s.fill():
                raise UploadRefused(400, "The form could not be read.")
        if is_file and size:
            file_no += 1
        if is_file and not why and body and len(files) >= lim.files and lenient:
            why = "too_many"
        if is_file and why:
            refused.append({"index": file_no, "name": display_name(hdr), "why": why, "bytes": size, "kind": kind or ""})
            continue
        if is_file:
            if not body:
                continue                   # an empty file box: the browser still sends the part
            if len(files) >= lim.files:
                raise UploadRefused(413, "At most %d %ss at a time." % (lim.files, lim.noun))
            total_files += len(body)
            files.append(UploadedFile(name, kind or "", bytes(body), _file_name(hdr) if lim.keep_name else ""))
        else:
            try:
                value = bytes(body).decode("utf-8")
            except UnicodeDecodeError:
                raise UploadRefused(400, "The form could not be read.") from None
            text_used += len(body)
            if parts == 1:
                if not check_token(value):
                    raise UploadRefused(403, "The form was too old or not from this board. Open the page again and retry.")
                token_seen = True
            else:
                fields.setdefault(name, []).append(value)
