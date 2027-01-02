"""Links without a cookie, in a real headless Chrome. Browsers send a localhost cookie to every port, so another program's page on this
computer, opened in the same browser, could replay the board's old read-only cookie and open files and the /x/ pages. Now the read-only
token lives in the board's service worker, which belongs to one address and port. Skipped without Chrome."""
import http.client
import http.server
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import helpers  # noqa: F401
from ftask import ask, auth, server
from chromecase import CHROME, ChromeCase

PASSPHRASE = "correct horse battery staple"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082")
PLUGIN = '''
def board_page(sub, query):
    return 200, ('<!doctype html><html><head><title>P</title></head><body><h1>Client secret plan</h1>'
                 '<img id="pic" src="/x/demo/pic.png?inline=1"><a id="built" href="/x/demo/built.html">built</a>'
                 '<a id="save" href="/x/demo/pic.png" download>save</a><a id="made" href="blob:x" download="x">made</a></body></html>')
def board_file(sub, query):
    if sub == "/pic.png":
        return 200, "image/png", bytes.fromhex("%s"), "pic.png"
    if sub == "/look.css":
        return 200, "text/css", b"h1{color:rgb(1, 2, 3)}", "look.css"
    if sub == "/built.html":
        return 200, "text/html", b'<!doctype html><link rel=stylesheet href="look.css"><h1>Built</h1><img id="pic" src="pic.png?inline=1">', "built.html"
''' % PNG.hex()
NO_WORKERS = "Object.defineProperty(Navigator.prototype, 'serviceWorker', {get: () => undefined});"


class Hostile(http.server.BaseHTTPRequestHandler):
    """Another local program's web page: keeps every header a browser sends it."""
    got: list = []

    def do_GET(self):
        self.got.append(dict(self.headers))
        body = b"<!doctype html><title>game</title><img src='/x/demo/pic.png'><img src='/api/files/1/view'><p>hello"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@unittest.skipUnless(CHROME, "Chrome is not installed")
