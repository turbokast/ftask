"""Who does an ask: the choice on it, the defaults, what agents are told, and one agent at a time (ftask take)."""
import json
import os
import re
import time
from types import SimpleNamespace
from unittest import mock

from helpers import ROOT, TempDbCase
from ftask import ask, mcp, redact, routing
from ftask import store as st


CALL = type("C", (), {"actor": "site/x"})()


class RoutingCase(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def setenv(self, **kw):
        for k, v in kw.items():
            old = os.environ.get(k)
            os.environ[k] = v
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k, None) if old is None else os.environ.__setitem__(k, old))

    def ask(self, text="look into train times", **want):
        return ask.get(self.s, ask.create(self.s, text, "", want=want)["id"])

    def defaults(self, handover=False, **kw):
        return routing.save(self.s, ["Codex", "Antigravity (AGY)"], [{"kind": "Research", "agent": "Antigravity (AGY)", "model": "", "effort": "high"},
                                                                    {"kind": "Review", "agent": "Codex", "model": "gpt-5.5", "effort": ""}], handover, **kw)


class ChoiceTests(RoutingCase):
    def test_default_says_nothing_when_nothing_is_set(self):
        t = self.ask()
        self.assertIsNone(t["wanted"])
        self.assertEqual(routing.advice(self.s, t), "")
        self.assertNotIn("wanted", [e["kind"] for e in self.s.task_events(t["id"])])

    def test_an_agent_with_model_and_effort_is_told_to_every_reader(self):
        t = self.ask(who="agent:Codex", model="gpt-5.5", effort="high")
        self.assertIn("on the board for Codex", ask.home_live(self.s))
        said = "The human wants Codex to do this, with gpt-5.5, high effort. If you are another agent, leave it alone"
        self.assertIn(said, self.ftask("show", t["id"]).stdout)
        self.assertIn(said, self.ftask("unhandled").stdout)
        self.assertIn(said, mcp.t_show(self.s, {"task": t["id"]}, CALL)["who"])
        self.assertIn(said, mcp.t_news(self.s, {}, None)["not_yet_handled"][0]["who"])
        self.assertIn("You chose: Codex, gpt-5.5, high effort.", ask.thread(self.s, t["id"], "", "n"))

    def test_the_choice_is_there_before_the_message_wakes_anybody(self):
        t = self.ask(who="agent:Codex")
        kinds = [e["kind"] for e in self.s.task_events(t["id"])]
        self.assertLess(kinds.index("wanted"), kinds.index("message"))

    def test_a_kind_brings_its_default_and_the_form_wins_over_it(self):
        self.defaults()
        self.assertEqual(self.ask(who="kind:Review", effort="max")["wanted"],
                         {"agent": "Codex", "model": "gpt-5.5", "effort": "max", "kind": "Review", "handover": False})
        with self.assertRaises(st.ValidationError):
            self.ask("other words", who="kind:Gone")

    def test_another_choice_for_the_same_words_is_another_ask(self):
        one = ask.create(self.s, "same", "", nonce="abcdef123456", want={"who": "agent:Codex"})
        again = ask.create(self.s, "same", "", nonce="abcdef123456", want={"who": "agent:Codex"})
        other = ask.create(self.s, "same", "", nonce="abcdef123456", want={"who": "agent:Cursor"})
        self.assertEqual((one["id"], ask.get(self.s, other["id"])["wanted"]["agent"]), (again["id"], "Cursor"))
        self.assertNotEqual(one["id"], other["id"])

    def test_a_retry_finds_its_own_ask_among_the_choices_made_from_one_page(self):
        send = lambda who, line="": ask.create(self.s, "same", line, nonce="abcdef123456", want={"who": who})["id"]  # noqa: E731
        codex, cursor = send("agent:Codex"), send("agent:Cursor")
        self.assertEqual((send("agent:Cursor"), send("agent:Codex"), send("agent:Cursor")), (cursor, codex, cursor))
        self.assertEqual(len(self.s.asks(ask.key_prefix())), 2)

    def test_back_to_no_product_is_another_ask_and_a_retry_survives_what_happened_since(self):
        (self.tmp / "p.json").write_text(json.dumps({"fallback": "shop", "products": [{"line": "hotel", "name": "Hotel", "project": "Hotel"}, {"line": "shop", "name": "Shop", "project": "Shop"}]}))
        self.setenv(FTASK_ASK_PRODUCTS=str(self.tmp / "p.json"))
        self.defaults()
        send = lambda line: ask.create(self.s, "same", line, nonce="abcdef123456", want={"who": "kind:Review"})["id"]  # noqa: E731
        hotel, auto = send("hotel"), send("")
        self.assertNotEqual(hotel, auto)
        self.s.ask_set_line(auto, "shop", "Shop", "board/ask", "claude")                         # routed, and the defaults changed
        routing.save(self.s, ["Cursor"], [{"kind": "Review", "agent": "Cursor"}])
        self.assertEqual((send(""), send("hotel")), (auto, hotel))

    def test_an_ask_from_before_this_version_is_found_by_its_words(self):
        t = self.s.upsert({"project": "Ask", "title": "x", "key": ask.key_prefix() + "abcdef123456"}, actor="board/ask")["task"]
        self.s.add_message(t["id"], "same")
        self.assertEqual(ask.create(self.s, "same", "", nonce="abcdef123456")["id"], t["id"])

    def test_a_retry_works_after_its_kind_of_work_was_removed(self):
        self.defaults()
        send = lambda: ask.create(self.s, "same", "", nonce="abcdef123456", want={"who": "kind:Review"})["id"]  # noqa: E731
        one = send()
        routing.save(self.s, ["Codex"], [])
        self.assertEqual(send(), one)

    def test_a_retry_brings_the_file_that_did_not_get_there_and_a_file_added_since_is_another_ask(self):
        f = lambda data: SimpleNamespace(name="report.txt", data=data)  # noqa: E731
        send = lambda *files: ask.create(self.s, "same", "", files, nonce="abcdef123456")  # noqa: E731
        real, n = st.Store.ingest, []
        def cut_off(*a, **kw):  # noqa: E306
            n.append(1)
            if len(n) == 2:
                raise st.StorageError("no")
            return real(*a, **kw)
        with mock.patch.object(st.Store, "ingest", cut_off), self.assertRaises(st.StorageError):
            send(f(b"one"), f(b"two"))
        t = send(f(b"one"), f(b"two"))
        held = lambda t: sorted(open(x["path"], "rb").read() for x in self.s.list_files(t["id"]))  # noqa: E731
        self.assertEqual((held(t), len(self.s.asks(ask.key_prefix()))), ([b"one", b"two"], 1))
        self.assertEqual(send(f(b"one"), f(b"two"))["id"], t["id"])
        self.assertEqual(held(send(f(b"one"), f(b"two"), f(b"two"))), [b"one", b"two", b"two"])

    def test_two_files_with_the_same_contents_keep_their_names(self):
        a, b = (SimpleNamespace(name=n, data=b"same") for n in ("notes/a.txt", "b.txt"))
        real = st.Store.ingest
        def cut_off(self_, *x, **kw):  # noqa: E306
            if kw["name"] == "b.txt":
                raise st.StorageError("no")
            return real(self_, *x, **kw)
        with mock.patch.object(st.Store, "ingest", cut_off), self.assertRaises(st.StorageError):
            ask.create(self.s, "same", "", [a, b], nonce="abcdef123456")
        t = ask.create(self.s, "same", "", [b, a], nonce="abcdef123456")
        self.assertEqual(sorted(f["name"] for f in self.s.list_files(t["id"])), ["a.txt", "b.txt"])

    def test_reading_does_not_wait_for_somebody_who_writes(self):
        t = self.ask()
        c = st.connect(self.db)
        c.execute("BEGIN IMMEDIATE")
        try:
            t0 = time.monotonic()
            self.assertEqual(mcp.t_show(self.s, {"task": t["id"]}, CALL)["id"], t["id"])
            self.assertLess(time.monotonic() - t0, 10)               # 30 seconds is what a write waits
        finally:
            c.execute("ROLLBACK")
            c.close()
        self.assertTrue(self.s.mark_seen(t["id"], "site/x"))

    def test_unhandled_as_json_says_it_too(self):
        self.defaults()
        self.ask()
        self.assertIn("Review: Codex", json.loads(self.ftask("unhandled", "--json").stdout)[0]["who"])

    def test_only_a_model_or_effort(self):
        self.assertIn("The human wants this done with low effort", routing.advice(self.s, self.ask(effort="low")))

    def test_defaults_are_told_with_an_ask_that_names_nobody(self):
        self.defaults()
        said = routing.advice(self.s, self.ask())
        self.assertIn("Research: Antigravity (AGY), high effort; Review: Codex, gpt-5.5.", said)
        self.assertIn("another agent than you: leave it alone", said)
        self.defaults(handover=True)
        said = routing.advice(self.s, self.ask("and now"))
        self.assertIn("another agent than you: when you can start that agent yourself, hand it over", said)

    def test_a_card_that_is_no_ask_says_nothing(self):
        self.defaults()
        t = self.s.upsert({"project": "Shop", "title": "x", "key": "s/x"}, actor="a")["task"]
        self.assertEqual(routing.advice(self.s, self.s.get(t["id"])), "")

    def test_refusals_save_no_ask(self):
        for want in ({"who": "agent:<b>"}, {"who": "agent:-x"}, {"who": "someone"}, {"model": "--dangerous"}, {"model": "a b"}, {"model": "a;b"},
                     {"model": "x\n--y"}, {"effort": "extreme"}):
            with self.subTest(want), self.assertRaises(st.ValidationError):
                self.ask(**want)
        self.assertEqual(self.s.asks(ask.key_prefix()), [])

    def test_agents_cannot_set_it(self):
        t = self.ask()
        with self.assertRaises(st.ValidationError):
            self.s.set_wanted(t["id"], {"agent": "Codex"}, actor="site/claude")
        self.assertFalse([x["name"] for x in mcp.TOOLS if "default" in x["name"] or "want" in x["name"]])


