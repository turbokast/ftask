"""An agent's reply, and what it says it did, may not hold a password, key or token, as a note may not. What is refused is not
stored and changes nothing, the agent is told what to do instead, and what programs and agents usually say goes through."""
from helpers import TempDbCase
from ftask import redact, store as st
from test_mcp import Client

# assembled from pieces so no secret scanner flags this file
TOKENS = {
    "twitch": "k3x9q2m7v8w1z4t" + "6y5u0p2r8s7d3f1",
    "github": "gh" + "p_" + "a1" * 18,
    "stripe": "sk_" + "live_" + "x" * 24,
    "jwt": "ey" + "J" + "hbGciOi.eyJzdWIiOiIx.c2ln",
    "bearer": "Bearer " + "abcdefghijklmnopqrstuvwxyz0123456789",
    "pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
}
USUAL = ("Done: version 1.4.2 is live, commit 4ce3f74a, order 20261231-0042.", "Booked for 09:15 on 2 Jan, ring +44 1738 555 0199 or a.smith@example.com.",
         "It is at https://docs.example.com/d/1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f/edit", "Report: docs/reports/2026-12-31-weekly-sales-report-summary.md",
         "Two lines:\n- one\n- two", "A newer proposal takes the place of this one.")


class StoreTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "T", "key": "p/t"}, actor="p/agent")
        self.s.add_message("p/t", "Did you renew it?", actor="founder")

    def said(self):
        return [(e["kind"], e["detail"]["text"]) for e in self.s.task_events("p/t") if e["kind"] in ("reply", "handled")]

    def test_a_token_is_refused_and_nothing_is_stored(self):
        for name, token in TOKENS.items():
            for text in (token, "The key is " + token + " now.", "All done.\n\n" + token):
                for say in (self.s.add_reply, self.s.add_handled):
                    with self.assertRaises(st.ValidationError, msg=name) as e:
                        say("p/t", text, actor="p/agent")
                    self.assertIn("looks like a password", str(e.exception))
                    self.assertIn("first 8 characters", str(e.exception))       # how to say an id that only looks like one
                    self.assertNotIn(token, str(e.exception))
        self.assertEqual(self.said(), [])
        self.assertEqual(len(self.s.unhandled()), 1)            # the message still waits for an answer

    def test_the_usual_words_go_through(self):
        for text in USUAL:
            self.s.add_reply("p/t", text, actor="p/agent")
            self.s.add_handled("p/t", text, actor="p/agent")
        self.assertEqual(self.said(), [x for t in USUAL for x in (("reply", t), ("handled", t))])

    def test_empty_and_too_long_are_still_their_own_errors(self):
        for say in (self.s.add_reply, self.s.add_handled):
            for bad, why in (("  ", "required"), ("word " * 5000, "long"), (None, "")):
                with self.assertRaises(st.ValidationError) as e:
                    say("p/t", bad, actor="p/agent")
                self.assertNotIn("password", str(e.exception))

    def test_what_it_knowingly_lets_through(self):
        """The check goes by shape, as for a note: a short password, and anything inside a link, is not recognised."""
        for text in ("the password is correct-Horse9", "https://example.com/cb?token=" + TOKENS["github"]):
            self.s.add_reply("p/t", text, actor="p/agent")
        self.assertEqual(len(self.said()), 2)

    def test_a_take_tells_the_agent_what_to_do(self):
        self.s.upsert({"project": "P", "title": "Ask", "key": "ask/1"}, actor="founder")
        with self.assertRaises(st.ValidationError) as e:
            self.s.take("ask/1", "trying " + TOKENS["github"], actor="p/agent")
        self.assertIn("first 8 characters", str(e.exception))


