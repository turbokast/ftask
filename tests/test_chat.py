"""Chat on a task: the human types a message on the board and it reaches the owning agent at
once; the agent answers with `ftask reply`; both show in the task's thread. Replies never change the task's status."""
import http.client
import importlib.util
import io
import json
import os
import sys
import threading
import unittest
from pathlib import Path

from helpers import ROOT, TempDbCase, eventually
from ftask import ask, hooks, redact, server
from ftask import store as st
from ftask.redact import MASK

KEY = "acme/chat/demo"


class ChatStoreTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.t = self.s.upsert({"project": "Chat", "title": "Pick a name", "key": KEY, "steps": ["one"]},
                               actor="chat/claude")["task"]

    def test_message_is_founder_only_and_capped(self):
        with self.assertRaises(st.ValidationError):
            self.s.add_message(KEY, "hi", actor="cli")
        with self.assertRaises(st.ValidationError):
            self.s.add_message(KEY, "   ", actor="founder")
        with self.assertRaises(st.ValidationError):
            self.s.add_message(KEY, "x" * (st.LIMITS["message"] + 1), actor="founder")
        r = self.s.add_message(KEY, "x" * st.LIMITS["message"], actor="founder")
        self.assertEqual(len(r["task"]["thread"]), 1)

    def test_a_message_sent_again_with_its_mark_is_stored_once(self):
        mark = "a" * 32
        first = self.s.add_message(KEY, "yes", once=mark)
        again = self.s.add_message(KEY, "yes", once=mark)
        self.assertEqual((again["seq"], len(again["task"]["thread"])), (first["seq"], 1))
        self.s.add_message(KEY, "no", once=mark)              # other words are never swallowed
        self.s.add_message(KEY, "yes", once="b" * 32)
        self.s.add_message(KEY, "yes")
        self.assertEqual([m["text"] for m in self.s.get(KEY)["thread"]], ["yes", "no", "yes", "yes"])

    def test_a_message_that_arrived_before_its_chat_moved_is_not_refused_when_sent_again(self):
        first = self.s.add_message(KEY, "yes", once="a" * 32)
        ask.from_task(self.s, KEY, "%012x" % 1)
        self.assertEqual(self.s.add_message(KEY, "yes", once="a" * 32)["seq"], first["seq"])
        with self.assertRaises(st.ChatMoved):
            self.s.add_message(KEY, "no", once="a" * 32)

    def test_words_that_moved_with_the_chat_are_not_stored_again_when_sent_with_their_mark(self):
        self.s.add_message(KEY, "is it right")
        a = ask.from_task(self.s, KEY, "%012x" % 1, "and Sam", once="a" * 32)["ask"]
        self.assertEqual(redact.mask_payload(self.s.get(KEY))["moved_to"]["once"], "a" * 32)     # how the page knows that they went along
        for reopened in (False, True):
            if reopened:
                self.s.set_status(KEY, "open", actor="founder")
            self.s.add_message(KEY, "and Sam", once="a" * 32)
            self.assertEqual([m["text"] for i in (KEY, a) for m in self.s.get(i)["thread"]], ["is it right", "is it right", "and Sam"])
        self.s.add_message(KEY, "and Bob", once="a" * 32)
        self.assertEqual(self.s.get(KEY)["thread"][-1]["text"], "and Bob")

    def test_words_that_moved_to_an_ask_they_cancelled_are_stored_on_the_task_when_sent_again(self):
        self.s.add_message(KEY, "is it right")
        a = ask.from_task(self.s, KEY, "%012x" % 1, "and Sam", once="a" * 32)["ask"]
        self.s.set_status(a, "cancelled", actor="founder")
        self.s.add_message(KEY, "and Sam", once="a" * 32)
        self.assertEqual([m["text"] for m in self.s.get(KEY)["thread"]], ["is it right", "and Sam"])

    def test_the_mark_and_not_the_words_say_whether_a_message_moves_with_the_chat(self):
        self.s.add_message(KEY, "yes", once="a" * 32)
        said = lambda n, once: [m["text"] for m in self.s.get(ask.from_task(self.s, KEY, "%012x" % n, "yes", once=once)["ask"])["thread"]]
        self.assertEqual(said(1, "a" * 32), ["yes"])                                          # it had arrived
        self.s.set_status(KEY, "open", actor="founder")
        self.s.add_message(KEY, "yes", once="c" * 32)
        self.assertEqual(said(2, "b" * 32), ["yes", "yes"])                                   # a new one with the same words
        self.assertEqual([m.get("once") for m in redact.mask_payload(self.s.get(KEY))["thread"]], ["a" * 32, "c" * 32])

    def test_reply_refuses_the_founder_actor(self):
        with self.assertRaises(st.ValidationError):
            self.s.add_reply(KEY, "hi", actor="founder")

    def test_thread_is_in_time_order_and_reply_changes_nothing_else(self):
        before = self.s.get(KEY)
        self.s.add_message(KEY, "which one?", actor="founder")
        self.s.add_reply(KEY, "the second", actor="chat/claude")
        self.s.add_message(KEY, "thanks", actor="founder")
        t = self.s.get(KEY)
        self.assertEqual([(m["kind"], m["by"], m["text"]) for m in t["thread"]],
                         [("message", "founder", "which one?"), ("reply", "chat/claude", "the second"),
                          ("message", "founder", "thanks")])
        for k in ("status", "note", "steps_done", "answers", "updated_at", "done_at", "waiting_on"):
            self.assertEqual(t[k], before[k], k)

    def test_reply_never_reopens_or_closes(self):
        self.s.set_status(KEY, "done", actor="founder")
        self.s.add_reply(KEY, "noted", actor="chat/claude")
        self.assertEqual(self.s.get(KEY)["status"], "done")
        self.s.set_status(KEY, "open", actor="founder")
        self.s.add_reply(KEY, "again", actor="chat/claude")
        self.assertEqual(self.s.get(KEY)["status"], "open")

    def test_unread_replies_clear_on_read_or_on_a_new_message(self):
        self.assertEqual(self.s.get(KEY)["unread_replies"], 0)
        self.s.add_reply(KEY, "one", actor="chat/claude")
        self.s.add_reply(KEY, "two", actor="chat/claude")
        self.assertEqual(self.s.get(KEY)["unread_replies"], 2)
        self.assertEqual([t["unread_replies"] for t in self.s.snapshot()["tasks"]], [2])
        self.assertTrue(self.s.mark_read(KEY)["changed"])
        self.assertEqual(self.s.get(KEY)["unread_replies"], 0)
        self.assertFalse(self.s.mark_read(KEY)["changed"])   # nothing unread: no event
        self.s.add_reply(KEY, "three", actor="chat/claude")
        self.assertEqual(self.s.get(KEY)["unread_replies"], 1)
        self.s.add_message(KEY, "ok", actor="founder")
        self.assertEqual(self.s.get(KEY)["unread_replies"], 0)

    def test_reply_is_not_a_founder_event_and_message_is(self):
        self.s.add_reply(KEY, "x", actor="chat/claude")
        self.s.add_message(KEY, "y", actor="founder")
        evs = {e["kind"]: e for e in self.s.task_events(KEY)}
        self.assertFalse(hooks.is_founder_event(evs["reply"]))
        self.assertTrue(hooks.is_founder_event(evs["message"]))

    def test_listeners_count_a_message_even_when_notify_is_close(self):
        self.write_hook("on-any", "cat >/dev/null\n")
        old = os.environ.get("FTASK_NOTIFY_ON")
        os.environ["FTASK_NOTIFY_ON"] = "close"
        self.addCleanup(lambda: os.environ.pop("FTASK_NOTIFY_ON") if old is None else os.environ.update(FTASK_NOTIFY_ON=old))
        self.assertTrue(self.s.listeners(KEY, "message")["any"])
        self.assertFalse(self.s.listeners(KEY, "note")["any"])


class ChatCliTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "Chat", "title": "Pick a name", "key": KEY}, actor="chat/claude")

    def test_reply_shows_in_show_and_json_and_keeps_status(self):
        self.ftask("reply", KEY, "Use", "the", "second", "--by", "chat/claude", check=0)
        out = self.ftask("show", KEY, check=0).stdout
        self.assertIn("thread", out)
        self.assertIn("chat/claude (agent): Use the second", out)
        self.assertIn("unread by the human", out)
        j = json.loads(self.ftask("show", KEY, "--json", check=0).stdout)
        self.assertEqual([(m["kind"], m["text"]) for m in j["thread"]], [("reply", "Use the second")])
        self.assertEqual(j["unread_replies"], 1)
        self.assertEqual(j["status"], "open")
        self.assertIn("reply", [e["kind"] for e in j["events"]])
        lst = json.loads(self.ftask("list", "--json", check=0).stdout)
        self.assertEqual(lst[0]["unread_replies"], 1)

    def test_reply_from_stdin(self):
        self.ftask("reply", KEY, "-", input="line one\nline two\n", check=0)
        self.assertEqual(self.s.get(KEY)["thread"][0]["text"], "line one\nline two")

    def test_cli_refuses_the_founder_actor(self):
        p = self.ftask("reply", KEY, "hello", "--by", "founder")
        self.assertEqual(p.returncode, 2)
        self.assertIn("reserved", p.stderr)
        p = self.ftask("reply", KEY, "hello", env={"FTASK_BY": "founder"})
        self.assertEqual(p.returncode, 2)
        self.assertEqual(self.s.get(KEY)["thread"], [])
        # and there is no CLI command that writes a human message at all
        self.assertEqual(self.ftask("message", KEY, "hi", "--by", "founder").returncode, 2)
        self.assertEqual(self.s.get(KEY)["thread"], [])

    def test_wait_for_message_wakes_under_close(self):
        close = {"FTASK_NOTIFY_ON": "close"}
        p = self.spawn("wait", KEY, "--for", "any", "--timeout", "8", "--json", env=close)
        eventually(lambda: self.s.listeners(KEY, "done")["waiters"] == 1)
        self.s.set_note(KEY, "a note does not wake it", actor="founder")
        threading.Timer(1.0, lambda: self.s.add_message(KEY, "hello agent", actor="founder")).start()
        out, _ = p.communicate(timeout=15)
        j = json.loads(out)
        self.assertEqual([e["kind"] for e in j["events"]], ["message"])
        self.assertEqual(j["events"][0]["detail"]["text"], "hello agent")

    def test_wait_for_done_ignores_a_message(self):
        p = self.spawn("wait", KEY, "--for", "done", "--timeout", "2", env={"FTASK_NOTIFY_ON": "close"})
        eventually(lambda: self.s.listeners(KEY, "done")["waiters"] == 1)
        self.s.add_message(KEY, "hello", actor="founder")
        p.communicate(timeout=15)
        self.assertEqual(p.returncode, 124)


class ChatHttpTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)
        self.store = self.srv.app.store
        self.t = self.store.upsert({"project": "Chat", "title": "Pick a name", "key": KEY}, actor="chat/claude")["task"]

    def _stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}"}
        h.update(headers or {})
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw) if raw else None

    def post(self, path, body, token=True, **extra):
        h = {"Content-Type": "application/json"}
        if token:
            h["X-CSRF-Token"] = self.srv.app.token
        h.update(extra)
        return self.req("POST", path, body, h)

    def test_message_needs_the_founder_session(self):
        status, j = self.post(f"/api/tasks/{self.t['id']}/message", {"text": "hi"})
        self.assertEqual((status, j["code"]), (401, "login"))
        status, j = self.post(f"/api/tasks/{self.t['id']}/message", {"text": "hi"}, **{"X-Ftask-Session": "nope"})
        self.assertEqual(status, 401)
        self.assertEqual(self.store.get(KEY)["thread"], [])

    def test_message_needs_the_csrf_token(self):
        self.sign_in()
        status, j = self.post(f"/api/tasks/{self.t['id']}/message", {"text": "hi"}, token=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.store.get(KEY)["thread"], [])

    def test_signed_in_message_is_recorded_as_the_founder_from_the_board(self):
        self.sign_in()
        status, j = self.post(f"/api/tasks/{self.t['id']}/message", {"text": "which name?"})
        self.assertEqual(status, 200, j)
        self.assertEqual([(m["kind"], m["by"], m["text"]) for m in j["task"]["thread"]],
                         [("message", "founder", "which name?")])
        ev = [e for e in self.store.task_events(KEY) if e["kind"] == "message"][0]
        self.assertEqual((ev["actor"], ev["detail"]["via"]), ("founder", "ui-session"))
        self.assertFalse(j["notified"])   # no hook installed in this temp setup
        self.assertEqual(self.store.get(KEY)["status"], "open")

    def test_message_validation(self):
        self.sign_in()
        base = f"/api/tasks/{self.t['id']}/message"
        self.assertEqual(self.post(base, {"text": ""})[0], 400)
        self.assertEqual(self.post(base, {"text": 5})[0], 400)
        self.assertEqual(self.post(base, {})[0], 400)
        self.assertEqual(self.post(base, {"text": "x" * (st.LIMITS["message"] + 1)})[0], 400)
        self.assertEqual(self.post("/api/tasks/nonesuch/message", {"text": "hi"})[0], 404)

    def test_notified_is_true_when_a_hook_will_hear_it(self):
        self.sign_in()
        self.write_hook("on-any", "cat >/dev/null\n")
        status, j = self.post(f"/api/tasks/{self.t['id']}/message", {"text": "hi"})
        self.assertTrue(j["notified"])

    def test_read_clears_the_badge_and_reply_shows_in_the_snapshot(self):
        self.sign_in()
        self.store.add_reply(KEY, "answer", actor="chat/claude")
        snap = self.req("GET", "/api/tasks")[1]
        self.assertEqual(snap["tasks"][0]["unread_replies"], 1)
        v = snap["version"]
        status, j = self.post(f"/api/tasks/{self.t['id']}/read", {})
        self.assertEqual((status, j["task"]["unread_replies"], j["changed"]), (200, 0, True))
        snap = self.req("GET", "/api/tasks")[1]
        self.assertEqual(snap["tasks"][0]["unread_replies"], 0)
        self.assertGreater(snap["version"], v)   # the board's version moves, so open tabs refresh
        self.assertEqual(len(snap["tasks"][0]["thread"]), 1)

    def test_read_needs_the_session(self):
        self.store.add_reply(KEY, "answer", actor="chat/claude")
        self.assertEqual(self.post(f"/api/tasks/{self.t['id']}/read", {})[0], 401)
        self.assertEqual(self.store.get(KEY)["unread_replies"], 1)

    def test_streaming_mode_masks_the_thread(self):
        self.sign_in()
        secret = "jordan.blake@example.com"
        self.post(f"/api/tasks/{self.t['id']}/message", {"text": f"send it to {secret}"})
        self.store.add_reply(KEY, f"ok, mailing {secret}", actor="chat/claude")
        _, snap = self.req("GET", "/api/tasks", headers={"X-Ftask-Stream": "1"})
        raw = json.dumps(snap)
        self.assertNotIn(secret, raw)
        self.assertIn(MASK, json.dumps(snap["tasks"][0]["thread"], ensure_ascii=False))
        _, plain = self.req("GET", "/api/tasks")
        self.assertIn(secret, json.dumps(plain))

    def test_page_has_the_chat_box(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/", headers={"Host": f"localhost:{self.port}"})
        html = c.getresponse().read().decode()
        c.close()
        for needle in ("Message the agent", "/message", "reply-new"):
            self.assertIn(needle, html)


class HookSpawnTests(TempDbCase):
    def test_a_message_runs_the_on_any_hook(self):
        s = st.Store(self.db)
        s.upsert({"project": "Chat", "title": "T", "key": KEY}, actor="chat/claude")
        out = self.tmp / "seen"
        self.write_hook("on-any", f'cat > "{out}"\n')
        s.add_message(KEY, "hi there", actor="founder")
        def read():
            try:
                return json.loads(out.read_text())
            except (OSError, ValueError):
                return None
        ev = eventually(read)
        self.assertEqual((ev["kind"], ev["actor"], ev["detail"]["text"]), ("message", "founder", "hi there"))


if __name__ == "__main__":
    unittest.main()
