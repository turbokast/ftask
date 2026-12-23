"""The weekly hours budget: the budget file, budget_week, `ftask budget`, the `add` load line, /api/budget, and the
optional rank behind the "budget" order of the To do list."""
import http.client
import json
import os
import threading
import unittest
from datetime import datetime, timedelta, timezone

from helpers import TempDbCase
from ftask import budget as bg
from ftask import server
from ftask import store as st

LINES = {"lines": {
    "helpline": {"role": "earn", "group": "Phone products"},
    "betline": {"role": "bet-active"},
    "datedbet": {"role": "bet-dated"},
    "launchy": {"role": "launch"},
    "mine": {"role": "own"},
    "oddity": {"role": "something-new"},
    "norole": {},
}}
BUDGET = {"weekly_hours": 30, "buckets": {
    "earn": {"share": 0.6, "roles": ["earn"], "label": "Paid work", "points": 40},
    "bets": {"share": 0.25, "roles": ["bet-active", "bet-dated"], "label": "Bets", "points": 25},
    "launch_own": {"share": 0.15, "roles": ["launch", "own"], "label": "Launches and own projects", "points": 10},
}}


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc(*a):
    return datetime(*a, tzinfo=timezone.utc)


class Base(TempDbCase):
    def setUp(self):
        super().setUp()
        saved = {k: os.environ.get(k) for k in ("FTASK_BUDGET", "FTASK_LINES", "XDG_CONFIG_HOME", "XDG_DATA_HOME")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        for k in saved:
            os.environ.pop(k, None)
        self.s = st.Store(self.db)

    def use(self, budget=BUDGET, lines=LINES):
        """Point FTASK_BUDGET / FTASK_LINES at temporary files (None: leave that one unset)."""
        if budget is not None:
            p = self.tmp / "budget.json"
            p.write_text(budget if isinstance(budget, str) else json.dumps(budget))
            os.environ["FTASK_BUDGET"] = str(p)
        if lines is not None:
            p = self.tmp / "lines.json"
            p.write_text(json.dumps(lines))
            os.environ["FTASK_LINES"] = str(p)

    def task(self, name, line=None, minutes=None, **kw):
        d = {"project": "P", "title": name, "key": name, "minutes": minutes}
        if line:
            d["line"] = line
        d.update(kw)
        return self.s.upsert(d, actor="agent")["task"]

    def ev(self, tid, when, actor="founder", kind="step"):
        c = st.connect(self.db)
        try:
            st._event(c, tid, actor, kind, {"index": 0}, at=iso(when) if isinstance(when, datetime) else when)
        finally:
            c.close()

    def bucket(self, week, bid):
        return next(g for g in week["buckets"] if g["id"] == bid)


class BudgetFileTests(Base):
    def test_valid_file_is_loaded(self):
        self.use()
        cfg = bg.load(self.db)
        self.assertEqual(cfg["weekly_hours"], 30.0)
        self.assertEqual(list(cfg["buckets"]), ["earn", "bets", "launch_own"])
        self.assertEqual(cfg["buckets"]["bets"], {"share": 0.25, "roles": ["bet-active", "bet-dated"], "label": "Bets", "points": 25})

    def test_label_is_optional_and_shares_need_not_add_up(self):
        self.use({"weekly_hours": 10.5, "buckets": {"a": {"share": 0.2, "roles": ["x"]}, "b": {"share": 0, "roles": ["y"]}}})
        cfg = bg.load(self.db)
        self.assertEqual((cfg["buckets"]["a"]["label"], cfg["weekly_hours"]), ("a", 10.5))

    def test_invalid_files_mean_no_budget(self):
        ok = json.loads(json.dumps(BUDGET))

        def mutated(fn):
            d = json.loads(json.dumps(ok))
            fn(d)
            return d
        bad = {
            "not json": "{nope",
            "list": [],
            "no hours": {"buckets": ok["buckets"]},
            "zero hours": mutated(lambda d: d.update(weekly_hours=0)),
            "negative hours": mutated(lambda d: d.update(weekly_hours=-3)),
            "too many hours": mutated(lambda d: d.update(weekly_hours=169)),
            "string hours": mutated(lambda d: d.update(weekly_hours="30")),
            "bool hours": mutated(lambda d: d.update(weekly_hours=True)),
            "no buckets": {"weekly_hours": 30},
            "empty buckets": {"weekly_hours": 30, "buckets": {}},
            "buckets a list": {"weekly_hours": 30, "buckets": []},
            "share above 1": mutated(lambda d: d["buckets"]["earn"].update(share=1.5)),
            "negative share": mutated(lambda d: d["buckets"]["earn"].update(share=-0.1)),
            "string share": mutated(lambda d: d["buckets"]["earn"].update(share="0.6")),
            "missing share": mutated(lambda d: d["buckets"]["earn"].pop("share")),
            "roles not a list": mutated(lambda d: d["buckets"]["earn"].update(roles="earn")),
            "empty roles": mutated(lambda d: d["buckets"]["earn"].update(roles=[])),
            "role not a string": mutated(lambda d: d["buckets"]["earn"].update(roles=[3])),
            "role in two buckets": mutated(lambda d: d["buckets"]["bets"].update(roles=["earn"])),
            "label not a string": mutated(lambda d: d["buckets"]["earn"].update(label=5)),
            "a bucket called other": mutated(lambda d: d["buckets"].update({"other": {"share": 0.1, "roles": ["z"]}})),
            "bucket not an object": mutated(lambda d: d["buckets"].update(earn=1)),
        }
        for name, content in bad.items():
            self.use(content, lines=None)
            self.assertIsNone(bg.load(self.db), name)
        self.assertIsNone(bg.parse(float("nan")))
        self.assertIsNone(bg.parse({"weekly_hours": float("nan"), "buckets": ok["buckets"]}))

    def test_no_file_means_no_budget_and_nothing_else_changes(self):
        self.assertIsNone(bg.load(self.db))
        self.assertIsNone(self.s.budget_week())
        os.environ["FTASK_BUDGET"] = str(self.tmp / "missing.json")
        self.assertIsNone(bg.load(self.db))
        self.assertIsNone(self.s.budget_week())
        t = self.task("k", minutes=5)
        snap = self.s.snapshot()
        self.assertNotIn("ranks", snap)
        self.assertTrue(all("rank" not in x for x in snap["tasks"]))
        self.assertNotIn("rank", self.s.get(t["id"]))

    def test_pointer_file_is_only_read_for_the_real_database(self):
        p = self.tmp / "budget.json"
        p.write_text(json.dumps(BUDGET))
        cfg = self.tmp / "cfg" / "ftask"
        cfg.mkdir(parents=True)
        (cfg / "budget-file").write_text("\n" + str(p) + "\n")
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "cfg")
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "data")
        self.assertIsNone(bg.load(self.db))  # a scratch database never reads the pointer
        real = self.tmp / "data" / "ftask" / "tasks.db"
        self.assertEqual(list(bg.load(real)["buckets"]), ["earn", "bets", "launch_own"])
        os.environ["FTASK_BUDGET"] = str(self.tmp / "nope.json")  # the env var wins over the pointer
        self.assertIsNone(bg.load(real))
        (cfg / "budget-file").write_text("relative/path.json\n")  # a relative pointer is not followed
        os.environ.pop("FTASK_BUDGET")
        self.assertIsNone(bg.load(real))

    def test_file_is_re_read_when_it_changes(self):
        self.use()
        self.assertIsNotNone(bg.load(self.db))
        p = self.tmp / "budget.json"
        p.write_text(json.dumps(dict(BUDGET, weekly_hours=40)) + "\n")  # different size
        self.assertEqual(bg.load(self.db)["weekly_hours"], 40.0)
        p.write_text("broken")
        self.assertIsNone(bg.load(self.db))


