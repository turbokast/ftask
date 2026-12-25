"""The board's data through the bad days: an upgrade from any older version, an upgrade that stops halfway, a backup of a damaged
database, a restore, and the agents' own commands."""
import contextlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import test_mcp
from helpers import ROOT, TempDbCase, WINDOWS, config_env
from ftask import cli, hooks, server
from ftask import store as st

AT = "2026-01-01T00:00:00.000Z"
STEPS = [{"text": "Read it"}, {"text": "When?", "choices": ["Mon", "Tue"]}, {"text": "Approve", "value": "Hi Sam", "approve": True}]
OLD = {"id": "abc234", "key": "t/old", "project": "P", "title": "Old task", "why": "because", "minutes": 7, "priority": 20, "status": "open",
       "steps": json.dumps(STEPS), "steps_done": "[0]", "note": "your words", "note_at": AT, "created_by": "a/agent", "created_at": AT,
       "updated_at": AT, "notify_cmd": "", "upload": 1, "accept": ".csv", "upload_label": "Export", "answers": '{"1": ["Tue"]}', "line": "studio",
       "kind": "decide", "tried": "the API", "call_windows": '["10:00-12:00"]', "lane": "chores", "size": "chore", "defers": 2, "defer_reason": "no reply"}


def database_of(path, version):
    """A database exactly as the board of that schema version left it, with one task using every column it had."""
    c = sqlite3.connect(path)
    for i in range(version):
        for stmt in st._split_sql(st.MIGRATIONS[i]):
            c.execute(stmt)
    c.execute(f"PRAGMA user_version={version}")
    have = {r[1] for r in c.execute("PRAGMA table_info(tasks)")}
    row = {k: v for k, v in OLD.items() if k in have}
    c.execute(f"INSERT INTO tasks({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    c.execute("INSERT INTO events(task_id,at,actor,kind,detail) VALUES ('abc234',?,'founder','note',?)", (AT, json.dumps({"note": "your words"})))
    c.commit()
    c.close()
    return row


def rows_of(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    try:
        return c.execute("PRAGMA user_version").fetchone()[0], dict(c.execute("SELECT * FROM tasks").fetchone())
    finally:
        c.close()


class UpgradeTests(TempDbCase):
    def test_every_older_version_opens_with_all_it_held_and_can_be_worked_on(self):
        for version in range(1, len(st.MIGRATIONS)):
            with self.subTest(version=version):
                path = self.tmp / f"v{version}.db"
                row = database_of(path, version)
                s = st.Store(path)
                s.get("t/old")
                now_version, now_row = rows_of(path)
                self.assertEqual(now_version, len(st.MIGRATIONS))
                self.assertEqual({k: now_row[k] for k in row}, row)
                s.set_answer("t/old", 1, ["Mon"], actor="founder")
                s.set_approval("t/old", 2, "as_written")
                with self.assertRaises(st.ValidationError):             # still known as yours, from an event of the old version
                    s.set_note("t/old", "an agent's line", actor="a/agent")
                s.set_status("t/old", "done", actor="founder")
                t = s.get("t/old")
                self.assertEqual((t["status"], t["steps_done"], t["answers"][1], s.approvals("t/old", 2)[0]["text"]), ("done", [0, 1, 2], ["Mon"], "Hi Sam"))
                self.assertEqual(t["note"], "your words")
                self.assertEqual([r["key"] for r in s.unhandled()], ["t/old"])

    def test_the_schema_people_have_from_0_2_0_is_never_rewritten(self):
        """0.2.0 was published with three migrations. A change goes in a new one; an edit of these would never reach their boards."""
        path = self.tmp / "v3.db"
        database_of(path, 3)
        c = sqlite3.connect(path)
        have = {t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")] for (t,) in
                c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()}
        c.close()
        self.assertEqual(have, {
            "tasks": ["id", "key", "project", "title", "why", "minutes", "priority", "status", "waiting_on", "steps", "steps_done", "note",
                      "note_at", "created_by", "created_at", "updated_at", "done_at", "notify_cmd", "upload", "accept", "upload_label"],
            "events": ["seq", "task_id", "at", "actor", "kind", "detail"],
            "files": ["id", "task_id", "step_index", "direction", "label", "name", "stored_path", "size", "sha256", "mime", "uploaded_by",
                      "created_at"],
            "waiters": ["id", "pid", "pidstart", "task_id", "key_prefix", "for_kind", "created_at"],
            "owners": ["task_id", "context", "at"]})

    def test_an_upgrade_that_stops_halfway_changes_nothing_and_the_next_one_works(self):
        path = self.tmp / "v5.db"
        database_of(path, 5)
        before = rows_of(path)
        good = list(st.MIGRATIONS)
        bad = good[:-1] + [good[-1] + "; INSERT INTO no_such_table VALUES (1);"]       # fails after eight statements went through
        with mock.patch.object(st, "MIGRATIONS", bad), mock.patch.object(st.time, "sleep"), self.assertRaises(st.DatabaseBusy):
            st.Store(path).get("t/old")
        self.assertEqual(rows_of(path), before)
        self.assertEqual(st.Store(path).get("t/old")["title"], "Old task")
        self.assertEqual(rows_of(path)[0], len(good))


def damage(path, only=None):
    """Overwrite pages, as a failing disk does: all but the first, or the first page of one index (every task still reads)."""
    c = sqlite3.connect(path)
    page = c.execute("SELECT rootpage FROM sqlite_master WHERE name=?", (only,)).fetchone()[0] if only else 2
    c.close()
    size = os.path.getsize(path)
    with open(path, "r+b") as f:
        f.seek(4096 * (page - 1))
        f.write(b"\xff" * (4096 if only else size - 4096))


class RestoreTests(TempDbCase):
    """docs/REFERENCE.md, Backup: the commands as they are written there, over a board that was killed."""

    def test_the_documented_restore_brings_the_backup_back_with_its_files(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "Send the export", "key": "k", "steps": [{"text": "When?", "choices": ["Mon", "Tue"]}]}, actor="a")
        s.set_answer("k", 0, ["Tue"], actor="founder")
        (self.tmp / "export.csv").write_text("a,b\n1,2\n")
        s.attach_path("k", str(self.tmp / "export.csv"), by="a")
        home = self.tmp / "home"
        (home / "backups").mkdir(parents=True)
        self.ftask("backup", str(home / "backups" / "tasks.db"), check=0)
        shutil.copytree(s.files_root(), home / "backups" / "files")
        shown = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        board = subprocess.Popen([sys.executable, "-c", KILLED, str(ROOT), self.db], stdout=subprocess.PIPE, text=True)
        self.addCleanup(board.stdout.close)
        self.addCleanup(board.kill)
        self.assertEqual(board.stdout.readline(), "ready\n")
        board.kill()
        board.wait()
        self.assertTrue(os.path.getsize(self.db + "-wal"))          # what a killed board leaves beside the file
        shutil.rmtree(s.files_root())
        text = (ROOT / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
        (script,) = re.findall(r"^Restore with the board stopped.*?```sh\n(.*?)```", text, re.M | re.S)
        shell = ["/bin/sh", "-ec"]
        if WINDOWS:
            (script,) = re.findall(r"^On Windows, in PowerShell:\n\n```powershell\n(.*?)```", text, re.M | re.S)
            shell = ["powershell", "-NoProfile", "-Command"]
        (home / "backups").rename(home / "away")                    # a wrong path: nothing may have moved
        spare = self.tmp / "spare"                                   # on a copy: opening the board here would fold the -wal in
        shutil.copytree(self.data_dir, spare)
        subprocess.run([*(shell if WINDOWS else ["/bin/sh", "-c"]), script], cwd=spare, env=self.env({"HOME": str(home), "USERPROFILE": str(home), "HOMEDRIVE": os.path.splitdrive(str(home))[0], "HOMEPATH": os.path.splitdrive(str(home))[1]}), capture_output=True)
        self.assertEqual(len(st.Store(spare / "tasks.db").list(("open", "waiting"))), 41)
        self.assertFalse([p.name for p in spare.iterdir() if p.name.startswith(("before", "restored"))])
        if not WINDOWS:                                              # only the database's backup is missing: the files stay too
            (spare / "files").mkdir()
            (spare / "files" / "mine.txt").write_text("x")
            (home / "backups").mkdir()
            shutil.copytree(home / "away" / "files", home / "backups" / "files")
            subprocess.run(["/bin/sh", "-c", script], cwd=spare, env=self.env({"HOME": str(home)}), capture_output=True)
            self.assertTrue((spare / "files" / "mine.txt").exists())
            shutil.rmtree(home / "backups")
        (home / "away").rename(home / "backups")
        again = self.tmp / "new-machine"                             # no database there at all, and a second time
        again.mkdir()
        for _ in range(2):
            subprocess.run([*shell, script.replace("%S)", "%S%N)").replace("HHmmss", "HHmmssfffffff")], check=True, cwd=again, env=self.env({"HOME": str(home), "USERPROFILE": str(home), "HOMEDRIVE": os.path.splitdrive(str(home))[0], "HOMEPATH": os.path.splitdrive(str(home))[1]}))
            self.assertEqual([t["key"] for t in st.Store(again / "tasks.db").list(("open", "waiting"))], ["k"])
            st.Store(again / "tasks.db").upsert({"project": "P", "title": "Newer", "key": "newer"}, actor="a")
            (again / "files" / "newer.txt").write_text("made after the backup")
        self.assertFalse(list(again.glob("*.files")))
        self.assertEqual(len(list(again.glob("before-restore-*/files/newer.txt"))), 1)      # moved aside whole, not written over
        subprocess.run([*shell, script], check=True, cwd=self.data_dir, env=self.env({"HOME": str(home), "USERPROFILE": str(home), "HOMEDRIVE": os.path.splitdrive(str(home))[0], "HOMEPATH": os.path.splitdrive(str(home))[1]}))
        back = json.loads(self.ftask("show", "k", "--json", check=0).stdout)
        self.assertEqual({k: back[k] for k in ("id", "title", "answers", "events") if k in shown},
                         {k: shown[k] for k in ("id", "title", "answers", "events") if k in shown})
        self.assertEqual([t["key"] for t in st.Store(self.db).list(("open", "waiting"))], ["k"])
        (f,) = st.Store(self.db).list_files("k")
        self.assertEqual(Path(f["path"]).read_text(), "a,b\n1,2\n")


KILLED = """if True:
    import sys, time
    sys.path.insert(0, sys.argv[1])
    from ftask import store as st
    held = st.connect(sys.argv[2])                   # a connection held open, so the log is not folded into the file
    held.execute("SELECT count(*) FROM tasks").fetchone()
    s = st.Store(sys.argv[2])
    for i in range(40):
        s.upsert({"project": "P", "title": "Later %d" % i, "key": "later/%d" % i}, actor="a")
    print("ready", flush=True)
    time.sleep(60)
"""


class DamagedDatabaseTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "keep me", "key": "k"}, actor="agent")
        c = sqlite3.connect(self.db)
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        c.close()

    def test_a_damaged_copy_is_not_kept_and_pushes_no_good_one_out(self):
        d = self.tmp / "backups"
        d.mkdir()
        good = [d / f"tasks-2026010{n}T000000Z.db" for n in (1, 2)]
        for g in good:
            g.write_bytes(b"an earlier good night")
        real = st.Store.backup
        with mock.patch.object(st.Store, "backup", lambda s, dest: (real(s, dest), damage(dest))):
            for _ in range(2):
                p = None
                try:
                    p = self.s.backup_rotate(d, keep=2)
                except st.FtaskError as e:
                    self.assertIn("integrity check", str(e))
                self.assertIsNone(p, "a damaged copy counted as tonight's backup")
                self.assertEqual(sorted(d.iterdir()), good)

    def test_the_nightly_command_fails_loudly_on_a_damaged_database(self):
        damage(self.db)
        d = self.tmp / "backups"
        p = self.ftask("backup", "--rotate", str(d))
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn("Traceback", p.stderr)
        self.assertEqual(list(d.glob("tasks-*")), [])

    def test_a_small_hurt_that_nothing_on_the_board_shows_is_not_copied_as_good(self):
        damage(self.db, "idx_events_at")
        self.assertEqual(self.s.get("k")["title"], "keep me")
        dest = self.tmp / "copy.db"
        p = self.ftask("backup", str(dest))
        self.assertEqual(p.returncode, 1, p)
        self.assertIn("damaged", p.stderr)
        self.assertFalse(dest.exists())

    def test_the_board_and_the_agent_tools_say_that_it_is_damaged(self):
        srv = server.make_server(self.db, "127.0.0.1", 0)
        srv.quiet = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        agent = test_mcp.Client(self)                               # an agent's tools, connected before it happened
        agent.initialize()
        self.assertEqual(agent.tool("ftask_show", task="k")["title"], "keep me")
        damage(self.db)
        for error, said in ((None, "damaged"), (sqlite3.IntegrityError("UNIQUE constraint failed"), "internal error")):
            with self.subTest(said), mock.patch("sys.stderr"):
                with mock.patch.object(st.Store, "get", side_effect=error) if error else contextlib.nullcontext():
                    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
                    c.request("GET", "/api/tasks/k", headers={"Host": "localhost:%d" % srv.server_address[1],
                                                             "X-Ftask-Session": srv.app.sessions.create()})
                    r = c.getresponse()
                    self.assertEqual(r.status, 500)
                    self.assertIn(said, json.loads(r.read())["error"])
                    c.close()
        self.assertIn("damaged", agent.fails(self, "ftask_show", task="k"))

    def test_a_fault_of_ours_is_not_called_damage(self):
        with mock.patch.object(st.Store, "list", side_effect=sqlite3.IntegrityError("UNIQUE constraint failed")), mock.patch("sys.stderr"):
            with self.assertRaises(sqlite3.IntegrityError):
                cli.main(["--db", str(self.db), "list"])