class DefaultsTests(RoutingCase):
    def form(self, **kw):
        return lambda k: kw.get(k, "")

    def test_the_form_round_trips_and_drops_empty_rows(self):
        ask.save_defaults(self.s, self.form(agents="Codex, Claude Code,codex", kind0="Research", agent0="Codex", kind1="Review", kind2="Mail", effort2="low",
                                            handover="1", open_on="ask"))
        self.assertEqual(routing.defaults(self.s), {"agents": ["Codex", "Claude Code"], "handover": True, "open_on": "ask", "kinds": [
            {"kind": "Research", "agent": "Codex", "model": "", "effort": ""}, {"kind": "Mail", "agent": "", "model": "", "effort": "low"}]})
        page = ask.defaults_page(self.s, "")
        self.assertIn('value="Research"', page)
        self.assertIn('value="Review"', page)                       # a suggestion again
        self.assertIn("Research: Codex", ask.home(self.s, "", "n"))

    def test_a_refused_form_keeps_what_was_typed(self):
        one = self.form(agents="Codex", kind0="Research", agent0="Codex", model0="two words")
        with self.assertRaises(st.ValidationError):
            ask.save_defaults(self.s, one)
        self.assertIn('value="two words"', ask.defaults_page(self.s, "", one, "no"))
        self.assertEqual(routing.defaults(self.s)["kinds"], [])

    def test_twice_the_same_kind_and_a_row_without_a_name(self):
        for kw in ({"kind0": "A", "agent0": "x", "kind1": "a", "agent1": "y"}, {"agent0": "x"}):
            with self.assertRaises(st.ValidationError):
                ask.save_defaults(self.s, self.form(**kw))

    def test_a_damaged_or_foreign_value_reads_as_the_plain_defaults(self):
        for v in ("x", [1], {"kinds": "x", "agents": 3}, {"kinds": [1, {"kind": ""}]}):
            self.s.set_pref(routing.PREF, v)
            self.assertEqual(routing.defaults(self.s), {"agents": routing.AGENTS, "kinds": [], "handover": False, "open_on": "todo"})

    def test_names_are_escaped(self):
        routing.save(self.s, ["R&D's agent"], [{"kind": "R&D", "agent": "R&D's agent"}])
        for page in (ask.home(self.s, "", "n"), ask.defaults_page(self.s, "")):
            self.assertIn("R&amp;D&#x27;s agent", page)
            self.assertNotIn("R&D", page)


