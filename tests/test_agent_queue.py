"""The agents' own queue: lane, size, claims,
counted defers with a cap on chores, promote, drop, stats, and the derived actor label."""
import json
import os
import threading
import unittest
from pathlib import Path

from helpers import TempDbCase

from ftask import cli
from ftask import store as st

KEY = "t/agents/chase"
DATE = "date 2026-12-01 (agent does this)"


def agent_task(s, key=KEY, **extra):
    data = {"project": "Agents", "title": "Agent: chase the reply", "key": key, "waiting_on": DATE}
    data.update(extra)
    return s.upsert(data, actor="maker/claude")["task"]


def come_due(s, ref):
    s.set_status(ref, "open", actor="tracker/script")


def park_again(s, ref, n, **extra):
    data = {"project": "Agents", "title": "Agent: chase the reply", "key": ref,
            "waiting_on": f"date 2026-12-2{n} (agent does this)", "defer_reason": f"no reply {n}"}
    data.update(extra)
    return s.upsert(data, actor="worker/claude")


class StoreTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def test_new_agent_task_is_a_chore_and_founder_task_has_no_size(self):
        self.assertEqual(agent_task(self.s)["size"], "chore")
        f = self.s.upsert({"project": "Studio", "title": "Approve the email", "key": "s/a"}, actor="x")["task"]
        self.assertIsNone(f["size"])
        self.assertEqual(f["defers"], 0)

    def test_lane_and_size_are_validated(self):
        with self.assertRaises(st.ValidationError):
            agent_task(self.s, size="huge")
        with self.assertRaises(st.ValidationError):
            agent_task(self.s, lane="Has Spaces")
        t = agent_task(self.s, lane="Repo:Acme", size="watch")
        self.assertEqual((t["lane"], t["size"]), ("repo:acme", "watch"))

    def test_parking_after_coming_due_counts_with_reason(self):
        agent_task(self.s)
        come_due(self.s, KEY)
        r = park_again(self.s, KEY, 1)
        self.assertEqual((r["task"]["defers"], r["task"]["defer_reason"]), (1, "no reply 1"))
        ev = [e for e in self.s.task_events(KEY) if e["kind"] == "waiting"][-1]
        self.assertEqual(ev["detail"]["defer"], 1)

    def test_parking_a_task_that_never_came_due_is_not_a_defer(self):
        t = self.s.upsert({"project": "Agents", "title": "Agent: do x", "key": "t/agents/new"}, actor="a")["task"]
        self.assertEqual(t["status"], "open")
        r = self.s.set_status("t/agents/new", "waiting", actor="a", waiting_on="date 2026-12-30 (agent does this)")
        self.assertEqual(r["task"]["defers"], 0)

    def test_parking_a_task_taken_from_the_queue_counts_even_if_it_never_came_due(self):
        # 14 Dec trial: the chores lane took two tasks that were simply open (never reopened from a date) and parked them
        t = self.s.upsert({"project": "Agents", "title": "Agent: do x", "key": "t/agents/open",
                           "lane": "chores"}, actor="a")["task"]
        self.assertEqual(t["status"], "open")
        self.assertEqual(self.s.next_agent_task("chores", actor="lane/chores")["key"], "t/agents/open")
        r = self.s.set_status("t/agents/open", "waiting", actor="lane/chores",
                              waiting_on="date 2026-12-16 (agent does this)", defer_reason="DNS not done")
        self.assertEqual((r["task"]["defers"], r["task"]["defer_reason"], r["task"]["claimed_by"]), (1, "DNS not done", ""))

    def test_promote_releases_the_claim_for_the_builds_lane(self):
        agent_task(self.s, lane="chores")
        come_due(self.s, KEY)
        self.assertEqual(self.s.next_agent_task("chores", actor="lane/chores")["key"], KEY)
        t = self.s.promote(KEY, actor="lane/chores")
        self.assertEqual((t["size"], t["lane"], t["claimed_by"]), ("build", "builds", ""))
        self.assertEqual(self.s.next_agent_task("builds", actor="lane/builds", sizes=("build",))["key"], KEY)

    def test_fourth_defer_of_a_chore_is_refused_with_the_ways_out(self):
        agent_task(self.s)
        for n in (1, 2, 3):
            come_due(self.s, KEY)
            park_again(self.s, KEY, n)
        come_due(self.s, KEY)
        with self.assertRaises(st.ValidationError) as cm:
            park_again(self.s, KEY, 4)
        msg = str(cm.exception)
        for words in ("3 times", "ftask agent promote", "ftask agent drop", "no reply 3"):
            self.assertIn(words, msg)
        self.assertEqual(self.s.get(KEY)["status"], "open")   # nothing changed
        with self.assertRaises(st.ValidationError):            # the plain status path is capped too
            self.s.set_status(KEY, "waiting", actor="w", waiting_on="date 2026-12-29 (agent does this)")

    def test_promoting_in_the_same_add_or_by_command_lifts_the_cap(self):
        agent_task(self.s)
        for n in (1, 2, 3):
            come_due(self.s, KEY)
            park_again(self.s, KEY, n)
        come_due(self.s, KEY)
        r = park_again(self.s, KEY, 4, size="watch")
        self.assertEqual((r["task"]["status"], r["task"]["size"], r["task"]["defers"]), ("waiting", "watch", 4))
        come_due(self.s, KEY)
        t = self.s.promote(KEY, actor="w")
        self.assertEqual((t["size"], t["lane"]), ("build", "builds"))
        self.s.set_status(KEY, "waiting", actor="w", waiting_on="date 2026-12-31 (agent does this)")

    def test_founder_is_never_refused(self):
        agent_task(self.s)
        for n in (1, 2, 3):
            come_due(self.s, KEY)
            park_again(self.s, KEY, n)
        come_due(self.s, KEY)
        self.s.set_status(KEY, "waiting", actor="founder", waiting_on="date 2026-12-31 (agent does this)")

    def test_claims_are_exclusive_and_end_when_parked_or_closed(self):
        agent_task(self.s, lane="chores")
        come_due(self.s, KEY)
        t = self.s.next_agent_task("chores", actor="w1")
        self.assertEqual(t["claimed_by"], "w1")
        self.assertIsNone(self.s.next_agent_task("chores", actor="w2"))
        with self.assertRaises(st.ValidationError):
            self.s.claim(KEY, actor="w2")
        self.s.claim(KEY, actor="w1")                     # renewing your own claim is fine
        self.s.claim(KEY, actor="w2", force=True)
        self.s.set_status(KEY, "done", actor="w2")
        self.assertEqual(self.s.get(KEY)["claimed_by"], "")

    def test_next_skips_builds_watches_founder_tasks_and_other_lanes(self):
        agent_task(self.s, key="t/agents/b", lane="chores", size="build")
        agent_task(self.s, key="t/agents/w", lane="chores", size="watch")
        agent_task(self.s, key="t/agents/o", lane="inbox")
        self.s.upsert({"project": "Studio", "title": "Founder thing", "key": "s/f", "lane": "chores"}, actor="x")
        agent_task(self.s, key="t/agents/c", lane="chores", priority=5)
        for k in ("t/agents/b", "t/agents/w", "t/agents/o", "t/agents/c"):
            come_due(self.s, k)
        self.assertEqual(self.s.next_agent_task("chores", actor="w")["key"], "t/agents/c")
        self.s.set_status("t/agents/c", "done", actor="w")      # one task at a time: finish it first
        self.assertIsNone(self.s.next_agent_task("chores", actor="w"))
        self.assertEqual(self.s.next_agent_task("chores", actor="w", sizes=("build",))["key"], "t/agents/b")

    def test_general_lane_takes_tasks_with_no_lane(self):
        agent_task(self.s)
        come_due(self.s, KEY)
        self.assertEqual(self.s.next_agent_task("general", actor="w")["key"], KEY)

    def test_concurrent_next_never_hands_out_the_same_task(self):
        for i in range(6):
            agent_task(self.s, key=f"t/agents/k{i}", lane="chores")
            come_due(self.s, f"t/agents/k{i}")
        got, lock = [], threading.Lock()

        def worker(n):
            s = st.Store(self.db)
            while True:
                t = s.next_agent_task("chores", actor=f"w{n}")
                if t is None:
                    return
                with lock:
                    got.append(t["key"])
                s.set_status(t["key"], "done", actor=f"w{n}")   # one task at a time: finish before the next
        ts = [threading.Thread(target=worker, args=(n,)) for n in range(4)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(got), sorted(f"t/agents/k{i}" for i in range(6)))

    def test_queue_and_stats(self):
        agent_task(self.s, lane="chores")
        come_due(self.s, KEY)
        park_again(self.s, KEY, 1)
        agent_task(self.s, key="t/agents/x", lane="chores")
        come_due(self.s, "t/agents/x")
        self.s.next_agent_task("chores", actor="w9")
        q = self.s.agent_queue()
        self.assertEqual(q["lanes"]["chores"]["open"], 1)
        self.assertEqual(q["lanes"]["chores"]["waiting"], 1)
        self.assertEqual(q["lanes"]["chores"]["claimed"], 1)
        a = self.s.agent_stats(st.parse_since("1d"))["actors"]
        self.assertEqual(a["worker/claude"]["defers"], 1)
        self.assertEqual(a["w9"]["claimed"], 1)

    def test_agent_commands_refuse_ftask(self):
        self.s.upsert({"project": "Studio", "title": "Founder thing", "key": "s/f"}, actor="x")
        with self.assertRaises(st.ValidationError):
            self.s.claim("s/f", actor="w")
        with self.assertRaises(st.ValidationError):
            self.s.promote("s/f", actor="w")


