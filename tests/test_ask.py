"""The Ask page (ftask/ask.py): an ask is saved and sent once, the product is picked or corrected, the pages show where it
is, the form gates hold, and the push hook takes it to the right agent."""
import contextlib
import http.client
import io
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from helpers import FTASK, TempDbCase
from ftask import ask, multipart, server
from ftask import store as st

PRODUCTS = {"fallback": "general", "products": [
    {"line": "general", "name": "General", "project": "General", "about": "everything else"},
    {"line": "hotel", "name": "Hotel", "project": "Hotel site", "about": "a hotel"},
    {"line": "books", "name": "Books", "project": "Books", "about": "books"}]}


SECRET = "my key is AKIA" + "IOSFODNN7EXAMPLE"      # the published example, split so no scanner trips on this file


class AskCase(TempDbCase):
    def setUp(self):
        super().setUp()
        f = self.tmp / "products.json"
        f.write_text(json.dumps(PRODUCTS))
        self.setenv(FTASK_ASK_PRODUCTS=str(f), FTASK_NOTIFY_ON="close")
        self.s = st.Store(self.db)

    def setenv(self, **kw):
        for k, v in kw.items():
            old = os.environ.get(k)
            os.environ[k] = v
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k, None) if old is None else os.environ.__setitem__(k, old))

    def picker(self, body):
        p = self.tmp / "picker"
        p.write_text("#!/bin/sh\n" + body)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
        self.setenv(FTASK_ASK_PICKER=str(p))

    def ask(self, text="has the hotel replied", line="", **kw):
        return ask.create(self.s, text, line, **kw)

    def kinds(self, t):
        return [e["kind"] for e in self.s.task_events(t["id"])]

    def look(self, t):
        return ask.state(ask.get(self.s, t["id"]), ask.products(self.s)["items"])


