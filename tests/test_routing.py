"""Who does an ask: the choice on it, the defaults, what agents are told, one agent at a time (ftask take), and the opt-in starter."""
import json
import os
import re
import signal
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock

from helpers import FTASK, PRIVATE, ROOT, WINDOWS, TempDbCase, config_env
from ftask import ask, mcp, osdep, paths, redact, routing, starter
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
        self.s.start_ended(t["id"], 1, "", "Codex failed, see /home/alice/log")
        for shown in (self.s.task_events(t["id"]), self.s.events(), dict(self.s.get(t["id"]), events=self.s.task_events(t["id"]))):
            text = json.dumps(redact.mask_payload(shown))
            for word in ("alice", "Marmalade", "secret/agent"):
                self.assertNotIn(word, text)

    def test_taking_is_no_answer(self):
        t = self.ask()
        self.s.take(t["id"], "", actor="a")
        self.assertEqual([r["id"] for r in self.s.unhandled()], [t["id"]])


class StarterTests(RoutingCase):
    """The program is a small script here; what it was given is what it writes down. The per-user folders are this test's own."""
    def setUp(self):
        super().setUp()
        self.setenv(**{"HOME": str(self.tmp), **config_env(self.tmp / "config", self.tmp / "data")}, FTASK_IN_HOOK="1")     # nothing starts by itself behind a test
        self.cfg = paths.config_dir() / "settings.json"
        self.cfg.parent.mkdir(parents=True)
        self.db = paths.real_db_path()
        self.s = st.Store(self.db)

    def configure(self, body='ftask reply "$FTASK_TEST_ID" "here you are"\n', default="Codex", **agent):
        exe = self.tmp / "fake-agent.py"
        exe.write_text("import json, os, subprocess, sys, time\nopen(%r, 'a').write(json.dumps({'pid': os.getpid(), 'argv': sys.argv[1:], 'by': os.environ.get('FTASK_BY'), 'claude': os.environ.get("
                       "'CLAUDE_CODE_SESSION_ID'), 'cwd': os.getcwd()}) + '\\n')\n%s" % (str(self.tmp / "ran"), body), encoding="utf-8")
        cfg = {"start_agents": {"Codex": {"command": [sys.executable, str(exe), ["-m", "{model}"], ["--effort={effort}"], "{prompt}"], "folder": str(self.tmp), **agent}}}
        if default:
            cfg["start_default"] = default
        self.cfg.write_text(json.dumps(cfg))
        self.setenv(CLAUDE_CODE_SESSION_ID="outer")

    TAKE = "subprocess.run([sys.executable, %r, 'take', sys.argv[-1].split('(id ')[1].split(')')[0], '--step', 'on it'], check=True)\n" % FTASK
    REPLY = "subprocess.run([sys.executable, %r, 'reply', sys.argv[-1].split('(id ')[1].split(')')[0], 'here you are'], check=True)\n" % FTASK

    def stray(self):
        """What an agent runs that leaves something behind it; `running` tells whether that is alive."""
        beat = self.tmp / "beat"
        self.running = lambda: beat.exists() and time.time() - beat.stat().st_mtime < 1.5
        code = "import time\nend = time.time() + 60\nwhile time.time() < end:\n    open(%r, 'w').close(); time.sleep(0.1)" % str(beat)
        return "subprocess.Popen([sys.executable, '-c', %r]); time.sleep(60)\n" % code

    def ran(self):
        f = self.tmp / "ran"
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def go(self, t):
        return starter.run(self.db, t["id"], max(m["seq"] for m in t["thread"]), grace=0)

    def test_off_unless_the_file_says_so(self):
        t = self.ask()
        self.assertFalse(starter.on(self.db))
        self.assertEqual(self.go(t), "off")
        for text in ("{", "[]", '{"start_agents": []}', '{"start_agents": {"Codex": {"command": "codex exec"}}}', '{"start_agents": {"Codex": {"command": []}}}'):
            self.cfg.write_text(text)
            self.assertFalse(starter.on(self.db), text)

    def test_starts_the_wanted_agent_with_model_and_effort(self):
        self.configure(self.REPLY)
        t = self.ask("$(touch pwned) {model} `id`", who="agent:Codex", model="gpt-5.5", effort="high")
        self.assertEqual(self.go(t), "Codex ended with code 0")
        ran, = self.ran()
        self.assertEqual(ran["argv"][:3], ["-m", "gpt-5.5", "--effort=high"])
        self.assertIn(t["id"], ran["argv"][3])
        self.assertNotIn("pwned", ran["argv"][3])                    # their words are read on the board, never put on a command line
        self.assertEqual((ran["by"], ran["claude"], ran["cwd"]), ("started/codex", None, str(self.tmp)))
        self.assertEqual([m["text"] for m in self.s.get(t["id"])["thread"]][1:], ["here you are"])

    def test_what_was_left_open_is_left_out(self):
        self.configure(self.REPLY)
        self.go(self.ask())
        self.assertEqual(len(self.ran()[0]["argv"]), 1)

    def test_not_for_an_agent_it_does_not_know_and_not_without_a_default(self):
        self.configure(default="")
        self.assertEqual(self.go(self.ask(who="agent:Cursor")), "nobody to start for this ask")
        self.assertEqual(self.go(self.ask("other")), "nobody to start for this ask")
        self.assertEqual(self.ran(), [])

    def test_not_when_an_agent_has_it_or_it_is_closed_or_they_wrote_again(self):
        self.configure()
        for i, act in enumerate((lambda t: self.s.take(t["id"], "", actor="a"), lambda t: self.s.mark_seen(t["id"], "a"),
                                 lambda t: self.s.add_reply(t["id"], "yes", actor="a"), lambda t: self.s.set_status(t["id"], "cancelled", actor="founder"),
                                 lambda t: self.s.add_message(t["id"], "wait"))):
            t = self.ask("ask %d" % i)
            act(t)
            self.assertIn("not needed", self.go(t))
        self.assertEqual(self.ran(), [])

    def test_no_answer_is_said_with_where_the_output_is(self):
        self.configure("print('no quota left'); sys.exit(3)\n")
        t = self.ask()
        self.go(t)
        self.assertEqual(len(self.s.get(t["id"])["thread"]), 1)                        # no answer, so their message still waits for one
        self.assertEqual([r["id"] for r in self.s.unhandled()], [t["id"]])
        last = ask.act_of(self.s, self.s.get(t["id"]))["text"]
        self.assertIn("Codex was started for this and ended with code 3 without an answer", last)
        log = re.search(r"in (\S+)\.$", last).group(1)
        self.assertIn("no quota left", open(log).read())
        self.assertEqual(stat.S_IMODE(os.stat(log).st_mode), PRIVATE)

    def test_it_is_stopped_after_its_time_with_what_it_started(self):
        self.configure(self.stray(), minutes=0.05)
        t0 = time.monotonic()
        self.assertIn("was stopped after", self.go(self.ask()))
        self.assertLess(time.monotonic() - t0, 20)
        self.assertTrue((self.tmp / "beat").exists())
        time.sleep(2)
        self.assertFalse(self.running())

    def test_a_failure_does_not_swallow_the_next_message(self):
        self.configure("sys.exit(1)\n")
        t = self.ask()
        self.s.add_message(t["id"], "and the buses")
        seqs = [m["seq"] for m in self.s.get(t["id"])["thread"]]
        with starter._locked(self.tmp / "ask.lock", 0) as lock:
            starter._start(self.s, self.s.get(t["id"]), "Codex", starter.config(self.db)["agents"]["Codex"], self.tmp, seqs[0], "s1", lock)
        self.assertEqual(self.go(self.s.get(t["id"])), "Codex ended with code 1")

    def test_a_follow_up_after_an_answer_that_left_it_open_starts_one_again(self):
        self.configure("subprocess.run([sys.executable, %r, 'take', sys.argv[-1].split('(id ')[1].split(')')[0], '--by', 'my/own-name'], check=True)\n" % FTASK + self.REPLY)
        t = self.ask()
        self.go(t)
        self.assertIsNone(self.s.taken(t["id"]))                     # it has ended, so it holds nothing
        self.s.add_message(t["id"], "more")
        self.go(self.s.get(t["id"]))
        self.assertEqual(len(self.ran()), 2)

    def test_only_for_a_message_of_theirs(self):
        self.configure()
        t = self.s.upsert({"project": "x", "title": "x", "key": "ask/made-by-an-agent"}, actor="a")["task"]
        for seq in (0, self.s.version(), 999):
            self.assertIn("not needed", starter.run(self.db, t["id"], seq, grace=0))
        self.assertEqual(self.ran(), [])

    def test_switched_off_while_it_waited(self):
        self.configure()
        t = self.ask()
        with mock.patch("time.sleep", side_effect=lambda s: self.cfg.write_text("{}")):
            self.assertEqual(self.go(t), "nobody to start for this ask")

    def test_nonsense_in_the_file_or_a_program_that_cannot_run_breaks_nothing(self):
        self.configure()
        cfg = json.loads(self.cfg.read_text())
        self.cfg.write_text(json.dumps(dict(cfg, start_default=[])))
        self.assertEqual(starter.config(self.db)["default"], "")
        bad = self.tmp / "bad"
        bad.write_text("no program")
        bad.chmod(0o755)
        cfg["start_agents"]["Codex"]["command"] = [str(bad)]
        self.cfg.write_text(json.dumps(cfg))
        t = self.ask()
        with mock.patch("subprocess.Popen", side_effect=OSError(8, "Exec format error")):
            self.assertIn("cannot start", self.go(t))
        self.assertIsNone(self.s.get(t["id"])["thread"][0]["status"]["delivered"])
        self.assertIn("Exec format error", ask.act_of(self.s, self.s.get(t["id"]))["text"])

    def test_who_has_got_it(self):
        t = self.ask()
        first = t["thread"][0]["seq"]
        self.s.add_message(t["id"], "second")
        second = self.s.get(t["id"])["thread"][-1]["seq"]
        self.s.record_delivery(t["id"], "pushed", first)
        self.assertFalse(self.s.start_claim(t["id"], first, "x"))    # not the newest
        mcp.t_show(self.s, {"task": t["id"]}, CALL)
        self.assertFalse(self.s.start_claim(t["id"], second, "x"))   # read over MCP
        u = self.ask("another")
        self.s.take(u["id"], "", actor="a")
        self.s.add_message(u["id"], "more")
        self.assertFalse(self.s.start_claim(u["id"], self.s.get(u["id"])["thread"][-1]["seq"], "x"))

    # the numbers are those of the second review (parity-0.4.0/codex-review2.md)
    def test_1_a_late_reply_about_what_was_moved_does_not_stop_a_start(self):
        t = self.s.upsert({"project": "x", "title": "x", "key": "t/x"}, actor="a")["task"]
        self.s.add_message(t["id"], "question A")
        a = ask.from_task(self.s, t["id"], "0123456789ab", "question B")["ask"]
        self.s.add_reply(t["id"], "answer A", actor="a")
        self.assertTrue(self.s.start_claim(a, self.s.get(a)["thread"][1]["seq"], "x"))

    def test_8_no_agent_is_left_running_when_something_breaks(self):
        self.configure(self.stray(), minutes=1)
        running = self.running

        def breaks(*a, **kw):
            until = time.monotonic() + 15
            while not running() and time.monotonic() < until:
                time.sleep(0.05)
            raise self.boom
        for self.boom in (st.DatabaseBusy("busy"), RuntimeError("anything")):
            t = self.ask("ask %s" % self.boom)
            with mock.patch.object(st.Store, "record_delivery", breaks), mock.patch.object(starter, "MINUTES", 1):
                cfg = json.loads(self.cfg.read_text())
                cfg["start_agents"]["Codex"]["minutes"] = 0.02
                self.cfg.write_text(json.dumps(cfg))
                try:
                    self.go(t)
                except RuntimeError:
                    pass
            until = time.monotonic() + 5
            while running() and time.monotonic() < until:
                time.sleep(0.1)
            self.assertFalse(running())
            self.assertIn("without an answer", self.s.start_failed(t["id"]))

    def test_8_told_to_stop_it_takes_the_agent_with_it(self):
        self.configure(self.stray())
        t = self.ask()
        self.setenv(FTASK_START_AFTER="0")
        p = subprocess.Popen([sys.executable, FTASK, "--db", str(self.db), "_start-agent", t["id"], "--seq", str(t["thread"][0]["seq"])],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(p.stdout.close)
        running = self.running
        until = time.monotonic() + 25
        while not running() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertTrue(running())
        p.terminate()
        p.wait(timeout=30)
        while running() and time.monotonic() < until + 10:
            time.sleep(0.1)
        self.assertFalse(running())
        if not WINDOWS:                                              # there it is ended without a word
            self.assertIn("was stopped without an answer", self.s.start_failed(t["id"]))

    def test_nobody_takes_it_while_the_program_starts_and_it_is_free_again_after(self):
        """Third review (codex-review5.md), 1."""
        self.configure(self.TAKE + self.REPLY)
        t, real, said = self.ask(), starter._start, []

        def late(store, *a):
            with self.assertRaises(st.ValidationError):
                store.take(t["id"], "", actor="existing-agent")
            said.append(ask.act_of(store, store.get(t["id"]))["text"])
            return real(store, *a)
        with mock.patch.object(starter, "_start", late):
            self.assertEqual(self.go(t), "Codex ended with code 0")
        self.assertEqual(said, ["started/codex is working on it"])
        self.assertEqual(self.s.get(t["id"])["thread"][-1]["text"], "here you are")
        self.s.take(t["id"], "", actor="existing-agent")
        self.configure(command=["/nowhere/no-such-program"])
        u = self.ask("another")
        self.assertIn("cannot start", self.go(u))
        self.s.take(u["id"], "", actor="existing-agent")

    def test_it_is_free_again_whatever_goes_wrong_before_the_program_runs(self):
        """Fourth review (codex-review6.md), 2."""
        self.configure(folder="~ftask_nonexistent_user_041")
        t = self.ask()
        self.assertIn("cannot start", self.go(t))
        self.assertIn("there is no folder", self.s.start_failed(t["id"]))
        self.s.take(t["id"], "", actor="existing-agent")
        self.configure()
        u = self.ask("another")
        with mock.patch.object(starter, "_child_env", side_effect=RuntimeError("anything")), self.assertRaises(RuntimeError):
            self.go(u)
        self.s.take(u["id"], "", actor="existing-agent")

    def test_an_agent_whose_starter_was_ended_without_a_word_does_not_hold_up_the_next_message(self):
        """Sixth review (codex-review8.md): a restart of the service on Windows ends both at once."""
        self.configure(self.stray())
        t = self.ask()
        self.setenv(FTASK_START_AFTER="0")
        p = subprocess.Popen([sys.executable, FTASK, "--db", str(self.db), "_start-agent", t["id"], "--seq", str(t["thread"][0]["seq"])], stdout=subprocess.DEVNULL)
        until = time.monotonic() + 25
        lock = self.db.parent / "agents" / (t["id"] + ".lock")       # which agent runs is written here a moment after it starts
        while not (self.running() and (WINDOWS or lock.stat().st_size)) and time.monotonic() < until:
            time.sleep(0.05)
        self.assertTrue(self.running())
        self.s.add_message(t["id"], "and now?")
        newest = self.s.get(t["id"])["thread"][-1]["seq"]
        self.assertFalse(self.s.start_claim(t["id"], newest, "x"))     # nobody who does not hold the lock may say that it is gone
        p.kill()
        p.wait()
        self.configure(self.REPLY)
        if not WINDOWS:                                              # only there does the agent end together with a starter that is killed
            with mock.patch.object(starter, "WAIT_FOR_SLOT_S", 0):
                self.assertIn("gave up", self.go(self.s.get(t["id"])))       # it is alive: nobody is started beside it
            self.assertEqual(len(self.ran()), 1)
            os.killpg(self.ran()[0]["pid"], signal.SIGKILL)
        self.assertEqual(self.go(self.s.get(t["id"])), "Codex ended with code 0")
        self.assertEqual(self.s.get(t["id"])["thread"][-1]["text"], "here you are")
        self.assertIsNone(self.s.taken(t["id"]))
        ends = [e["detail"].get("text", "") for e in self.s.task_events(t["id"]) if e["kind"] == "start-failed"]
        self.assertEqual(ends, ["Codex was started for this and was stopped without an answer."])

    def test_a_message_that_a_started_agent_only_read_before_it_ended_starts_another(self):
        t = self.ask()
        first = t["thread"][0]["seq"]
        self.assertTrue(self.s.start_claim(t["id"], first, "Codex", "started/codex", "one"))
        self.s.add_message(t["id"], "and now?")
        self.setenv(FTASK_SESSION="one", FTASK_BY="started/codex")
        self.s.mark_seen(t["id"], "started/codex")
        os.environ.pop("FTASK_SESSION"), os.environ.pop("FTASK_BY")
        self.s.start_ended(t["id"], first, "one", "ended without an answer")
        newest = self.s.get(t["id"])["thread"][-1]["seq"]
        self.assertFalse(self.s.start_claim(t["id"], newest, "x"))
        self.configure(self.REPLY)
        self.assertEqual(self.go(self.s.get(t["id"])), "Codex ended with code 0")
        self.assertEqual(self.s.get(t["id"])["thread"][-1]["text"], "here you are")

    def test_an_agent_does_not_close_an_ask_over_a_message_it_has_not_read(self):
        """Seen with real Codex: it read the first message, they wrote again, it answered the first and closed the ask."""
        t = self.ask()
        ftask = lambda *a, by="started/codex", session="one": subprocess.run(                                         # noqa: E731
            [sys.executable, FTASK, "--db", str(self.db), *a], capture_output=True, text=True, env=dict(os.environ, FTASK_BY=by, FTASK_SESSION=session))
        ftask("show", t["id"])
        self.s.add_message(t["id"], "and April?")
        ftask("reply", t["id"], "March has 31 days")
        r = ftask("done", t["id"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("wrote again", r.stderr)
        self.assertEqual(self.s.get(t["id"])["status"], "open")
        self.assertIn("and April?", ftask("show", t["id"]).stdout)
        ftask("reply", t["id"], "April has 30")
        self.assertEqual(ftask("done", t["id"]).returncode, 0)
        u = self.ask("another")                                      # the human's own Done, and an agent that never read it, are as before
        ftask("show", u["id"])
        self.s.add_message(u["id"], "more")
        self.s.record_delivery(u["id"], "pushed", self.s.get(u["id"])["thread"][-1]["seq"], actor="board/push")      # to some other agent
        self.assertNotEqual(ftask("cancel", u["id"]).returncode, 0)
        self.assertEqual(ftask("done", u["id"], by="else", session="two").returncode, 0)
        self.s.set_status(u["id"], "open", actor="founder")
        self.s.add_message(u["id"], "never mind")
        self.assertTrue(self.s.set_status(u["id"], "done", actor="founder")["changed"])

    def test_a_person_at_a_terminal_is_never_refused(self):
        t = self.ask()
        self.s.add_handled(t["id"], "looked at it", actor="cli")
        self.s.add_message(t["id"], "more")
        self.assertTrue(self.s.set_status(t["id"], "done", actor="cli")["changed"])

    def test_a_message_that_a_started_agent_never_read_starts_another_although_it_answered_the_one_before(self):
        self.configure(self.REPLY)
        t = self.ask()
        self.assertTrue(self.s.start_claim(t["id"], t["thread"][0]["seq"], "Codex", "started/codex", "one"))
        self.s.add_message(t["id"], "and now?")
        token = st.AGENT_SESSION.set("one")
        self.s.add_reply(t["id"], "to the first", actor="started/codex")
        st.AGENT_SESSION.reset(token)
        self.s.start_ended(t["id"], t["thread"][0]["seq"], "one")
        newest = [m["seq"] for m in self.s.get(t["id"])["thread"] if m["kind"] == "message"][-1]
        self.assertEqual(starter.run(self.db, t["id"], newest, grace=0), "Codex ended with code 0")
        self.assertEqual(starter.run(self.db, t["id"], newest, grace=0).split(":")[0], "not needed")      # it has its answer now
        self.assertEqual(len(self.ran()), 1)

    def test_an_agent_whose_starter_was_killed_is_ended_when_its_time_is_up(self):
        if WINDOWS:
            self.skipTest("there it ends with the starter")
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        with open(self.tmp / "l", "w+b") as f:
            for ends, gone in ((time.time() + 60, False), (time.time(), True)):
                starter._write_down(f, {"pid": p.pid, "born": starter._born(p.pid), "ends": ends})
                f.seek(0)
                self.assertEqual(starter._outlived(f, time.monotonic() + (20 if gone else 0)), gone)
            starter._write_down(f, {"pid": os.getpid(), "born": "another time", "ends": 0})          # the number was given out again
            f.seek(0)
            self.assertTrue(starter._outlived(f, 0))

    def test_what_an_agent_leaves_running_does_not_keep_the_ask(self):
        """In a session of its own, that the end of the agent does not reach."""
        if WINDOWS:
            self.skipTest("there it ends with the starter")
        left = self.tmp / "left"
        self.configure("import pathlib\np = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True, close_fds=False)\n"
                       "pathlib.Path(%r).write_text(str(p.pid))\n" % str(left) + self.REPLY)
        t = self.ask()
        try:
            self.go(t)
            os.kill(int(left.read_text()), 0)
            self.s.add_message(t["id"], "and now?")
            self.configure(self.REPLY)
            with mock.patch.object(starter, "WAIT_FOR_SLOT_S", 0):
                self.assertEqual(self.go(self.s.get(t["id"])), "Codex ended with code 0")
        finally:
            os.kill(int(left.read_text()), signal.SIGKILL)

    def test_9_one_message_starts_one_agent(self):
        self.configure("")
        t = self.ask()
        self.assertEqual(self.go(t), "Codex ended with code 0")
        self.assertIn("not needed", self.go(t))
        self.assertEqual(len(self.ran()), 1)
        self.s.add_message(t["id"], "and now?")                      # they ask again: that is another start
        self.go(self.s.get(t["id"]))
        self.assertEqual(len(self.ran()), 2)

    def test_9_of_many_that_look_at_once_one_starts_it(self):
        t = self.ask()
        gate, got = threading.Barrier(6), []

        def look():
            s = st.Store(self.db)
            gate.wait()
            got.append(s.start_claim(t["id"], t["thread"][0]["seq"], "x"))
        many = [threading.Thread(target=look) for _ in range(6)]
        [x.start() for x in many]
        [x.join() for x in many]
        self.assertEqual(sorted(got), [False] * 5 + [True])

    def test_10_a_late_word_from_the_hook_is_about_its_own_message(self):
        t = self.ask()
        first = t["thread"][0]["seq"]
        self.s.add_message(t["id"], "second")
        second = self.s.get(t["id"])["thread"][-1]["seq"]
        self.assertEqual(self.ftask("_ask-route", t["id"], "pushed", env={"FTASK_DB": str(self.db), "FTASK_SEQ": str(first)}).returncode, 0)
        self.assertEqual([bool(m["status"]["delivered"]) for m in self.s.get(t["id"])["thread"]], [True, False])
        self.assertNotIn("has it", ask.state(ask.get(self.s, t["id"]), [])["where"])
        self.assertTrue(self.s.start_claim(t["id"], second, "x"))

    def test_11_a_message_that_comes_while_it_looks_waits_its_turn(self):
        t = self.ask()
        first, seen = t["thread"][0]["seq"], []
        real = st._taken

        def meanwhile(c, task_id):                                   # another process tries to write in the middle of the look
            try:
                other = sqlite3.connect(self.db, timeout=0, isolation_level=None)
                other.execute("BEGIN IMMEDIATE")
                other.execute("ROLLBACK")
                seen.append("got in")
            except sqlite3.OperationalError:
                seen.append("waits")
            finally:
                other.close()
            return real(c, task_id)
        with mock.patch.object(st, "_taken", meanwhile):
            self.assertTrue(self.s.start_claim(t["id"], first, "x"))
        self.assertEqual(seen, ["waits"])

    def test_the_boards_own_settings_reach_the_agent(self):
        self.setenv(FTASK_ASK_KEY_PREFIX="instructions/", FTASK_SOMETHING="x")
        env = starter._child_env(self.s, "Codex", "s")
        self.assertEqual((env["FTASK_ASK_KEY_PREFIX"], "FTASK_SOMETHING" in env), ("instructions/", False))

    def test_the_prompt_can_be_given_to_a_batch_file(self):
        with mock.patch.object(osdep, "WINDOWS", True):
            osdep.check_batch_args(["codex.cmd", starter.PROMPT.replace("{id}", "abc123").replace("{by}", "started/codex")])

    def test_settings_saved_by_notepad_are_read(self):
        self.configure()
        self.cfg.write_text(self.cfg.read_text(), encoding="utf-16")
        self.assertTrue(starter.on(self.db))

    def test_a_missing_program_or_folder_is_said(self):
        self.configure(folder="/nowhere/at/all")
        t = self.ask()
        self.go(t)
        self.assertIn("there is no folder /nowhere/at/all", ask.live(self.s, t["id"], "")["act"])

    def test_a_board_that_is_not_the_real_one_never_reads_the_real_settings(self):
        self.configure()
        self.assertTrue(starter.on(self.db))
        self.setenv(FTASK_START_AGENTS=str(self.cfg))
        self.assertFalse(starter.on(self.tmp / "other.db"))

    def test_from_the_page_to_the_agent(self):
        self.configure(self.REPLY)
        self.setenv(FTASK_START_AFTER="0.2", FTASK_IN_HOOK="")
        t = self.ask()
        until = time.monotonic() + 25
        while time.monotonic() < until and len(self.s.get(t["id"])["thread"]) < 2:
            time.sleep(0.2)
        self.assertEqual(self.s.get(t["id"])["thread"][-1]["text"], "here you are")
        self.assertEqual(len(self.ran()), 1)