class CliTests(TempDbCase):
    def test_defer_promote_drop_and_queue_from_the_command_line(self):
        self.ftask("add", "--project", "Agents", "--title", "Agent: chase", "--key", KEY, "--waiting-on", DATE,
                   "--lane", "chores", "--by", "m/claude", check=0)
        self.ftask("open", KEY, "--by", "tracker/script", check=0)
        out = self.ftask("agent", "next", "--lane", "chores", "--by", "w/claude", check=0).stdout
        self.assertIn("claimed by w/claude", out)
        self.ftask("agent", "defer", KEY, "--until", "2026-12-20", "--by", "w/claude", check=2)   # needs a reason
        out = self.ftask("agent", "defer", KEY, "--until", "2026-12-20", "--reason", "no reply", "--by", "w/claude",
                         check=0).stdout
        self.assertIn("put off 1x", out)
        t = json.loads(self.ftask("show", KEY, "--json", check=0).stdout)
        t = t.get("task", t)
        self.assertEqual((t["waiting_on"], t["defer_reason"], t["claimed_by"]),
                         ("date 2026-12-20 (agent does this)", "no reply", ""))
        self.assertIn("chores", self.ftask("agent", "queue", check=0).stdout)
        self.ftask("agent", "next", "--lane", "chores", "--by", "w/claude", check=1)    # nothing due
        self.ftask("agent", "drop", KEY, "--reason", "superseded", "--by", "w/claude", check=0)
        self.assertEqual(json.loads(self.ftask("show", KEY, "--json", check=0).stdout).get("status")
                         or json.loads(self.ftask("show", KEY, "--json", check=0).stdout)["task"]["status"], "cancelled")
        notice = json.loads(self.ftask("show", "t/agent-queue/dropped-" + t["id"], "--json", check=0).stdout)
        notice = notice.get("task", notice)
        self.assertEqual((notice["kind"], notice["status"]), ("notice", "done"))
        self.assertFalse(st.is_agent_task(notice))   # the human sees it
        self.assertIn("w/claude", self.ftask("agent", "stats", check=0).stdout)

    def test_derived_actor_inside_a_session(self):
        p = self.ftask("add", "--project", "P", "--title", "T", "--key", "p/t",
                       env={"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abcd1234-ef"}, check=0)
        self.assertIn("no --by given", p.stderr)
        t = json.loads(self.ftask("show", "p/t", "--json", check=0).stdout)
        t = t.get("task", t)
        self.assertRegex(t["created_by"], r"^[^/]+/claude#abcd$")
        p = self.ftask("add", "--project", "P", "--title", "T2", "--key", "p/t2", check=0)   # outside a session
        self.assertNotIn("no --by given", p.stderr)

    def test_by_in_the_json_is_who_did_it(self):
        inside = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "abcd1234-ef"}
        def add(items, *flags, code=0):
            return self.ftask("add", "--json", "-", *flags, env=inside, input=json.dumps(items), check=code)
        def who(key):
            return [e["actor"] for e in json.loads(self.ftask("show", key, "--json").stdout)["events"]]
        p = add([{"project": "P", "title": "A", "key": "p/a", "by": "one"}, {"project": "P", "title": "B", "key": "p/b", "by": "two"}])
        self.assertNotIn("no --by given", p.stderr)
        self.assertEqual((who("p/a"), who("p/b")), (["one"], ["two"]))
        p = add([{"project": "P", "title": "C", "key": "p/c", "by": "one"}, {"project": "P", "title": "D", "key": "p/d"}])
        self.assertIn("no --by given", p.stderr)                      # said for the one that has none
        self.assertEqual(who("p/c"), ["one"])
        self.assertRegex(who("p/d")[0], r"/claude#abcd$")
        add({"project": "P", "title": "E", "key": "p/e", "by": "one"}, "--by", "three")
        self.assertEqual(who("p/e"), ["three"])                       # the flag wins, on the card too
        made = lambda key: json.loads(self.ftask("show", key, "--json").stdout)["created_by"]
        self.assertEqual((made("p/e"), made("p/a")), ("three", "one"))
        add({"project": "P", "title": "G", "key": "p/g", "by": "one", "created_by": "maker"})
        self.assertEqual((who("p/g"), made("p/g")), (["one"], "maker"))
        self.assertIn("by must be text", add({"project": "P", "title": "H", "by": 7}, code=2).stderr)
        self.assertIn("reserved", add({"project": "P", "title": "F", "by": "founder"}, code=2).stderr)
        self.assertIn("empty", add([], code=2).stderr)

    def test_derived_actor_function(self):
        self.assertEqual(cli.derived_actor({}, "/x/y"), "cli")
        self.assertEqual(cli.derived_actor({"CLAUDECODE": "1"}, "/home/a/work/acme"), "acme/claude")
        self.assertEqual(cli.derived_actor({"CLAUDE_CODE_SESSION_ID": "9f8e7d"}, "/w"), "w/claude#9f8e")
        self.assertEqual(cli.derived_actor({"CODEX_THREAD_ID": "zz11"}, "/w/q"), "q/codex#zz11")