class AskStoreTests(AskCase):
    def test_an_ask_is_a_task_with_his_words_as_the_first_message(self):
        t = self.ask("  um has the hotel replied\r\nyet  ", "hotel")
        self.assertTrue(ask.is_ask(t))
        self.assertEqual((t["project"], t["line"], t["status"]), ("Hotel site", "hotel", "open"))
        self.assertEqual([(m["kind"], m["by"], m["text"]) for m in t["thread"]], [("message", "founder", "um has the hotel replied\nyet")])

    def test_the_same_form_sent_twice_is_one_ask(self):
        a, b = self.ask(nonce="0123456789ab"), self.ask(nonce="0123456789ab")
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(b["thread"]), 1)
        self.assertNotEqual(self.ask(nonce="../../evil")["id"], a["id"])

    def test_refusals_save_nothing(self):
        for text in ("", "  \n", "x" * (st.LIMITS["message"] + 1), SECRET):
            with self.assertRaises(st.ValidationError):
                self.ask(text)
        with self.assertRaises(st.ValidationError):
            self.ask("hello there", "no-such-line")
        self.assertEqual(self.s.snapshot()["tasks"], [])

    def test_titles(self):
        self.assertEqual(ask.title_of("Fix the menu page. Then tell me."), "Ask: Fix the menu page.")
        long = ask.title_of("word " * 60)
        self.assertLessEqual(len(long), ask.TITLE_MAX + 6)
        self.assertTrue(long.endswith("word…"))

    def test_pick_uses_the_model_and_records_who_chose(self):
        self.picker("cat > %s/said; echo hotel" % self.tmp)
        t = ask.pick(self.s, self.ask()["id"])
        self.assertEqual((t["line"], t["project"]), ("hotel", "Hotel site"))
        self.assertEqual((self.tmp / "said").read_text(), "has the hotel replied")
        self.assertEqual(self.look(t)["picked"], "claude")

    def test_an_unclear_or_failing_model_falls_back_and_says_so(self):
        for body in ("echo hotel or books", "exit 3", "echo nonsense"):
            self.picker(body)
            t = ask.pick(self.s, self.ask()["id"])
            self.assertEqual((t["line"], self.look(t)["picked"]), ("general", "fallback"), body)
        self.setenv(FTASK_ASK_PICKER="/nonexistent/picker")
        self.assertEqual(ask.pick(self.s, self.ask()["id"])["line"], "general")

    def test_read_pick(self):
        for out, want in (("hotel\n", "hotel"), ("`hotel`.", "hotel"), ("The id is hotel", "hotel"), ("hotels", None), ("", None), ("hotel, books", None),
                          ("live-stream\n", "svc-live-stream"), ("Live Stream Co", "svc-live-stream"), ("HOTEL", "hotel"), ("shared", None)):
            items = [{"line": l, "name": n} for l, n in (("hotel", "Hotel"), ("books", "Books"), ("svc-live-stream", "Live Stream Co"), ("a-shared", "A"), ("b-shared", "B"))]
            self.assertEqual(ask.read_pick(out, items), want, out)

    def test_his_own_choice_beats_a_slow_pick(self):
        t = self.ask()
        ask.move(self.s, t["id"], "books")                        # while the pick was still running
        self.assertEqual(self.s.ask_set_line(t["id"], "hotel", "Hotel site", ask.ACTOR, "claude", only_if_empty=True)["task"]["line"], "books")
        self.assertEqual(len(self.s.get(t["id"])["thread"]), 1)   # nobody had it yet: no correction message needed

    def test_moving_tells_the_agent_and_reopens(self):
        t = self.ask(line="hotel")
        self.s.set_status(t["id"], "done", actor="work/claude")
        t = ask.move(self.s, t["id"], "books")
        self.assertEqual((t["line"], t["project"], t["status"]), ("books", "Books", "open"))
        self.assertEqual(t["thread"][-1]["text"], "This is for Books, not Hotel.")
        n = len(self.s.task_events(t["id"]))
        ask.move(self.s, t["id"], "books")                        # the same again: nothing happens
        self.assertEqual(len(self.s.task_events(t["id"])), n)

    def test_follow_up_reopens_a_finished_ask(self):
        t = self.ask(line="hotel")
        self.s.add_reply(t["id"], "yes", actor="work/claude")
        self.s.set_status(t["id"], "done", actor="work/claude")
        self.assertEqual(self.look(t)["label"], "Finished")
        t = ask.follow_up(self.s, t["id"], "and the menu?")
        self.assertEqual((t["status"], len(t["thread"])), ("open", 3))
        self.assertEqual(self.look(t)["kind"], "working")

    def test_where_it_is(self):
        t = self.ask(line="hotel")
        self.assertIn("The Hotel agent reads it the next time it looks", self.look(t)["where"])
        for how, words in (("pushed", "The Hotel agent has it"), ("busy", "is busy"), ("opening", "Starting the Hotel agent"), ("responder", "A fresh agent")):
            self.s.ask_route(t["id"], how, ask.ACTOR)
            self.assertIn(words, self.look(t)["where"])
        self.s.add_reply(t["id"], "yes", actor="work/claude")
        st_ = self.look(t)
        self.assertEqual((st_["kind"], st_["new"]), ("replied", True))

    def test_a_retry_during_a_slow_upload_is_still_one_ask(self):
        slow, real = threading.Event(), ask.attach
        ask.attach = lambda *a, **k: (slow.wait(0.3), real(*a, **k))
        self.addCleanup(setattr, ask, "attach", real)
        f = multipart.UploadedFile(field="file", kind="", name="a.txt", data=b"x")
        ts = [threading.Thread(target=lambda: self.ask(line="hotel", nonce="0123456789ab", files=[f])) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        (t,) = self.s.asks(ask.key_prefix())
        self.assertEqual((len(t["thread"]), len(t["files"])), (1, 1))

    def test_back_then_other_words_is_a_new_ask(self):
        a = self.ask("first words here", nonce="0123456789ab")
        b = self.ask("other words here", nonce="0123456789ab")
        self.assertNotEqual(a["id"], b["id"])
        self.assertEqual(b["thread"][0]["text"], "other words here")

    def test_the_same_follow_up_pressed_twice_is_one_message(self):
        t = self.ask(line="hotel")
        ask.follow_up(self.s, t["id"], "and the menu?")
        self.assertEqual(len(ask.follow_up(self.s, t["id"], "and the menu?")["thread"]), 2)
        self.s.add_reply(t["id"], "yes", actor="work/claude")
        self.assertEqual(len(ask.follow_up(self.s, t["id"], "and the menu?")["thread"]), 4)

    def test_no_pick_before_his_words_are_saved(self):
        self.picker("echo hotel")
        t = self.s.upsert({"key": ask.key_prefix() + "0123456789ab", "project": "Ask", "title": "Ask: x"}, actor=ask.ACTOR)["task"]
        self.assertIsNone(ask.pick(self.s, t["id"])["line"])

    def age(self, t, kind, minutes):
        at = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        c = sqlite3.connect(self.db)
        c.execute("UPDATE events SET at=? WHERE task_id=? AND kind=?", (at, t["id"], kind))
        c.commit()
        c.close()

    def test_an_ask_is_chased_until_it_is_answered_and_closed(self):
        chased = lambda: [u["id"] for u in self.s.unhandled()]
        t = self.ask(line="hotel")
        self.assertEqual(chased(), [t["id"]])
        self.s.add_reply(t["id"], "On it", actor="work/claude")
        self.assertEqual(chased(), [])
        self.age(t, "reply", 100)                                  # the agent went silent after "on it"
        self.assertEqual(chased(), [t["id"]])
        self.s.set_status(t["id"], "done", actor="work/claude")
        self.assertEqual(chased(), [])

    def test_the_window_that_has_it_owns_it_until_it_moves(self):
        owner = lambda: self.s.unhandled()[0]["owner"]
        t = self.ask(line="hotel")
        self.s.ask_route(t["id"], "pushed", ask.ACTOR, "hotel", "sess-h", "w1:p1")
        self.assertEqual(owner(), {"session": "sess-h", "pane": "w1:p1"})
        ask.move(self.s, t["id"], "books")
        self.assertEqual(owner(), {})

    def test_a_reply_that_came_after_the_page_was_drawn_stays_unread(self):
        t = self.ask(line="hotel")
        seen = self.s.add_reply(t["id"], "one", actor="work/claude")["seq"]
        self.s.add_reply(t["id"], "two", actor="work/claude")
        self.assertEqual(self.s.mark_read(t["id"], upto=seen)["task"]["unread_replies"], 1)
        self.assertEqual(self.s.mark_read(t["id"])["task"]["unread_replies"], 0)

    def test_closed_without_an_answer_says_so(self):
        t = self.ask(line="hotel")
        self.s.set_status(t["id"], "done", actor="work/claude")
        self.assertIn("without writing an answer", ask.live(self.s, t["id"], "tok")["head"])

    def test_only_asks_can_be_opened_here(self):
        other = self.s.upsert({"project": "P", "title": "Not an ask", "key": "a/b/c"}, actor="x/claude")["task"]
        for fn in (lambda: ask.get(self.s, other["id"]), lambda: ask.move(self.s, other["id"], "hotel"), lambda: ask.follow_up(self.s, other["id"], "hi there")):
            with self.assertRaises(st.NotFound):
                fn()

    def test_rich_escapes_and_links(self):
        out = ask.rich('<img src=x onerror=1> see https://a.example/x?a=1&b="2')
        self.assertNotIn("<img", out)
        self.assertIn('href="https://a.example/x?a=1&amp;b="', out)

    def test_commands_the_hook_uses(self):
        self.picker("echo books")
        t = self.ask()
        run = lambda *a: subprocess.run([sys.executable, FTASK, *a], capture_output=True, text=True, env=self.env())
        self.assertEqual(run("_ask-pick", t["id"]).stdout.strip(), "books")
        self.assertEqual(run("_ask-route", t["id"], "pushed", "--seat", "s").returncode, 0)
        self.assertEqual(self.s.get(t["id"])["line"], "books")
        self.assertIn("The Books agent has it", self.look(t)["where"])


class AskHttpTests(AskCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.session = self.srv.app.sessions.create()
        self.cookie = self.srv.app.sessions.cookie_for(self.session)

    def req(self, method, path, body=None, headers=None, cookie=True):
        h = {"Host": "localhost:%d" % self.port, **({"Cookie": "ftask_session=" + self.cookie} if cookie else {}), **(headers or {})}
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        out = (r.status, r.read().decode(), dict(r.getheaders()))
        c.close()
        return out

    def token(self):
        st, body, _ = self.req("GET", "/api/form-token", headers={"X-Ftask-Session": self.session}, cookie=False)
        self.assertEqual(st, 200, body)
        return json.loads(body)["token"]

    def post(self, path, fields, token=None, origin=True, files=(), **kw):
        b, out = "BoUnDaRy123", io.BytesIO()
        for k, v in [("_ftoken", self.token() if token is None else token), *fields.items()]:
            out.write(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (b, k, v)).encode())
        for name, data in files:
            out.write(('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n' % (b, name)).encode() + data + b"\r\n")
        out.write(("--%s--\r\n" % b).encode())
        h = {"Content-Type": "multipart/form-data; boundary=" + b}
        if origin:
            h["Origin"] = "http://localhost:%d" % self.port if origin is True else origin
        return self.req("POST", path, out.getvalue(), h, **kw)

    def press(self, path, **fields):
        """A button form (no files): urlencoded, as the browser sends it."""
        return self.req("POST", path, urlencode({"_ftoken": self.token(), **fields}),
                        {"Content-Type": "application/x-www-form-urlencoded", "Origin": "http://localhost:%d" % self.port})

    def asks(self):
        return self.s.asks(ask.key_prefix())

    def test_send_and_read_the_answer(self):
        status, _, h = self.post("/x/ask/send", {"text": "has <b>it</b> come", "line": "hotel", "nonce": "0123456789ab"},
                                 files=[("notes 1.csv", b"a,b\n"), ("clip.mov", b"\0\1")])
        self.assertEqual(status, 303)
        t = self.asks()[0]
        self.assertTrue(h["Location"].startswith("/x/ask/" + t["id"]), h["Location"])
        self.assertEqual([f["direction"] for f in self.s.get(t["id"])["files"]], ["founder", "founder"])
        page = self.req("GET", "/x/ask/" + t["id"])[1]
        self.assertIn("has &lt;b&gt;it&lt;/b&gt; come", page)
        self.assertNotIn("<b>it</b>", page)
        self.s.add_reply(t["id"], "It came <today>", actor="work/claude")
        live = self.req("GET", "/x/ask/%s/live" % t["id"])
        self.assertEqual(live[0], 200)
        self.assertIn("&lt;today&gt;", live[1])
        self.assertEqual(self.s.asks_unread(ask.key_prefix()), 1)
        self.assertLess(self.press("/x/ask/%s/read" % t["id"])[0], 400)
        self.assertEqual(self.s.asks_unread(ask.key_prefix()), 0)

    def test_a_refused_form_keeps_his_words(self):
        status, body, _ = self.post("/x/ask/send", {"text": SECRET, "line": "hotel"})
        self.assertEqual(status, 400)
        self.assertIn(SECRET + "</textarea>", body)
        self.assertEqual(self.asks(), [])
        self.assertEqual(self.req("GET", "/x/ask/send")[0], 303)     # a reload of that page

    def test_gates(self):
        good = {"text": "hello there", "line": "hotel"}
        self.assertEqual(self.req("GET", "/x/ask", cookie=False)[0], 401)
        token = self.token()
        self.assertGreaterEqual(self.post("/x/ask/send", good, token=token, cookie=False)[0], 400)
        self.assertEqual(self.post("/x/ask/send", good, token="0" * 64)[0], 403)
        self.assertEqual(self.post("/x/ask/send", good, origin="https://evil.example")[0], 403)
        self.assertEqual(self.post("/x/ask/send", good, origin=None)[0], 403)
        self.assertEqual(self.asks(), [])

    def test_other_tasks_and_paths_are_not_found(self):
        other = self.s.upsert({"project": "P", "title": "Private title", "key": "a/b/c"}, actor="x/claude")["task"]
        for p in ("/x/ask/" + other["id"], "/x/ask/zzzzzz", "/x/ask/../../etc/passwd"):
            status, body, _ = self.req("GET", p)
            self.assertEqual(status, 404, p)
            self.assertNotIn("Private title", body)
        self.assertEqual(self.post("/x/ask/%s/send" % other["id"], {"text": "hello there"})[0], 404)

    def test_move_by_form_and_script_policy(self):
        t = self.ask(line="hotel")
        self.assertEqual(self.press("/x/ask/%s/move" % t["id"], line="books")[0], 303)
        self.assertEqual(self.s.get(t["id"])["line"], "books")
        _, body, h = self.req("GET", "/x/ask/" + t["id"])
        nonce = re.search(r"script-src 'nonce-([^']+)'", h["Content-Security-Policy"]).group(1)
        self.assertIn('nonce="%s"' % nonce, body)
        self.assertNotIn("unsafe-inline' 'nonce", h["Content-Security-Policy"])

    def test_too_many_files(self):
        self.assertGreaterEqual(self.post("/x/ask/send", {"text": "hello there"}, files=[("f%d" % i, b"x") for i in range(ask.MAX_FILES + 1)])[0], 400)
        self.assertEqual(self.asks(), [])


