"""Alerts on the phone, switched on on the board (alerts.Phone): the file it writes, what is news, when it is told, and the routes."""
import http.client
import http.server
import json
import os
import re
import socket
import stat
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from unittest import mock
from urllib.parse import urlsplit

from helpers import TempDbCase, WINDOWS
from ftask import alerts, ask, auth, qr, server
from ftask import store as st

NOON = datetime(2026, 12, 23, 12, tzinfo=timezone.utc).timestamp()


class Took:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return b"{}"


class PhoneCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.file = self.tmp / "config" / "alerts.json"
        saved = {k: os.environ.get(k) for k in ("FTASK_ALERTS", "FTASK_TIMEZONE")}
        os.environ["FTASK_ALERTS"] = str(self.file)
        os.environ["FTASK_TIMEZONE"] = "Europe/London"
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        self.store = st.Store(self.db)
        self.t, self.sent, self.answer = NOON, [], None
        self.p = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        real = urllib.request.OpenerDirector.open

        def never_out(opener, req, *a, **kw):           # no test reaches a real server: what would go out is kept here
            if urlsplit(req if isinstance(req, str) else req.full_url).hostname == "127.0.0.1":
                return real(opener, req, *a, **kw)
            return self.opener(req)
        m = mock.patch.object(urllib.request.OpenerDirector, "open", never_out)
        m.start()
        self.addCleanup(m.stop)
        self.addCleanup(self.back)

    def back(self):
        """Every alert that was given up has ended: none is left to count against the next test."""
        for t in list(alerts._late):
            t.join(30)
            self.assertFalse(t.is_alive())
        del alerts._late[:]

    def opener(self, req, timeout=None):
        self.sent.append(req)
        if isinstance(self.answer, int):
            raise urllib.error.HTTPError(req.full_url, self.answer, "no", {}, None)
        if self.answer:
            raise self.answer
        return Took()

    def on(self, **kw):
        page = self.p.act("on", {})
        if kw:
            page = self.p.act("set", {"what": "all", "quiet": False, **kw})
        self.assertEqual(self.p.look(), "none")
        return page

    def state(self):
        return self.store.get_pref(alerts.STATE)

    def told(self, later=120):
        """How many alerts a round sends, so many seconds on."""
        self.t += later
        n = len(self.sent)
        self.p.look()
        return len(self.sent) - n

    def card(self, key="k", actor="a/b", **kw):
        return self.store.upsert({"project": "P", "title": "Secret title", "key": key, **kw}, actor=actor)["task"]

    def held(self):
        return json.loads(self.file.read_text(encoding="utf-8"))


class SwitchTests(PhoneCase):
    def test_on_makes_a_name_only_its_human_reads_and_a_code_for_the_phone(self):
        self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False})
        page = self.p.act("on", {})
        held = self.held()
        self.assertRegex(held["ntfy_topic"], r"^ftask-[a-z2-9]{16}$")
        self.assertEqual((held["what"], held["on"]), ("all", True))
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual([p.name for p in self.file.parent.iterdir()], ["alerts.json"])         # nothing half-written is left
        self.assertEqual((page["on"], page["what"], page["topic"], page["server"], page["own_server"], page["by_hand"]),
                         (True, "all", held["ntfy_topic"], "ntfy.sh", False, False))
        self.assertEqual(page["link"], f"ntfy://ntfy.sh/{held['ntfy_topic']}?display=ftask")
        self.assertEqual(page["quiet"], "22:00-07:00")
        self.assertTrue(page["qr"].startswith("<svg") and "<script" not in page["qr"])
        self.assertEqual(alerts.load(self.db)["ntfy_topic"], held["ntfy_topic"])

    def test_names_differ_and_cannot_be_guessed(self):
        names = {alerts.new_topic() for _ in range(200)}
        self.assertEqual(len(names), 200)
        self.assertTrue(all(re.fullmatch(r"ftask-[a-km-np-z2-9]{16}", n) for n in names))

    def test_off_keeps_the_name_and_on_again_tells_nothing_old(self):
        name = self.on()["topic"]
        self.assertEqual(self.p.act("off", {}), {"can": True, "on": False, "kept": True})
        self.assertIsNone(alerts.load(self.db))
        self.card()
        self.assertEqual(self.told(), 0)
        self.assertEqual(self.p.look(), "off")
        self.assertEqual(self.p.act("on", {})["topic"], name)          # the phone needs nothing new
        self.assertEqual(self.p.look(), "none")
        self.assertEqual(self.told(), 0, "what came while it was off")
        self.card("k2")
        self.assertEqual(self.told(), 1)

    def test_what_comes_right_after_the_switch_is_told_and_what_came_before_it_is_not(self):
        self.card("before")
        self.p.act("on", {})
        self.card()                                     # before the board has looked once
        self.assertEqual(self.told(), 1)
        self.p.act("off", {})
        self.card("while-off")                          # and no look between off and on
        self.p.act("on", {})
        self.assertEqual(self.told(), 0)
        self.card("k2")
        self.assertEqual(self.told(), 1)
        self.p.act("set", {"what": "all", "quiet": False})         # choosing moves nothing
        self.card("k3")
        self.p.act("set", {"what": "all", "quiet": True})
        self.assertEqual(self.told(), 1)

    def test_a_new_code_is_another_name_and_starts_afresh(self):
        name = self.on()["topic"]
        self.card()
        page = self.p.act("new", {})
        self.assertNotEqual(page["topic"], name)
        self.assertTrue(page["on"])
        self.assertEqual(self.p.look(), "none")
        self.assertEqual(self.told(), 0)
        self.card("k2")
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.sent[-1].full_url, "https://ntfy.sh/" + page["topic"])

    def test_what_they_choose_is_kept_and_checked(self):
        self.on()
        page = self.p.act("set", {"what": "urgent", "quiet": False})
        self.assertEqual((page["what"], page["quiet"], self.held()["quiet"]), ("urgent", "", ""))
        self.assertEqual(self.p.act("set", {"what": "all", "quiet": True})["quiet"], "22:00-07:00")
        for bad in ({}, {"what": "everything"}, {"what": ["all"]}, {"what": None}):
            with self.assertRaises(st.ValidationError):
                self.p.act("set", bad)
        with self.assertRaises(st.ValidationError):
            self.p.act("burn", {})
        self.p.act("off", {})
        with self.assertRaises(st.ValidationError):
            self.p.act("set", {"what": "all"})

    def test_hours_and_other_lines_written_by_hand_stay(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", "quiet": "21:30-08:15", "board_url": "https://b.example/", "mine": 1}))
        page = self.p.page()
        self.assertEqual((page["on"], page["by_hand"], page["what"], page["quiet"]), (True, True, "urgent", "21:30-08:15"))
        page = self.p.act("set", {"what": "all", "quiet": True})
        self.assertEqual((page["by_hand"], page["what"], page["quiet"]), (False, "all", "21:30-08:15"))
        held = self.held()
        self.assertEqual((held["ntfy_topic"], held["board_url"], held["mine"]), ("my-own-long-topic-name", "https://b.example/", 1))

    def test_a_file_it_cannot_read_is_left_alone(self):
        self.file.parent.mkdir()
        for text in ("{not json", "[1, 2]"):
            self.file.write_text(text)
            self.assertFalse(self.p.page()["on"])
            self.assertIn("alerts.json", self.p.page()["broken"])
            for do in ("on", "new", "off", "test", "set"):
                with self.assertRaises(st.ValidationError) as e:
                    self.p.act(do, {"what": "all"})
                self.assertIn(str(self.file), str(e.exception))
            self.assertEqual(self.file.read_text(), text)
            self.assertEqual(self.p.look(), "off")

    def test_a_name_too_short_or_a_server_that_is_no_address_is_not_used(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "short", "what": "all"}))
        self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False, "odd": True})      # the page says a new name is made
        self.assertRegex(self.p.act("on", {})["topic"], "^ftask-")
        for server_ in ("file:///etc/passwd", "ntfy.sh", "https://", "https://[x", "https://ntfy.sh:port", "https://ntfy.sh/?a=b", "https://ntfy.sh/#x",
                        "https://ntfy.sh/a b", "https://ntfy.sh/\r\nX-Evil: 1", "https://example.invalid/ntfy", 7, None):      # a path: the code has no place for it
            self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", "what": "all", "server": server_}))
            self.assertIsNone(alerts.load(self.db), server_)
            self.assertEqual(self.p.look(), "off")
            with self.assertRaises(st.ValidationError):
                self.p.act("on", {})
            with self.assertRaises(st.ValidationError):
                self.p.act("test", {})
        self.assertEqual(self.sent, [])

    def test_a_name_that_could_be_part_of_an_address_is_not_used(self):
        self.file.parent.mkdir()
        for name in ("../../v1/account/x", "name with spaces ok", "name?auth=abcdefgh", "a" * 65, "name\nX-Evil: 1....", "näme-with-ümlauts-x"):
            self.file.write_text(json.dumps({"ntfy_topic": name, "what": "all"}))
            self.assertIsNone(alerts.load(self.db), name)
            self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False, "odd": True})
            with self.assertRaises(st.ValidationError):
                self.p.act("test", {})
        self.assertRegex(self.p.act("on", {})["topic"], "^ftask-")         # turning on gives it a name of the board's own
        self.assertEqual(self.sent, [])

    def test_another_server_is_named_to_the_phone(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", "what": "all", "server": "http://ntfy.home.example:8080/"}))
        page = self.p.page()
        self.assertEqual((page["server"], page["own_server"], page["address"]), ("ntfy.home.example:8080", True, "http://ntfy.home.example:8080"))
        self.assertEqual(page["link"], "ntfy://ntfy.home.example:8080/my-own-long-topic-name?display=ftask&secure=false")
        self.card("before")
        self.p.look()
        self.card()
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.sent[0].full_url, "http://ntfy.home.example:8080/my-own-long-topic-name")

    def test_only_for_the_real_board(self):
        del os.environ["FTASK_ALERTS"]
        self.assertEqual(self.p.page(), {"can": False})
        with self.assertRaises(st.ValidationError):
            self.p.act("on", {})
        self.assertEqual(self.p.look(), "off")
        self.assertFalse(self.file.exists())

    def test_on_air_nothing_of_it_is_shown(self):
        name = self.on()["topic"]
        self.assertEqual(self.p.page(stream=True), {"can": True, "hidden": "stream"})
        self.assertNotIn(name, json.dumps(self.p.page(stream=True)))


