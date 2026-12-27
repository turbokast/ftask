"""Shared base for the end-to-end tests: a real headless Chrome on its own debugging port, driven over the DevTools
protocol. Skipped when Chrome is not installed."""
import http.server
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path

from helpers import TempDbCase
from ftask import auth, osdep, server
import wsclient

CHROME = shutil.which("google-chrome") or shutil.which("google-chrome-stable") or shutil.which("chromium")
if os.name == "nt" and not CHROME:
    CHROME = next((p for p in (os.path.join(os.environ.get(v, ""), r"Google\Chrome\Application\chrome.exe") for v in ("ProgramFiles", "ProgramFiles(x86)")) if os.path.isfile(p)), None)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Tab:
    """One browser tab over the DevTools protocol (test helper)."""
    def __init__(self, ws_url):
        self.ws, self.n = wsclient.connect(ws_url, timeout=15), 0

    def close(self):
        try:
            self.ws.close()
        except (wsclient.WebSocketError, OSError):
            pass

    def call(self, method, **params):
        self.n += 1
        self.ws.send_text(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.n:
                break
        if "error" in m:
            raise RuntimeError(f"browser error on {method}: {m['error'].get('message')}")
        return m.get("result", {})

    def js(self, expr):
        return self.call("Runtime.evaluate", expression=expr, returnByValue=True).get("result", {}).get("value")


@unittest.skipUnless(CHROME, "Chrome is not installed")
class ChromeCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.port = free_port()
        assert self.port not in (9222, 9223)
        # Chrome's own downloads go to the temporary folder and stay there when it is stopped early: give it one inside the
        # test's folder, which is deleted with it. TMPDIR is for Linux and macOS, TEMP and TMP for Windows.
        chrome_tmp = self.tmp / "ct"
        chrome_tmp.mkdir()
        self.proc = subprocess.Popen(
            [CHROME, "--headless=new", "--no-first-run", "--disable-gpu", "--no-sandbox", f"--user-data-dir={self.tmp / 'chrome'}",
             f"--remote-debugging-port={self.port}", "--remote-debugging-address=127.0.0.1", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env=dict(os.environ, **{k: str(chrome_tmp) for k in ("TMPDIR", "TEMP", "TMP")}), **osdep.own_group())
        self.addCleanup(self.stop_chrome)
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=1).read()
                break
            except OSError:
                time.sleep(0.2)
        else:
            self.fail("headless Chrome did not start")
        self.tabs = []
        self.addCleanup(lambda: [t.close() for t in self.tabs])

    def stop_chrome(self):
        osdep.end_group(self.proc, grace=10)      # only the group this test started

    def new_tab(self, url):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/json/new?{url}", method="PUT")
        info = json.load(urllib.request.urlopen(req, timeout=10))
        tab = Tab(info["webSocketDebuggerUrl"])
        self.tabs.append(tab)
        return tab

    def ev(self, tab, expr):
        r = tab.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in r:
            self.fail("page script failed: " + json.dumps(r["exceptionDetails"])[:400])
        return r.get("result", {}).get("value")

    def settles(self, read, want, timeout=20):
        """What the page shows becomes `want` and stays so: a slow computer may need longer than any fixed pause."""
        end = time.time() + timeout
        while read() != want and time.time() < end:
            time.sleep(0.15)
        time.sleep(0.7)
        self.assertEqual(read(), want)

    def until(self, tab, expr, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            v = self.ev(tab, expr)
            if v:
                return v
            time.sleep(0.15)
        self.fail("page condition not met: " + expr[:120])