class LinkWorkerTests(ChromeCase):
    def setUp(self):
        super().setUp()
        auth.PATH_OVERRIDE = Path(tempfile.mkdtemp(dir=self.tmp)) / "founder-auth.json"
        self.addCleanup(lambda: setattr(auth, "PATH_OVERRIDE", None))
        auth.store_passphrase(PASSPHRASE)
        name = "lw_demo_%d" % os.getpid()
        (self.tmp / (name + ".py")).write_text(PLUGIN)
        (self.tmp / "plugins.json").write_text(json.dumps([{"mount": "demo", "label": "Demo", "module": name, "path": str(self.tmp)}]))
        with mock.patch.dict(os.environ, {"FTASK_PLUGINS_FILE": str(self.tmp / "plugins.json")}):
            self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.bport = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.base = f"http://localhost:{self.bport}"
        self.task = self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon",
                                       "steps": [{"text": "Look", "link": self.base + "/api/version"}]}, actor="agent")["task"]
        (self.tmp / "plan.png").write_bytes(PNG)
        (self.tmp / "clip.mp4").write_bytes(b"\0\0\0\x18ftypmp42" + bytes(range(256)) * 12000)          # about 3 MB
        self.pic, self.clip = (self.store.attach_path(self.task["id"], str(self.tmp / n), by="agent")["file"] for n in ("plan.png", "clip.mp4"))
        self.downloads = self.tmp / "downloads"
        self.downloads.mkdir()

    def hostile(self):
        Hostile.got = []
        bad = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hostile)
        threading.Thread(target=bad.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (bad.shutdown(), bad.server_close()))
        return f"http://localhost:{bad.server_address[1]}"

    def enter(self, tab):
        self.until(tab, "(document.getElementById('signin') || {}).open")
        self.ev(tab, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true" % json.dumps(PASSPHRASE))

    def sign_in(self, tab, path="/"):
        tab.call("Page.enable")
        tab.call("Page.navigate", url=self.base + path)
        self.enter(tab)
        self.until(tab, "(document.body || {innerText: ''}).innerText.includes('Water the lemon tree')")

    def go(self, tab, path, ready="true"):
        self.ev(tab, "window.old = true")
        tab.call("Page.navigate", url=self.base + path)
        self.until(tab, "document.readyState === 'complete' && " + ready)

    def press(self, tab, selector):
        """A press as their own finger makes it: without a user gesture Chrome takes a link that opens a tab for a pop-up."""
        r = tab.call("Runtime.evaluate", expression="document.querySelector(%s).click(); true" % json.dumps(selector), userGesture=True, returnByValue=True)
        self.assertNotIn("exceptionDetails", r)

    def get(self, path, headers):
        c = http.client.HTTPConnection("127.0.0.1", self.bport, timeout=10)
        c.request("GET", path, headers={**headers, "Host": f"localhost:{self.bport}"})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, raw

    PIC = "(document.getElementById('pic') || {}).naturalWidth === 1"
    TOLD = "(document.body || {innerText: ''}).innerText.includes('did not let the board open the link')"

    def test_what_another_local_server_receives_opens_nothing(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/demo", "(document.body || {innerText: ''}).innerText.includes('Client secret plan')")
        tab.call("Page.navigate", url=self.hostile() + "/x/demo")
        self.until(tab, "document.title === 'game' && document.readyState === 'complete'")
        self.assertGreaterEqual(len(Hostile.got), 3)
        for h in Hostile.got:
            for p in ("/x/demo", "/x/ask", "/x/demo/pic.png", f"/api/files/{self.pic['id']}/download", f"/api/files/{self.pic['id']}/view",
                      f"/api/tasks/{self.task['id']}/go/0"):
                with self.subTest(path=p):
                    status, raw = self.get(p, h)
                    self.assertEqual(status, 401)
                    self.assertNotIn(b"Client secret plan", raw)

    def test_files_pictures_and_pages_open_after_one_sign_in(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/#task=lemon", "[...document.querySelectorAll('.fimg img')].some(i => i.naturalWidth === 1)")      # a picture in the card
        # the Download buttons, pressed: each opens a tab that closes by itself (a `download` attribute would send them past the worker)
        tab.call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(self.downloads))
        for f in (self.pic, self.clip):
            self.press(tab, "a[href='/api/files/%d/download']" % f["id"])
            helpers.eventually(lambda f=f: (self.downloads / f["name"]).is_file()
                               and (self.downloads / f["name"]).read_bytes() == (self.tmp / f["name"]).read_bytes())
        # a part of a video, as a player asks for it
        got = self.ev(tab, "fetch('/api/files/%d/view', {headers: {Range: 'bytes=100-199'}}).then(async r => [r.status, (await r.arrayBuffer()).byteLength])" % self.clip["id"])
        self.assertEqual(got, [206, 100])
        # a plugin page, its picture, and a built page with its own style sheet
        self.go(tab, "/x/demo", self.PIC)
        self.ev(tab, "document.getElementById('built').click(); true")
        self.until(tab, "location.pathname === '/x/demo/built.html' && " + self.PIC + " && getComputedStyle(document.querySelector('h1')).color === 'rgb(1, 2, 3)'")
        self.go(tab, f"/api/tasks/{self.task['id']}/go/0", "location.pathname === '/api/version'")            # a step's link, a redirect
        self.assertNotIn("ftask_session", json.dumps(tab.call("Network.getCookies", urls=[self.base + "/"])))

    def test_a_plugins_own_download_link_still_downloads(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/demo", self.PIC)
        tab.call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(self.downloads))
        self.press(tab, "#save")
        got = self.downloads / "pic.png"
        helpers.eventually(lambda: got.is_file() and got.read_bytes() == PNG)
        self.assertEqual(self.ev(tab, "location.pathname"), "/x/demo")
        self.assertTrue(self.ev(tab, "document.getElementById('made').hasAttribute('download')"))      # not a link to the board: left alone

    def test_a_slow_board_is_not_called_a_fault_of_the_browser(self):
        """The wait is cut from 6 seconds to 0.6 in the page, and the board answers /api/session after 2."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Page.addScriptToEvaluateOnNewDocument", source="const later = window.setTimeout; window.setTimeout = (f, ms, ...a) => later(f, ms === 6000 ? 600 : ms, ...a);")
        slow, plain = [True], server.Handler.do_GET

        def do_get(h):
            if slow[0] and h.path == "/api/session":
                time.sleep(2)
            return plain(h)
        with mock.patch.object(server.Handler, "do_GET", do_get):
            self.go(tab, "/x/demo?a=1#b", "(document.body || {innerText: ''}).innerText.includes('Client secret plan')")
            self.ev(tab, "window.old = true")
            tab.call("Page.reload", ignoreCache=True)                 # past the worker: the gate
            self.until(tab, "!window.old && (document.body || {innerText: ''}).innerText.includes('The board is slow to answer')")
            self.assertFalse(self.ev(tab, self.TOLD))
            self.assertEqual(self.ev(tab, "document.title"), "This link did not open yet")
            slow[0] = False
            self.press(tab, "#go")                                    # Try again
            self.until(tab, "(document.body || {innerText: ''}).innerText.includes('Client secret plan')")
            self.assertEqual(self.ev(tab, "location.pathname + location.search + location.hash"), "/x/demo?a=1#b")
            slow[0] = True                                            # the way back after a sign-in: the link is kept for a reload
            self.go(tab, "/?next=%2Fx%2Fdemo", "document.getElementById('toast').textContent.includes('slow to answer')")
            slow[0] = False
            self.ev(tab, "window.old = true")
            tab.call("Page.reload")
            self.until(tab, "!window.old && location.pathname === '/x/demo' && (document.body || {innerText: ''}).innerText.includes('Client secret plan')")

    def test_a_worker_that_hangs_is_not_called_a_slow_board(self):
        """The board answers at once, but the browser's link worker never does: trying again later would not help."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Page.addScriptToEvaluateOnNewDocument", source="ServiceWorker.prototype.postMessage = () => {};")       # the page's own 6 s: with less, a busy computer is a slow board
        self.ev(tab, "window.old = true")
        self.go(tab, "/?next=%2Fx%2Fdemo", "!window.old && document.getElementById('toast') && document.getElementById('toast').textContent.includes('did not open')")
        self.assertNotIn("slow to answer", self.ev(tab, "document.getElementById('toast').textContent"))
        self.go(tab, "/x/demo", "!document.getElementById('toast') && (document.body || {innerText: ''}).innerText.includes('Client secret plan')")
        self.ev(tab, "window.old = true")
        tab.call("Page.reload", ignoreCache=True)                     # past the worker: the gate
        self.until(tab, "!window.old && " + self.TOLD)
        self.assertNotIn("slow to answer", self.ev(tab, "document.body.innerText"))
        self.assertEqual(self.ev(tab, "document.title"), "This link did not open")

    def test_a_slow_worker_script_is_a_slow_board_too(self):
        """On a first visit the worker's own script comes from the board: when that is late, it is not the browser's fault."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/demo", "(document.body || {innerText: ''}).innerText.includes('Client secret plan')")
        self.ev(tab, "navigator.serviceWorker.getRegistrations().then(l => Promise.all(l.map(r => r.unregister()))).then(() => true)")
        tab.call("Page.addScriptToEvaluateOnNewDocument", source="const later = window.setTimeout; window.setTimeout = (f, ms, ...a) => later(f, ms === 6000 ? 1500 : ms, ...a);")
        plain = server.Handler.do_GET

        def do_get(h):
            if h.path == "/sw.js":
                time.sleep(4)
            return plain(h)
        with mock.patch.object(server.Handler, "do_GET", do_get):
            self.ev(tab, "window.old = true")
            tab.call("Page.reload", ignoreCache=True)
            self.until(tab, "!window.old && document.title === 'Opening\u2026'")
            self.until(tab, "!window.old && document.title.startsWith('This link did not open')")
            self.assertIn("slow to answer", self.ev(tab, "document.body.innerText"))

    def test_a_new_tab_and_a_hard_reload_open_the_page(self):
        self.sign_in(self.new_tab("about:blank"))
        tab = self.new_tab(self.base + "/x/demo")                     # typed in or bookmarked
        self.until(tab, self.PIC + " && (document.body || {innerText: ''}).innerText.includes('Client secret plan')")
        tab.call("Page.enable")
        for _ in range(2):                                            # past the worker, twice in a row: the gate brings it back each time
            self.ev(tab, "window.old = true")
            tab.call("Page.reload", ignoreCache=True)
            self.until(tab, "!window.old && document.readyState === 'complete' && " + self.PIC)
            time.sleep(0.2)

    def test_the_update_from_the_cookie_signs_nobody_out(self):
        """A browser signed in by 0.7: a session, its cookie, and no worker yet."""
        token = self.srv.app.sessions.create()
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Network.setCookie", name="ftask_session", value="a" * 64, domain="localhost", path="/", httpOnly=True)
        self.go(tab, "/api/version")
        self.ev(tab, "localStorage.setItem('ftask_session', %s); true" % json.dumps(token))
        self.go(tab, "/x/demo", self.PIC + " && (document.body || {innerText: ''}).innerText.includes('Client secret plan')")       # a page left open, reloaded
        self.assertNotIn("ftask_session", json.dumps(tab.call("Network.getCookies", urls=[self.base + "/"])))

    def test_an_open_ask_page_whose_worker_lost_the_token_puts_it_right_by_itself(self):
        t = ask.create(self.store, "Has the parcel come?", "")
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/ask/" + t["id"], "!!document.querySelector('textarea[name=text]')")
        self.ev(tab, "document.querySelector('textarea[name=text]').value = 'half typed'; navigator.serviceWorker.controller.postMessage({link: 'dead'}); true")
        self.store.add_reply(t["id"], "It came this morning.", actor="work/agent")
        self.until(tab, "(document.body || {innerText: ''}).innerText.includes('It came this morning.') && document.getElementById('gone').hidden")
        self.assertEqual(self.ev(tab, "document.querySelector('textarea[name=text]').value"), "half typed")

    def test_after_a_sign_in_they_are_at_the_very_address(self):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        at = "/x/demo/two?show=all&n=200&q=a%26b%20c#edit"
        tab.call("Page.navigate", url=self.base + at)
        self.enter(tab)
        self.until(tab, "document.readyState === 'complete' && (document.body || {innerText: ''}).innerText.includes('Client secret plan')")
        self.assertEqual(self.ev(tab, "location.pathname + location.search + location.hash"), at)

    def test_a_file_link_goes_on_after_the_sign_in(self):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Browser.setDownloadBehavior", behavior="allow", downloadPath=str(self.downloads))
        tab.call("Page.navigate", url=self.base + "/api/files/%d/download" % self.clip["id"])
        self.enter(tab)
        got = self.downloads / self.clip["name"]
        helpers.eventually(lambda: got.is_file() and got.stat().st_size == self.clip["size"])
        self.until(tab, "(document.body || {innerText: ''}).innerText.includes('Water the lemon tree')")               # a download leaves this page standing: the board

    def test_a_browser_without_service_workers_is_told_and_never_goes_round(self):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Page.addScriptToEvaluateOnNewDocument", source=NO_WORKERS)
        self.sign_in(tab)                                             # the board itself still works
        self.go(tab, "/x/demo", self.TOLD)
        self.go(tab, "/?next=%2Fx%2Fdemo", "document.getElementById('toast').textContent.includes('did not open') && (document.body || {innerText: ''}).innerText.includes('Water the lemon tree')")
        # a board that opens on the Ask page stays on the tasks here
        with mock.patch("ftask.routing.defaults", lambda s, real=server.routing.defaults: {**real(s), "open_on": "ask"}):
            self.go(tab, "/", "(document.body || {innerText: ''}).innerText.includes('Water the lemon tree')")
            time.sleep(0.5)
            self.assertEqual(self.ev(tab, "location.pathname"), "/")

    def test_a_worker_that_does_not_help_never_sends_them_round(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        loads = []
        gate, read = server.Handler._gate_page, server.Handler._read_ok
        with mock.patch.object(server.Handler, "_read_ok", lambda h: h.path != "/x/demo" and read(h)), \
                mock.patch.object(server.Handler, "_gate_page", lambda h: loads.append(1) or gate(h)):
            self.go(tab, "/x/demo", self.TOLD)
            time.sleep(1)
        self.assertEqual(len(loads), 5)

    def test_a_form_made_by_another_local_server_is_not_sent_on_as_ours(self):
        """The worker leaves posts alone: re-sent by it, another site's form would carry the board's own Origin."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        seen = []
        plain = server.Handler._plugin_post
        with mock.patch.object(server.Handler, "_plugin_post", lambda h, mount, sub: seen.append(sub) or plain(h, mount, sub)):
            tab.call("Page.navigate", url=self.hostile() + "/")
            self.until(tab, "document.title === 'game' && document.readyState === 'complete'")
            self.ev(tab, "const f = document.createElement('form'); f.method = 'post'; f.action = '%s/x/ask/send'; f.innerHTML = '<input name=text value=forged>'; "
                         "document.body.append(f); f.submit(); true" % self.base)
            self.until(tab, "(document.body || {innerText: ''}).innerText.includes('cross-origin request refused')")
        self.assertEqual(seen, [])                                    # refused by its Origin, before anything looked at the form
        self.assertEqual(self.store.asks(ask.key_prefix()), [])

    def test_a_missing_file_never_replaces_the_board_and_what_they_typed(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/#task=lemon", '!!document.querySelector("a[href$=\'/download\']")')
        self.ev(tab, "window.typed = 'kept'")
        Path(self.pic["path"]).unlink()
        self.press(tab, "a[href='/api/files/%d/download']" % self.pic["id"])
        helpers.eventually(lambda: any(i["url"].endswith("/download") for i in json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list", timeout=5))))
        self.assertEqual(self.ev(tab, "[location.pathname, window.typed]"), ["/", "kept"])

    def test_a_step_link_to_another_server_takes_no_token_along(self):
        t = self.store.upsert({"project": "P", "title": "Out", "key": "out", "steps": [{"text": "x", "link": self.hostile() + "/out"}]}, actor="agent")["task"]
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Page.navigate", url=self.base + f"/api/tasks/{t['id']}/go/0")
        self.until(tab, "document.title === 'game' && document.readyState === 'complete'")
        self.assertTrue(Hostile.got)
        for h in Hostile.got:
            self.assertFalse({"x-ftask-link", "x-ftask-session", "cookie"} & {k.lower() for k in h})

    def test_the_way_back_goes_only_to_this_boards_own_pages(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        for n in ("//example.com/x/demo", "/\\example.com/x/demo", "https://example.com/x/demo", "javascript:alert(1)//x/demo", "/api/version?/x/demo",
                  "/\t/example.com/x/demo", "x/demo", "http://["):
            with self.subTest(n):
                self.go(tab, "/?next=" + quote(n, safe=""), "!window.old && (document.body || {innerText: ''}).innerText.includes('Water the lemon tree')")
                time.sleep(0.3)
                self.assertEqual(self.ev(tab, "location.origin + location.pathname"), self.base + "/")


if __name__ == "__main__":
    unittest.main()
