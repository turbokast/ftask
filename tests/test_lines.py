"""A product line and a kind on every task: the migration, add/show/list, the optional lines file, backfill-lines."""
import json
import os
import sqlite3
import unittest

from helpers import TempDbCase
from ftask import store as st

LINES = {"roles": ["earn", "shelf"], "lines": {
    "helpline": {"role": "earn", "motion": "A", "group": "Phone products"},
    "bookshop": {"role": "shelf", "motion": "C", "group": "Bookshop shop"},
}}


class MigrationTests(TempDbCase):
    def old_db(self, n=3000):
        """A database exactly as the schema before this change made it (migrations 1-4 only), with rows in it."""
        os.makedirs(os.path.dirname(self.db), exist_ok=True)
        c = sqlite3.connect(self.db, isolation_level=None)
        for i, script in enumerate(st.MIGRATIONS[:4], 1):
            for stmt in st._split_sql(script):
                c.execute(stmt)
            c.execute(f"PRAGMA user_version={i}")
        c.execute("BEGIN")
        for i in range(n):
            c.execute("INSERT INTO tasks(id,key,project,title,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                      (f"id{i:05d}", f"k/{i}", "Acme", f"task {i}", "2026-11-01T00:00:00.000Z", "2026-11-01T00:00:00.000Z"))
        c.execute("INSERT INTO events(task_id,at,actor,kind) VALUES ('id00000','2026-11-01T00:00:00.000Z','a','created')")
        c.execute("COMMIT")
        c.close()

    def test_adds_nullable_columns_and_keeps_every_row(self):
        self.old_db()
        self.assertEqual(len(st.MIGRATIONS), 10)   # v10 (23 Dec): prefs; v6: tasks.tried; v7: tasks.call_windows; v8 (14 Dec): agent queue; v9 (15 Dec): runs
        c = st.connect(self.db)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], len(st.MIGRATIONS))
        cols = {r["name"]: r for r in c.execute("PRAGMA table_info(tasks)")}
        for name in ("line", "kind"):
            self.assertEqual((cols[name]["type"], cols[name]["notnull"], cols[name]["dflt_value"]), ("TEXT", 0, None))
        self.assertEqual(c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 3000)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM tasks WHERE line IS NOT NULL OR kind IS NOT NULL").fetchone()[0], 0)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM events").fetchone()[0], 1)
        c.close()
        st.connect(self.db).close()  # idempotent: opening again changes nothing and does not fail
        s = st.Store(self.db)
        t = s.get("k/7")
        self.assertEqual((t["line"], t["kind"], t["title"]), (None, None, "task 7"))
        self.assertNotIn("line_role", t)  # no lines file: nothing extra
        r = s.upsert({"project": "Acme", "title": "task 7", "key": "k/7", "line": "helpline", "kind": "pay"}, actor="x")
        self.assertEqual(r["action"], "updated")
        self.assertEqual(s.get("k/7")["line"], "helpline")

    def test_reopening_a_migrated_database_is_safe(self):
        self.old_db(50)
        for _ in range(3):
            st.connect(self.db).close()
        self.assertEqual(st.connect(self.db).execute("PRAGMA user_version").fetchone()[0], len(st.MIGRATIONS))


class LineKindTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def lines_file(self, data=None):
        p = self.tmp / "lines.json"
        p.write_text(json.dumps(data if data is not None else LINES))
        return str(p)

    def test_store_round_trip_and_re_add_keeps_values(self):
        r = self.s.upsert({"project": "P", "title": "T", "key": "k", "line": "helpline", "kind": "decide"}, actor="a")
        self.assertEqual((r["task"]["line"], r["task"]["kind"]), ("helpline", "decide"))
        # re-add without the fields: neither is cleared, and nothing changes
        r = self.s.upsert({"project": "P", "title": "T", "key": "k"}, actor="a")
        self.assertEqual(r["action"], "unchanged")
        r = self.s.upsert({"project": "P", "title": "T2", "key": "k"}, actor="a")
        self.assertEqual((r["task"]["line"], r["task"]["kind"]), ("helpline", "decide"))
        # changing one is an update event naming the field
        r = self.s.upsert({"project": "P", "title": "T2", "key": "k", "kind": "approve"}, actor="a")
        self.assertEqual((r["changed"], r["task"]["kind"], r["task"]["line"]), (["kind"], "approve", "helpline"))
        # an explicit empty value clears it
        r = self.s.upsert({"project": "P", "title": "T2", "key": "k", "line": ""}, actor="a")
        self.assertEqual((r["task"]["line"], r["task"]["kind"]), (None, "approve"))

    def test_both_are_optional_and_empty_is_allowed(self):
        t = self.s.upsert({"project": "P", "title": "T", "line": "", "kind": ""}, actor="a")["task"]
        self.assertEqual((t["line"], t["kind"]), (None, None))

    def test_validation(self):
        for bad in ({"kind": "nonsense"}, {"kind": "Decide"}, {"kind": 5}, {"line": "has space"}, {"line": "-x"},
                    {"line": "a/b"}, {"line": "x" * 65}, {"line": 7}):
            with self.assertRaises(st.ValidationError, msg=str(bad)):
                self.s.upsert({"project": "P", "title": "T", **bad})
        self.assertEqual(self.s.list(None), [])
        for k in st.KINDS:
            self.s.upsert({"project": "P", "title": k, "kind": k, "tried": "tried it first" if k in st.TRY_FIRST_KINDS else ""})
        self.assertEqual(st.KINDS, ("decide", "approve", "sign-in", "pay", "call", "console", "read", "post", "do", "notice"))

    def test_cli_round_trip(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", "--line", "helpline", "--kind", "sign-in",
                   "--tried", "no saved login for this site", check=0)
        t = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        self.assertEqual((t["line"], t["kind"]), ("helpline", "sign-in"))
        text = self.ftask("show", "k", check=0).stdout
        self.assertIn("line helpline", text)
        self.assertIn("kind sign-in", text)
        row = json.loads(self.ftask("list", "--json", check=0).stdout)[0]
        self.assertEqual((row["line"], row["kind"]), ("helpline", "sign-in"))
        # re-add by key without them keeps them
        self.assertIn("unchanged", self.ftask("add", "--project", "P", "--title", "T", "--key", "k", check=0).stdout)
        doc = {"project": "P", "title": "T", "key": "k", "why": "now with a reason"}
        self.ftask("add", "--json", "-", input=json.dumps(doc), check=0)
        t = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        self.assertEqual((t["line"], t["kind"], t["why"]), ("helpline", "sign-in", "now with a reason"))
        # JSON input accepts both
        self.ftask("add", "--json", "-", input=json.dumps({"project": "P", "title": "J", "key": "j", "line": "bookshop",
                                                           "kind": "post"}), check=0)
        self.assertEqual(json.loads(self.ftask("show", "j", "--json").stdout)["line"], "bookshop")
        # an old-style task with neither still works and shows no line row
        self.ftask("add", "--project", "P", "--title", "Old", "--key", "old", check=0)
        self.assertNotIn("line ", self.ftask("show", "old", check=0).stdout.split("history:")[0])
        o = json.loads(self.ftask("show", "old", "--json").stdout)
        self.assertEqual((o["line"], o["kind"]), (None, None))

    def test_cli_list_filters(self):
        for key, line, kind in (("a", "helpline", "pay"), ("b", "helpline", "do"), ("c", "bookshop", "pay"), ("d", None, None)):
            args = ["add", "--project", "P", "--title", key, "--key", key]
            if line:
                args += ["--line", line, "--kind", kind]
            if kind in st.TRY_FIRST_KINDS:
                args += ["--tried", "the API refused without their account"]
            self.ftask(*args, check=0)
        keys = lambda *a: sorted(t["key"] for t in json.loads(self.ftask("list", "--json", *a, check=0).stdout))
        self.assertEqual(keys("--line", "helpline"), ["a", "b"])
        self.assertEqual(keys("--kind", "pay"), ["a", "c"])
        self.assertEqual(keys("--line", "helpline", "--kind", "pay"), ["a"])
        self.assertEqual(keys(), ["a", "b", "c", "d"])
        self.assertEqual(self.ftask("list", "--kind", "bogus").returncode, 2)

    def test_invalid_kind_is_a_validation_error_exit_2(self):
        p = self.ftask("add", "--project", "P", "--title", "T", "--kind", "bogus")
        self.assertEqual(p.returncode, 2)
        self.assertIn("kind must be one of", p.stderr)
        self.assertEqual(self.ftask("add", "--project", "P", "--title", "T", "--line", "no spaces allowed").returncode, 2)
        self.assertEqual(self.ftask("add", "--json", "-", input=json.dumps({"project": "P", "title": "T", "kind": "x"})).returncode, 2)
        self.assertEqual(json.loads(self.ftask("list", "--json", "--status", "all").stdout), [])

    def test_unknown_line_warns_only_with_a_lines_file(self):
        env = {"FTASK_LINES": self.lines_file()}
        p = self.ftask("add", "--project", "P", "--title", "T", "--key", "k", "--line", "nonesuch", env=env, check=0)
        self.assertTrue(p.stdout.startswith("created"))
        warn = [ln for ln in p.stderr.splitlines() if ln]
        self.assertEqual(len(warn), 1)
        self.assertIn("nonesuch", warn[0])
        self.assertEqual(json.loads(self.ftask("show", "k", "--json", check=0).stdout)["line"], "nonesuch")  # saved anyway
        # a known line: no warning
        p = self.ftask("add", "--project", "P", "--title", "T2", "--key", "k2", "--line", "helpline", env=env, check=0)
        self.assertEqual(p.stderr, "")
        # re-adding the task without --line does not warn about the line it already has
        p = self.ftask("add", "--project", "P", "--title", "T", "--key", "k", env=env, check=0)
        self.assertEqual(p.stderr, "")
        # no lines file: no warning at all (FTASK_LINES unset; the pointer file is not read for a temporary database)
        p = self.ftask("add", "--project", "P", "--title", "T3", "--key", "k3", "--line", "whatever", check=0)
        self.assertEqual(p.stderr, "")
        # an invalid or wrongly shaped file counts as no file
        for content in ("not json", "[]", '{"lines": []}'):
            bad = self.tmp / "bad.json"
            bad.write_text(content)
            p = self.ftask("add", "--project", "P", "--title", "T4", "--key", "k4", "--line", "whatever",
                           env={"FTASK_LINES": str(bad)}, check=0)
            self.assertEqual(p.stderr, "", content)
        p = self.ftask("add", "--project", "P", "--title", "T5", "--key", "k5", "--line", "whatever",
                       env={"FTASK_LINES": str(self.tmp / "missing.json")}, check=0)
        self.assertEqual(p.stderr, "")

    def test_role_and_group_come_from_the_lines_file(self):
        env = {"FTASK_LINES": self.lines_file()}
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", "--line", "helpline", env=env, check=0)
        self.ftask("add", "--project", "P", "--title", "U", "--key", "u", "--line", "nonesuch", env=env, check=0)
        self.ftask("add", "--project", "P", "--title", "V", "--key", "v", env=env, check=0)
        t = json.loads(self.ftask("show", "k", "--json", env=env, check=0).stdout)
        self.assertEqual((t["line_role"], t["line_group"]), ("earn", "Phone products"))
        rows = {r["key"]: r for r in json.loads(self.ftask("list", "--json", env=env, check=0).stdout)}
        self.assertEqual((rows["k"]["line_role"], rows["k"]["line_group"]), ("earn", "Phone products"))
        self.assertEqual((rows["u"]["line_role"], rows["u"]["line_group"]), (None, None))
        self.assertEqual((rows["v"]["line_role"], rows["v"]["line_group"]), (None, None))
        self.assertIn("(Phone products, earn)", self.ftask("show", "k", env=env, check=0).stdout)
        # without the file the same task carries no role or group keys
        t = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        self.assertNotIn("line_role", t)
        self.assertNotIn("line_group", t)

    def test_lines_file_pointer_is_only_read_for_the_real_database(self):
        from ftask import lines
        cfg = self.tmp / "cfg" / "ftask"
        cfg.mkdir(parents=True)
        (cfg / "lines-file").write_text("\n" + self.lines_file() + "\n")
        saved = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "FTASK_LINES")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        os.environ["XDG_CONFIG_HOME"] = str(self.tmp / "cfg")
        os.environ["XDG_DATA_HOME"] = str(self.tmp / "data")
        os.environ.pop("FTASK_LINES", None)
        self.assertIsNone(lines.load(self.db))  # a scratch database never reads the pointer
        real = self.tmp / "data" / "ftask" / "tasks.db"
        self.assertEqual(sorted(lines.load(real)["lines"]), ["bookshop", "helpline"])
        os.environ["FTASK_LINES"] = str(self.tmp / "nope.json")  # the env var wins over the pointer
        self.assertIsNone(lines.load(real))