class TakeTests(RoutingCase):
    def later(self, t, minutes):
        c = st.connect(self.db)
        c.execute("UPDATE events SET at=strftime('%Y-%m-%dT%H:%M:%fZ', at, ?) WHERE task_id=?", ("-%d minutes" % minutes, t["id"]))
        c.close()

    def line(self, t):
        return ask.act_of(self.s, self.s.get(t["id"]))

    def test_one_agent_at_a_time_and_the_human_sees_it(self):
        t = self.ask()
        self.assertIn("is yours", self.ftask("take", t["id"], "--step", "reading  the timetable", "--by", "site/agy#12ab").stdout)
        self.assertEqual(self.line(t), {"kind": "working", "text": "site/agy is working on it: reading the timetable"})
        r = self.ftask("take", t["id"], "--by", "site/codex", check=None)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("site/agy#12ab is working on this", r.stderr)
        self.assertIn("leave it to them", self.ftask("unhandled").stdout)
        self.assertIn("Working", ask.home_live(self.s))
        self.assertIn("reading the timetable", ask.live(self.s, t["id"], "")["act"])

    def test_after_a_quarter_of_an_hour_of_silence_another_may(self):
        t = self.ask()
        self.s.take(t["id"], "x", actor="a/one")
        self.later(t, 16)
        self.assertEqual(self.line(t)["kind"], "quiet")
        self.assertEqual(self.s.take(t["id"], "", actor="a/two")["from"], "a/one")

    def test_an_answer_ends_the_line_but_keeps_others_off(self):
        t = self.ask()
        self.s.take(t["id"], "x", actor="a/one")
        self.s.add_reply(t["id"], "on it", actor="a/one")
        self.assertEqual(self.line(t), {})
        with self.assertRaises(st.ValidationError):
            self.s.take(t["id"], "", actor="a/two")
        self.s.take(t["id"], "second half", actor="a/one")
        self.assertIn("second half", self.line(t)["text"])
        self.s.add_handled(t["id"], "did it", actor="a/one")
        self.assertEqual((self.line(t), self.s.taken(t["id"])), ({}, None))

    def test_closed_or_by_the_human_is_refused(self):
        t = self.ask()
        for who in ("founder", "board/ask"):
            with self.assertRaises(st.ValidationError):
                self.s.take(t["id"], "", actor=who)
        self.s.set_status(t["id"], "done", actor="a")
        with self.assertRaises(st.ValidationError):
            self.s.take(t["id"], "", actor="a")

    def test_the_tool(self):
        t = self.ask(who="agent:Codex")
        call = type("C", (), {"actor": "site/codex"})()
        out = mcp.t_take(self.s, {"task": t["id"], "step": "looking"}, call)
        self.assertEqual(out["taken_by"], "site/codex")
        self.assertIn("wants Codex", out["who"])
        self.assertEqual(mcp.t_show(self.s, {"task": t["id"]}, call)["taken_by"], {"agent": "site/codex", "step": "looking", "minutes_ago": 0})

    def test_two_sessions_with_one_name_are_two_agents(self):
        t = self.ask()
        one, two = {"CODEX_THREAD_ID": "019a-1"}, {"CODEX_THREAD_ID": "019a-2"}
        self.assertEqual(self.ftask("take", t["id"], "--by", "site/codex", env=one).returncode, 0)
        r = self.ftask("take", t["id"], "--by", "site/codex", env=two)
        self.assertIn("another session of site/codex is working on this", r.stderr)
        self.assertEqual(self.ftask("take", t["id"], "--by", "site/codex", "--step", "on", env=one).returncode, 0)
        self.assertNotIn("019a", json.dumps(self.s.task_events(t["id"])))

    def test_an_agent_without_a_name_or_a_session_is_asked_for_one(self):
        none, i = {"CLAUDECODE": "", "CLAUDE_CODE_SESSION_ID": "", "CODEX_THREAD_ID": "", "FTASK_SESSION": "", "FTASK_BY": ""}, self.ask()["id"]
        for env in (none, dict(none, CLAUDECODE="1")):               # every Claude in this folder would be "<folder>/claude"
            r = self.ftask("take", i, env=env, check=None)
            self.assertEqual(r.returncode, 2)
            self.assertIn("say who you are", r.stderr)
        self.assertIsNone(self.s.taken(i))
        self.ftask("take", i, env=dict(none, CLAUDECODE="1", FTASK_BY="shop/claude"))

    def test_another_session_of_the_same_name_neither_ends_nor_prolongs_it(self):
        i = self.ask()["id"]
        one, two = {"CLAUDE_CODE_SESSION_ID": "aaaa-1"}, {"CLAUDE_CODE_SESSION_ID": "bbbb-2"}
        run = lambda env, *a, **kw: self.ftask(*a, "--by", "proj/worker", env=env, **kw)  # noqa: E731
        run(one, "take", i, "--step", "the first half")
        run(two, "handled", i, "not mine")
        run(two, "reply", i, "somebody else has this")
        self.assertIn("the first half", self.line({"id": i})["text"])
        self.assertIn("another session of proj/worker", run(two, "take", i, check=None).stderr)
        self.later({"id": i}, 16)
        run(two, "reply", i, "still here")
        self.assertEqual(self.line({"id": i})["kind"], "quiet")
        run(two, "take", i)
        run(one, "handled", i, "late")                               # the one that went quiet no longer has it to give back
        self.assertIsNotNone(self.s.taken(i))
        run(two, "handled", i, "done")
        self.assertIsNone(self.s.taken(i))

    def test_what_another_agent_writes_does_not_hide_who_is_at_work(self):
        t = self.ask()
        self.s.take(t["id"], "digging", actor="a/one")
        self.s.add_reply(t["id"], "have you tried the hatch", actor="a/two")
        self.s.add_handled(t["id"], "said so", actor="a/two")
        self.assertIn("a/one is working on it: digging", self.line(t)["text"])

    def test_the_session_is_told_to_nobody(self):
        i = self.ask()["id"]
        env = {"CLAUDE_CODE_SESSION_ID": "cccc-secret"}
        self.ftask("take", i, "--by", "x/y", env=env)
        for out in (self.ftask("show", i, "--json").stdout, json.dumps(self.s.unhandled()[0]["taken"]), json.dumps(self.s.events()), json.dumps(self.s.taken(i))):
            self.assertNotIn("cccc-secret", out)

    def test_only_the_holder_lets_go_and_a_close_ends_it_for_good(self):
        t = self.ask()
        self.s.take(t["id"], "", actor="a/one")
        self.s.add_handled(t["id"], "seen", actor="a/two")
        self.assertEqual(self.s.taken(t["id"])["by"], "a/one")
        self.s.set_status(t["id"], "done", actor="founder")
        self.s.set_status(t["id"], "open", actor="founder")
        self.assertIsNone(self.s.taken(t["id"]))

    def test_on_air_no_agent_is_named_by_anything_it_did(self):
        routing.save(self.s, ["Codex"], [{"kind": "Call 07700 900123", "agent": "Codex"}])
        t = self.ask(who="kind:Call 07700 900123")
        for do in (self.s.mark_seen, lambda i, a: self.s.take(i, "", actor=a), lambda i, a: self.s.add_reply(i, "ok", actor=a), lambda i, a: self.s.add_handled(i, "ok", actor=a)):
            do(t["id"], "alex@example.com")
        full = self.s.get(t["id"])
        for shown in (self.s.task_events(t["id"]), self.s.events(), full, self.s.snapshot(), self.s.unhandled(), self.s.notes()):
            text = json.dumps(redact.mask_payload(shown))
            self.assertNotIn("alex", text)
            self.assertNotIn("900123", text)
        self.assertEqual({e["actor"] for e in redact.mask_payload(self.s.task_events(t["id"]))}, {"founder", "board/ask", "agent"})
        self.assertEqual([m["by"] for m in redact.mask_payload(full)["thread"]], ["founder", "agent"])

    def test_every_kind_the_board_writes_is_known_on_air(self):
        src = (ROOT / "ftask" / "store.py").read_text()
        written = set(re.findall(r'_event\(c, [^{\n]*?, "([a-z-]+)"', src)) | set(st.KINDS) | set(st.STATUSES) | {"reopened"}
        self.assertGreater(len(written), 25)
        self.assertEqual(written - redact.KNOWN_KINDS, set())

    def test_on_air_nothing_of_it_shows(self):
        t = self.ask()
        self.s.take(t["id"], "writing to alice@example.com about Marmalade", actor="secret/agent")
        for shown in (self.s.task_events(t["id"]), self.s.events(), dict(self.s.get(t["id"]), events=self.s.task_events(t["id"]))):
            text = json.dumps(redact.mask_payload(shown))
            for word in ("alice", "Marmalade", "secret/agent"):
                self.assertNotIn(word, text)

    def test_taking_is_no_answer(self):
        t = self.ask()
        self.s.take(t["id"], "", actor="a")
        self.assertEqual([r["id"] for r in self.s.unhandled()], [t["id"]])
