"""Optional read-only pages from other local tools, shown inside the board (a link per page in the views bar).

Off unless a config file lists them: $FTASK_PLUGINS_FILE, or plugins.json in the config folder (see paths.py):

    [{"mount": "calls", "label": "Calls", "module": "my_calls.boardview", "path": "/home/me/work/my-calls"}]

`path` may start with "~"; one that is not absolute starts at the folder of plugins.json. A guide with an example to copy: docs/EXTEND.md.

`module` (importable once `path` is on sys.path) must define

    board_page(sub: str, query: dict[str, list[str]]) -> tuple[int, str]

returning an HTTP status and a whole HTML document. The board serves it at /x/<mount><sub> with a CSP that allows none
of its scripts, so a plugin page is plain HTML: links, tables and forms back to itself. The board adds one small script of its own to
every page, which clears it when the human signs out in another tab.

A plugin may also define

    board_post(sub: str, form: dict[str, list[str]]) -> tuple[int, str]

to answer a form POST to /x/<mount><sub> (an ordinary application/x-www-form-urlencoded browser form; the plugin's page runs no script of its own). The
board does the safety work first, so the plugin never sees a request that failed it: the Host check, a same-origin
Origin or Referer, and the human's sign-in as a per-session token that the page must carry in a hidden
field. A plugin writes that field as `<input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__">`; the board
serves it empty and adds one small script that puts the token in what the signed-in tab sends, never in the page (from /api/form-token, which answers only to
the session header, so the read-only link token never gets one). The body is at most MAX_FORM_BYTES. Return
(303, "/x/<mount>/...") to send the browser to a page (post, redirect, get: a reload never posts twice), or any other
status with a whole HTML page. A plugin without board_post answers 405 and behaves exactly as before.

A GET must never change anything: a link from anywhere opens the page signed in (the board's link worker, links.py, adds the read-only
token to every navigation), and the worker's requests always look same-origin, so Referer and Sec-Fetch-Site say nothing on a GET.
Other sites cannot read or frame the page, and a POST has its form token.

A plugin may ask for pictures: `FILE_POSTS = ("/save",)` lists the sub-paths whose form may be a
multipart/form-data post, and for those the board calls `board_post(sub, form, files)` with a third argument, a list of
`multipart.UploadedFile(field, kind, data)` (kind is jpeg, png, webp or gif, taken from the file's own first bytes). Every
gate above still applies first (Host, same-origin Origin or Referer, form token, no streaming mode), and the
token must be the FIRST field of the form, so a request without it is refused before any file is read. Limits, firm and
enforced while reading (ftask/multipart.py): at most 6 files a post, 8 MB each, 24 MB in all, only those four picture
types, text fields 512 KB together. File names and the browser's own file types are never used. A sub-path not in FILE_POSTS
still refuses multipart (415), exactly as before. A plugin that sets `FILE_REFUSALS = True` is called as
`board_post(sub, form, files, refused)` and a picture over a limit no longer refuses the whole post: its bytes are read and dropped,
the text fields and the good pictures arrive as usual, and `refused` lists each dropped file ({"index", "name", "why", "bytes",
"kind"}; why is too_big, not_picture, total or too_many; the name is for showing only). `FILE_LIMITS = (one, all)` raises the 8 MB and 24 MB for that plugin, up to FILE_LIMITS_CAP. A plugin may also define

    board_file(sub: str, query: dict[str, list[str]]) -> tuple[int, str, bytes, str] | None

to answer a GET with a picture instead of a page: (status, content type, bytes, download file name) where the content type is
one of FILE_CTYPES (pictures, CSS, fonts, and text/html for a whole built page), or None for "not a file, use board_page". It is
served only to the signed-in session, never in streaming mode, with nosniff and no-store. A picture is a download
(Content-Disposition: attachment) unless the query has `inline=1`; CSS, fonts and HTML are inline. Do not use the `download`
attribute on a link: browsers fetch such a link past the board's link worker, so it would arrive not signed in. The board takes it off
your board_page pages, but cannot in a built HTML file. HTML is served with
FILE_HTML_CSP (no script, ever) and `X-Robots-Tag: noindex`; every other file with `default-src 'none'; sandbox`. Plugin pages are never shown
in streaming mode (they usually list other people's names and numbers), and a plugin that fails to import or raises
gives a short error page, never a traceback. When a .py file of the plugin's top-level package changes on disk, its
modules are dropped and imported again on the next page view, so the board needs no restart for a plugin change.
"""
from __future__ import annotations

import html
import importlib
import json
import os
import re
import sys
import threading
from pathlib import Path

from . import multipart
from . import osdep, paths