class CalibrationTests(TempDbCase):
    def test_ratio_per_kind_needs_enough_closes_and_is_clamped(self):
        s = st.Store(self.db)
        c = st.connect(self.db)
        for i in range(10):
            t = s.upsert({"project": "Studio", "title": f"Approve {i}", "key": f"s/a{i}", "kind": "approve", "minutes": 10},
                         actor="x")["task"]
            # three human events a minute apart = 2 measured minutes, then their Done
            for m, kind in ((0, "read"), (1, "step"), (2, "done")):
                c.execute("INSERT INTO events(task_id,at,actor,kind) VALUES (?,?,?,?)",
                          (t["id"], st._iso_utc(st.datetime.now(st.timezone.utc) - st.timedelta(hours=i + 1, minutes=-m)),
                           "founder", kind))
            c.execute("UPDATE tasks SET status='done', done_at=? WHERE id=?", (st.now(), t["id"]))
        c.commit()
        st._CALIBRATION_CACHE.clear()
        cal = s.calibration()
        self.assertEqual(cal["approve"], 0.5)     # 2 of 10 minutes = 0.2, clamped up to the 0.5 floor
        self.assertNotIn("call", cal)             # no data
        self.assertEqual(st.calibrated_minutes(10, "approve", cal), 5)
        self.assertEqual(st.calibrated_minutes(10, "call", cal), 5)   # falls back to the overall ratio
        self.assertEqual(st.calibrated_minutes(10, "call", {}), 10)   # no data at all: unchanged


