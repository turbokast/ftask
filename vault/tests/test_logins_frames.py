"""The frame path of `ftask-vault fill` / `code --fill` where the sign-in form is a
frame from idmsa.apple.com inside appstoreconnect.apple.com. A small fake browser answers the debugging-protocol calls
the tool makes (no real browser, no network, nothing on 9222/9223); every test uses a temporary store."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401  (puts the repo on sys.path)
from ftask_vault import logins as lg

PW = "Pw-Frame-Marker-71c2!"
TOTP_KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
PORT = 59321  # never used: the browser below is fake
ASC = "https://appstoreconnect.apple.com/login"
IDMSA = "https://idmsa.apple.com/appleauth/auth/signin?widgetKey=abc"
ASC_ORIGIN = "https://appstoreconnect.apple.com"
LOGIN_FIELDS = {"user": "text", "pass": "password"}


class Doc:
    """One document: the top page of a tab, or one frame. `ancestors` is what the document itself reports
    (location.ancestorOrigins): nearest first, top last; [] for a top page, None when the browser does not say."""

    def __init__(self, url, fields=(), top=False, ancestors=None):
        self.url = url
        self.fields = {k: {"type": t, "value": ""} for k, t in dict(fields).items()}
        self.top = top
        self.ancestors = [] if top else ancestors
        self.navigate_on_pick = None  # an address the document moves to right after a field in it is chosen
        self.navigate_after_href = None  # an address the top page moves to right after the tool checked where it is
        self.claims_top = None  # what the document says about being the top page, when it is not the truth

    def values(self):
        return {k: f["value"] for k, f in self.fields.items()}


class Node:
    """A frame in one browser process: its document and the same-process frames inside it."""

    def __init__(self, fid, doc, children=()):
        self.id, self.doc, self.children = fid, doc, list(children)

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()


class FakeBrowser:
    def __init__(self):
        self.targets = {}  # id -> dict(type, root Node, parent)
        self.objects = {}  # object id -> (target id, Doc, field kind)
        self.contexts = {}  # execution context id -> (target id, Node)
        self.calls = []  # (target id, method, params)
        self.sockets = []
        self.hide_parent = set()  # target ids listed without parentId
        self.hide_ws = set()  # target ids listed without webSocketDebuggerUrl
        self.list_url = {}  # target id -> the address /json/list shows (when it differs from the document's)
        self.navigate_on_connect = {}  # target id -> the address its document moves to when the tool connects to it
        self.main_world_picks = []  # target ids where a box was looked for with the page's own scripts in the way
        self.world_reply = None  # when set: what Page.createIsolatedWorld answers instead of a context (a browser that gives none)

    # building the scene
    def tab(self, tid, url, fields=(), frames=()):
        self.targets[tid] = {"type": "page", "root": Node(tid, Doc(url, fields, top=True), frames), "parent": None}
        return self.targets[tid]["root"].doc

    def oopif(self, tid, parent, url, fields=(), ancestors=None):
        doc = Doc(url, fields, ancestors=ancestors)
        self.targets[tid] = {"type": "iframe", "root": Node(tid, doc), "parent": parent}
        return doc

    # /json/list
    def list(self):
        out = []
        for tid, t in self.targets.items():
            e = {"id": tid, "type": t["type"], "url": self.list_url.get(tid, t["root"].doc.url), "title": ""}
            if tid not in self.hide_ws:
                e["webSocketDebuggerUrl"] = f"ws://127.0.0.1:{PORT}/devtools/page/{tid}"
            if t["parent"] and tid not in self.hide_parent:
                e["parentId"] = t["parent"]
            out.append(e)
        return out

    def connect(self, ws_url, timeout=None):
        tid = ws_url.rsplit("/", 1)[1]
        assert tid in self.targets, ws_url
        if tid in self.navigate_on_connect:
            self.targets[tid]["root"].doc.url = self.navigate_on_connect[tid]
        ws = FakeWS(self, tid)
        self.sockets.append(ws)
        return ws

    def methods(self, tid=None):
        return [m for t, m, _ in self.calls if tid is None or t == tid]

    # the protocol
    def handle(self, tid, method, params):
        self.calls.append((tid, method, params))
        t = self.targets[tid]
        if method == "Runtime.evaluate":
            expr = params["expression"]
            if expr == "location.href":
                url = t["root"].doc.url
                if t["root"].doc.navigate_after_href:
                    t["root"].doc.url = t["root"].doc.navigate_after_href
                return {"result": {"result": {"type": "string", "value": url}}}
            assert expr.startswith(lg.Tab._PICK_JS), expr[:80]
            sel, mode = json.loads("[" + expr[len(lg.Tab._PICK_JS) + 1:-1] + "]")
            if "contextId" in params:
                ctx_tid, node = self.contexts.get(params["contextId"], (None, None))
                if ctx_tid != tid:
                    return {"error": {"code": -32000, "message": "Cannot find context with specified id"}}
            else:
                self.main_world_picks.append(tid)
                node = t["root"]
            if sel == lg.USER_SEL:  # text boxes in page order; the "user" mode skips search boxes (as the script does)
                kinds = [k for k in node.doc.fields if k == "user" or (k == "search" and mode != "user")]
            else:
                kinds = [k for k in [{lg.PASS_SEL: "pass", lg.CODE_SEL: "code"}.get(sel, sel.lstrip("#"))] if k in node.doc.fields]
            if not kinds:
                return {"result": {"result": {"type": "object", "subtype": "null", "value": None}}}
            kind = kinds[0]
            oid = f"obj-{len(self.objects) + 1}"
            self.objects[oid] = (tid, node.doc, kind)
            if node.doc.navigate_on_pick:
                node.doc.url = node.doc.navigate_on_pick
            return {"result": {"result": {"type": "object", "subtype": "node", "objectId": oid}}}
        if method == "Runtime.callFunctionOn":
            o_tid, doc, kind = self.objects[params["objectId"]]
            assert o_tid == tid, "an object id used on another target's connection"
            args = [a.get("value") for a in params.get("arguments", [])]
            if params["functionDeclaration"] == lg.Tab._INFO_JS:
                return {"result": {"result": {"type": "object", "value": {
                    "href": doc.url, "top": doc.top if doc.claims_top is None else doc.claims_top, "connected": True, "tag": "INPUT",
                    "type": doc.fields[kind]["type"], "ancestors": doc.ancestors}}}}
            assert params["functionDeclaration"] == lg.Tab._SET_JS
            in_frame = bool(args[1]) if len(args) > 1 else False
            if in_frame == doc.top:  # the script's own check: the element must still be where it was found
                return {"result": {"result": {"type": "string", "value": "gone"}}}
            doc.fields[kind]["value"] = args[0]
            return {"result": {"result": {"type": "string", "value": "ok"}}}
        if method == "Page.getFrameTree":
            def tree(n):
                d = {"frame": {"id": n.id, "url": n.doc.url}}
                if n.children:
                    d["childFrames"] = [tree(c) for c in n.children]
                return d
            return {"result": {"frameTree": tree(t["root"])}}
        if method == "Page.createIsolatedWorld":
            if self.world_reply is not None:
                return self.world_reply
            for n in t["root"].walk():
                if n.id == params["frameId"]:
                    ctx = 100 + len(self.contexts)
                    self.contexts[ctx] = (tid, n)
                    return {"result": {"executionContextId": ctx}}
            return {"error": {"code": -32000, "message": "No frame for given id found"}}
        if method == "Input.dispatchKeyEvent":
            return {"result": {}}
        return {"error": {"code": -32601, "message": f"'{method}' wasn't found"}}


class FakeWS:
    def __init__(self, browser, tid):
        self.b, self.tid, self.queue, self.closed = browser, tid, [], False

    def send_text(self, text):
        assert not self.closed
        m = json.loads(text)
        r = self.b.handle(self.tid, m["method"], m.get("params", {}))
        self.queue.append(json.dumps(dict(r, id=m["id"])))

    def recv(self):
        return self.queue.pop(0)

    def close(self):
        self.closed = True


class FrameCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        d = Path(self._tmp.name) / "logins"
        d.mkdir(mode=0o700)
        saved = os.environ.get(lg.ENV_DIR)
        os.environ[lg.ENV_DIR] = str(d)
        self.addCleanup(lambda: os.environ.pop(lg.ENV_DIR, None) if saved is None else os.environ.__setitem__(lg.ENV_DIR, saved))
        lg.save("apple", url=ASC, username="human@example.com", password=PW, hosts="idmsa.apple.com")
        self.b = FakeBrowser()

    def run_it(self, fn, *args, **kw):
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(lg, "_tabs", lambda port: self.b.list()), \
                mock.patch("ftask_vault.wsclient.connect", self.b.connect):
            fn(*args, **kw)
        return out.getvalue()

    def fill(self, name="apple", **kw):
        return self.run_it(lg.fill, name, PORT, **kw)

    def refused(self, name="apple", **kw):
        with self.assertRaises(lg.LoginError) as cm:
            self.fill(name, **kw)
        self.assertNotIn(PW, str(cm.exception))
        return str(cm.exception)

    def apple_frame(self, fields=LOGIN_FIELDS, ancestors=(ASC_ORIGIN,), url=IDMSA):
        return Node("FRAME1", Doc(url, fields, ancestors=list(ancestors) if ancestors is not None else None))

    def worlds(self):
        """The frames a private script world was made in, in order."""
        return [p["frameId"] for _, m, p in self.b.calls if m == "Page.createIsolatedWorld"]

    def nothing_typed(self):
        for t in self.b.targets.values():
            for n in t["root"].walk():
                self.assertEqual(set(n.doc.values().values()) - {""}, set(), n.doc.url)
        self.assertEqual([p for _, _, p in self.b.calls if p.get("functionDeclaration") == lg.Tab._SET_JS], [])


class FrameOkTests(unittest.TestCase):
    def test_frame_host_must_be_exactly_the_stored_host_or_an_extra_host(self):
        ok = [(IDMSA, ASC, ["idmsa.apple.com"]), ("https://IDMSA.apple.com/x", ASC, ["idmsa.apple.com"]),
              ("https://appstoreconnect.apple.com/frame", ASC, []), ("https://www.example.com/f", "https://example.com/", []),
              ("http://127.0.0.1:5/f", "http://localhost:4/", ["127.0.0.1"])]
        for frame, rec, extras in ok:
            self.assertTrue(lg.frame_ok(frame, rec, extras), (frame, rec, extras))
        bad = [(IDMSA, ASC, []),                                                # not listed: never typed into
               ("https://appleid.apple.com/", ASC, ["idmsa.apple.com"]),        # a sibling on apple.com is not enough
               ("https://sub.appstoreconnect.apple.com/", ASC, []),             # a page there would pass, a frame does not
               ("https://evil-idmsa.apple.com/", ASC, ["idmsa.apple.com"]),
               ("https://idmsa.apple.com.evil.net/", ASC, ["idmsa.apple.com"]),
               ("http://idmsa.apple.com/", ASC, ["idmsa.apple.com"]),           # https only (http for loopback)
               ("about:srcdoc", ASC, []), ("about:blank", ASC, []), ("", ASC, []), ("data:text/html,x", ASC, []),
               ("javascript:alert(1)", ASC, []), ("https://[::1", ASC, [])]
        for frame, rec, extras in bad:
            self.assertFalse(lg.frame_ok(frame, rec, extras), (frame, rec, extras))
        self.assertTrue(lg.page_ok("https://sub.appstoreconnect.apple.com/", ASC))  # the page rule is unchanged


class SameProcessFrameTests(FrameCase):
    def test_frame_on_an_extra_host_gets_the_username_and_password(self):
        top = self.b.tab("TAB1", ASC, frames=[self.apple_frame()])
        frame = self.b.targets["TAB1"]["root"].children[0].doc
        out = self.fill()
        self.assertEqual(frame.values(), {"user": "human@example.com", "pass": PW})
        self.assertEqual(top.values(), {})
        self.assertIn("typed the username (in the frame on idmsa.apple.com)", out)
        self.assertIn("typed the password (in the frame on idmsa.apple.com)", out)
        self.assertNotIn(PW, out)
        worlds = [p for _, m, p in self.b.calls if m == "Page.createIsolatedWorld"]
        self.assertTrue(all(p.keys() == {"frameId", "worldName"} and p["worldName"] == "ftask-vault" for p in worlds), worlds)
        self.assertEqual(self.worlds(), ["TAB1", "FRAME1", "TAB1", "FRAME1"])  # the page first, then the frame (no universal access)
        self.assertEqual(self.b.main_world_picks, [])
        sets = [p for _, m, p in self.b.calls if p.get("functionDeclaration") == lg.Tab._SET_JS]
        self.assertEqual([a[1]["value"] for a in (p["arguments"] for p in sets)], [True, True])  # set as "in a frame"
        self.assertTrue(all(ws.closed for ws in self.b.sockets))

    def test_no_private_world_means_nothing_is_typed_anywhere(self):
        # a browser that gives no isolated world must never lead to the page's own world.
        for reply in ({"result": {}}, {"result": {"executionContextId": None}}, {"error": {"code": -32000, "message": "no"}}):
            with self.subTest(reply=reply):
                self.b = FakeBrowser()
                self.b.world_reply = reply
                self.b.tab("TAB1", ASC, LOGIN_FIELDS, frames=[self.apple_frame()])
                self.refused()
                self.nothing_typed()
                self.assertEqual(self.b.main_world_picks, [])

    def test_the_page_itself_still_comes_first(self):
        top = self.b.tab("TAB1", ASC, LOGIN_FIELDS, frames=[self.apple_frame()])
        out = self.fill()
        self.assertEqual(top.values(), {"user": "human@example.com", "pass": PW})
        self.assertEqual(self.b.targets["TAB1"]["root"].children[0].doc.values(), {"user": "", "pass": ""})
        self.assertEqual(self.worlds(), ["TAB1", "TAB1"])  # the frame is not looked into
        self.assertEqual(self.b.main_world_picks, [])  # the page's own scripts are not in the way either
        self.assertNotIn("in the frame", out)
        sets = [p for _, m, p in self.b.calls if p.get("functionDeclaration") == lg.Tab._SET_JS]
        self.assertEqual([p["arguments"][1]["value"] for p in sets], [False, False])  # set as "in the top document"

    def test_frame_on_a_host_the_human_did_not_list_gets_nothing(self):
        lg.save("plain", url=ASC, username="human@example.com", password=PW)  # no other host names
        self.b.tab("TAB1", ASC, frames=[self.apple_frame()])
        msg = self.refused("plain")
        self.assertIn("Other host names", msg)
        self.assertIn("(none stored)", msg)
        self.nothing_typed()
        self.assertNotIn("FRAME1", self.worlds())

    def test_frame_from_another_site_or_a_sibling_host_gets_nothing(self):
        for url in ("https://evil.example/signin", "https://appleid.apple.com/signin", "https://x.appstoreconnect.apple.com/f",
                    "http://idmsa.apple.com/appleauth/auth/signin", "about:srcdoc"):
            self.b = FakeBrowser()
            self.b.tab("TAB1", ASC, frames=[self.apple_frame(url=url)])
            self.refused()
            self.nothing_typed()
            self.assertNotIn("FRAME1", self.worlds())  # not even looked into

    def test_frame_inside_a_frame_from_another_site_is_not_looked_into(self):
        evil = Node("EVIL", Doc("https://evil.example/ad", ancestors=[ASC_ORIGIN]), [self.apple_frame()])
        self.b.tab("TAB1", ASC, frames=[evil])
        self.refused()
        self.nothing_typed()
        self.assertEqual(self.worlds(), ["TAB1", "TAB1"])

    def test_frames_are_not_looked_into_once_the_top_page_left_the_site(self):
        top = self.b.tab("TAB1", ASC, frames=[self.apple_frame()])
        top.navigate_after_href = "https://evil.example/"
        self.assertIn("the tab is now on evil.example", self.refused())
        self.nothing_typed()
        self.assertEqual(self.worlds(), [])  # nothing read in the page that took its place

    def test_pages_around_the_frame_are_checked_on_the_frame_itself(self):
        for ancestors in (["https://evil.example", ASC_ORIGIN], ["null"], [], None, ["https://evil.example"]):
            self.b = FakeBrowser()
            self.b.tab("TAB1", ASC, frames=[self.apple_frame(ancestors=ancestors)])
            msg = self.refused()
            self.assertIn("inside a page that is not on appstoreconnect.apple.com", msg)
            self.nothing_typed()

    def test_frame_that_moves_to_another_host_after_the_choice_is_refused(self):
        node = self.apple_frame()
        node.doc.navigate_on_pick = "https://evil.example/"
        self.b.tab("TAB1", ASC, frames=[node])
        self.assertIn("the frame is now on evil.example", self.refused())
        self.nothing_typed()

    def test_frame_that_moves_to_a_subdomain_of_the_stored_site_is_refused_too(self):
        node = self.apple_frame()
        node.doc.navigate_on_pick = "https://x.appstoreconnect.apple.com/f"  # fine for a page, not for a frame
        self.b.tab("TAB1", ASC, frames=[node])
        self.assertIn("the frame is now on x.appstoreconnect.apple.com", self.refused())
        self.nothing_typed()

    def test_frame_box_whose_document_says_it_is_the_top_page_is_refused(self):
        node = self.apple_frame()
        node.doc.claims_top = True
        self.b.tab("TAB1", ASC, frames=[node])
        self.assertIn("no longer in the frame", self.refused())
        self.nothing_typed()

    def test_search_box_in_the_frame_is_skipped_for_the_username(self):
        self.b.tab("TAB1", ASC, frames=[self.apple_frame(fields={"search": "text", "user": "text", "pass": "password"})])
        self.fill()
        self.assertEqual(self.b.targets["TAB1"]["root"].children[0].doc.values(),
                         {"search": "", "user": "human@example.com", "pass": PW})

    def test_password_only_into_a_password_box_in_a_frame_too(self):
        self.b.tab("TAB1", ASC, frames=[self.apple_frame()])
        self.assertIn("password box", self.refused(only="pass", pass_selector="#user"))
        self.nothing_typed()

    def test_boxes_in_two_frames_are_not_guessed_between(self):
        second = Node("FRAME2", Doc(IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN]))
        self.b.tab("TAB1", ASC, frames=[self.apple_frame(), second])
        self.assertIn("2 frames on the page (idmsa.apple.com, idmsa.apple.com)", self.refused())
        self.nothing_typed()

    def test_too_many_frames_are_refused_not_cut_short(self):
        frames = [Node(f"F{i}", Doc(IDMSA, {} if i < lg.MAX_FRAMES else LOGIN_FIELDS, ancestors=[ASC_ORIGIN]))
                  for i in range(lg.MAX_FRAMES + 1)]  # the only form is in the frame past the limit
        self.b.tab("TAB1", ASC, frames=frames)
        self.assertIn(f"more than {lg.MAX_FRAMES} frames", self.refused())
        self.nothing_typed()

    def test_top_page_off_the_site_is_refused_whatever_its_frame_is(self):
        self.b.tab("TAB1", "https://evil.example/login", frames=[self.apple_frame(ancestors=["https://evil.example"])])
        self.assertIn("no open https tab on appstoreconnect.apple.com", self.refused())
        self.nothing_typed()

    def test_two_tabs_still_need_tab_and_only_that_tabs_frame_is_used(self):
        self.b.tab("AAA111", ASC, frames=[self.apple_frame()])
        self.b.tab("BBB222", ASC, frames=[Node("FRAME2", Doc(IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN]))])
        self.assertIn("--tab", self.refused())
        self.nothing_typed()
        self.fill(tab_id="bbb")
        self.assertEqual(self.b.targets["BBB222"]["root"].children[0].doc.values()["pass"], PW)
        self.assertEqual(self.b.targets["AAA111"]["root"].children[0].doc.values(), {"user": "", "pass": ""})

    def test_code_fill_goes_into_the_frame(self):
        lg.save("apple2fa", url=ASC, username="human@example.com", password=PW, totp_key=TOTP_KEY, hosts="idmsa.apple.com")
        self.b.tab("TAB1", ASC, frames=[self.apple_frame(fields={"code": "text"})])
        out = self.run_it(lg.code, "apple2fa", True, PORT)
        got = self.b.targets["TAB1"]["root"].children[0].doc.values()["code"]
        self.assertRegex(got, r"^\d{6}$")
        self.assertIn("typed the 2FA code (in the frame on idmsa.apple.com)", out)


class OutOfProcessFrameTests(FrameCase):
    def test_frame_of_this_tab_in_its_own_process_gets_them(self):
        self.b.tab("TAB1", ASC)
        frame = self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        out = self.fill()
        self.assertEqual(frame.values(), {"user": "human@example.com", "pass": PW})
        self.assertIn("typed the password (in the frame on idmsa.apple.com)", out)
        self.assertTrue(all(ws.closed for ws in self.b.sockets))
        self.assertIn("Runtime.callFunctionOn", self.b.methods("OOP1"))  # set over the frame's own connection

    def test_frame_with_its_address_left_out_of_the_list_still_works(self):
        self.b.tab("TAB1", ASC)
        frame = self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        self.b.hide_ws.add("OOP1")
        self.fill()
        self.assertEqual(frame.values()["pass"], PW)

    def test_frame_in_another_tab_or_of_unknown_parent_is_never_used(self):
        self.b.tab("TAB1", ASC)
        self.b.tab("OTHER", "https://evil.example/")
        self.b.oopif("OOP1", "OTHER", IDMSA, LOGIN_FIELDS, ancestors=["https://evil.example"])
        self.b.oopif("OOP2", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        self.b.hide_parent.add("OOP2")  # the browser does not say whose frame it is
        self.refused()
        self.nothing_typed()
        self.assertEqual(self.b.methods("OOP1") + self.b.methods("OOP2"), [])  # not even connected to

    def test_frame_below_a_frame_from_another_site_is_never_used(self):
        self.b.tab("TAB1", ASC)
        self.b.oopif("MID", "TAB1", "https://evil.example/ad", ancestors=[ASC_ORIGIN])
        self.b.oopif("OOP1", "MID", IDMSA, LOGIN_FIELDS, ancestors=["https://evil.example", ASC_ORIGIN])
        self.refused()
        self.nothing_typed()
        self.assertEqual(self.b.methods("OOP1"), [])  # not even connected to

    def test_frame_on_a_subdomain_of_the_stored_site_is_never_used(self):
        self.b.tab("TAB1", ASC)
        self.b.oopif("OOPX", "TAB1", "https://x.appstoreconnect.apple.com/f", LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        self.refused()
        self.nothing_typed()
        self.assertEqual(self.b.methods("OOPX"), [])

    def test_frame_that_moved_after_the_listing_is_checked_on_its_own_connection_and_not_read(self):
        for moved in ("https://evil.example/", "https://x.appstoreconnect.apple.com/f"):
            self.b = FakeBrowser()
            self.b.tab("TAB1", ASC)
            self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
            self.b.navigate_on_connect["OOP1"] = moved
            self.refused()
            self.nothing_typed()
            self.assertEqual(self.b.methods("OOP1"), ["Page.getFrameTree"], moved)  # nothing run in the new page

    def test_frames_are_read_in_a_private_world_on_their_own_connection(self):
        self.b.tab("TAB1", ASC)
        self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        self.fill()
        self.assertEqual(self.b.main_world_picks, [])
        self.assertEqual(self.worlds(), ["TAB1", "OOP1", "TAB1", "OOP1"])
        picks = [p for t, m, p in self.b.calls if t == "OOP1" and m == "Runtime.evaluate"]
        self.assertTrue(picks and all("contextId" in p for p in picks))

    def test_tab_that_left_the_site_in_the_listing_has_no_frames(self):
        self.b.tab("TAB1", ASC)
        self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        rec = lg._load_full("apple")
        with mock.patch.object(lg, "_tabs", lambda port: self.b.list()), \
                mock.patch("ftask_vault.wsclient.connect", self.b.connect):
            tab = lg.Tab(f"ws://127.0.0.1:{PORT}/devtools/page/TAB1", PORT, "TAB1")
            self.assertEqual([t["id"] for t in tab._frame_targets(rec)], ["OOP1"])
            self.b.list_url["TAB1"] = "https://evil.example/"  # parentId names the tab, but the tab is elsewhere now
            self.assertEqual(tab._frame_targets(rec), [])
            tab.close()

    def test_top_page_that_left_the_site_gets_nothing_in_its_separate_frame(self):
        top = self.b.tab("TAB1", ASC)
        top.navigate_after_href = "https://evil.example/"
        self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=["https://evil.example"])
        self.assertIn("the tab is now on evil.example", self.refused())
        self.nothing_typed()
        self.assertEqual(self.b.methods("OOP1"), [])

    def test_same_process_frame_off_the_host_between_the_tab_and_a_separate_frame(self):
        # store.apple.com is the same site as the tab, so it shares its process and is no browser target of its own:
        # parentId of the frame inside it names the tab. The frame's own list of the pages around it gives it away.
        mid = Node("MID", Doc("https://store.apple.com/x", ancestors=[ASC_ORIGIN]))
        self.b.tab("TAB1", ASC, frames=[mid])
        self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=["https://store.apple.com", ASC_ORIGIN])
        self.assertIn("inside a page that is not on appstoreconnect.apple.com", self.refused())
        self.nothing_typed()

    def test_frame_reporting_a_page_off_the_site_around_it_is_refused(self):
        self.b.tab("TAB1", ASC)
        self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=["https://evil.example", ASC_ORIGIN])
        self.assertIn("inside a page that is not on", self.refused())
        self.nothing_typed()

    def test_a_same_process_frame_and_a_separate_one_both_with_boxes_are_refused(self):
        self.b.tab("TAB1", ASC, frames=[self.apple_frame()])
        self.b.oopif("OOP1", "TAB1", IDMSA, LOGIN_FIELDS, ancestors=[ASC_ORIGIN])
        self.assertIn("2 frames", self.refused())
        self.nothing_typed()
        self.assertTrue(all(ws.closed for ws in self.b.sockets))


if __name__ == "__main__":
    unittest.main()