class WeekBoundsTests(unittest.TestCase):
    def test_winter_week_is_monday_to_monday_utc(self):
        a, b = st.week_bounds(utc(2026, 12, 2, 15))
        self.assertEqual((iso(a), iso(b)), ("2026-11-30T00:00:00.000Z", "2026-12-07T00:00:00.000Z"))

    def test_sunday_midnight_edge_in_winter(self):
        self.assertEqual(iso(st.week_bounds(utc(2026, 12, 6, 23, 59, 59))[0]), "2026-11-30T00:00:00.000Z")
        self.assertEqual(iso(st.week_bounds(utc(2026, 12, 7, 0, 0, 0))[0]), "2026-12-07T00:00:00.000Z")

    def test_summer_week_starts_at_23_00_utc_on_sunday(self):
        a, b = st.week_bounds(utc(2026, 6, 3, 12))
        self.assertEqual((iso(a), iso(b)), ("2026-05-31T23:00:00.000Z", "2026-06-07T23:00:00.000Z"))
        # Sunday 23:59:59 in London (BST) is still the old week, Monday 00:00:00 the new one
        self.assertEqual(iso(st.week_bounds(utc(2026, 6, 7, 22, 59, 59))[0]), "2026-05-31T23:00:00.000Z")
        self.assertEqual(iso(st.week_bounds(utc(2026, 6, 7, 23, 0, 0))[0]), "2026-06-07T23:00:00.000Z")

    def test_week_with_the_clock_change_is_23_or_25_hours_shorter_or_longer(self):
        a, b = st.week_bounds(utc(2026, 3, 25, 12))   # clocks go forward on Sunday 29 March: a 167-hour week
        self.assertEqual((b.astimezone(timezone.utc) - a.astimezone(timezone.utc)), timedelta(hours=167))
        a, b = st.week_bounds(utc(2026, 10, 22, 12))  # and back on 25 October: 169 hours
        self.assertEqual((b.astimezone(timezone.utc) - a.astimezone(timezone.utc)), timedelta(hours=169))

    def test_accepts_strings_and_naive_datetimes_as_utc(self):
        self.assertEqual(iso(st.week_bounds("2026-12-02T10:00:00Z")[0]), "2026-11-30T00:00:00.000Z")
        self.assertEqual(iso(st.week_bounds(datetime(2026, 12, 2, 10))[0]), "2026-11-30T00:00:00.000Z")
        with self.assertRaises(st.ValidationError):
            st.week_bounds("garbage")