class BackfillTests(TempDbCase):
    MAP = {"by_key_prefix": {"acme/helpline/": "helpline", "acme/helpline/legal/": "cb-legal"},
           "by_project": {"HelpLine": "helpline", "Bookshop": "bookshop"}}

    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        for key, project, line in (
                ("acme/helpline/a", "Acme", None),       # key prefix
                ("acme/helpline/legal/b", "Acme", None),  # longest prefix wins
                (None, "HelpLine", None),                           # project
                ("acme/helpline/c", "Bookshop", None),       # prefix before project
                ("acme/other/d", "Acme", None),              # nothing matches
                ("acme/helpline/e", "Bookshop", "mine"),     # already has a line: never touched
                ("x/f", "helpline", None)):                         # project is exact: wrong case does not match
            d = {"project": project, "title": key or "no key " + project}
            if key:
                d["key"] = key
            if line:
                d["line"] = line
            self.s.upsert(d, actor="agent")
        self.map = self.tmp / "map.json"
        self.map.write_text(json.dumps(self.MAP))

    def lines(self):
        return {t["key"] or t["title"]: t["line"] for t in self.s.list(None)}

    def test_dry_run_changes_nothing(self):
        before = self.lines()
        n_events = len(self.s.events())
        p = self.ftask("backfill-lines", "--map", str(self.map), "--dry-run", check=0)
        self.assertIn("dry run, nothing changed: 4 task(s) would get a line", p.stdout)
        self.assertEqual(self.lines(), before)
        self.assertEqual(len(self.s.events()), n_events)

    def test_real_run(self):
        p = self.ftask("backfill-lines", "--map", str(self.map), check=0)
        self.assertIn("4 task(s) got a line", p.stdout)
        self.assertIn("by key prefix:        3", p.stdout)
        self.assertIn("by project:           1", p.stdout)
        self.assertIn("already had a line:   1", p.stdout)
        self.assertIn("still without a line: 2", p.stdout)
        self.assertEqual(self.lines(), {
            "acme/helpline/a": "helpline", "acme/helpline/legal/b": "cb-legal",
            "no key HelpLine": "helpline", "acme/helpline/c": "helpline",
            "acme/other/d": None, "acme/helpline/e": "mine", "x/f": None})
        ev = [e for e in self.s.events() if e["actor"] == "backfill"]
        self.assertEqual(len(ev), 4)
        self.assertTrue(all(e["kind"] == "updated" and e["detail"]["fields"] == ["line"] for e in ev))
        # running it again changes nothing and records nothing
        p = self.ftask("backfill-lines", "--map", str(self.map), check=0)
        self.assertIn("0 task(s) got a line", p.stdout)
        self.assertEqual(len([e for e in self.s.events() if e["actor"] == "backfill"]), 4)

    def test_bad_maps_are_validation_errors(self):
        for bad in ('{"by_project": {"A": "has space"}}', '{"nope": {}}', '[]', '{"by_project": []}', "not json"):
            self.map.write_text(bad)
            self.assertEqual(self.ftask("backfill-lines", "--map", str(self.map)).returncode, 2, bad)
        self.assertEqual(self.ftask("backfill-lines", "--map", str(self.tmp / "missing.json")).returncode, 2)

    def test_warns_about_lines_missing_from_the_lines_file(self):
        lf = self.tmp / "lines.json"
        lf.write_text(json.dumps(LINES))
        p = self.ftask("backfill-lines", "--map", str(self.map), "--dry-run", env={"FTASK_LINES": str(lf)}, check=0)
        self.assertIn("cb-legal", p.stderr)
        self.assertNotIn("bookshop", p.stderr)