MOUNT_RE = re.compile(r"[a-z][a-z0-9-]{0,30}")
MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
MAX_FORM_BYTES = 512 * 1024
FILE_LIMITS_CAP = (32 * 1024 * 1024, 96 * 1024 * 1024)     # the most a plugin's FILE_LIMITS may ask for
FILE_CTYPES = ("image/jpeg", "image/png", "image/gif", "image/webp", "image/svg+xml", "image/x-icon", "text/css", "font/woff2", "text/html")
# a plugin's text/html file (a built page) is served with this CSP: its own styles, fonts and pictures, and NO script at all
FILE_HTML_CSP = ("default-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; base-uri 'none'; "
                 "form-action 'none'; frame-ancestors 'none'")
FORM_TOKEN_PLACEHOLDER = "__FTASK_FORM_TOKEN__"
CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data: 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; "
       "frame-ancestors 'none'")
# The board's look for every plugin page: its typefaces and colours, laid over the plugin's own CSS by
# redefining the custom properties the plugins share (--fg, --bg, --card, --line, --accent, --ok, --warn, --bad, --muted).
# Added just before </head>, so a plugin's layout is untouched; a page without those properties only gets the fonts.
def _skin_css() -> str:
    """The shared theme (fonts and tokens) plus the names older plugin CSS reads, for pages the board does not frame (the
    sign-in-first page, the on-air page). One source of truth: theme.css and frame.py."""
    from . import frame
    return ("<style>" + frame.THEME_PATH.read_text(encoding="utf-8") + frame.PLUGIN_VARS +
            'body{font-family:var(--sans);background:var(--paper);color:var(--ink);-webkit-font-smoothing:antialiased}'
            'h1{font-family:var(--display);letter-spacing:-.02em}a{color:var(--link);text-underline-offset:3px}'
            ':focus-visible{outline:3px solid var(--focus);outline-offset:2px;border-radius:6px}</style>')


SKIN = _skin_css()


def skin(page: str) -> str:
    """The page with the board's look added just before </head> (unchanged when it has no head)."""
    i = page.lower().find("</head>")
    return page if i < 0 else page[:i] + SKIN + page[i:]


def config_path() -> Path:
    p = os.environ.get("FTASK_PLUGINS_FILE")
    return Path(p) if p else paths.config_dir() / "plugins.json"