class CommandTests(TempDbCase):
    def test_the_command_line_says_why_and_the_second_try_arrives(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "p/t", "--by", "p/agent")
        for cmd in ("reply", "handled"):
            p = self.ftask(cmd, "p/t", "The key is " + TOKENS["github"], "--by", "p/agent", check=2)
            self.assertIn("looks like a password", p.stderr)
            self.assertNotIn(TOKENS["github"], p.stdout + p.stderr)
            self.ftask(cmd, "p/t", "The key is in the secrets store as web/github", "--by", "p/agent")
        self.assertEqual([e["kind"] for e in st.Store(self.db).task_events("p/t") if e["kind"] in ("reply", "handled")], ["reply", "handled"])

    def test_a_refused_end_keeps_the_task_and_the_claim(self):
        s = st.Store(self.db)
        self.ftask("add", "--project", "Agents", "--title", "Agent: build", "--key", "p/agents/b", "--lane", "builds", "--size", "build",
                   "--tried", "agent work", "--by", "p/agent", check=0)
        self.ftask("agent", "claim", "p/agents/b", "--by", "p/agent", check=0)
        for args in (("done", "p/agents/b", "--evidence"), ("agent", "drop", "p/agents/b", "--reason")):
            self.ftask(*args, "it runs with " + TOKENS["stripe"], "--by", "p/agent", check=2)
            t = s.get("p/agents/b")
            self.assertEqual((t["status"], t["note"], t["claimed_by"]), ("open", "", "p/agent"), args)


class RecordTests(TempDbCase):
    """Evidence goes to the thread when the note is the human's own words: a token in it is refused before the task is closed."""
    def test_evidence_with_a_token_closes_nothing(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "T", "key": "p/t"}, actor="p/agent")
        s.set_note("p/t", "do not deploy", actor="founder")
        p = self.ftask("done", "p/t", "--evidence", "it runs with " + TOKENS["stripe"], "--by", "p/agent", check=2)
        t = s.get("p/t")
        self.assertEqual((t["status"], t["note"], [e for e in s.task_events("p/t") if e["kind"] == "reply"]), ("open", "do not deploy", []))
        self.ftask("done", "p/t", "--evidence", "it runs", "--by", "p/agent")
        t = s.get("p/t")
        self.assertEqual((t["status"], t["note"]), ("done", "do not deploy"))
        self.assertIn("it runs", [e for e in s.task_events("p/t") if e["kind"] == "reply"][0]["detail"]["text"])


class ToolTests(TempDbCase):
    def test_the_tools_refuse_it_and_a_close_is_refused_whole(self):
        s, c = st.Store(self.db), Client(self)
        c.initialize()
        c.tool("ftask_add", project="P", title="T", key="p/t")
        for name, more in (("ftask_reply", {}), ("ftask_handled", {}), ("ftask_close", {"outcome": "finished"}), ("ftask_close", {"outcome": "withdrawn"})):
            out = c.fails(self, name, task="p/t", text="The key is " + TOKENS["github"], **more)
            self.assertIn("looks like a password", out)
            self.assertNotIn(TOKENS["github"], out)
        self.assertEqual((s.get("p/t")["status"], [e for e in s.task_events("p/t") if e["kind"] in ("reply", "handled")]), ("open", []))
        self.assertEqual(c.tool("ftask_close", task="p/t", outcome="finished", text="It is renewed")["status"], "done")