if __name__ == "__main__":
    unittest.main()


class BackfillOwnerTests(TempDbCase):
    """backfill-lines labels old tasks; it must not make the agent that ran it their owner (human replies would then be
    pushed to the wrong agent)."""

    def test_backfill_does_not_change_who_owns_a_task(self):
        import os
        from unittest import mock
        s = st.Store(self.db)
        with mock.patch.dict(os.environ, {"FTASK_OWNER_PANE": "pane-owner", "CLAUDE_CODE_SESSION_ID": "sess-owner"}):
            s.upsert({"project": "HelpLine", "title": "owned by another agent", "key": "acme/helpline/x"}, actor="agent-a")
        t = s.get("acme/helpline/x")
        before = s._conn().execute("SELECT context FROM owners WHERE task_id=?", (t["id"],)).fetchone()
        self.assertIsNotNone(before)
        with mock.patch.dict(os.environ, {"FTASK_OWNER_PANE": "pane-backfill", "CLAUDE_CODE_SESSION_ID": "sess-backfill"}):
            res = s.backfill_lines({"by_project": {"HelpLine": "helpline"}})
        self.assertEqual(res["changed"], 1)
        after = s._conn().execute("SELECT context FROM owners WHERE task_id=?", (t["id"],)).fetchone()
        self.assertEqual(after["context"], before["context"])
        self.assertNotIn("pane-backfill", after["context"])