class TestAlertTests(PhoneCase):
    def test_a_test_says_only_that_it_is_one(self):
        name = self.on()["topic"]
        self.assertEqual(self.p.act("test", {}), {"ok": True})
        r = self.sent[0]
        self.assertEqual((r.full_url, r.get_method(), r.data.decode()), (f"https://ntfy.sh/{name}", "POST", alerts.TEST))
        with self.assertRaises(st.ValidationError):
            self.p.act("test", {})                  # not one after the other: the server counts them
        self.t += alerts.TEST_GAP
        self.assertEqual(self.p.act("test", {}), {"ok": True})

    def test_a_test_that_does_not_go_says_why(self):
        self.on()
        for answer, words in ((OSError("down"), "could not reach ntfy.sh"), (429, "too many alerts"), (403, "error 403")):
            self.t += alerts.TEST_GAP
            self.answer = answer
            with self.assertRaises(st.ValidationError) as e:
                self.p.act("test", {})
            self.assertIn(words, str(e.exception))
            self.assertNotIn(self.held()["ntfy_topic"], str(e.exception))

    def test_no_test_while_off(self):
        with self.assertRaises(st.ValidationError):
            self.p.act("test", {})
        self.on()
        self.p.act("off", {})
        with self.assertRaises(st.ValidationError):
            self.p.act("test", {})
        self.assertEqual(self.sent, [])