if __name__ == "__main__":
    unittest.main()


class LifecycleTests(TempDbCase):
    """Agent runs, session ids on events, claim heartbeat, one task at a time."""

    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self._env = {k: os.environ.pop(k, None) for k in ("FTASK_SESSION", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID")}     # agent_session() reads these

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        super().tearDown()

    def test_agent_events_carry_the_session_and_founder_events_do_not(self):
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-a"
        agent_task(self.s)
        self.s.set_note(KEY, "agent note", actor="work/claude")
        self.s.set_note(KEY, "their note", actor="founder")
        ev = self.s.task_events(KEY)
        c = st.connect(self.db)
        rows = c.execute("SELECT actor, session FROM events WHERE kind='note' ORDER BY seq").fetchall()
        self.assertEqual([(r[0], r[1]) for r in rows], [("work/claude", "sess-a"), ("founder", None)])
        self.assertTrue(ev)

    def test_heartbeat_extends_the_holders_claim_only(self):
        agent_task(self.s, lane="chores")
        come_due(self.s, KEY)
        t = self.s.next_agent_task("chores", actor="lane/chores", minutes=1)
        first = t["claim_until"]
        self.s.set_note(KEY, "other agent", actor="other/claude")
        self.assertEqual(self.s.get(KEY)["claim_until"], first)
        self.s.set_note(KEY, "progress", actor="lane/chores")
        self.assertGreater(self.s.get(KEY)["claim_until"], first)

    def test_next_refuses_while_holding_a_claim_unless_forced(self):
        agent_task(self.s, key="t/agents/a", lane="chores")
        agent_task(self.s, key="t/agents/b", lane="chores")
        for k in ("t/agents/a", "t/agents/b"):
            come_due(self.s, k)
        got = self.s.next_agent_task("chores", actor="lane/chores")["key"]
        with self.assertRaises(st.ValidationError) as e:
            self.s.next_agent_task("chores", actor="lane/chores")
        self.assertIn(got, str(e.exception))
        self.assertIsNotNone(self.s.next_agent_task("chores", actor="lane/chores", force=True))
        self.s.set_status(got, "done", actor="lane/chores")          # finishing frees the next one
        self.assertIsNone(self.s.next_agent_task("chores", actor="w9"))  # both taken now

    def test_run_lifecycle_counts_and_releases_claims_at_the_end(self):
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-r"
        self.s.run_start("sess-r", kind="seat", seat="studio", actor="lane/x", source="startup")
        agent_task(self.s, lane="chores")
        come_due(self.s, KEY)
        self.s.next_agent_task("chores", actor="lane/x")
        self.assertEqual(self.s.run_bump("sess-r", "compactions"), 1)
        self.assertEqual(self.s.run_bump("sess-r", "compactions"), 2)
        self.s.run_bump("sess-r", "pushes")
        r = self.s.run_end("sess-r", reason="clear", tokens_in=10, tokens_out=5)
        self.assertEqual((r["end_reason"], r["compactions"], r["pushes"], r["released"]), ("clear", 2, 1, [KEY]))
        self.assertEqual(self.s.get(KEY)["claimed_by"], "")
        row = self.s.runs()[0]
        self.assertEqual((row["tasks_touched"], row["kind"]), (1, "seat"))
        stats = self.s.run_stats("2000-01-01T00:00:00Z")["seat"]
        self.assertEqual((stats["runs"], stats["over_2_compactions"], stats["rotated"]), (1, 1, 1))
        again = self.s.run_start("sess-r", kind="seat", source="resume")     # resumed: reopened, counts kept
        self.assertEqual((again["ended_at"], again["compactions"]), (None, 2))

    def test_run_commands_from_the_cli(self):
        tr = self.tmp / "t.jsonl"
        tr.write_text('{"message":{"id":"m1","usage":{"input_tokens":3,"cache_creation_input_tokens":4,"output_tokens":5}}}\n'
                      '{"message":{"id":"m1","usage":{"input_tokens":3,"cache_creation_input_tokens":4,"output_tokens":5}}}\n')
        out = self.ftask("run", "start", "--session", "s-cli", "--kind", "worker", "--lane", "chores", "--json", check=0).stdout
        self.assertEqual(json.loads(out)["lane"], "chores")
        self.assertEqual(self.ftask("run", "compact", "--session", "s-cli", check=0).stdout.strip(), "1")
        out = self.ftask("run", "end", "--session", "s-cli", "--reason", "done", "--transcript", str(tr), "--json",
                         check=0).stdout
        self.assertEqual((json.loads(out)["tokens_in"], json.loads(out)["tokens_out"]), (7, 5))
        self.assertIn("worker", self.ftask("run", "stats", check=0).stdout)

    def test_run_end_releases_claims_made_by_the_session_under_any_name(self):
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-z"
        self.s.run_start("sess-z", kind="seat", actor="work/claude#sess")
        agent_task(self.s, lane="chores")
        come_due(self.s, KEY)
        self.s.next_agent_task("chores", actor="other-folder/claude#sess")   # claimed from another folder
        r = self.s.run_end("sess-z", reason="clear")
        self.assertEqual(r["released"], [KEY])
        self.assertEqual(self.s.get(KEY)["claimed_by"], "")

    def test_run_end_preserves_another_open_sessions_claim_under_the_same_actor(self):
        actor = "shop/claude"
        other = "t/agents/other"
        self.s.run_start("sess-ending", actor=actor)
        self.s.run_start("sess-running", actor=actor)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-ending"
        for key in (KEY, other):
            agent_task(self.s, key=key)
            come_due(self.s, key)
            self.s.claim(key, actor=actor)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-running"
        claimed = self.s.claim(other, actor=actor)
        events = self.s.task_events(other)

        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-ending"
        r = self.s.run_end("sess-ending")

        self.assertEqual(r["released"], [KEY])
        self.assertEqual(self.s.get(KEY)["claimed_by"], "")
        self.assertIsNone(self.s.get(KEY)["claim_until"])
        release = self.s.task_events(KEY)[-1]
        self.assertEqual((release["actor"], release["kind"], release["detail"]),
                         (actor, "released", {"was": actor, "why": "session ended (other)"}))
        kept = self.s.get(other)
        self.assertEqual((kept["claimed_by"], kept["claim_until"]), (actor, claimed["claim_until"]))
        self.assertEqual(self.s.task_events(other), events)
        self.assertEqual([run["session"] for run in self.s.runs(open_only=True)], ["sess-running"])

    def test_run_end_releases_actor_claim_without_a_session_id(self):
        actor = "shop/claude"
        self.s.run_start("sess-ending", actor=actor)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        agent_task(self.s)
        come_due(self.s, KEY)
        self.s.claim(KEY, actor=actor)

        r = self.s.run_end("sess-ending", reason="clear")

        self.assertEqual(r["released"], [KEY])
        self.assertEqual(self.s.get(KEY)["claimed_by"], "")
        self.assertIsNone(self.s.get(KEY)["claim_until"])
        release = self.s.task_events(KEY)[-1]
        self.assertEqual((release["actor"], release["kind"], release["detail"]),
                         (actor, "released", {"was": actor, "why": "session ended (clear)"}))

    def test_run_end_releases_actor_claim_from_an_already_ended_session(self):
        actor = "shop/claude"
        self.s.run_start("sess-ending", actor=actor)
        self.s.run_start("sess-ended", actor=actor)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-ended"
        agent_task(self.s)
        come_due(self.s, KEY)
        self.s.claim(KEY, actor=actor)
        # A stale claim left behind by a session whose run has already ended.
        c = st.connect(self.db)
        c.execute("UPDATE runs SET ended_at=? WHERE session=?", (st.now(), "sess-ended"))
        c.commit()
        c.close()

        r = self.s.run_end("sess-ending")

        self.assertEqual(r["released"], [KEY])
        self.assertEqual(self.s.get(KEY)["claimed_by"], "")
        self.assertIsNone(self.s.get(KEY)["claim_until"])
        release = self.s.task_events(KEY)[-1]
        self.assertEqual((release["actor"], release["kind"], release["detail"]),
                         (actor, "released", {"was": actor, "why": "session ended (other)"}))

    def test_run_end_preserves_actor_claim_from_a_session_without_a_run(self):
        actor = "shop/claude"
        self.s.run_start("sess-ending", actor=actor)
        os.environ["CLAUDE_CODE_SESSION_ID"] = "sess-unknown"
        agent_task(self.s)
        come_due(self.s, KEY)
        claimed = self.s.claim(KEY, actor=actor)
        events = self.s.task_events(KEY)

        r = self.s.run_end("sess-ending")

        self.assertEqual(r["released"], [])
        kept = self.s.get(KEY)
        self.assertEqual((kept["claimed_by"], kept["claim_until"]), (actor, claimed["claim_until"]))
        self.assertEqual(self.s.task_events(KEY), events)

    def _claimed_from_the_cli(self, key, **ids):
        agent_task(self.s, key=key)
        come_due(self.s, key)
        self.ftask("agent", "claim", key, "--by", "shop/claude", env=ids, check=0)

    def _run_end_from_the_cli(self, session, **ids):
        return json.loads(self.ftask("run", "end", "--session", session, "--json", env=ids, check=0).stdout)["released"]

    def test_run_end_from_the_cli_keeps_the_claim_of_another_session_with_the_same_name(self):
        for sid, key in (("one", KEY), ("two", "t/agents/other")):
            self.ftask("run", "start", "--session", sid, "--actor", "shop/claude", check=0)
            self._claimed_from_the_cli(key, CLAUDE_CODE_SESSION_ID=sid)
        self.assertEqual(self._run_end_from_the_cli("one", CLAUDE_CODE_SESSION_ID="one"), [KEY])
        self.assertEqual(self.s.get("t/agents/other")["claimed_by"], "shop/claude")

    def test_run_end_releases_the_claims_of_an_agent_the_board_started(self):
        for hook in ({}, {"CLAUDE_CODE_SESSION_ID": "tool"}):                 # its hooks may or may not be given the tool's own id
            self.ftask("run", "start", "--session", "tool", "--actor", "shop/claude", check=0)
            self._claimed_from_the_cli(KEY, FTASK_SESSION="board", CLAUDE_CODE_SESSION_ID="tool")
            self.assertEqual(self._run_end_from_the_cli("tool", FTASK_SESSION="board", **hook), [KEY])

    def test_ending_another_session_keeps_the_claims_of_the_one_that_ends_it(self):
        self.ftask("run", "start", "--session", "old", "--actor", "shop/claude", check=0)
        self._claimed_from_the_cli(KEY, FTASK_SESSION="board", CLAUDE_CODE_SESSION_ID="tool")
        self.assertEqual(self._run_end_from_the_cli("old", FTASK_SESSION="board", CLAUDE_CODE_SESSION_ID="tool"), [])
        self.assertEqual(self.s.get(KEY)["claimed_by"], "shop/claude")

    def test_the_second_id_frees_nothing_of_a_session_with_its_own_run_or_another_name(self):
        for sid in ("old", "live"):
            self.ftask("run", "start", "--session", sid, "--actor", "shop/claude", check=0)
        self._claimed_from_the_cli(KEY, FTASK_SESSION="live")
        self.assertEqual(self._run_end_from_the_cli("old", FTASK_SESSION="live"), [])
        self.ftask("run", "start", "--session", "nested", "--actor", "shop/helper", check=0)      # it got FTASK_SESSION from the agent that started it
        self._claimed_from_the_cli("t/agents/other", FTASK_SESSION="board")
        self.assertEqual(self._run_end_from_the_cli("nested", FTASK_SESSION="board", CLAUDE_CODE_SESSION_ID="nested"), [])

    def test_agent_build_done_wants_evidence_and_records_it(self):
        self.ftask("add", "--project", "Agents", "--title", "Agent: build x", "--key", "t/agents/bx",
                   "--size", "build", "--lane", "builds", "--by", "m/claude", check=0)
        r = self.ftask("done", "t/agents/bx", "--by", "w/claude")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--evidence", r.stderr)
        self.assertNotEqual(json.loads(self.ftask("show", "t/agents/bx", "--json", check=0).stdout).get("task", {}).get("status"), "done")
        self.ftask("done", "t/agents/bx", "--evidence", "pnpm verify green; used it on a phone", "--by", "w/claude",
                   check=0)
        t = json.loads(self.ftask("show", "t/agents/bx", "--json", check=0).stdout)
        t = t.get("task", t)
        self.assertEqual(t["status"], "done")
        self.assertIn("evidence (w/claude): pnpm verify green", t["note"])
