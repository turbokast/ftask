"""Measuring the human's real time on a task: time_spent, the board's "opened" read mark, `ftask stats`."""
import http.client
import json
import os
import threading
import unittest
from datetime import datetime, timedelta, timezone

from helpers import TempDbCase
from ftask import server
from ftask import store as st

T0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


def at(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ev(seconds, actor="founder", kind="step"):
    return {"at": at(seconds), "actor": actor, "kind": kind}


class TimeSpentTests(unittest.TestCase):
    def test_no_events_is_zero(self):
        self.assertEqual(st.time_spent([]), 0)
        self.assertEqual(st.time_spent([ev(0, "agent/claude")]), 0)

    def test_single_isolated_event_counts_sixty_seconds(self):
        self.assertEqual(st.time_spent([ev(5)]), 60)

    def test_gaps_are_summed(self):
        self.assertEqual(st.time_spent([ev(0), ev(30), ev(100)]), 100)

    def test_a_gap_over_the_cap_counts_only_the_cap(self):
        self.assertEqual(st.time_spent([ev(0), ev(10), ev(4000), ev(4020)]), 10 + 300 + 20)
        self.assertEqual(st.time_spent([ev(0), ev(1000)], cap_seconds=120), 120)
        self.assertEqual(st.time_spent([ev(0), ev(300)]), 300)   # exactly the cap
        self.assertEqual(st.time_spent([ev(0), ev(301)]), 300)

    def test_agent_events_never_count(self):
        evs = [ev(0), ev(5, "tasks/claude"), ev(20, "backfill"), ev(40, "cli", "reply"), ev(60)]
        self.assertEqual(st.time_spent(evs), 60)   # only the two human events, 60 s apart
        self.assertEqual(st.time_spent([ev(0, "agent"), ev(500, "agent"), ev(30)]), 60)   # one human event left: isolated

    def test_order_of_the_list_does_not_matter(self):
        self.assertEqual(st.time_spent([ev(100), ev(0), ev(30)]), 100)

    def test_same_instant_and_bad_times(self):
        self.assertEqual(st.time_spent([ev(7), ev(7)]), 0)
        self.assertEqual(st.time_spent([ev(0), {"at": "garbage", "actor": "founder"}, {"actor": "founder"}, ev(40)]), 40)
        self.assertEqual(st.time_spent([{"at": "garbage", "actor": "founder"}]), 0)

    def test_times_with_offsets_and_without_z(self):
        evs = [{"at": "2026-12-01T10:00:00+00:00", "actor": "founder"}, {"at": "2026-12-01T11:00:10+01:00", "actor": "founder"}]
        self.assertEqual(st.time_spent(evs), 10)


class AttributeTimeTests(unittest.TestCase):
    """One timeline across tasks."""

    def e(self, sec, tid, actor="founder"):
        return {"at": at(sec), "actor": actor, "task_id": tid}

    def test_one_task_alone_matches_time_spent(self):
        for secs in ([5], [0, 30, 100], [0, 10, 4000, 4020], [7, 7], [0, 300], [0, 301]):
            with self.subTest(secs=secs):
                want = st.time_spent([ev(s) for s in secs]) or st.SINGLE_EVENT_S
                self.assertEqual(st.attribute_time([self.e(s, "a") for s in secs]), {"a": want})

    def test_interleaved_tasks_share_the_clock(self):
        # a and b open side by side for 4 minutes: 240 s in all, never 480
        evs = [self.e(0, "a"), self.e(30, "b"), self.e(60, "a"), self.e(120, "b"), self.e(240, "a")]
        got = st.attribute_time(evs)
        self.assertEqual(sum(got.values()), 240)
        self.assertEqual(got, {"a": 30 + 120, "b": 30 + 60})
        per_task = st.time_spent([ev(0), ev(60), ev(240)]) + st.time_spent([ev(30), ev(120)])
        self.assertGreater(per_task, sum(got.values()))   # the old sum counted the overlap twice

    def test_a_break_then_another_task_is_a_new_sitting(self):
        got = st.attribute_time([self.e(0, "a"), self.e(60, "a"), self.e(5000, "b"), self.e(5030, "b")])
        self.assertEqual(got, {"a": 60, "b": 30})
        got = st.attribute_time([self.e(0, "a"), self.e(5000, "a")])   # same task after a break: the cap, as time_spent
        self.assertEqual(got, {"a": 300})

    def test_isolated_events_and_agents(self):
        got = st.attribute_time([self.e(0, "a"), self.e(0, "b"), self.e(10, "c", actor="agent/claude"), self.e(9000, "d")])
        self.assertEqual(got, {"a": 60, "b": 60, "d": 60})
        self.assertEqual(st.attribute_time([]), {})


class Base(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def task(self, name, minutes=None, close="founder", close_at=0, events=(), **kw):
        """A task closed (done) by `close` at second `close_at`, with the human's other events at the given seconds."""
        d = {"project": "P", "title": name, "key": name, "minutes": minutes}
        d.update(kw)
        t = self.s.upsert(d, actor="agent")["task"]
        c = st.connect(self.db)
        try:
            for sec in events:
                st._event(c, t["id"], "founder", "step", {"index": 0}, at=at(sec))
            if close:
                self.s.set_status(t["id"], "done", actor=close)
                c.execute("UPDATE events SET at=? WHERE task_id=? AND kind='done'", (at(close_at), t["id"]))
        finally:
            c.close()
        return t["id"]


class MeasuredTests(Base):
    def test_show_json_has_measured_seconds(self):
        self.task("k", events=[0, 100], close_at=130)
        self.assertEqual(json.loads(self.ftask("show", "k", "--json", check=0).stdout)["measured_seconds"], 130)
        self.task("none", close=None)
        self.assertEqual(json.loads(self.ftask("show", "none", "--json", check=0).stdout)["measured_seconds"], 0)
        self.assertEqual(self.s.measured_seconds("k"), 130)


class StatsTests(Base):
    LINES = {"lines": {"x": {"role": "earn", "group": "G1"}, "y": {"role": "shelf", "group": "G2"}}}

    def setUp(self):
        super().setUp()
        self.task("a", 10, line="x", kind="decide", events=[0, 120], close_at=200)       # 200 s
        # each task in its own sitting (hours apart): one timeline, so tasks worked at the same time share the minutes
        self.task("b", 5, line="x", kind="pay", close_at=10050)                           # one event: 60 s
        self.task("c", 20, events=[20000, 21000], close_at=21100)                         # 300 + 100 capped: 400 s
        self.task("d", 3, line="nonesuch", kind="decide", close_at=30000)                 # 60 s
        # not counted:
        self.task("agent-closed", 99, close="agent/claude")
        self.task("agent-project", 99, project="Agents")
        # (the waiting-on marker is not tested here: closing a task clears waiting_on; see test_settings.py)
        self.task("agent-title", 99, title="Agent: tidy up")
        self.task("agent-key", 99, key="acme/agents/x")
        self.task("still-open", 99, close=None)
        old = self.task("old", 99, close_at=0)
        c = st.connect(self.db)
        c.execute("UPDATE tasks SET done_at='2020-01-01T00:00:00.000Z' WHERE id=?", (old,))
        c.close()
        self.lines_path = self.tmp / "lines.json"
        self.lines_path.write_text(json.dumps(self.LINES))

    def groups(self, res):
        return {g["group"]: (g["tasks"], g["estimated_minutes"], g["measured_seconds"]) for g in res["groups"]}

    def test_by_line_excludes_agent_tasks_and_old_closes(self):
        res = self.s.stats(by="line")
        self.assertEqual(self.groups(res), {"x": (2, 15, 260), "nonesuch": (1, 3, 60), "unassigned": (1, 20, 400)})
        self.assertEqual((res["total"]["tasks"], res["total"]["estimated_minutes"], res["total"]["measured_seconds"]),
                         (4, 38, 720))
        self.assertEqual(res["total"]["measured_minutes"], 12.0)
        self.assertEqual(res["total"]["ratio"], round(12.0 / 38, 2))
        self.assertEqual([g["group"] for g in res["groups"]], ["unassigned", "x", "nonesuch"])  # most measured time first

    def test_by_kind_and_project(self):
        self.assertEqual(self.groups(self.s.stats(by="kind")),
                         {"decide": (2, 13, 260), "pay": (1, 5, 60), "unassigned": (1, 20, 400)})
        self.assertEqual(self.groups(self.s.stats(by="project")), {"P": (4, 38, 720)})

    def test_by_role_uses_the_lines_file_and_unknown_is_unassigned(self):
        os.environ["FTASK_LINES"] = str(self.lines_path)
        self.addCleanup(os.environ.pop, "FTASK_LINES", None)
        res = self.s.stats(by="role")
        self.assertEqual(self.groups(res), {"earn": (2, 15, 260), "unassigned": (2, 23, 460)})
        self.assertEqual(res["lines_file"], str(self.lines_path))

    def test_window(self):
        self.assertEqual(self.s.stats(since="2999-01-01")["total"]["tasks"], 0)
        self.assertIsNone(self.s.stats(since="2999-01-01")["total"]["ratio"])
        self.assertEqual(self.s.stats(since="2019-01-01")["total"]["tasks"], 5)   # the old one is in a wider window
        with self.assertRaises(st.ValidationError):
            self.s.stats(by="nonsense")

    def test_cli_json_and_table(self):
        j = json.loads(self.ftask("stats", "--json", check=0).stdout)
        self.assertEqual((j["by"], j["total"]["tasks"], j["total"]["measured_minutes"]), ("line", 4, 12.0))
        p = self.ftask("stats", "--since", "7d", "--by", "kind", check=0)
        lines = p.stdout.splitlines()
        self.assertEqual(lines[0].split(), ["KIND", "TASKS", "EST_MIN", "MEASURED_MIN", "RATIO"])
        self.assertEqual(lines[1].split(), ["unassigned", "1", "20", "6.7", "0.33"])
        self.assertEqual(lines[-1].split(), ["total", "4", "38", "12", "0.32"])
        self.assertEqual(len({len(x) for x in lines if not x.startswith("-")}), 1)   # aligned: same width on every row
        self.assertEqual(self.ftask("stats", "--by", "nonsense").returncode, 2)
        self.assertEqual(self.ftask("stats", "--since", "nonsense").returncode, 2)

    def test_cli_role_without_a_lines_file_says_so(self):
        p = self.ftask("stats", "--by", "role", check=0)
        self.assertIn("no lines file", p.stderr)
        self.assertEqual(p.stdout.splitlines()[1].split()[0], "unassigned")

    def test_empty_window_is_readable(self):
        p = self.ftask("stats", "--since", "2999-01-01", check=0)
        self.assertIn("no tasks closed by the human", p.stdout)


class OpenedTests(Base):
    def setUp(self):
        super().setUp()
        self.t = self.s.upsert({"project": "P", "title": "T", "key": "k"}, actor="agent")["task"]

    def opened(self):
        return [e for e in self.s.task_events("k") if e["kind"] == "read" and e["detail"].get("opened")]

    def test_one_event_per_task_per_minute(self):
        r = self.s.record_open("k")
        self.assertTrue(r["changed"])
        self.assertFalse(self.s.record_open("k")["changed"])
        self.assertEqual(len(self.opened()), 1)
        self.assertEqual((self.opened()[0]["actor"], self.opened()[0]["detail"]), ("founder", {"opened": True}))
        # another task has its own limit
        self.s.upsert({"project": "P", "title": "U", "key": "u"}, actor="agent")
        self.assertTrue(self.s.record_open("u")["changed"])
        # a minute later it records again
        c = st.connect(self.db)
        minute_ago = (datetime.now(timezone.utc) - timedelta(seconds=61)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        c.execute("UPDATE events SET at=? WHERE kind='read' AND task_id=?", (minute_ago, self.t["id"]))
        c.close()
        self.assertTrue(self.s.record_open("k")["changed"])
        self.assertEqual(len(self.opened()), 2)

    def test_opening_does_not_mark_replies_as_seen_and_counts_as_time(self):
        self.s.add_reply("k", "an answer", actor="agent/claude")
        self.s.record_open("k")
        self.assertEqual(self.s.get("k")["unread_replies"], 1)
        self.assertEqual(self.s.measured_seconds("k"), 60)
        self.assertTrue(self.s.mark_read("k")["changed"])
        self.assertEqual(self.s.get("k")["unread_replies"], 0)

    def test_no_hook_runs_for_it(self):
        out = self.tmp / "hook.out"
        self.write_hook("on-any", f"cat >> {out}\n")
        self.s.record_open("k")
        import time
        time.sleep(0.5)
        self.assertFalse(out.exists())


class OpenedHttpTests(Base):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)
        self.store = self.srv.app.store
        self.t = self.store.upsert({"project": "P", "title": "T", "key": "k"}, actor="agent")["task"]

    def _stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, body, token=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}", "Content-Type": "application/json"}
        if token:
            h["X-CSRF-Token"] = self.srv.app.token
        c.request("POST", path, body=json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw) if raw else None

    def test_needs_the_session_and_the_csrf_token(self):
        self.assertEqual(self.post(f"/api/tasks/{self.t['id']}/read", {"opened": True})[0], 401)
        self.sign_in()
        self.assertEqual(self.post(f"/api/tasks/{self.t['id']}/read", {"opened": True}, token=False)[0], 403)
        self.assertEqual([e for e in self.store.task_events("k") if e["kind"] == "read"], [])

    def test_rate_limited_and_recorded_as_the_founder_from_the_board(self):
        self.sign_in()
        path = f"/api/tasks/{self.t['id']}/read"
        s1, j1 = self.post(path, {"opened": True})
        s2, j2 = self.post(path, {"opened": True})
        self.assertEqual((s1, j1["changed"], s2, j2["changed"]), (200, True, 200, False))
        evs = [e for e in self.store.task_events("k") if e["kind"] == "read"]
        self.assertEqual(len(evs), 1)
        self.assertEqual((evs[0]["actor"], evs[0]["detail"]["via"], evs[0]["detail"]["opened"]), ("founder", "ui-session", True))
        # the old meaning of /read (replies seen) is unchanged
        self.store.add_reply("k", "hi", actor="agent/claude")
        s3, j3 = self.post(path, {})
        self.assertEqual((s3, j3["changed"], j3["task"]["unread_replies"]), (200, True, 0))

    def test_board_page_carries_the_chips_and_the_opened_call(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/", headers={"Host": f"localhost:{self.port}"})
        html = c.getresponse().read().decode()
        c.close()
        for needle in ("qchip", "t.line_group || t.line", "noteOpened", "{ opened: true }"):
            self.assertIn(needle, html)


if __name__ == "__main__":
    unittest.main()