class WaitingTests(TempDbCase):
    """What a task waits for, and why it was put off, are checked like a note, whichever command says it."""
    LONG = "worker-7f3a9c2e5b8d1f4a6c0e9b7d"          # an agent's own label that looks like a key

    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.ftask("add", "--project", "Agents", "--title", "Agent: chore", "--key", "p/agents/w", "--size", "chore", "--tried", "agent work", "--by", "p/agent")
        self.ftask("agent", "claim", "p/agents/w", "--by", "p/agent")

    def state(self):
        t = self.s.get("p/agents/w")
        return t["status"], t["waiting_on"], t["defer_reason"], t["defers"], t["claimed_by"], len(self.s.task_events("p/agents/w"))

    def test_a_token_in_it_changes_nothing(self):
        before, text = self.state(), "it needs " + TOKENS["stripe"]
        add = ("add", "--project", "Agents", "--title", "Agent: chore", "--key", "p/agents/w")
        for args in (("agent", "defer", "p/agents/w", "--until", "2030-01-02", "--reason", text), ("wait", "p/agents/w", "--on", text), (*add, "--waiting-on", text),
                     (*add, "--waiting-on", "the bank", "--defer-reason", text)):
            p = self.ftask(*args, "--by", "p/agent", check=2)
            self.assertIn("first 8 characters", p.stderr)
            self.assertNotIn(TOKENS["stripe"], p.stdout + p.stderr)
            self.assertEqual(self.state(), before, args)
        for more in (("--waiting-on", text), ("--waiting-on", "the bank", "--defer-reason", text)):
            self.ftask("add", "--project", "P", "--title", "New", "--key", "p/new", *more, "--by", "p/agent", check=2)
        with self.assertRaises(st.NotFound):
            self.s.get("p/new")

    def test_the_usual_words_go_through(self):
        self.ftask("agent", "defer", "p/agents/w", "--until", "2030-01-02", "--reason", "next step: read build 6b370996, see 2026-12-31-weekly-sales-report-summary.md", "--by", "p/agent")
        t = self.s.get("p/agents/w")
        self.assertEqual((t["status"], t["defers"]), ("waiting", 1))
        self.assertIn("6b370996", t["defer_reason"])
        self.ftask("wait", "p/agents/w", "--on", "Apple review (2-3 days), https://example.com/app/1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f", "--by", "p/agent")
        self.assertIn("Apple review", self.s.get("p/agents/w")["waiting_on"])

    def test_what_stood_there_before_does_not_stop_an_update(self):
        c = self.s._conn()
        c.execute("UPDATE tasks SET status='waiting', claimed_by='', waiting_on=?", ("order " + TOKENS["github"],))
        c.close()
        self.ftask("add", "--project", "Agents", "--title", "Agent: chore, renamed", "--key", "p/agents/w", "--waiting-on", "order " + TOKENS["github"], "--by", "p/agent")
        self.assertEqual(self.s.get("p/agents/w")["title"], "Agent: chore, renamed")
        self.ftask("wait", "p/agents/w", "--on", "order " + TOKENS["github"], "--by", "p/agent")

    def test_the_agents_own_label_is_not_what_is_checked(self):
        self.assertTrue(redact.looks_like_credential(self.LONG))
        self.ftask("done", "p/agents/w", "--evidence", "it runs with " + TOKENS["stripe"], "--by", self.LONG, check=2)
        self.assertEqual(self.s.get("p/agents/w")["note"], "")
        self.ftask("agent", "claim", "p/agents/w", "--by", self.LONG, "--force")
        self.ftask("done", "p/agents/w", "--evidence", "it runs", "--by", self.LONG)
        t = self.s.get("p/agents/w")
        self.assertEqual(t["status"], "done")
        self.assertTrue(t["note"].endswith("evidence (worker-7f3a9…): it runs"))
        self.assertEqual(self.s.task_events("p/agents/w")[-1]["actor"], self.LONG)          # the history has it whole
        self.s.set_note("p/agents/w", t["note"] + "\nthanks", actor="founder", base=t["note"])       # and the note can be written in

    def test_nor_when_a_task_is_dropped(self):
        self.ftask("agent", "claim", "p/agents/w", "--by", self.LONG, "--force")
        self.ftask("agent", "drop", "p/agents/w", "--reason", "not " + TOKENS["jwt"], "--by", self.LONG, check=2)
        self.assertEqual(self.s.get("p/agents/w")["status"], "open")
        self.ftask("agent", "drop", "p/agents/w", "--reason", "nobody needs it", "--by", self.LONG)
        self.assertEqual(self.s.get("p/agents/w")["status"], "cancelled")

    def test_evidence_in_the_thread_is_checked_without_the_label(self):
        self.s.set_note("p/agents/w", "do not deploy", actor="founder")
        self.ftask("agent", "claim", "p/agents/w", "--by", self.LONG, "--force")
        self.ftask("done", "p/agents/w", "--evidence", "it runs with " + TOKENS["stripe"], "--by", self.LONG, check=2)
        self.ftask("done", "p/agents/w", "--evidence", "it runs", "--by", self.LONG)
        t = self.s.get("p/agents/w")
        self.assertEqual((t["status"], t["note"]), ("done", "do not deploy"))