class BudgetWeekTests(Base):
    NOW = utc(2026, 12, 2, 12)   # a Wednesday; the week is 30 Nov to 7 Dec (UTC, London in winter)

    def test_budget_minutes_per_bucket_and_total(self):
        self.use()
        w = self.s.budget_week(self.NOW)
        self.assertEqual([g["budget_minutes"] for g in w["buckets"]], [1080, 450, 270, None])
        self.assertEqual(w["total"]["budget_minutes"], 1800)
        self.assertEqual([g["id"] for g in w["buckets"]], ["earn", "bets", "launch_own", "other"])
        self.assertEqual((w["week_start"][:10], w["week_end"][:10]), ("2026-11-30", "2026-12-07"))
        self.assertIsNone(self.bucket(w, "other")["left_minutes"])

    def test_events_belong_to_the_week_they_happened_in_across_the_boundary(self):
        self.use()
        t = self.task("a", "helpline")      # created now, but its events are spread over three weeks
        self.ev(t["id"], utc(2026, 11, 29, 23, 59))      # Sunday night of the week before
        self.ev(t["id"], utc(2026, 11, 30, 0, 0, 30))    # Monday 00:00:30: this week
        self.ev(t["id"], utc(2026, 11, 30, 0, 1, 30))    # 60 s later
        self.ev(t["id"], utc(2026, 12, 6, 23, 59))       # Sunday night: still this week (gap capped at 300 s)
        self.ev(t["id"], utc(2026, 12, 7, 0, 0, 10))     # Monday 00:00:10 of the next week
        self.ev(t["id"], utc(2026, 12, 3), actor="agent/claude")   # an agent's event never counts
        w = self.s.budget_week(self.NOW)
        self.assertEqual(self.bucket(w, "earn")["measured_seconds"], 60 + 300)
        self.assertEqual(self.bucket(w, "earn")["measured_minutes"], 6.0)
        self.assertEqual(self.s.budget_week(utc(2026, 12, 8, 9))["buckets"][0]["measured_seconds"], 60)   # one event: next week
        self.assertEqual(self.s.budget_week(utc(2026, 11, 25))["buckets"][0]["measured_seconds"], 60)     # one event: last week

    def test_sunday_to_monday_in_summer_uses_london_time(self):
        self.use()
        t = self.task("b", "helpline")
        self.ev(t["id"], utc(2026, 6, 7, 22, 30))   # Sunday 23:30 BST: the week of 1 June
        self.ev(t["id"], utc(2026, 6, 7, 23, 30))   # Monday 00:30 BST: the week of 8 June
        self.ev(t["id"], utc(2026, 5, 31, 23, 30))  # Monday 00:30 BST: also the week of 1 June, though still Sunday in UTC
        w1 = self.s.budget_week(utc(2026, 6, 3, 12))
        w2 = self.s.budget_week(utc(2026, 6, 9, 12))
        self.assertEqual(w1["buckets"][0]["measured_seconds"], 300)   # two events days apart: the gap counts its 300 s cap
        self.assertEqual(w2["buckets"][0]["measured_seconds"], 60)
        self.assertEqual((w1["week_start"][:10], w2["week_start"][:10]), ("2026-06-01", "2026-06-08"))
        self.assertTrue(w1["week_start"].endswith("+01:00"))

    def test_bucket_mapping_including_unknown_roles(self):
        self.use()
        for key, line in (("e", "helpline"), ("b1", "betline"), ("b2", "datedbet"), ("l", "launchy"), ("o", "mine"),
                          ("odd", "oddity"), ("norole", "norole"), ("unknown", "not-in-the-file"), ("none", None)):
            t = self.task(key, line)
            self.ev(t["id"], utc(2026, 12, 1, 10))   # one isolated event = 60 s each
        w = self.s.budget_week(self.NOW)
        got = {g["id"]: g["measured_seconds"] for g in w["buckets"]}
        self.assertEqual(got, {"earn": 60, "bets": 120, "launch_own": 120, "other": 240})
        self.assertEqual(w["total"]["measured_seconds"], 540)

    def test_without_a_lines_file_everything_is_other(self):
        self.use(lines=None)
        t = self.task("e", "helpline", minutes=10)
        self.ev(t["id"], utc(2026, 12, 1, 10))
        w = self.s.budget_week(self.NOW)
        self.assertEqual((self.bucket(w, "other")["measured_seconds"], self.bucket(w, "other")["open_tasks"]), (60, 1))
        self.assertEqual(self.bucket(w, "earn")["measured_seconds"], 0)

    def test_left_minutes_is_budget_minus_measured_and_never_below_zero(self):
        self.use({"weekly_hours": 1, "buckets": {"earn": {"share": 0.5, "roles": ["earn"], "label": "Paid"}}})   # 30 min
        t = self.task("e", "helpline")
        self.ev(t["id"], utc(2026, 12, 1, 10, 0))
        self.ev(t["id"], utc(2026, 12, 1, 10, 4))        # 240 s + ... one gap of 240 s
        w = self.s.budget_week(self.NOW)
        self.assertEqual((w["buckets"][0]["budget_minutes"], w["buckets"][0]["measured_minutes"], w["buckets"][0]["left_minutes"]),
                         (30, 4.0, 26.0))
        for m in range(5, 60, 4):                        # plenty more time than the 30 minutes
            self.ev(t["id"], utc(2026, 12, 1, 10, m))
        w = self.s.budget_week(self.NOW)
        self.assertGreater(w["buckets"][0]["measured_minutes"], 30)
        self.assertEqual(w["buckets"][0]["left_minutes"], 0.0)
        self.assertEqual(w["total"]["left_minutes"], max(0.0, 60 - w["total"]["measured_minutes"]))

    def test_open_tasks_and_asked_minutes_skip_waiting_done_and_agent_tasks(self):
        self.use()
        self.task("a", "helpline", minutes=30)
        self.task("b", "helpline", minutes=15)
        self.task("nominutes", "helpline")
        self.task("w", "helpline", minutes=99, waiting_on="a third party")
        self.task("d", "helpline", minutes=99)
        self.s.set_status("d", "done")
        self.task("c1", "helpline", minutes=99, project="Agents")
        self.task("c2", "helpline", minutes=99, waiting_on="x (agent does this)")
        self.task("c3", "helpline", minutes=99, title="Agent: tidy")
        self.task("c4", "helpline", minutes=99, key="acme/agents/x")
        self.task("o", None, minutes=7)
        w = self.s.budget_week(self.NOW)
        self.assertEqual((self.bucket(w, "earn")["open_tasks"], self.bucket(w, "earn")["asked_minutes"]), (3, 45))
        self.assertEqual((self.bucket(w, "other")["open_tasks"], self.bucket(w, "other")["asked_minutes"]), (1, 7))
        self.assertEqual((w["total"]["open_tasks"], w["total"]["asked_minutes"]), (4, 52))

    def test_events_of_the_secrets_log_and_other_tasks_less_rows_are_ignored(self):
        self.use()
        self.ev("secrets", utc(2026, 12, 1, 10))     # a human event that belongs to no task
        self.assertEqual(self.s.budget_week(self.NOW)["total"]["measured_seconds"], 0)

    def test_default_now_is_the_current_week(self):
        self.use()
        t = self.task("a", "helpline")
        self.ev(t["id"], datetime.now(timezone.utc))
        self.assertEqual(self.s.budget_week()["total"]["measured_seconds"], 60)


