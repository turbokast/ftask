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
import time
from unittest import mock
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from helpers import FTASK, TempDbCase, shell_script
from ftask import ask, mcp, multipart, server, waiting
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
        p = shell_script(self.tmp / "picker", body, self.tmp)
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

    def test_the_open_page_does_not_look_at_the_database_for_every_old_ask(self):
        """The Ask page asks again every few seconds, and old asks pile up: more of them must not mean more questions to the database."""
        def add(n):
            for _ in range(n):
                t = self.ask()
                self.s.add_reply(t["id"], "done", actor="agent")
                self.s.set_status(t["id"], "done", actor="agent")

        def statements(what):
            seen, conn = [], self.s._conn

            def spied():
                c = conn()
                c.set_trace_callback(seen.append)
                return c
            with mock.patch.object(self.s, "_conn", spied):
                what()
            return len(seen)
        unread = lambda: self.s.asks_unread(ask.key_prefix())
        add(2)
        few = statements(unread)
        add(5)
        self.assertEqual(statements(unread), few)
        self.assertEqual(unread(), 7)
        with mock.patch.object(st, "IDS_MAX", 3):                   # more asks than one statement can name
            self.assertEqual(unread(), 7)
        self.s.mark_read(self.s.asks(ask.key_prefix())[0]["id"])
        self.assertEqual(unread(), 6)
        old = self.s.asks(ask.key_prefix())[0]
        self.assertEqual(statements(lambda: ask.act_of(self.s, old)), 0)
        self.assertEqual(self.s.asks(ask.key_prefix()), [ask.get(self.s, t["id"]) for t in self.s.asks(ask.key_prefix())])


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