class Plugins:
    def __init__(self, path: Path | None = None):
        self.path = path or config_path()
        self.items: dict[str, dict] = {}
        self.errors: list[str] = []
        self._mods: dict[str, tuple] = {}
        self._lock = threading.Lock()
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(osdep.read_text(self.path))
        except (OSError, ValueError) as e:
            self.errors.append(f"{self.path}: {e}")
            return
        for i, p in enumerate(data if isinstance(data, list) else []):
            if not isinstance(p, dict):
                continue
            mount, label, module = str(p.get("mount", "")), str(p.get("label", "")).strip(), str(p.get("module", ""))
            path = str(p.get("path", ""))
            if path:            # "~" is your home folder; a path that is not absolute starts at the folder of this file
                path = str(self.path.parent / os.path.expanduser(path))
            if not MOUNT_RE.fullmatch(mount) or not label or len(label) > 24 or not MODULE_RE.fullmatch(module):
                self.errors.append(f"plugin {i}: needs mount [a-z0-9-], a label of 1-24 characters and a module name")
                continue
            if mount == "ask":
                self.errors.append(f"plugin {i}: the mount 'ask' is the board's own Ask page; choose another")
                continue
            if path and not Path(path).is_dir():
                self.errors.append(f"plugin {mount}: path {path} is not a folder")
                continue
            self.items[mount] = {"mount": mount, "label": label, "module": module, "path": path}

    def nav_html(self) -> str:
        """The links for the views bar (hidden in streaming mode by the page's CSS)."""
        return "".join(f'<a href="/x/{p["mount"]}" class="plugin-link" id="tab-x-{p["mount"]}">{html.escape(p["label"])}</a>'
                       for p in self.items.values())

    def _source_stamp(self, mount):
        """Newest mtime and file count of the plugin's top-level package (or module) on disk."""
        p = self.items[mount]
        top = p["module"].split(".")[0]
        roots = [Path(p["path"])] if p["path"] else [Path(x) for x in sys.path if x]
        for root in roots:
            pkg, single = root / top, root / f"{top}.py"
            try:
                if pkg.is_dir():
                    files = [f.stat().st_mtime_ns for f in pkg.rglob("*.py")]
                    return (max(files, default=0), len(files))
                if single.is_file():
                    return (single.stat().st_mtime_ns, 1)
            except OSError:
                continue
        return None

    def _module(self, mount):
        with self._lock:
            stamp = self._source_stamp(mount)
            if mount in self._mods:
                mod, old = self._mods[mount]
                if stamp == old:
                    return mod
                top = self.items[mount]["module"].split(".")[0]
                for name in [n for n in sys.modules if n == top or n.startswith(top + ".")]:
                    del sys.modules[name]
                importlib.invalidate_caches()
            p = self.items[mount]
            if p["path"] and p["path"] not in sys.path:
                sys.path.insert(0, p["path"])
            mod = importlib.import_module(p["module"])
            if not callable(getattr(mod, "board_page", None)):
                raise RuntimeError(f"{p['module']} has no board_page(sub, query)")
            self._mods[mount] = (mod, stamp)
            return mod

    def page(self, mount: str, sub: str, query: dict) -> tuple[int, str]:
        if mount not in self.items:
            return 404, error_page("Not found", "No such page on this board.")
        try:
            status, body = self._module(mount).board_page(sub or "", query)
            return int(status), str(body)
        except Exception as e:  # noqa: BLE001 - a broken plugin must never take the board down or leak a traceback
            print(f"plugin {mount} failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            return 502, error_page(self.items[mount]["label"], f"This page could not be built ({type(e).__name__}). "
                                   "The board itself is fine; the error is in the server log.")


    def takes_files(self, mount: str, sub: str) -> bool:
        """Does this plugin accept a multipart post (pictures) at this sub-path? False for anything unknown or broken."""
        if mount not in self.items:
            return False
        try:
            mod = self._module(mount)
            return callable(getattr(mod, "board_post", None)) and (sub or "") in tuple(getattr(mod, "FILE_POSTS", ()) or ())
        except Exception:  # noqa: BLE001
            return False

    def file(self, mount: str, sub: str, query: dict):
        """A GET that may be a picture: None (not a file), or (status, content type, bytes, name). Never raises."""
        if mount not in self.items:
            return None
        try:
            fn = getattr(self._module(mount), "board_file", None)
            if not callable(fn):
                return None
            r = fn(sub or "", query)
            if r is None:
                return None
            status, ctype, data, name = r
            if ctype not in FILE_CTYPES or not isinstance(data, (bytes, bytearray)):
                raise ValueError("not a picture")
            return int(status), ctype, bytes(data), str(name)
        except Exception as e:  # noqa: BLE001
            print(f"plugin {mount} file failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            return 502, "text/html", error_page(self.items[mount]["label"], "This file could not be served "
                                                f"({type(e).__name__}). The board itself is fine."), ""

    def wants_refusals(self, mount: str) -> bool:
        """Does this plugin set FILE_REFUSALS? Then a picture over a limit does not refuse the whole post: the plugin gets the
        text fields, the good pictures and a list describing each refused file (board_post(sub, form, files, refused))."""
        if mount not in self.items:
            return False
        try:
            return bool(getattr(self._module(mount), "FILE_REFUSALS", False))
        except Exception:  # noqa: BLE001
            return False

    def file_limits(self, mount: str) -> tuple[int, int]:
        """(largest picture, all pictures of one post) in bytes: the plugin's FILE_LIMITS, capped, or the board's own limits."""
        std = (multipart.MAX_FILE_BYTES, multipart.MAX_TOTAL_BYTES)
        if mount not in self.items:
            return std
        try:
            one, total = getattr(self._module(mount), "FILE_LIMITS", None) or std
            return min(int(one), FILE_LIMITS_CAP[0]), min(int(total), FILE_LIMITS_CAP[1])
        except Exception:  # noqa: BLE001
            return std

    def post(self, mount: str, sub: str, form: dict, files=None, refused=None) -> tuple[int, str]:
        """A form POST to a plugin that defines board_post. Same never-take-the-board-down guarantee as page().
        `files` is None for an ordinary form (board_post(sub, form)) and a list for a sub-path in FILE_POSTS; `refused` is a
        list only for a plugin with FILE_REFUSALS (board_post(sub, form, files, refused))."""
        if mount not in self.items:
            return 404, error_page("Not found", "No such page on this board.")
        try:
            mod = self._module(mount)
            if not callable(getattr(mod, "board_post", None)):
                return 405, error_page(self.items[mount]["label"], "This page does not take form posts.")
            if files is not None and refused is not None:
                status, body = mod.board_post(sub or "", form, files, refused)
            elif files is not None:
                status, body = mod.board_post(sub or "", form, files)
            else:
                status, body = mod.board_post(sub or "", form)
            return int(status), str(body)
        except Exception as e:  # noqa: BLE001
            print(f"plugin {mount} post failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            return 502, error_page(self.items[mount]["label"], f"This action could not be completed ({type(e).__name__}). "
                                   "The board itself is fine; the error is in the server log.")


def error_page(title, text):
    return skin("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>%s</title>"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<style>body{font:17px/1.55 system-ui,sans-serif;max-width:640px;margin:48px auto;padding:0 20px;background:var(--bg);color:var(--fg)}"
            "a{color:var(--accent)}</style></head>"
            "<body><p><a href=\"/\">&larr; Board</a></p><h1>%s</h1><p>%s</p></body></html>"
            % (html.escape(title), html.escape(title), html.escape(text)))


STREAM_PAGE = error_page("Hidden while streaming", "This page lists other people's names and numbers, so it is not shown "
                         "while streaming mode is on. Switch streaming mode off on the board, then open it again.")