class NewsTests(PhoneCase):
    def test_a_new_task_is_told_once_and_says_nothing(self):
        self.card("before")
        name = self.on()["topic"]
        self.assertEqual(self.told(), 0)                # what was there already is not news
        self.card()
        self.card("k2")
        self.assertEqual([self.told(), self.told()], [1, 0])
        r = self.sent[0]
        self.assertEqual((r.data.decode(), r.get_method(), r.full_url), (alerts.NEWS["all"], "POST", f"https://ntfy.sh/{name}"))
        self.assertEqual(r.get_header("Priority"), "high")
        self.assertNotIn("Secret", str(r.header_items()) + r.data.decode())
        self.assertIsNone(r.get_header("Click"))

    def test_what_is_news(self):
        self.on()
        for what, make in {
            "their own": lambda: self.card("mine", actor="founder"),
            "a notice": lambda: self.card("n", kind="notice"),
            "waiting": lambda: self.card("w", waiting_on="the bank"),
            "agents' own": lambda: self.card("ag", project="Agents"),
            "answered already": lambda: (self.card("quick"), self.store.set_status("quick", "done", actor="founder")),
            "a changed card": lambda: self.card("before", why="more"),
        }.items():
            if what == "a changed card":
                self.card("before")
                self.told()
            make()
            self.assertEqual(self.told(), 0, what)
        self.store.set_status("w", "open", actor="a/b")
        self.assertEqual(self.told(), 1, "came back")
        self.store.add_reply("w", "Look again", actor="a/b")
        self.assertEqual(self.told(), 1, "a reply")
        self.store.add_reply("w", "And again", actor="a/b")
        self.store.mark_read("w", actor="founder")
        self.assertEqual(self.told(), 0, "a reply they have read")
        seen = self.store.add_reply("w", "One more", actor="a/b")
        self.store.add_reply("w", "Came while their page was saying that it had shown the one before", actor="a/b")
        self.store.mark_read("w", actor="founder", upto=seen["seq"])
        self.assertEqual(self.told(), 1, "a reply after the one they have read")
        self.store.add_reply("n", "About your question", actor="a/b")
        self.assertEqual(self.told(), 1, "a reply on a notice")
        self.card("q", project="Agents", steps=[{"text": "Pick", "choices": ["a", "b"]}])
        self.assertEqual(self.told(), 1, "an agents' own task that asks")
        step = lambda text: [{"text": "Approve", "value": text, "approve": True}]      # noqa: E731
        self.card("ap", steps=step("one"))
        self.told()
        self.store.set_approval("ap", 0, "as_written")
        self.assertEqual(self.told(), 0)
        self.card("ap", steps=step("two"))
        self.assertEqual(self.told(), 1, "an approved text that changed")

    def test_a_task_they_opened_is_not_news(self):
        self.on()
        self.card()
        self.store.record_open("k", actor="founder")
        self.assertEqual(self.told(), 0)

    def test_a_question_added_to_a_task_they_know_is_news(self):
        self.on()
        self.card(steps=["Read this"])
        self.assertEqual(self.told(), 1)
        self.store.record_open("k", actor="founder")
        ask = {"text": "Which one?", "choices": ["a", "b"]}
        self.card(steps=["Read this", ask])
        self.assertEqual(self.told(), 1, "a question")
        self.card(steps=["Read this, please", ask])
        self.assertEqual(self.told(), 0, "the same question")
        self.card(steps=["Read this, please", ask, {"text": "Approve", "value": "Dear X", "approve": True}])
        self.assertEqual(self.told(), 1, "a text to approve")
        self.card(steps=["Read this, please", ask, {"text": "Approve", "value": "Dear X", "approve": True}, {"text": "Send the export", "upload": True}])
        self.assertEqual(self.told(), 1, "a file asked for in a step")
        self.card(upload=True)
        self.assertEqual(self.told(), 1, "a file asked for on the task")
        self.card(upload=False)
        self.assertEqual(self.told(), 0, "asked for no more")
        self.card("ag", project="Agents", steps=["Do it"])
        self.assertEqual(self.told(), 0)
        self.card("ag", project="Agents", steps=["Do it", ask])
        self.assertEqual(self.told(), 1, "an agents' own task that asks now")
        ev = [json.loads(r["detail"]) for r in self.store._conn().execute("SELECT detail FROM events WHERE kind='updated' ORDER BY seq")]
        self.assertEqual([e.get("asks", False) for e in ev], [True, False, True, True, True, False, True])

    def test_a_question_that_changed_is_asked_again(self):
        self.on()
        day = lambda *days: [{"text": "Choose a day", "choices": list(days)}]      # noqa: E731
        self.card(steps=day("Monday", "Tuesday"))
        self.assertEqual(self.told(), 1)
        self.store.set_answer("k", 0, ["Monday"], actor="founder")
        self.card(steps=day("Wednesday", "Thursday"))
        self.assertEqual(self.told(), 1, "their answer was to other choices")
        self.store.record_open("k", actor="founder")
        ok = lambda *texts: [{"text": "Approve", "value": t, "approve": True} for t in texts]      # noqa: E731
        self.card("ap", steps=ok("Dear A"))
        self.assertEqual(self.told(), 1)
        self.store.record_open("ap", actor="founder")
        self.card("ap", steps=ok("Dear A", "Dear B"))
        self.assertEqual(self.told(), 1, "a second text to approve under the same words")
        self.card("ap", steps=ok("Dear A", "Dear A"))
        self.assertEqual(self.told(), 1, "the same text once more")
        self.card("ap", steps=ok("Dear A"))
        self.assertEqual(self.told(), 0, "one question fewer")

    def test_what_they_ask_themselves_is_not_news_and_the_answer_is(self):
        self.assertEqual(alerts.OWN, (auth.FOUNDER, ask.ACTOR))
        self.on()
        a = ask.create(self.store, "Please look into the logs", "", (), "n1", {})
        self.assertEqual(self.told(), 0)
        self.store.add_reply(a["id"], "Here is what I found", actor="a/b")
        self.assertEqual(self.told(), 1)
        ask.follow_up(self.store, a["id"], "And the other one?", ())
        self.assertEqual(self.told(), 0)
        self.store.mark_seen(a["id"], "a/b")
        self.store.set_status(a["id"], "done", actor="a/b")
        ask.follow_up(self.store, a["id"], "One more thing", ())       # the Ask page opens it again for them
        self.assertEqual(self.told(), 0)

    def test_a_chat_moved_to_an_ask_keeps_what_was_unread_and_adds_nothing(self):
        self.on()
        self.card()
        seen = self.store.add_reply("k", "First", actor="a/b")["seq"]
        self.assertEqual(self.told(), 1)
        self.store.mark_read("k", actor="founder")
        moved = ask.from_task(self.store, "k", "a" * 12, upto=seen)           # all read, and nothing typed
        self.assertEqual(self.told(), 0, "the ask they made by moving the chat")
        self.card("k2")
        seen = self.store.add_reply("k2", "First", actor="a/b")["seq"]
        self.assertEqual(self.told(), 1)
        self.store.mark_read("k2", actor="founder")
        self.store.add_reply("k2", "Came while they were typing", actor="a/b")
        moved = ask.from_task(self.store, "k2", "b" * 12, "Tell me more", upto=seen)
        self.assertEqual(self.store.get(moved["ask"])["unread_replies"], 1)     # the board says so
        self.assertEqual(self.told(), 1, "the reply they had not seen is unread in the ask")
        self.store.mark_read(moved["ask"], actor="founder")
        self.store.add_reply(moved["ask"], "More", actor="a/b")
        self.assertEqual(self.told(), 1)

    def test_a_reply_counts_where_its_chat_is_now(self):
        self.on()
        self.card("ag", project="Agents", steps=["Do it"])
        seen = self.store.add_reply("ag", "First", actor="a/b")["seq"]
        self.assertEqual(self.told(), 0, "the agents' own task, which asks nothing")
        self.store.mark_read("ag", actor="founder")
        self.store.add_reply("ag", "Came while they were typing", actor="a/b")
        moved = ask.from_task(self.store, "ag", "c" * 12, "Tell me more", upto=seen)
        self.assertEqual(self.store.get(moved["ask"])["unread_replies"], 1)
        self.assertEqual(self.told(), 1, "unread in the ask, and the ask is theirs")
        self.p.act("set", {"what": "urgent", "quiet": False})
        self.card("u", priority=5)
        seen = self.store.add_reply("u", "First", actor="a/b")["seq"]
        self.assertEqual(self.told(), 1)
        self.store.mark_read("u", actor="founder")
        self.store.add_reply("u", "Later", actor="a/b")
        moved = ask.from_task(self.store, "u", "d" * 12, "Go on", upto=seen)
        self.assertGreater(self.store.get(moved["ask"])["priority"], 10)
        self.assertEqual(self.store.get(moved["ask"])["unread_replies"], 1)
        self.assertEqual(self.told(), 0, "the ask it is in now is not urgent")

    def test_a_reply_moved_away_unread_is_not_hidden_by_a_later_one_they_read(self):
        self.on()
        self.card()
        seen = self.store.add_reply("k", "First", actor="a/b")["seq"]
        self.assertEqual(self.told(), 1)
        self.store.mark_read("k", actor="founder")
        self.store.add_reply("k", "Came while they were typing", actor="a/b")
        moved = ask.from_task(self.store, "k", "e" * 12, "Tell me more", upto=seen)
        if self.store.get("k")["status"] == "open":
            self.store.set_status("k", "done", actor="founder")
        self.store.set_status("k", "open", actor="founder")     # they open the task again: what comes now is its own chat once more
        self.store.add_reply("k", "Back on the task", actor="a/b")
        self.store.mark_read("k", actor="founder")          # all of it before the board looks again
        self.assertEqual((self.store.get("k")["unread_replies"], self.store.get(moved["ask"])["unread_replies"]), (0, 1))
        self.assertEqual(self.told(), 1, "unread in the ask")

    def test_an_answer_lost_to_a_new_step_is_asked_for_again(self):
        self.on()
        q = {"text": "Which one?", "choices": ["a", "b"]}
        self.card(steps=[q])
        self.assertEqual(self.told(), 1)
        self.store.set_answer("k", 0, ["a"], actor="founder")
        self.card(steps=[q, "Then file it"])
        self.assertFalse(self.store.get("k")["answers"])
        self.assertEqual(self.told(), 1, "their answer went with the old steps: the question is open again")
        self.store.set_answer("k", 0, ["a"], actor="founder")
        self.card(steps=[q, "Then file it away"])
        self.assertTrue(self.store.get("k")["answers"])
        self.assertEqual(self.told(), 0, "the answer stays: nothing is asked")
        self.card("d", steps=[q, q, "Then file it"])
        self.assertEqual(self.told(), 1)
        self.store.set_answer("d", 0, ["a"], actor="founder")
        self.card("d", steps=[q, q, "Then file it away"])
        self.assertEqual(self.told(), 0, "the same question twice, one answered: the other was open before, too")
        self.card("d", steps=[q, q, "Then file it away", "And tell me"])
        self.assertEqual(self.told(), 1, "now the answer went, and both are open")

    def test_a_changed_file_that_ends_an_approval_is_news(self):
        self.on()
        path = self.tmp / "quote.pdf"
        def attach(text):
            path.write_text(text)
            return self.store.attach_path("k", str(path), by="a/b")["file"]["id"]
        self.card(steps=[{"text": "Approve", "value": "Dear Ann", "approve": True}])
        attach("one")
        self.assertEqual(self.told(), 1)
        attach("two")
        self.assertEqual(self.told(), 0, "nothing was decided yet: the card asks what it asked")
        self.store.set_approval("k", 0, "as_written")
        attach("two")
        self.assertEqual(self.told(), 0, "the same file again: the approval stands")
        attach("three")
        self.assertEqual(self.store.get("k")["answers"][0]["decision"], "stale")
        self.assertEqual(self.told(), 1, "another file in its place: they are asked again")
        attach("four")
        self.assertEqual(self.told(), 0, "it was to be decided again already")
        self.store.set_approval("k", 0, "as_written")
        self.store.remove_file(self.store.get("k")["files"][0]["id"], actor="a/b")
        self.assertEqual(self.store.get("k")["answers"][0]["decision"], "stale")
        self.assertEqual(self.told(), 1, "the file taken away: they are asked again")
        self.assertEqual([(e["actor"], e["detail"]["approvals_cleared"]) for e in self.store.task_events("k") if e["kind"] == "updated"],
                         [("a/b", [1])] * 2)

    def test_another_file_asked_for_is_news(self):
        self.on()
        up = lambda label, accept=None: [{"text": "Send the file", "upload": True, "label": label, **({"accept": accept} if accept else {})}]      # noqa: E731
        self.card(steps=up("Invoice"))
        self.assertEqual(self.told(), 1)
        self.store.record_open("k", actor="founder")
        self.card(steps=up("Bank statement"))
        self.assertEqual(self.told(), 1, "the same words, another file")
        self.store.record_open("k", actor="founder")
        self.card(steps=up("Bank statement", ".csv"))
        self.assertEqual(self.told(), 1, "another kind of file")
        self.card("t", upload=True, upload_label="Invoice")
        self.assertEqual(self.told(), 1)
        self.store.record_open("t", actor="founder")
        self.card("t", upload_label="Bank statement")
        self.assertEqual(self.told(), 1, "on the task itself")
        self.store.record_open("t", actor="founder")
        self.card("t", upload=False, upload_label="Nothing")
        self.assertEqual(self.told(), 0, "asked for no more")

    def test_opening_the_card_is_not_reading_a_reply_that_came_as_it_opened(self):
        self.on()
        self.card()
        self.assertEqual(self.told(), 1)
        self.store.add_reply("k", "Look again", actor="a/b")
        self.store.record_open("k", actor="founder")    # their page says "opened" after the reply came, and shows the task as it was before
        self.assertEqual(self.told(), 1)
        self.store.add_reply("k", "And again", actor="a/b")
        self.store.add_message("k", "Thanks", actor="founder")
        self.assertEqual(self.told(), 0, "they wrote back: they were in the thread")
        self.store.add_reply("k", "Once more", actor="a/b")
        self.assertEqual(self.told(), 1)

    def test_only_urgent(self):
        self.on(what="urgent")
        self.card()
        self.assertEqual(self.told(), 0)
        self.card("u", priority=10)
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.sent[0].data.decode(), alerts.NEWS["urgent"])
        self.card(priority=5)
        self.assertEqual(self.told(), 1, "one that became urgent")
        self.store.record_open("k", actor="founder")
        self.card(priority=9)
        self.assertEqual(self.told(), 0, "it was urgent already, and they have seen it")
        self.card(priority=40)
        self.card(priority=10)
        self.assertEqual(self.told(), 1, "urgent again")

    def test_urgent_counts_from_when_it_became_so(self):
        self.on(what="urgent")
        self.card()
        self.assertEqual(self.told(), 0)
        self.card(priority=5)
        self.store.record_open("k", actor="founder")
        self.card(priority=9)                           # all three before the board looks again
        self.assertEqual(self.told(), 0, "they opened it after it became urgent; the later change did not make it so")
        self.card("h")
        self.card("h", actor="founder", priority=5)
        self.assertEqual(self.told(), 0, "made urgent by themselves")

    def test_urgent_is_what_the_file_says_it_is(self):
        self.on(what="urgent")
        self.file.write_text(json.dumps({**self.held(), "max_priority": 30}))
        self.card(priority=30)
        self.assertEqual(self.told(), 1)
        self.card("k2", priority=31)
        self.assertEqual(self.told(), 0)

    def test_many_ordinary_tasks_do_not_hide_an_urgent_one(self):
        self.on(what="urgent")
        for i in range(120):
            self.card(f"k{i}")
        self.card("u", priority=5)
        self.assertEqual(self.told(), 1)

    def test_the_tap_opens_the_board_when_the_file_names_it(self):
        self.on()
        self.file.write_text(json.dumps({**self.held(), "board_url": "https://board.example/"}))
        self.card()
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.sent[0].get_header("Click"), "https://board.example/")
        for i, bad in enumerate(("javascript:alert(1)", "board.example", "https://board.example/\r\nX-Evil: 1", "https://b.example/a b", "https://", 7, ["x"], "https://b.example/" + "a" * 500)):
            self.file.write_text(json.dumps({**self.held(), "board_url": bad}))
            self.card(f"k{i}")
            self.assertEqual(self.told(), 1, bad)       # the alert goes all the same, and opens the app
            self.assertIsNone(self.sent[-1].get_header("Click"), bad)