class FromTaskTests(AskCase):
    """The chat on a task has outgrown it: it carries on in a new ask, and the task is done."""
    presses = 0

    def task(self, chat=True, **kw):
        t = self.s.upsert({"project": "Hotel site", "title": "Check the menu", "key": "t/menu", "line": "hotel", "steps": [{"text": "Which?", "choices": ["a", "b"]}], **kw}, actor="agent")["task"]
        if chat:
            self.s.add_message(t["id"], "is the soup right")
            self.s.add_reply(t["id"], "yes it is", actor="agent")
        return t

    def move(self, t, text="", nonce=None, **kw):
        FromTaskTests.presses += 1
        return ask.from_task(self.s, t["id"], nonce or "%012x" % self.presses, text, **kw)

    def again(self, t, *words):
        """They open the task again and the chat goes on there."""
        self.s.set_status(t["id"], "open", actor="founder")
        for i, w in enumerate(words):
            self.s.add_reply(t["id"], w, actor="agent") if i % 2 else self.s.add_message(t["id"], w)

    def words(self, ref):
        return [m["text"] for m in ask.get(self.s, ref)["thread"]]

    def answered(self, ref):
        return [bool(m["status"]["answered"]) for m in ask.get(self.s, ref)["thread"] if m["kind"] == "message"]

    def test_the_whole_chat_is_in_the_ask_and_the_task_is_done(self):
        t = self.task()
        r = self.move(t)
        a, old = ask.get(self.s, r["ask"]), self.s.get(t["id"])
        self.assertEqual((a["line"], a["project"], a["status"], a["title"]), ("hotel", "Hotel site", "open", "Ask: Check the menu"))
        self.assertEqual(self.words(a["id"]), ["is the soup right", "yes it is"])
        self.assertEqual((old["status"], old["moved_to"]["ask"], old["answers"], r["closed"]), ("done", a["id"], {}, True))
        self.assertEqual(self.look(a)["label"], "Replied")

    def test_moving_is_not_their_done_and_wakes_nobody(self):
        t = self.task()
        r = self.move(t)
        founder = [e["kind"] for ref in (t["id"], r["ask"]) for e in self.s.task_events(ref) if e["actor"] == "founder"]
        self.assertEqual(founder, ["message"])
        self.assertEqual(self.s.unhandled(), [])
        self.assertEqual([n["moved_to"] for n in self.s.notes("2020-01-01") if n["id"] == t["id"]], [r["ask"]])
        self.assertIn("not their Done", self.ftask("notes").stdout)
        self.assertIn("not their Done", json.dumps(mcp.t_news(self.s, {}, None)))

    def test_what_they_had_typed_is_the_next_message(self):
        t = self.task()
        r = self.move(t, "  and the wine list ")
        self.assertEqual(self.words(r["ask"]), ["is the soup right", "yes it is", "and the wine list"])
        self.assertEqual([x["id"] for x in self.s.unhandled()], [r["ask"]])

    # review 2, finding 1
    def test_a_late_reply_answers_what_was_carried_and_not_what_they_wrote_since(self):
        t = self.task()
        self.s.add_message(t["id"], "and the fish")
        r = self.move(t, "and the wine list")
        self.assertEqual({x["id"] for x in self.s.unhandled()}, {t["id"], r["ask"]})
        out = self.ftask("reply", t["id"], "the fish too", "--by", "agent")
        self.assertIn(r["ask"], out.stdout)
        self.assertEqual(self.answered(r["ask"]), [True, True, False])
        self.assertEqual([x["id"] for x in self.s.unhandled()], [r["ask"]])
        self.assertTrue(self.s.mark_seen(r["ask"], "agent"))                   # nobody has read that one yet
        self.s.add_reply(r["ask"], "and the wine", actor="agent")
        self.assertEqual((self.answered(r["ask"]), self.s.unhandled()), ([True, True, True], []))

    def test_a_question_still_owed_is_answered_in_the_ask(self):
        t = self.task()
        self.s.add_message(t["id"], "and the fish")
        r = self.move(t)
        self.assertEqual([x["id"] for x in self.s.unhandled()], [t["id"]])      # still owed: chased there, answered here
        self.assertIn("answers here", self.look(ask.get(self.s, r["ask"]))["where"])
        self.s.add_reply(t["id"], "the fish too", actor="agent")
        a = ask.get(self.s, r["ask"])
        self.assertEqual((self.words(a["id"])[-1], a["unread_replies"], self.s.get(t["id"])["unread_replies"]), ("the fish too", 1, 0))
        self.assertEqual(self.s.unhandled(), [])

    # third review (codex-review5.md): 3, 2, 4
    def test_a_late_reply_to_the_old_question_is_not_the_reply_to_the_new_one(self):
        t = self.task()
        self.s.add_message(t["id"], "and the fish")
        a = self.move(t, "and the wine")["ask"]
        self.s.add_reply(t["id"], "the fish too", actor="agent")
        self.assertEqual((self.look(ask.get(self.s, a))["label"], self.look(ask.get(self.s, a))["new"]), ("Waiting for a reply", True))
        self.s.add_reply(a, "the wine too", actor="agent")
        self.assertEqual(self.look(ask.get(self.s, a))["label"], "Replied")

    def test_a_moved_question_is_chased_whatever_happens_on_the_task_it_came_from(self):
        """Fifth review (codex-review7.md), 1."""
        t = self.task()
        self.s.add_message(t["id"], "please do A")
        self.s.add_reply(t["id"], "working", actor="agent")
        a = self.move(t)["ask"]
        c = st.connect(self.db)
        c.execute("UPDATE events SET at=? WHERE task_id IN (?,?)", ((datetime.now(timezone.utc) - timedelta(minutes=100)).isoformat(timespec="seconds"), a, t["id"]))
        c.commit(); c.close()
        self.assertEqual([x["id"] for x in self.s.unhandled()], [t["id"]])
        self.again(t, "something else")
        self.assertEqual([x["id"] for x in self.s.unhandled()], [a, t["id"]])
        self.s.add_handled(t["id"], "did it", actor="agent")
        self.assertEqual([x["id"] for x in self.s.unhandled()], [a])
        self.s.add_reply(a, "A is done", actor="agent")
        self.assertEqual(self.s.unhandled(), [])
        self.s.add_handled(a, "A is done", actor="agent")
        self.assertEqual(self.s.unhandled(), [])

    def test_an_agent_that_says_on_it_and_goes_quiet_is_chased_after_a_move_too(self):
        for i in range(3):                                   # it said so before the move, to the task after it, in the ask
            t = self.task(key="t/%d" % i)
            self.s.add_message(t["id"], "and the fish")
            if i == 0:
                self.s.add_reply(t["id"], "working", actor="agent")
            a = self.move(t)["ask"]
            if i:
                self.s.add_reply(t["id"] if i == 1 else a, "working", actor="agent")
            self.assertEqual(self.s.unhandled(), [])
            c = st.connect(self.db)
            c.execute("UPDATE events SET at=? WHERE task_id IN (?,?)", ((datetime.now(timezone.utc) - timedelta(minutes=100)).isoformat(timespec="seconds"), a, t["id"]))
            c.close()
            self.assertEqual([x["id"] for x in self.s.unhandled()], [t["id"]])
            self.s.add_handled(a, "there", actor="agent")
            self.assertEqual(self.s.unhandled(), [])

    def test_an_agent_waiting_on_its_own_task_hears_that_the_chat_moved(self):
        t = self.task(project="Agents", key="t/agents/x")
        cursor = self.s.version()
        a = self.move(t)["ask"]
        r = self.ftask("wait", t["id"], "--for", "any", "--since", str(cursor), "--timeout", "5")
        self.assertEqual(r.returncode, 7)
        self.assertIn("in the ask %s; the task itself stays open" % a, r.stdout)
        self.assertEqual(waiting.wait(self.s, ref=t["id"], kind="message", timeout=1)["ask"], a)
        self.assertTrue(waiting.wait(self.s, ref=t["id"], kind="done", timeout=0)["timeout"])
        self.s.set_status(a, "cancelled", actor="founder")   # then the chat is the task's own again
        self.assertIsNone(self.s.get(t["id"])["moved_to"])
        self.s.add_message(t["id"], "here after all")
        self.assertTrue(waiting.wait(self.s, ref=t["id"], kind="message", timeout=0)["timeout"])

    # 2
    def test_the_same_press_again_changes_nothing_whatever_happened_since(self):
        t = self.task()
        one = self.move(t, "more", nonce="0123456789ab")
        self.assertEqual(self.move(t, "more", nonce="0123456789ab")["ask"], one["ask"])
        self.assertEqual(self.words(one["ask"]).count("more"), 1)
        self.again(t, "something else")
        self.assertEqual(self.move(t, "more", nonce="0123456789ab")["ask"], one["ask"])
        self.assertEqual((self.s.get(t["id"])["status"], self.words(one["ask"])[-1], len(self.s.asks(ask.key_prefix()))), ("open", "more", 1))

    # 3
    def test_two_at_the_same_moment_make_one_ask(self):
        t = self.task()
        gate, got = threading.Barrier(2), []

        def press(i):
            gate.wait()
            try:
                got.append(st.Store(self.db).move_chat(t["id"], {"key": "ask/%012x" % i, "project": "x", "title": "x"}, "%012x" % i, "more")["ask"])
            except st.ChatMoved:
                got.append(None)
        both = [threading.Thread(target=press, args=(i,)) for i in (1, 2)]
        [x.start() for x in both]
        [x.join() for x in both]
        self.assertEqual((got.count(None), len(self.s.asks(ask.key_prefix()))), (1, 1))

    def test_a_crash_half_way_leaves_everything_as_it_was(self):
        t = self.task()
        real = st._event
        for kind in ("moved", "carried", "done", "message"):
            with mock.patch.object(st, "_event", side_effect=lambda c, i, a, k, *x: (_ for _ in ()).throw(OSError("no")) if k == kind else real(c, i, a, k, *x)):
                with self.assertRaises(OSError):
                    self.move(t, "more")
            self.assertEqual((self.s.get(t["id"])["status"], self.s.get(t["id"])["moved_to"], self.s.asks(ask.key_prefix())), ("open", None, []))
        self.assertEqual(self.words(self.move(t, "more")["ask"])[-1], "more")

    # 4: what the page cannot prevent (another tab, a slow line)
    def test_a_message_that_comes_after_the_move_is_refused_not_lost_in_a_closed_task(self):
        t = self.task()
        r = self.move(t, "more")
        with self.assertRaises(st.ChatMoved):
            self.s.add_message(t["id"], "more")
        self.assertEqual(self.s.get(t["id"])["moved_to"]["ask"], r["ask"])

    def test_words_that_were_just_sent_are_not_sent_again_with_the_move(self):
        t = self.task()
        self.s.add_message(t["id"], "more")
        self.assertEqual(self.words(self.move(t, "more")["ask"]), ["is the soup right", "yes it is", "more"])

    # 12, 13, 14: what is unread
    def test_a_reply_they_had_not_seen_is_unread_in_the_ask(self):
        t = self.task()
        shown = self.s.get(t["id"])["thread"][-1]["seq"]
        self.s.add_reply(t["id"], "wait, the soup is off", actor="agent")
        for text in ("", "thanks"):
            r = self.move(t, text, upto=shown)
            page = ask.live(self.s, r["ask"], "")
            self.assertEqual((ask.get(self.s, r["ask"])["unread_replies"], page["unread"] > 0, page["live"].count("is-new")), (1, True, 1))
            self.assertEqual(next(x["unread_replies"] for x in self.s.snapshot()["tasks"] if x["id"] == r["ask"]), 1)
            self.s.mark_read(r["ask"])
            self.assertEqual(ask.get(self.s, r["ask"])["unread_replies"], 0)
            self.again(t, "x")
            shown = self.s.get(t["id"])["thread"][-1]["seq"]
            self.s.add_reply(t["id"], "y", actor="agent")

    def test_a_late_read_mark_brings_nothing_back(self):
        t = self.task()
        first = self.s.get(t["id"])["thread"][-1]["seq"]
        self.s.add_reply(t["id"], "two", actor="agent")
        self.s.mark_read(t["id"])
        self.s.add_reply(t["id"], "three", actor="agent")
        self.s.mark_read(t["id"], upto=first)
        self.assertEqual(self.s.get(t["id"])["unread_replies"], 1)

    # 15, 16: opening the task again ends the move, and what happens there then is not in the ask
    def test_opened_again_the_task_has_a_chat_of_its_own_and_its_next_move_makes_another_ask(self):
        t = self.task()
        self.s.ingest(t["id"], io.BytesIO(b"x"), name="menu.pdf", size=1, by="agent", direction="agent")
        self.s.add_message(t["id"], "and the fish")
        a = self.move(t)["ask"]
        self.again(t)
        self.s.ingest(t["id"], io.BytesIO(b"y"), name="later.pdf", size=1, by="agent", direction="agent")
        self.s.take(t["id"], "the new thing", actor="agent")
        self.s.add_message(t["id"], "one more here")
        self.s.add_reply(t["id"], "here it is", actor="agent")
        self.assertEqual((self.s.get(t["id"])["thread"][-1]["text"], self.s.get(t["id"])["moved_to"]), ("here it is", None))
        self.assertEqual((self.words(a), self.answered(a)), (["is the soup right", "yes it is", "and the fish"], [True, False]))
        self.assertEqual([f["name"] for f in ask.get(self.s, a)["from_task"]["files"]], ["menu.pdf"])
        self.assertEqual(ask.act_of(self.s, ask.get(self.s, a)), {})
        self.s.set_status(a, "cancelled", actor="founder")
        b = self.move(t)["ask"]
        self.assertNotEqual(a, b)
        self.assertEqual((self.words(b), ask.get(self.s, b)["status"]), (["one more here", "here it is"], "open"))
        self.assertEqual([f["name"] for f in ask.get(self.s, b)["from_task"]["files"]], ["later.pdf"])

    def test_a_late_file_goes_where_a_late_reply_does_and_the_ask_lists_what_came_along(self):
        t = self.task()
        (self.tmp / "menu.pdf").write_bytes(b"x")
        (self.tmp / "late.pdf").write_bytes(b"y")
        self.assertNotIn("moved_from", self.s.attach_path(t["id"], str(self.tmp / "menu.pdf"), by="agent"))
        a = self.move(t)["ask"]
        r = self.s.attach_path(t["id"], str(self.tmp / "late.pdf"), by="agent")
        self.assertEqual((r["file"]["task_id"], r["moved_from"], r["action"]), (a, t["id"], "created"))
        self.assertEqual(self.s.attach_path(t["id"], str(self.tmp / "late.pdf"), by="agent")["action"], "unchanged")
        names = lambda ref: [f["name"] for f in self.s.list_files(ref)]
        self.assertEqual((names(a), names(t["id"])), (["menu.pdf", "late.pdf"], ["menu.pdf"]))
        self.assertEqual(self.s.ingest(t["id"], io.BytesIO(b"z"), name="theirs.pdf", size=1, by="founder", direction="founder")["file"]["task_id"], t["id"])
        self.s.set_status(a, "cancelled", actor="founder")
        self.assertEqual(self.s.attach_path(t["id"], str(self.tmp / "late.pdf"), by="agent")["file"]["task_id"], t["id"])

    def put(self, ref, body, name="quote.pdf", **kw):
        (self.tmp / name).write_bytes(body)
        return self.s.attach_path(ref, str(self.tmp / name), by="agent", **kw)

    def held(self, ref):
        """[(name, bytes)] of what the human can open from this task or ask."""
        out = []
        for f in self.s.list_files(ref):
            with self.s.open_file(f["id"])[1] as fh:
                out.append((f["name"], fh.read()))
        return out

    def test_a_newer_version_on_the_task_leaves_the_ask_the_one_that_was_moved(self):
        t = self.task()
        old = self.put(t["id"], b"old")["file"]
        a = self.move(t)["ask"]
        self.again(t)
        for body, action in ((b"new", "replaced"), (b"new", "unchanged"), (b"newer", "replaced")):
            r = self.put(t["id"], body)
            self.assertEqual((r["action"], r["file"]["task_id"]), (action, t["id"]))
            self.assertEqual((self.held(a), self.held(t["id"])), ([("quote.pdf", b"old")], [("quote.pdf", body)]))
        self.assertEqual((r["file"]["name"], os.path.basename(r["file"]["path"])), ("quote.pdf", "quote (2).pdf"))    # the old one lies there still
        self.assertEqual(self.s.get_file(old["id"])["id"], old["id"])              # a link to it on an open page still works
        page = ask.thread_live(ask.get(self.s, a), [])
        self.assertEqual((page.count("quote.pdf"), page.count("/api/files/%d/" % old["id"])), (1, 1))
        # the version for the ask itself is a file of its own, and replacing that one leaves the moved one alone too
        for body in (b"for the ask", b"for the ask 2"):
            self.assertEqual(self.put(a, body)["file"]["task_id"], a)
            self.assertEqual(self.held(a), [("quote.pdf", b"old"), ("quote.pdf", body)])
        self.assertEqual([f for f in (self.tmp / "files").rglob(".incoming-*")], [])
        self.s.remove_file(old["id"], ref=a)
        self.assertEqual((self.held(a), self.held(t["id"])), ([("quote.pdf", b"for the ask 2")], [("quote.pdf", b"newer")]))

    def test_a_step_file_replaced_while_the_chat_is_in_the_ask_stays_there_as_it_was(self):
        t = self.task()
        self.put(t["id"], b"old", step_index=0)
        a = self.move(t)["ask"]
        self.assertEqual(self.put(t["id"], b"new", step_index=0)["action"], "replaced")
        self.assertEqual((self.held(a), self.held(t["id"])), ([("quote.pdf", b"old")], [("quote.pdf", b"new")]))
        self.assertIsNone(self.s.list_files(a)[0]["step_index"])                  # the ask has no such step

    def test_each_ask_keeps_the_version_of_its_own_time(self):
        t, asks = self.task(), []
        for body in (b"one", b"two"):
            self.put(t["id"], body)
            asks.append(self.move(t)["ask"])
            self.again(t, "and now this")
        self.put(t["id"], b"three")
        self.assertEqual([self.held(r) for r in (*asks, t["id"])], [[("quote.pdf", b)] for b in (b"one", b"two", b"three")])

    def test_a_replacement_that_fails_leaves_both_as_they_were(self):
        t = self.task()
        self.put(t["id"], b"old")
        a = self.move(t)["ask"]
        self.again(t)
        files = lambda: sorted(str(p) for p in (self.tmp / "files").rglob("*") if p.is_file())
        before = files()
        real = st._Tx.__exit__

        def full(tx, et, ev, tb):                # the disk is full at the COMMIT
            real(tx, st.StorageError, st.StorageError("full"), None)
            raise st.StorageError("full")
        for broken in (mock.patch.object(st.osdep, "replace", side_effect=PermissionError()), mock.patch.object(st._Tx, "__exit__", full)):
            with broken, self.assertRaises((st.StorageError, PermissionError)):
                self.put(t["id"], b"new")
            self.assertEqual((self.held(a), self.held(t["id"]), files()), ([("quote.pdf", b"old")], [("quote.pdf", b"old")], before))

    def test_an_interruption_just_after_it_was_recorded_loses_no_file(self):
        t = self.task()
        self.put(t["id"], b"old")
        a = self.move(t)["ask"]
        self.again(t)
        with mock.patch("ftask.hooks.after_commit", side_effect=KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
            self.put(t["id"], b"new")
        self.assertEqual((self.held(a), self.held(t["id"])), ([("quote.pdf", b"old")], [("quote.pdf", b"new")]))

    def test_a_file_on_its_way_while_they_move_the_chat_is_asked_for_again(self):
        t = self.task()

        class Slow(io.BytesIO):
            def read(this, n=-1):
                if not this.tell():
                    self.move(t)
                return super().read(n)
        with self.assertRaises(st.ChatMoved):
            self.s.ingest(t["id"], Slow(b"x"), name="late.pdf", size=1, by="agent", direction="agent")
        self.assertEqual(self.s.list_files(), [])

    def test_a_late_reply_never_goes_to_an_ask_they_cancelled(self):
        t = self.task()
        a = self.move(t)["ask"]
        self.s.set_status(a, "cancelled", actor="founder")
        r = self.s.add_reply(t["id"], "late", actor="agent")
        self.assertEqual((r["task"]["id"], r["task"]["unread_replies"]), (t["id"], 1))

    def test_nothing_new_to_move(self):
        t = self.task()
        self.move(t)
        with self.assertRaises(st.ChatMoved):
            self.move(t)
        self.s.set_status(t["id"], "open", actor="founder")
        with self.assertRaises(st.ValidationError):
            self.move(t)

    def test_an_agents_own_task_stays_on_its_list_and_a_closed_one_as_it_was(self):
        t = self.task(project="Agents", key="t/agents/x", line="other-line")
        r = self.move(t)
        a = ask.get(self.s, r["ask"])
        self.assertEqual((self.s.get(t["id"])["status"], r["closed"], st.is_agent_task(a)), ("open", False, False))
        self.s.set_status(t["id"], "waiting", waiting_on="date 2027-01-01", actor="agent")      # putting it off is not opening it again
        self.s.set_status(t["id"], "open", actor="agent")
        self.assertEqual(self.s.add_reply(t["id"], "late", actor="agent")["task"]["id"], r["ask"])
        c = self.task(key="t/closed")
        self.s.set_status(c["id"], "cancelled", actor="founder")
        self.assertFalse(self.move(c)["closed"])
        self.assertEqual(self.s.get(c["id"])["status"], "cancelled")

    def test_refusals_move_nothing(self):
        t = self.task()
        for text in (SECRET, "x" * (st.LIMITS["message"] + 1), "A\x07B"):
            with self.assertRaises(st.ValidationError):
                self.move(t, text)
        for nonce in (None, "", "xyz", 5):
            with self.assertRaises(st.ValidationError):
                ask.from_task(self.s, t["id"], nonce)
        self.assertEqual((self.s.get(t["id"])["status"], self.s.get(t["id"])["moved_to"], self.s.asks(ask.key_prefix())), ("open", None, []))
        for x in (self.task(chat=False, key="t/silent"), self.ask()):
            with self.assertRaises(st.ValidationError):
                self.move(x)

    # 17
    def test_a_waiting_agent_is_told_it_moved_and_was_not_done(self):
        t = self.task()
        cursor = self.s.version()
        a = self.move(t)["ask"]
        for since, reason in ((None, "already-moved"), (cursor, "already-moved")):
            r = waiting.wait(self.s, ref=t["id"], kind="done", since=since, timeout=1)
            self.assertEqual((r["reason"], r["ask"]), (reason, a))
        self.assertEqual(waiting.wait(self.s, ref=t["id"], kind="any", since=cursor, timeout=1)["reason"], "moved")
        for args in ((), ("--since", str(cursor), "--for", "any")):
            r = self.ftask("wait", t["id"], "--timeout", "5", *(args or ("--for", "done")))
            self.assertEqual(r.returncode, 7)
            self.assertIn(a, r.stdout)
        call = type("C", (), {"actor": "x", "session": "", "progress": None, "cancelled": threading.Event()})()
        out = mcp.t_wait(self.s, {"task": t["id"], "for": "done"}, call)
        self.assertEqual(out["task"]["moved_to"]["task"], a)
        self.assertIn("not their Done", out["next"])
        shown = mcp.t_show(self.s, {"task": a}, call)
        self.assertEqual(([m["text"] for m in shown["messages"]], shown["from_task"]["id"]), (["is the soup right", "yes it is"], t["id"]))

    def test_a_wait_for_a_message_that_starts_after_the_move_ends_at_once(self):
        t = self.task()
        a = self.move(t)["ask"]
        for since in (None, self.s.version()):
            r = waiting.wait(self.s, ref=t["id"], kind="message", since=since, timeout=0)
            self.assertEqual((r["reason"], r["ask"]), ("already-moved", a))

    def test_an_agent_already_waiting_for_a_message_hears_that_the_move_closed_the_task(self):
        for how in ("ref", "key_prefix"):
            t = self.task(key="t/%s" % how)
            got = {}
            th = threading.Thread(target=lambda: got.update(waiting.wait(self.s, kind="message", timeout=10, **{how: t["key"]})))
            th.start()
            while not self.s._conn().execute("SELECT 1 FROM waiters").fetchone():
                time.sleep(0.01)
            r = self.move(t, "one more thing")
            th.join(15)
            self.assertTrue(r["closed"])
            self.assertEqual((got["timeout"], got["reason"], got["ask"], [e["kind"] for e in got["events"]]), (False, "moved", r["ask"], ["moved"]))
        cursor = self.s.version()
        t = self.task(key="t/cursor")
        a = self.move(t)["ask"]
        r = self.ftask("wait", t["id"], "--for", "message", "--since", str(cursor), "--timeout", "5")
        self.assertEqual(r.returncode, 7)
        self.assertIn(a, r.stdout)
        self.assertNotIn("stays open", r.stdout)

    def test_a_message_written_where_they_still_are_goes_before_a_move(self):
        t, cursor = self.task(), self.s.version()
        a = self.move(t)["ask"]
        self.s.set_status(t["id"], "open", actor="founder")
        self.assertTrue(waiting.wait(self.s, ref=t["id"], kind="message", since=cursor, timeout=0)["timeout"])      # that move holds no more
        self.s.add_message(t["id"], "here again")
        r = waiting.wait(self.s, ref=t["id"], kind="message", since=cursor, timeout=1)
        self.assertEqual((r["reason"], r["ask"], [e["kind"] for e in r["events"]]), ("event", None, ["message"]))
        u, cursor = self.task(key="t/other"), self.s.version()
        self.s.add_message(t["id"], "on the first")
        b = self.move(u)["ask"]
        r = waiting.wait(self.s, key_prefix="t/", kind="message", since=cursor, timeout=1)
        self.assertEqual((r["reason"], r["task"]["id"], [e["kind"] for e in r["events"]]), ("event", t["id"], ["message", "moved"]))
        self.assertNotEqual(a, b)
        v, cursor = self.task(chat=False, key="t/third"), self.s.version()
        self.s.add_message(v["id"], "this goes along")
        c = self.move(v)["ask"]
        r = waiting.wait(self.s, ref=v["id"], kind="message", since=cursor, timeout=1)
        self.assertEqual((r["reason"], r["ask"]), ("moved", c))

    def test_their_own_done_stays_theirs_and_a_wait_on_many_shows_every_event(self):
        t, u = self.task(), self.task(key="t/other", title="The other one")
        self.s.set_status(u["id"], "done", actor="founder")
        self.move(u)
        self.assertEqual(waiting.wait(self.s, ref=u["id"], kind="done", timeout=1)["reason"], "already-done")
        v = self.task(key="t/third", title="The third")
        cursor = self.s.version()
        self.move(t)
        self.s.set_status(v["id"], "done", actor="founder")
        r = self.ftask("wait", "--key-prefix", "t/", "--for", "done", "--since", str(cursor), "--timeout", "5")
        self.assertIn("not their Done", r.stdout)
        self.assertIn("The third", r.stdout)

    def test_the_page_and_show_say_where_it_came_from(self):
        t = self.task(title="Check <the> menu")
        self.s.ingest(t["id"], io.BytesIO(b"x"), name="menu.pdf", size=1, by="agent", direction="agent")
        r = self.move(t)
        page = ask.thread(self.s, r["ask"], "", "n")
        self.assertIn('Carried on from the task <a href="/#task=%s">Check &lt;the&gt; menu</a>, now done.' % t["id"], page)
        self.assertIn("menu.pdf", page)
        self.assertIn("Check &lt;the&gt; menu", ask.home_live(self.s))
        self.assertIn("approved and answered nothing", self.ftask("show", t["id"]).stdout)
        self.assertIn("is the soup right", self.ftask("show", r["ask"]).stdout)

    def test_the_agent_that_had_the_chat_is_the_one_the_hook_finds(self):
        t = self.task()
        c = st.connect(self.db)
        c.execute("INSERT OR REPLACE INTO owners(task_id, context, at) VALUES (?,?,?)", (t["id"], '{"session": "s1"}', st.now()))
        a = self.move(t, "more")["ask"]
        self.assertEqual(c.execute("SELECT context FROM owners WHERE task_id=?", (a,)).fetchone()[0], '{"session": "s1"}')
        c.close()