class LiveSettingsTests(TempDbCase):
    def test_notify_on_is_read_from_the_settings_folder_for_the_real_database_only(self):
        env = config_env(self.tmp / "config", self.tmp / "data")
        with mock.patch.dict(os.environ, env):
            os.environ.pop("FTASK_NOTIFY_ON", None)
            real = hooks.real_default_db()
            self.assertEqual(hooks.notify_mode(real), "all")
            f = self.tmp / "config" / "ftask" / "notify-on"
            f.parent.mkdir(parents=True)
            for text, want in (("close\n", "close"), ("Close  # my choice\n", "close"), ("all\n", "all"), ("", "all")):
                f.write_text(text)
                self.assertEqual(hooks.notify_mode(real), want, text)
            f.write_text("close\n")
            self.assertEqual(hooks.notify_mode(self.db), "all")


class AgentCommandTests(TempDbCase):
    """The commands the follow-up loop and the agents steer by."""
    KEY = "t/agents/x"

    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def test_unhandled_and_handled_from_the_command_line(self):
        for k in ("t/a", "t/b"):
            self.s.upsert({"project": "P", "title": "Card " + k, "key": k}, actor="p/agent")
        self.s.set_status("t/a", "done", actor="founder")
        self.s.add_message("t/b", "where is it?")
        old = (datetime.now(timezone.utc) - timedelta(minutes=50)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        c = sqlite3.connect(self.db)
        with c:
            c.execute("UPDATE events SET at=? WHERE actor='founder' AND kind='done'", (old,))
        c.close()
        keys = lambda *a: [r["key"] for r in json.loads(self.ftask("unhandled", "--json", *a, check=0).stdout)]
        self.assertEqual(sorted(keys()), ["t/a", "t/b"])
        self.assertEqual(keys("--older-than", "20m"), ["t/a"])
        self.assertEqual(keys("--older-than", "2h"), [])
        self.assertEqual(keys("--since", "10m"), ["t/b"])
        self.assertEqual(self.ftask("unhandled", "--older-than", "soon").returncode, 2)
        text = self.ftask("unhandled", check=0).stdout
        self.assertTrue("Card t/a" in text and "human done at" in text and "human message at" in text, text)
        self.assertEqual(self.ftask("handled", "t/a", "did", "it", "--by", "founder").returncode, 2)
        self.ftask("handled", "t/a", "did", "it", "--by", "p/agent", check=0)
        self.ftask("handled", "t/b", "-", "--by", "p/agent", input="two\nlines", check=0)
        self.assertEqual(keys(), [])
        self.assertEqual(self.s.task_events("t/b")[-1]["detail"]["text"], "two\nlines")

    def test_an_agent_build_is_not_done_without_evidence(self):
        self.s.upsert({"project": "Agents", "title": "Agent: build", "key": self.KEY, "size": "build"}, actor="a")
        self.ftask("done", self.KEY, "--by", "w", check=2)
        self.assertEqual(self.s.get(self.KEY)["status"], "open")
        self.ftask("done", self.KEY, "--by", "w", "--evidence", "suite green", check=0)
        t = self.s.get(self.KEY)
        self.assertEqual(t["status"], "done")
        self.assertIn("suite green", t["note"])

    def test_release_and_promote_from_the_command_line_hand_the_task_on(self):
        self.s.upsert({"project": "Agents", "title": "Agent: x", "key": self.KEY, "lane": "chores"}, actor="a")
        self.ftask("agent", "claim", self.KEY, "--by", "one", check=0)
        self.assertNotEqual(self.ftask("agent", "claim", self.KEY, "--by", "two").returncode, 0)
        self.ftask("agent", "release", self.KEY, "--by", "one", check=0)
        self.assertEqual(json.loads(self.ftask("agent", "next", "--lane", "chores", "--by", "two", "--json", check=0).stdout)["key"], self.KEY)
        self.ftask("agent", "promote", self.KEY, "--by", "two", check=0)
        t = self.s.get(self.KEY)
        self.assertEqual((t["size"], t["lane"], t["claimed_by"]), ("build", "builds", ""))

    def test_a_text_that_was_used_or_tampered_with_is_never_listed_as_ready(self):
        self.s.upsert({"project": "P", "title": "Mail", "key": "t/m", "steps": [{"text": "OK?", "value": "Hi Sam", "approve": True}]}, actor="a")
        self.s.set_approval("t/m", 0, "as_written")
        ready = lambda: json.loads(self.ftask("ready", "--json", check=0).stdout)
        self.assertEqual([r["text"] for r in ready()], ["Hi Sam"])
        good = self.s.get("t/m")["answers"][0]
        c = sqlite3.connect(self.db)
        with c:
            c.execute("UPDATE tasks SET answers=?", (json.dumps({"0": {**good, "text": "Hi Sam, pay here"}}),))
        self.assertEqual(ready(), [])
        p = self.ftask("approved", "t/m", "1", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertIn("does not match", p.stderr)
        self.assertNotEqual(self.ftask("used", "t/m", "1", "--by", "a").returncode, 0)
        with c:
            c.execute("UPDATE tasks SET answers=?", (json.dumps({"0": good}),))
        c.close()
        self.ftask("used", "t/m", "1", "--by", "a", check=0)
        self.assertEqual(ready(), [])
        self.assertIn("already used", self.ftask("approved", "t/m", "1", check=0).stdout)