class WhenTests(PhoneCase):
    def test_at_most_one_in_the_gap_and_the_rest_in_one_more(self):
        self.on()
        self.card()
        self.assertEqual(self.told(), 1)
        self.card("k2")
        self.card("k3")
        self.assertEqual(self.told(later=60), 0)
        self.assertEqual(self.p.look(), "wait")
        self.assertEqual(self.told(later=60), 1)
        self.assertEqual(self.told(), 0)

    def test_the_gap_is_the_files(self):
        self.on()
        self.file.write_text(json.dumps({**self.held(), "min_gap_s": 10}))
        self.card()
        self.assertEqual(self.told(), 1)
        self.card("k2")
        self.assertEqual(self.told(later=10), 1)
        self.file.write_text(json.dumps({**self.held(), "min_gap_s": "soon", "max_priority": None}))     # written by hand, and wrongly
        self.card("k3")
        self.assertEqual([self.told(later=100), self.told(later=20)], [0, 1])

    def test_nothing_at_night_and_in_the_morning_only_what_is_still_news(self):
        self.on(quiet=True)
        night = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc).timestamp()
        self.t = night
        self.card()
        self.card("read")
        self.assertEqual(self.told(), 0)
        self.assertEqual(self.p.look(), "quiet")
        self.t = datetime(2026, 12, 24, 6, 59, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.told(later=0), 0)
        self.assertEqual(self.told(later=60), 1, "at seven")
        self.assertEqual(self.sent[0].get_header("At"), None)       # the server holds nothing: it is sent when the night is over
        self.assertEqual(self.told(), 0)

    def test_what_they_dealt_with_in_the_night_is_not_told_in_the_morning(self):
        self.on(quiet=True)
        self.t = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc).timestamp()
        self.card()
        self.told()
        self.store.set_status("k", "done", actor="founder")
        self.t = datetime(2026, 12, 24, 7, 1, tzinfo=timezone.utc).timestamp()
        self.assertEqual(self.told(later=0), 0)
        self.assertEqual(self.p.look(), "none")

    def test_without_quiet_hours_the_night_is_told(self):
        self.on(quiet=False)
        self.t = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc).timestamp()
        self.card()
        self.assertEqual(self.told(), 1)

    def test_a_failure_is_tried_again_ever_later_and_the_page_says_so(self):
        name = self.on()["topic"]
        self.card()
        self.answer = OSError("down")
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.p.look(), "wait")
        self.assertIn("could not reach ntfy.sh", self.p.page()["trouble"])
        self.assertEqual([self.told(later=120), self.told(later=120)], [0, 1])          # 240 s after the first failure
        self.assertEqual([self.told(later=400), self.told(later=80)], [0, 1])           # 480 s after the second
        self.assertEqual([self.told(later=590), self.told(later=10)], [0, 1])           # never longer than ten minutes
        self.answer = 429
        self.assertEqual(self.told(later=600), 1)
        self.assertIn("too many alerts", self.p.page()["trouble"])
        self.answer = None
        self.assertEqual(self.told(later=600), 1)
        self.assertEqual(self.p.page()["trouble"], "")
        self.assertEqual(self.told(later=600), 0)
        self.assertNotIn(name, json.dumps(self.state()))            # the name is in one file only
        self.assertFalse((self.data_dir / "alerts-state.json").exists())

    def test_a_gap_of_nothing_does_not_hammer_a_server_that_is_down(self):
        self.on()
        self.file.write_text(json.dumps({**self.held(), "min_gap_s": 0}))
        self.card()
        self.answer = OSError("down")
        self.assertEqual(self.told(later=1), 1)
        self.assertEqual([self.told(later=5), self.told(later=50), self.told(later=5)], [0, 0, 1])     # a minute, then two, ...
        self.answer = None
        self.assertEqual(self.told(later=120), 1)
        self.card("k2")
        self.assertEqual(self.told(later=1), 1, "and no gap at all when it works, as the file says")

    def test_two_boards_on_one_database_tell_once(self):
        self.on()
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.card()
        self.t += 120
        self.assertEqual([self.p.look(), other.look()], ["sent", "none"])
        self.assertEqual(len(self.sent), 1)

    def slow(self, phone, fail=False, do=None):
        """This board's alert is on its way until `go` is set."""
        there, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        long = mock.patch.object(alerts, "DEADLINE", 600)       # the test says when the server answers, never the clock
        long.start()
        self.addCleanup(long.stop)

        def opener(req, timeout=None):
            self.sent.append(req)
            there.set()
            go.wait(60)
            if fail:
                raise OSError("down")
            return Took()
        phone.opener = opener
        said = []
        t = threading.Thread(target=lambda: said.append(do(phone) if do else phone.look()), daemon=True)
        t.start()
        self.assertTrue(there.wait(30))
        return go, t, said

    def test_two_boards_at_the_same_moment_tell_once(self):
        self.on()
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.card()
        self.t += 120
        go, t, said = self.slow(self.p)
        self.assertEqual(other.look(), "wait")          # the first took it before it sent
        self.assertNotIn(self.held()["ntfy_topic"], json.dumps(self.state()))
        go.set()
        t.join(10)
        self.assertEqual((said, len(self.sent)), (["sent"], 1))
        self.assertEqual(other.look(), "none")
        self.assertEqual(sorted(self.state()), ["failed", "last", "mark", "seq"])

    def test_an_alert_one_board_could_not_send_is_sent_by_whichever_looks_next(self):
        self.on()
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.card()
        self.t += 120
        go, t, said = self.slow(self.p, fail=True)
        self.assertEqual(other.look(), "wait")
        go.set()
        t.join(10)
        self.assertEqual(said, ["failed"])
        self.assertEqual(other.look(), "wait")
        self.t += 240
        self.assertEqual(other.look(), "sent")
        self.assertEqual(self.p.look(), "none")

    def test_a_board_that_stopped_while_its_alert_was_on_its_way_loses_none(self):
        self.on()
        self.card()
        self.t += 120

        with mock.patch.object(alerts.Phone, "_settle", side_effect=KeyboardInterrupt):     # it never comes back to say what became of the alert
            with self.assertRaises(KeyboardInterrupt):
                self.p.look()
        self.sent.clear()                               # whether that one reached the phone, nobody knows
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.assertEqual(other.look(), "wait")
        self.t += alerts.TAKEN - 1
        self.assertEqual(other.look(), "wait")
        self.t += 1
        self.assertEqual((other.look(), len(self.sent)), ("sent", 1))
        self.assertEqual(other.look(), "none")

    def test_a_database_too_busy_to_hear_that_the_alert_went_hears_it_at_the_next_look(self):
        self.on()
        self.card()
        self.t += 120
        real, calls = alerts.Phone._put, []

        def busy(c, s):
            calls.append(s)
            if len(calls) == 2:                          # the first write takes the alert, the second says it went
                raise st.DatabaseBusy("database is busy")
            return real(c, s)
        with mock.patch.object(alerts.Phone, "_put", staticmethod(busy)):
            with self.assertRaises(st.DatabaseBusy):
                self.p.look()
        self.assertEqual(len(self.sent), 1)
        self.assertIn("taken", self.state())
        self.t += alerts.TAKEN + 1                       # long enough for another board to take it over, had this one not come back
        self.assertEqual((self.p.look(), len(self.sent)), ("none", 1))
        self.assertNotIn("taken", self.state())
        self.card("k2")
        self.assertEqual(self.told(), 1)

    def test_switched_off_while_an_alert_is_on_its_way(self):
        self.on()
        self.card()
        self.t += 120
        go, t, said = self.slow(self.p)
        begun, off, order = threading.Event(), threading.Event(), []

        def switch():
            begun.set()
            self.p.act("off", {})
            order.append("off")
            off.set()
        threading.Thread(target=switch, daemon=True).start()
        self.assertTrue(begun.wait(30))
        self.assertFalse(off.wait(0.3), "off waits for what is on its way: after it nothing more goes to that name")
        order.append("answered")
        go.set()
        self.assertTrue(off.wait(30))
        t.join(30)
        self.assertEqual((order, said, len(self.sent)), (["answered", "off"], ["sent"], 1))
        self.assertIsNone(self.state())
        self.card("k2")
        self.assertEqual(self.told(), 0)
        self.assertEqual(self.p.look(), "off")
        self.assertEqual(self.p.act("on", {})["on"], True)
        self.assertEqual(self.p.look(), "none")

    def test_a_test_alert_waits_its_turn_and_off_waits_for_it(self):
        self.on()
        go, t, said = self.slow(self.p, do=lambda p: p.act("test", {}))
        off = threading.Event()
        threading.Thread(target=lambda: (self.p.act("off", {}), off.set()), daemon=True).start()
        self.assertFalse(off.wait(0.3))
        go.set()
        self.assertTrue(off.wait(30))
        t.join(30)
        self.assertEqual(said, [{"ok": True}])
        with self.assertRaises(st.ValidationError):
            self.p.act("test", {})                      # off has answered: no test goes to that name
        self.assertEqual(len(self.sent), 1)

    def test_switched_off_on_a_second_board_while_an_alert_is_on_its_way(self):
        self.on()
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.card()
        self.t += 120
        go, t, said = self.slow(self.p, fail=True)
        other.act("off", {})                            # another lock: it does not wait
        go.set()
        t.join(30)
        self.assertEqual(said, ["failed"])
        self.assertIsNone(self.state(), "what failed is not kept for a phone that was switched off")
        self.assertEqual([self.p.look(), other.look()], ["off", "off"])

    def test_switched_off_in_the_file_just_before_it_would_go(self):
        self.on()
        self.card()
        self.t += 120
        weigh = self.p._weigh

        def then_off(*a):
            out = weigh(*a)
            self.file.write_text(json.dumps({**self.held(), "on": False}))      # by hand, or by a second board
            return out
        self.p._weigh = then_off
        self.assertEqual((self.p.look(), self.sent), ("off", []))
        self.assertNotIn("taken", self.state() or {})

    def test_a_board_that_saw_it_off_cannot_lose_what_came_after_another_switched_it_on(self):
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.on()
        self.file.write_text(json.dumps({**self.held(), "on": False}))      # off, and the database still holds how far it was told
        real, asked = alerts.load, []

        def a_moment_ago(path=None):
            asked.append(path)
            if len(asked) > 1:
                return real(path)
            other.act("on", {})                         # after this board read the file as off, the other switches it on
            self.card()
            return None
        with mock.patch.object(alerts, "load", a_moment_ago):
            self.assertEqual(self.p.look(), "off")      # and throws away what the other had written down
        self.assertIsNone(self.state())
        self.t += 120
        self.assertEqual(([other.look(), other.look()], len(self.sent)), (["start", "sent"], 1), "the file says since when: nothing is left out")

    def test_the_switch_of_one_board_cannot_lose_what_came_after_the_switch_of_another(self):
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.on()
        late = self.p._from_here

        def paused(cfg):                                # this board has written "off" to the file, and only now comes to the database
            other.act("on", {})
            self.card()
            return late(cfg)
        self.p._from_here = paused
        self.p.act("off", {})
        self.assertTrue(self.held()["on"])
        self.t += 120
        self.assertEqual(([other.look(), other.look()], len(self.sent)), (["start", "sent"], 1))

    def test_a_board_that_saw_the_old_name_cannot_lose_what_came_after_a_new_code(self):
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.on()
        old, real, asked = alerts.load(self.db), alerts.load, []

        def a_moment_ago(path=None):
            asked.append(path)
            if len(asked) > 1:
                return real(path)
            other.act("new", {})
            self.card()
            return old
        with mock.patch.object(alerts, "load", a_moment_ago):
            self.assertEqual(self.p.look(), "start")    # for the old name, over what the other had written down for the new one
        self.t += 120
        self.assertEqual(([self.p.look(), self.p.look()], len(self.sent)), (["start", "sent"], 1))
        self.assertIn(self.held()["ntfy_topic"], self.sent[0].full_url)

    def busy_on(self):
        """Switched on while the database is too busy to hear of it: only the file says so."""
        real, calls = alerts.Phone._put, []

        def busy(c, s):
            calls.append(s)
            if len(calls) == 1:
                raise st.DatabaseBusy("database is busy")
            return real(c, s)
        with mock.patch.object(alerts.Phone, "_put", staticmethod(busy)):
            self.assertTrue(self.p.act("on", {})["on"])
        self.assertEqual(len(calls), 1)
        self.assertIsNone(self.state())

    def test_switched_on_while_the_database_is_busy_still_tells_what_comes_next(self):
        self.card("before")
        self.busy_on()
        self.assertEqual(([self.p.look(), self.p.look()], self.sent), (["start", "none"], []), "what was there before the switch is not news")
        self.card()
        self.assertEqual(self.told(), 1)

    def test_switched_on_while_the_database_is_busy_and_a_task_comes_before_the_next_look(self):
        self.busy_on()
        self.card()
        self.assertEqual(([self.p.look(), self.p.look()], len(self.sent)), (["start", "sent"], 1))

    def test_switched_on_while_the_database_is_busy_and_the_board_is_started_again(self):
        self.busy_on()
        self.card()
        again = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)       # nothing was kept in the board that stopped
        self.assertEqual(([again.look(), again.look()], len(self.sent)), (["start", "sent"], 1))

    def test_switched_on_while_the_database_is_busy_and_a_choice_made_before_the_next_look(self):
        self.busy_on()
        self.card()
        self.p.act("set", {"what": "all", "quiet": False})
        self.assertEqual(self.state()["seq"], self.held()["since"])
        self.assertEqual((self.p.look(), len(self.sent)), ("sent", 1))

    def test_switched_on_while_the_database_is_busy_then_off_and_on_again_on_another_board(self):
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.busy_on()
        first = self.held()
        other.act("off", {})
        self.card()                                     # while it is off
        other.act("on", {})
        self.assertEqual(self.held()["ntfy_topic"], first["ntfy_topic"])
        self.assertNotEqual((self.held()["turn"], self.held()["since"]), (first["turn"], first["since"]))
        self.assertEqual(self.told(), 0, "what came while it was off is not told: this is another switching-on")
        self.card("k2")
        self.assertEqual(self.told(), 1)

    def test_a_choice_on_a_file_without_a_turn_moves_nothing(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", "what": "all", "quiet": ""}))      # written by hand, for the board to tell
        self.assertEqual([self.p.look(), self.p.look()], ["start", "none"])
        self.card()
        self.p.act("set", {"what": "all", "quiet": True})      # before the board has told of the task
        self.assertNotIn("turn", self.held())
        self.t = NOON
        self.assertEqual(self.told(), 1, "still to be told")

    def test_on_while_it_is_on_changes_nothing(self):
        self.on()
        first = self.held()
        self.card()
        self.assertEqual(self.p.act("on", {})["on"], True)
        self.assertEqual(self.held(), first)
        self.assertEqual(self.told(), 1)

    def test_a_server_that_never_answers_does_not_hold_the_switch(self):
        self.on()
        self.card()
        self.t += 120
        found, begun = threading.Event(), []
        self.addCleanup(found.set)

        def stuck(req, timeout=None):
            begun.append(req)
            found.wait(120)                             # the name is looked up, for as long as that takes
            req.gate.leave()                            # as the connection asks, before a byte goes
            self.sent.append(req)
            return Took()
        self.p.opener = stuck
        with mock.patch.object(alerts, "DEADLINE", 0.2):
            began = time.monotonic()
            self.assertEqual(self.p.look(), "failed")
            self.assertIn("could not reach ntfy.sh", self.p.page()["trouble"])
            with self.assertRaises(st.ValidationError) as e:
                self.p.act("test", {})
            self.assertIn("could not reach", str(e.exception))
            self.assertEqual(self.p.act("off", {})["on"], False)
            self.assertLess(time.monotonic() - began, 60, "none of it waited for the server")
            self.assertFalse(found.is_set())
            cfg = {**alerts.DEFAULTS, "ntfy_topic": "my-own-long-topic-name"}
            for _ in range(alerts.MOST - 2):
                self.assertEqual(alerts._send(cfg, "x", opener=stuck), "TimeoutError")
            self.assertEqual(len(alerts._late), alerts.MOST)
            self.assertEqual(alerts._send(cfg, "x", opener=stuck), "TimeoutError")
            self.assertEqual(len(alerts._late), alerts.MOST, "with so many still out, no more are begun")
            for _ in range(200):                        # however slow the computer: every one that was begun has reached the opener
                if len(begun) == alerts.MOST:
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            self.assertEqual(len(begun), alerts.MOST)
        found.set()
        self.back()
        self.assertEqual(self.sent, [], "found after Turn off had answered: nothing goes to that name any more")
        self.assertEqual(alerts._send(cfg, "x", opener=self.opener), "")       # and alerts go again

    def test_a_file_that_cannot_be_written_changes_nothing(self):
        self.on()
        self.card()
        with mock.patch.object(alerts, "_write", side_effect=PermissionError(13, "in use")):
            for do in ("off", "new"):
                with self.assertRaises(PermissionError):
                    self.p.act(do, {"what": "all"})
        self.assertTrue(self.p.page()["on"])
        self.assertEqual(self.told(), 1, "still on, and the task that waited is told")

    def test_the_clock_put_back_does_not_shorten_the_gap(self):
        self.on()
        self.card()
        self.assertEqual(self.told(), 1)
        self.t -= 1000
        self.card("k2")
        self.assertEqual(self.p.look(), "wait")
        self.assertEqual([self.told(later=119), self.told(later=1)], [0, 1])

    def test_a_long_gap_in_the_file_is_kept(self):
        self.on()
        self.file.write_text(json.dumps({**self.held(), "min_gap_s": 3600}))
        self.card()
        self.assertEqual(self.told(), 1)
        self.card("k2")
        self.assertEqual([self.told(later=700), self.told(later=2800), self.told(later=100)], [0, 0, 1])

    def test_what_it_kept_is_checked_before_it_is_used(self):
        self.on()
        good = self.state()
        self.card()
        for bad in ("nonsense", ["a"], {"seq": "7", "mark": good["mark"]}, {"seq": True, "mark": good["mark"]}, {"seq": -1, "mark": good["mark"]},
                    {"seq": 10 ** 9, "mark": good["mark"]}, {"seq": good["seq"]}, {"seq": good["seq"], "mark": 7}):
            self.store.set_pref(alerts.STATE, bad)
            self.assertEqual(self.p.look(), "start", bad)       # from where it was switched on, as the file says
            self.assertEqual(self.told(), 1, "what came since and is still unseen is told again rather than left out")
        self.store.record_open("k", actor="founder")
        self.store.set_pref(alerts.STATE, "nonsense")
        self.assertEqual((self.p.look(), self.told()), ("start", 0))
        for more in ({"failed": "bad", "last": "soon"}, {"failed": -3, "last": float("inf")}, {"failed": None, "last": float("nan")},
                     {"failed": 2.5, "last": None, "why": 7}, {"failed": [], "last": True}, {"taken": "x"}, {"taken": self.t + 10 ** 6, "by": 3}):
            self.card("k" + str(len(self.sent)))
            self.store.set_pref(alerts.STATE, {**self.state(), **more})
            self.assertEqual(self.told(), 1, more)
            self.assertEqual(self.p.page()["trouble"], "")
        self.store.set_pref(alerts.STATE, {**self.state(), "failed": "bad", "why": 7})
        self.assertEqual(self.p.page()["trouble"], "")

    def test_only_what_came_up_to_the_look_is_looked_at_and_only_the_new_events_are_read(self):
        self.on()
        first = self.state()["seq"]
        self.card()
        upto = first + 1                                # the task; the reply and their "done" come after
        self.store.add_reply("k", "Later", actor="a/b")
        self.store.set_status("k", "done", actor="founder")
        c = self.store._conn()
        try:
            self.assertFalse(self.p._news(c, first, upto, "all", 10))          # the task is closed, and the reply came after `upto`
            self.assertTrue(self.p._news(c, first, upto + 5, "all", 10))
            for what in alerts.WHAT:
                plan = " ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + alerts._since(what), (first, upto, *alerts.OWN)))
                self.assertIn("USING INTEGER PRIMARY KEY (rowid>? AND rowid<?)", plan)
                self.assertNotIn("idx_events", plan)
        finally:
            c.close()


class ByHandTests(PhoneCase):
    """A file written by hand, without "what": as before the board had the switch."""

    def setUp(self):
        super().setUp()
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name"}))

    def test_the_board_tells_nothing_and_the_program_that_adds_the_task_does(self):
        self.assertFalse(alerts.by_board(alerts.load(self.db)))
        self.card()
        self.assertEqual(self.sent, [])
        self.card("u", priority=5)
        self.assertEqual([(r.full_url, r.data.decode()) for r in self.sent], [("https://ntfy.sh/my-own-long-topic-name", alerts.TEXT)])
        self.assertEqual(self.p.look(), "off")
        self.store.add_reply("u", "Look again", actor="a/b")
        self.assertEqual(self.told(), 0)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("alert", (self.data_dir / "hooks.log").read_text())

    def test_once_the_board_has_the_switch_only_the_board_tells(self):
        self.p.act("set", {"what": "urgent", "quiet": True})
        t = {"id": "abc", "status": "open", "priority": 10, "kind": "decide", "project": "P", "title": "Secret", "key": "k"}
        self.assertEqual(alerts.send(t, self.db, opener=self.opener), "board")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.p.look(), "none")
        self.card("u", priority=5)                      # `ftask add` runs the old path too: it must stay silent and write no log line
        self.assertFalse((self.data_dir / "hooks.log").exists() and "alert" in (self.data_dir / "hooks.log").read_text())
        self.assertEqual(self.told(), 1)
        self.assertEqual(len(self.sent), 1)

    def test_a_file_the_old_way_is_taken_as_it_always_was(self):
        for more in ({"server": "ntfy.sh"}, {"ntfy_topic": "a name the old way took too"}, {"ntfy_topic": "x" * 80}):       # it tried, and the log said why not
            self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", **more}))
            self.assertEqual(alerts.load(self.db)["ntfy_topic"], more.get("ntfy_topic", "my-own-long-topic-name"))
        self.file.write_text(json.dumps({"ntfy_topic": "short"}))
        self.assertIsNone(alerts.load(self.db))

    def test_off_and_on_again_on_the_board_leaves_it_the_old_way(self):
        self.p.act("off", {})
        page = self.p.act("on", {})
        self.assertEqual((page["on"], page["by_hand"], page["topic"]), (True, True, "my-own-long-topic-name"))
        self.assertNotIn("what", self.held())           # only "What to tell me" hands it to the board
        self.assertFalse(alerts.by_board(alerts.load(self.db)))
        self.card()
        self.assertEqual(self.told(), 0)
        page = self.p.act("new", {})
        self.assertEqual((page["by_hand"], "what" in self.held()), (True, False))
        self.assertRegex(page["topic"], "^ftask-")
        self.assertEqual(self.p.look(), "off")

    def test_a_name_the_old_way_that_ntfy_would_not_take_shows_as_off_and_on_makes_a_new_one(self):
        self.file.write_text(json.dumps({"ntfy_topic": "x" * 80}))
        self.assertEqual(alerts.load(self.db)["ntfy_topic"], "x" * 80)      # the program that adds a task tries it, as ever
        self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False, "odd": True})
        page = self.p.act("on", {})
        self.assertRegex(page["topic"], "^ftask-")
        self.assertEqual((page["by_hand"], self.held()["what"]), (False, "all"))

    def test_switched_off_on_the_board_the_old_way_is_off_too(self):
        self.p.act("off", {})
        self.assertIsNone(alerts.load(self.db))
        t = {"id": "abc", "status": "open", "priority": 10, "kind": "decide", "project": "P", "title": "Secret", "key": "k"}
        self.assertEqual(alerts.send(t, self.db, opener=self.opener), "off")