class CliTests(Base):
    def run_add(self, *extra, env=None, key="k1", line="helpline"):
        return self.ftask("add", "--project", "P", "--title", "T " + key, "--key", key, "--line", line, "--minutes", "30",
                          "--by", "t/claude", *extra, env=env, check=0)

    def test_budget_command_text_and_json(self):
        self.use()
        self.task("a", "helpline", minutes=30)
        p = self.ftask("budget", check=0)
        lines = p.stdout.splitlines()
        self.assertEqual(lines[0].split(), ["BUCKET", "BUDGET_H", "USED_H", "LEFT_H", "OPEN", "ASKED_H"])
        self.assertTrue(lines[1].startswith("Paid work"))
        self.assertEqual(lines[1].split()[2:], ["18.0", "0.0", "18.0", "1", "0.5"])
        self.assertEqual(lines[4].split(), ["Other", "-", "0.0", "-", "0", "0.0"])
        self.assertEqual(lines[-2].split(), ["Total", "30.0", "0.0", "30.0", "1", "0.5"])
        widths = {len(x) for x in lines[:5] + [lines[-2]]}
        self.assertEqual(len(widths), 1)   # aligned: every table row is as wide as the next
        j = json.loads(self.ftask("budget", "--json", check=0).stdout)
        self.assertTrue(j["active"])
        self.assertEqual((j["weekly_hours"], j["total"]["budget_minutes"], j["buckets"][0]["id"]), (30.0, 1800, "earn"))

    def test_budget_command_without_a_file(self):
        p = self.ftask("budget", check=0)
        self.assertEqual(p.stdout, "")
        self.assertIn("no budget file", p.stderr)
        self.assertEqual(json.loads(self.ftask("budget", "--json", check=0).stdout), {"active": False})

    def test_add_prints_one_load_line_on_stderr_with_a_budget(self):
        self.use()
        p = self.run_add()
        self.assertEqual(p.stdout.split()[0], "created")
        self.assertEqual(len(p.stderr.strip().splitlines()), 1)
        self.assertEqual(p.stderr.strip(),
                         "the human's load this week: Paid work 0.0 of 18.0 h used, 1 open (0.5 h asked); Bets 0.0 of 7.5 h; "
                         "Launches and own projects 0.0 of 4.5 h; other 0.0 h")
        # an update by key prints it too, and never blocks or changes the add
        p = self.run_add("--minutes", "60")
        self.assertTrue(p.stdout.startswith("updated"))
        self.assertIn("1 open (1.0 h asked)", p.stderr)
        # a task in the unbudgeted bucket reports it on "other"
        p = self.run_add(key="k2", line="oddity")
        self.assertIn("Paid work 0.0 of 18.0 h;", p.stderr)
        self.assertTrue(p.stderr.strip().endswith("other 0.0 h, 1 open (0.5 h asked)"), p.stderr)

    def test_the_line_shows_the_hours_measured_this_week(self):
        self.use()
        t = self.task("a", "helpline")
        now = datetime.now(timezone.utc)
        self.ev(t["id"], now - timedelta(seconds=400))
        self.ev(t["id"], now - timedelta(seconds=100))   # a 300 s capped gap: 5 minutes
        week_start = st.week_bounds(now)[0].astimezone(timezone.utc)
        if now - timedelta(seconds=400) < week_start:    # the test ran in the first minutes of a week: nothing to check
            self.skipTest("too close to the start of the week")
        p = self.run_add(key="k3")
        self.assertIn("Paid work 0.1 of 18.0 h used", p.stderr)

    def test_no_line_without_a_budget_and_stdout_is_the_same(self):
        p_without = self.run_add(key="same")
        self.assertEqual(p_without.stderr, "")
        self.use()
        p_with = self.run_add(key="same2")
        self.assertIn("the human's load", p_with.stderr)
        norm = lambda s: s.split()[0]
        self.assertEqual(norm(p_with.stdout), norm(p_without.stdout))
        self.assertEqual(len(p_with.stdout.splitlines()), len(p_without.stdout.splitlines()))
        self.assertNotIn("the human's load", p_with.stdout)
        # an invalid budget file: nothing at all
        (self.tmp / "budget.json").write_text("{broken")
        self.assertEqual(self.run_add(key="same3").stderr, "")

    def test_no_line_for_the_agents_own_tasks(self):
        self.use()
        for n, extra in enumerate((("--project", "Agents"), ("--title", "Agent: tidy up"),
                                   ("--waiting-on", "x (agent does this)"))):
            args = ["add", "--project", "P", "--title", "T", "--key", f"ag/{n}", "--line", "helpline", *extra]
            p = self.ftask(*args, check=0)
            self.assertEqual(p.stderr, "", extra)
            self.assertEqual(p.returncode, 0)

    def test_json_input_prints_one_line_for_several_tasks(self):
        self.use()
        doc = [{"project": "P", "title": "one", "key": "j1", "line": "helpline"},
               {"project": "P", "title": "two", "key": "j2", "line": "betline"}]
        p = self.ftask("add", "--json", "-", input=json.dumps(doc), check=0)
        self.assertEqual(len([x for x in p.stderr.splitlines() if x.startswith("the human's load")]), 1)
        self.assertEqual(len([x for x in p.stdout.splitlines() if x.startswith("created")]), 2)

    def test_a_failing_budget_never_fails_the_add(self):
        self.use()
        os.environ["FTASK_BUDGET"] = str(self.tmp)   # a directory: unreadable as a file, so no budget
        p = self.run_add()
        self.assertEqual((p.returncode, p.stderr), (0, ""))