class RealServerTests(PhoneCase):
    """Against a server on this computer: the name goes to the server in the file and nowhere else."""

    def serve(self, handler):
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        return srv.server_address[1]

    def test_it_arrives_and_a_redirect_is_not_followed(self):
        got = []

        class Elsewhere(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(("elsewhere", self.path))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *a):
                pass
        elsewhere = self.serve(Elsewhere)

        class Ntfy(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                got.append((self.path, body.decode(), self.headers["Title"], self.headers["User-Agent"]))
                if self.path.startswith("/moved"):
                    self.send_response(307)
                    self.send_header("Location", f"http://127.0.0.1:{elsewhere}{self.path}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *a):
                pass
        port = self.serve(Ntfy)
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", "what": "all", "quiet": "", "server": f"http://127.0.0.1:{port}"}))
        p = alerts.Phone(self.store, clock=lambda: self.t)
        self.assertEqual(p.act("test", {}), {"ok": True})
        self.assertEqual(got[0][:3], ("/my-own-long-topic-name", alerts.TEST, "ftask"))
        self.assertRegex(got[0][3], r"^ftask/\d")
        self.file.write_text(json.dumps({"ntfy_topic": "moved-long-topic-name", "what": "all", "quiet": "", "server": f"http://127.0.0.1:{port}"}))
        self.t += alerts.TEST_GAP
        with self.assertRaises(st.ValidationError) as e:
            p.act("test", {})
        self.assertIn("error 307", str(e.exception))
        self.assertEqual([g[0] for g in got], ["/my-own-long-topic-name", "/moved-long-topic-name"])


    def test_an_alert_whose_time_is_up_is_cut_off(self):
        got, arrived, answer = [], threading.Event(), threading.Event()
        self.addCleanup(answer.set)

        class Slow(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(self.path)
                arrived.set()
                answer.wait(120)
                try:
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                except OSError:
                    pass

            def log_message(self, *a):
                pass
        port = self.serve(Slow)
        cfg = {**alerts.DEFAULTS, "ntfy_topic": "my-own-long-topic-name", "server": f"http://127.0.0.1:{port}"}
        # Windows does not wake a read when its own side shuts the connection: with a server that never reacts, the read ends at its own timeout
        wait = 10 if os.name == "nt" else 120
        gate, said = alerts._Gate(), []
        t = threading.Thread(target=lambda: said.append(alerts._post(cfg, "x", timeout=wait, gate=gate)), daemon=True)
        t.start()
        self.assertTrue(arrived.wait(60))                       # it has gone, and the server keeps it waiting for the answer
        self.assertTrue(t.is_alive())
        gate.cut()
        t.join(30)                                              # far sooner than the 120 s it would wait for the server
        self.assertEqual((t.is_alive(), len(said), bool(said and said[0])), (False, 1, True), "the cut ends the wait, not the server")
        self.assertFalse(answer.is_set())
        real, reached = socket.create_connection, threading.Event()
        self.addCleanup(reached.set)

        def late(*a, **kw):                                     # the server is reached only when the time is up
            reached.wait(120)
            return real(*a, **kw)
        with mock.patch.object(alerts, "DEADLINE", 0.3), mock.patch.object(socket, "create_connection", late):
            self.assertEqual(alerts._send(cfg, "x"), "TimeoutError")
            reached.set()
            self.back()
        answer.set()
        arrived.clear()
        self.assertEqual(alerts._send(cfg, "x"), "")
        self.assertEqual(len(got), 2, "reached after its time was up, it said nothing: not a byte of the name")


class RouteTests(PhoneCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.srv.app.phone.opener = self.opener
        self.srv.app.phone.clock = lambda: self.t       # a slow machine must not let the second test alert through
        self.sign_in()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}", **(headers or {})}
        if body is not None:
            h = {"Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token, **h}
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw)

    def test_the_switch_from_the_page(self):
        self.assertEqual(self.req("GET", "/api/phone"), (200, {"can": True, "on": False, "kept": False}))
        s, page = self.req("POST", "/api/phone", {"do": "on"})
        self.assertEqual((s, page["on"], page["what"]), (200, True, "all"))
        self.assertEqual(self.req("GET", "/api/phone")[1]["topic"], page["topic"])
        self.assertEqual(self.req("POST", "/api/phone", {"do": "set", "what": "urgent", "quiet": True})[1]["what"], "urgent")
        self.assertEqual(self.req("POST", "/api/phone", {"do": "test"}), (200, {"ok": True}))
        self.assertEqual(self.sent[0].data.decode(), alerts.TEST)
        s, said = self.req("POST", "/api/phone", {"do": "test"})
        self.assertEqual((s, said["code"]), (400, "ValidationError"))
        self.assertEqual(self.req("POST", "/api/phone", {"do": "nonsense"})[0], 400)
        self.assertEqual(self.req("POST", "/api/phone", {"do": "off"}), (200, {"can": True, "on": False, "kept": True}))

    def test_only_the_signed_in_human_and_never_from_another_site(self):
        self.sign_out()
        self.assertEqual(self.req("GET", "/api/phone")[0], 401)
        self.assertEqual(self.req("POST", "/api/phone", {"do": "on"})[0], 401)
        self.assertFalse(self.file.exists())
        self.sign_in()
        self.assertEqual(self.req("POST", "/api/phone", {"do": "on"}, {"X-CSRF-Token": "wrong"})[0], 403)
        self.assertEqual(self.req("POST", "/api/phone", {"do": "on"}, {"Origin": "https://evil.example"})[0], 403)
        self.assertFalse(self.file.exists())

    def test_on_air_the_name_is_neither_shown_nor_changed(self):
        name = self.req("POST", "/api/phone", {"do": "on"})[1]["topic"]
        on_air = {"X-Ftask-Stream": "1"}
        s, page = self.req("GET", "/api/phone", headers=on_air)
        self.assertEqual((s, page), (200, {"can": True, "hidden": "stream"}))
        for do in ("on", "new", "off", "test", "set"):
            s, said = self.req("POST", "/api/phone", {"do": do, "what": "all"}, on_air)
            self.assertEqual((s, said["code"]), (403, "streaming"), do)
            self.assertNotIn(name, json.dumps(said))
        self.assertEqual(self.held()["ntfy_topic"], name)
        self.assertEqual(self.sent, [])

    def test_a_board_that_is_not_the_real_one_offers_nothing(self):
        del os.environ["FTASK_ALERTS"]
        self.assertEqual(self.req("GET", "/api/phone"), (200, {"can": False}))
        self.assertEqual(self.req("POST", "/api/phone", {"do": "on"})[0], 400)


class QrTests(TempDbCase):
    def test_the_code_has_the_parts_a_camera_looks_for(self):
        m = qr.matrix("ntfy://ntfy.sh/ftask-abcdefghijkmnpqr?display=ftask")
        size = len(m)
        self.assertEqual((size - 17) % 4, 0)
        self.assertTrue(all(len(row) == size for row in m))
        eye = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]
        for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
            self.assertEqual(["".join("1" if m[r0 + r][c0 + c] else "0" for c in range(7)) for r in range(7)], eye)
        self.assertEqual([m[6][c] for c in range(8, size - 8)], [c % 2 == 0 for c in range(8, size - 8)])       # the timing row
        with self.assertRaises(ValueError):
            qr.matrix("x" * 214)