class RankTests(Base):
    NOW = utc(2026, 12, 2, 12)

    POINTS = {"earn": 40, "bets": 25, "launch_own": 10}

    def r(self, bucket="other", now=None, **task):
        t = {"priority": 100, "kind": None, "minutes": None, "created_at": iso(self.NOW)}
        t.update(task)
        return bg.rank_task(t, bucket, now or self.NOW, self.POINTS.get(bucket, 0))

    def test_points_come_from_the_file_or_the_share(self):
        cfg = bg.parse({"weekly_hours": 10, "buckets": {
            "a": {"share": 0.6, "roles": ["x"]}, "b": {"share": 0.25, "roles": ["y"], "points": 70},
            "c": {"share": 0.15, "roles": ["z"], "points": 0}}})
        self.assertEqual([bg.points_of(b, cfg) for b in ("a", "b", "c", "other", "nope")], [30, 70, 0, 0, 0])
        for bad in (-1, 101, 2.5, "40", True):
            self.assertIsNone(bg.parse({"weekly_hours": 10, "buckets": {"a": {"share": 0.5, "roles": ["x"], "points": bad}}}), bad)
        self.assertEqual(bg.rank_task({"priority": 100}, bg.OTHER, self.NOW, 50)[0], 0)   # "other" never scores

    def test_the_formula_part_by_part(self):
        self.assertEqual(self.r()[0], 0)
        self.assertEqual(self.r(priority=10)[0], 100)
        self.assertEqual(self.r(priority=11)[0], 0)
        self.assertEqual(self.r(priority=-5)[0], 100)
        self.assertEqual([self.r(b)[0] for b in ("earn", "bets", "launch_own", "other", "made-up")], [40, 25, 10, 0, 0])
        for kind, pts in (("sign-in", 5), ("pay", 5), ("call", 5), ("decide", 0), ("approve", 0), ("do", 0), (None, 0)):
            self.assertEqual(self.r(kind=kind)[0], pts, kind)
        for days, pts in ((0, 0), (1, 1), (5, 5), (14, 14), (15, 14), (400, 14)):
            created = iso(self.NOW - timedelta(days=days, hours=3 if days else 0))
            self.assertEqual(self.r(created_at=created)[0], pts if days else 0, days)
        self.assertEqual(self.r(created_at=iso(self.NOW - timedelta(hours=23, minutes=59)))[0], 0)   # not a full day yet
        for minutes, pts in ((0, 5), (5, 5), (6, 0), (60, 0), (None, 0)):
            self.assertEqual(self.r(minutes=minutes)[0], pts, minutes)

    def test_parts_add_up_and_the_why_names_them(self):
        score, why = self.r("earn", priority=10, kind="pay", minutes=3, created_at=iso(self.NOW - timedelta(days=3, hours=1)))
        self.assertEqual(score, 100 + 40 + 5 + 3 + 5)
        self.assertEqual(why, "needs you now +100, earn +40, pay unblocks others +5, 3 days open +3, quick +5")
        self.assertEqual(self.r()[1], "no points")
        self.assertEqual(self.r(created_at=iso(self.NOW - timedelta(days=1, hours=1)))[1], "1 day open +1")

    def test_unreadable_creation_time_counts_no_days(self):
        self.assertEqual(self.r(created_at="garbage")[0], 0)

    def make(self):
        self.use({"weekly_hours": 1, "buckets": {"earn": {"share": 0.5, "roles": ["earn"], "label": "Paid", "points": 40},
                                                 "bets": {"share": 0.5, "roles": ["bet-active"], "label": "Bets", "points": 25}}})
        a = self.task("alpha", None, minutes=30, priority=50)
        b = self.task("bravo", "helpline", minutes=30, priority=60)
        c = self.task("charlie", "betline", minutes=30, priority=10)
        d = self.task("delta", "betline", minutes=30, priority=70, kind="pay")
        return a, b, c, d

    def fill(self, tid, minutes, hour=1):
        """`minutes` of the human's time on one task, starting `hour` hours into the week (one timeline: two fills at
        the same clock time would share their minutes)."""
        start = st.week_bounds()[0].astimezone(timezone.utc)
        for i in range(minutes // 4 + 1):
            self.ev(tid, start + timedelta(hours=hour, minutes=4 * i))

    def by_key(self, snap):
        return {t["key"]: t for t in snap["tasks"]}

    def test_snapshot_carries_rank_and_why_on_every_open_task(self):
        self.make()
        snap = self.by_key(self.s.snapshot())
        self.assertEqual(snap["alpha"]["rank"], 0 + 0)
        self.assertEqual(snap["bravo"]["rank"], 40)
        self.assertEqual(snap["charlie"]["rank"], 100 + 25)
        self.assertEqual(snap["delta"]["rank"], 25 + 5)
        self.assertEqual(snap["charlie"]["rank_why"], "needs you now +100, bets +25")
        self.assertFalse(any(t["rank_later"] for t in snap.values()))
        ranks = self.s.snapshot()["ranks"]
        self.assertEqual({k: ranks[snap[k]["id"]]["rank"] for k in snap}, {k: t["rank"] for k, t in snap.items()})

    def test_a_task_in_a_used_up_bucket_is_marked_later_and_only_that_bucket(self):
        a, b, c, d = self.make()
        self.fill(b["id"], 40)                    # Paid: 30 min budget, 40 spent
        snap = self.by_key(self.s.snapshot())
        self.assertEqual({k: t["rank_later"] for k, t in snap.items()},
                         {"alpha": False, "bravo": True, "charlie": False, "delta": False})   # other has no budget
        self.fill(c["id"], 40, hour=3)
        snap = self.by_key(self.s.snapshot())
        self.assertTrue(snap["charlie"]["rank_later"] and snap["delta"]["rank_later"])
        # still listed everywhere else: counts, list, show, the plain list order
        self.assertEqual(len(self.s.list(("open",))), 4)
        self.assertEqual([t["key"] for t in self.s.list(("open",))], ["charlie", "alpha", "bravo", "delta"])

    def test_the_agents_own_tasks_are_never_later_and_closed_ones_have_no_rank(self):
        a, b, c, d = self.make()
        own = self.task("own", "helpline", minutes=5, title="Agent: tidy up")
        self.fill(b["id"], 40)
        done = self.task("finished", "helpline")
        self.s.set_status(done["id"], "done")
        snap = self.by_key(self.s.snapshot())
        self.assertFalse(snap["own"]["rank_later"])
        self.assertNotIn("rank", snap["finished"])

    def test_delta_snapshot_refreshes_the_rank_of_tasks_it_does_not_resend(self):
        a, b, c, d = self.make()
        k = st.connect(self.db)                    # make everything look old, so only a later event marks a task as changed
        k.execute("UPDATE events SET at='2026-01-01T00:00:00.000Z'")
        k.execute("UPDATE tasks SET updated_at='2025-01-01T00:00:00.000Z', created_at='2025-01-01T00:00:00.000Z'")
        k.close()
        v = self.s.snapshot()["version"]
        self.fill(b["id"], 40)                     # events only on bravo: bravo is re-sent, the others are not
        delta = self.s.snapshot(since=v)
        self.assertTrue(delta.get("delta"))
        sent = {t["key"] for t in delta["tasks"]}
        self.assertIn("bravo", sent)
        self.assertNotIn("alpha", sent)
        self.assertEqual(set(delta["ranks"]), {a["id"], b["id"], c["id"], d["id"]})
        self.assertTrue(delta["ranks"][b["id"]]["rank_later"])
        self.assertTrue([t for t in delta["tasks"] if t["key"] == "bravo"][0]["rank_later"])

    def test_priority_order_is_untouched_by_default(self):
        self.make()
        keys = [t["key"] for t in self.s.list(("open",))]
        self.assertEqual(keys, ["charlie", "alpha", "bravo", "delta"])          # priority, then created
        for t in self.s.list(("open",)):
            self.assertNotIn("rank", t)                                          # list / list --json / show: no new keys
        self.assertNotIn("rank", self.s.get("alpha"))
        out = json.loads(self.ftask("list", "--json", check=0).stdout)
        self.assertTrue(all("rank" not in t and "rank_why" not in t for t in out))
        self.assertEqual([t["key"] for t in out], keys)

    def test_a_broken_budget_never_breaks_the_snapshot(self):
        self.make()
        (self.tmp / "budget.json").write_text("{broken")
        snap = self.s.snapshot()
        self.assertEqual(len(snap["tasks"]), 4)
        self.assertNotIn("ranks", snap)

    def test_the_http_snapshot_has_the_ranks(self):
        self.make()
        srv = server.make_server(self.db, "127.0.0.1", 0)
        srv.quiet = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        port = srv.server_address[1]
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        c.request("GET", "/api/tasks", headers={"Host": f"localhost:{port}", "X-Ftask-Session": srv.app.sessions.create()})
        j = json.loads(c.getresponse().read())
        c.close()
        self.assertEqual({t["key"]: t["rank"] for t in j["tasks"]}, {"alpha": 0, "bravo": 40, "charlie": 125, "delta": 30})


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)
        self.sign_in()  # reading the board needs the human's sign-in

    def _stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def get(self, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", path, headers=dict({"Host": f"localhost:{self.port}"}, **(headers or {})))
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw)

    def test_api_budget_without_a_file(self):
        self.assertEqual(self.get("/api/budget"), (200, {"active": False}))

    def test_api_budget_with_a_file(self):
        self.use()
        t = self.task("a", "helpline", minutes=20)
        self.ev(t["id"], datetime.now(timezone.utc))
        status, j = self.get("/api/budget")
        self.assertEqual(status, 200)
        self.assertTrue(j["active"])
        earn = j["buckets"][0]
        self.assertEqual((earn["id"], earn["label"], earn["budget_minutes"], earn["open_tasks"], earn["asked_minutes"]),
                         ("earn", "Paid work", 1080, 1, 20))
        self.assertEqual(j["total"]["measured_seconds"], 60)

    def test_api_budget_is_hidden_while_streaming(self):
        self.use()
        self.task("a", "helpline")
        self.assertEqual(self.get("/api/budget?stream=1"), (200, {"active": False, "hidden": "stream"}))
        self.assertEqual(self.get("/api/budget", {"X-Ftask-Stream": "1"})[1]["active"], False)
        self.assertTrue(self.get("/api/budget", {"X-Ftask-Stream": "0"})[1]["active"])

    def test_board_page_carries_the_strip_code_and_no_static_strip(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/", headers={"Host": f"localhost:{self.port}"})
        html = c.getresponse().read().decode()
        c.close()
        for needle in ("/api/budget", "renderBudget", "bb-fill", "bb-other"):   # the unbudgeted "Other" hours have their own line
            self.assertIn(needle, html)
        self.assertNotIn('id="budget"', html)   # the strip is created by the page only when a budget is active


if __name__ == "__main__":
    unittest.main()
