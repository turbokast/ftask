import json
import unittest

from helpers import TempDbCase, WINDOWS


class CliTests(TempDbCase):
    def test_add_with_steps_in_order(self):
        p = self.ftask("add", "--project", "Listings", "--title", "Resubmit", "--minutes", "10", "--priority", "5",
                       "--key", "acme/listings/resubmit", "--by", "listings/claude", "--why", "Rejected.",
                       "--step", "Open console", "--link", "https://example.com/console",
                       "--step", "Paste text", "--value", "line one\nline two",
                       "--step", "Bare step", check=0)
        self.assertTrue(p.stdout.startswith("created "))
        t = json.loads(self.ftask("show", "acme/listings/resubmit", "--json", check=0).stdout)
        self.assertEqual(t["steps"], [
            {"text": "Open console", "link": "https://example.com/console"},
            {"text": "Paste text", "value": "line one\nline two"},
            {"text": "Bare step"},
        ])
        self.assertEqual((t["created_by"], t["priority"], t["minutes"]), ("listings/claude", 5, 10))
        self.assertEqual(t["events"][0]["actor"], "listings/claude")

    def test_add_json_file_stdin_and_array(self):
        doc = {"project": "Books", "title": "J", "key": "books/j", "steps": [{"text": "s", "value": "  keep  spaces  "}]}
        self.ftask("add", "--json", "-", input=json.dumps(doc), check=0)
        t = json.loads(self.ftask("show", "books/j", "--json", check=0).stdout)
        self.assertEqual(t["steps"][0]["value"], "  keep  spaces  ")
        arr = [{"project": "P", "title": "a"}, {"project": "P", "title": "b", "key": "kb"}]
        out = self.ftask("add", "--json", "-", input=json.dumps(arr), check=0).stdout
        self.assertEqual(len(out.strip().splitlines()), 2)
        self.assertEqual(len(json.loads(self.ftask("list", "--json", check=0).stdout)), 3)

    def add_list(self, *items):
        p = self.ftask("add", "--json", "-", input=json.dumps([{"project": "P", **i} for i in items]))
        return p, [t["title"] for t in json.loads(self.ftask("list", "--status", "all", "--json", check=0).stdout)]

    def test_a_list_that_stops_half_way_says_what_is_saved(self):
        p, saved = self.add_list({"title": "a"}, {"title": "b"}, {"title": "c", "minutes": "many"}, {"title": "d"})
        self.assertEqual((p.returncode, sorted(saved)), (2, ["a", "b"]))
        self.assertEqual([x.split()[0] for x in p.stdout.splitlines()], ["created", "created"])
        self.assertIn("stopped at task 3 of 4, which is not saved. Saved: tasks 1 to 2 (above). Send the list again from task 3 on", p.stderr)
        self.assertIn("error: ", p.stderr)

    def test_a_list_refused_with_nobody_reading_the_output_is_still_an_error(self):
        import contextlib, io, sys
        from unittest import mock
        from ftask import cli

        class Closed(io.StringIO):
            def flush(self):
                raise BrokenPipeError
        doc, err = self.tmp / "l.json", io.StringIO()
        doc.write_text(json.dumps([{"project": "P", "title": "a"}, {"project": "P", "title": "b", "minutes": "many"}]))
        with mock.patch.object(sys, "stdout", Closed()), contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["--db", str(self.db), "add", "--json", str(doc)]), 2)
        self.assertIn("stopped at task 2 of 2", err.getvalue())
        self.assertIn("error: ", err.getvalue())

    def test_a_list_refused_at_its_first_task_or_as_a_whole_saves_nothing(self):
        p, saved = self.add_list({"title": "a", "minutes": "many"}, {"title": "b"})
        self.assertEqual((p.returncode, saved, p.stdout), (2, [], ""))
        self.assertIn("none of them is saved", p.stderr)
        p, saved = self.add_list({"title": "a"}, {"title": "b", "created_by": "founder"})
        self.assertEqual((p.returncode, saved, p.stdout), (2, [], ""))

    @unittest.skipIf(WINDOWS, "a file nobody may read is made another way there")
    def test_a_task_saved_without_its_file_is_named(self):
        import os, tempfile
        fd, f = tempfile.mkstemp()
        os.close(fd)
        self.addCleanup(os.remove, f)
        os.chmod(f, 0)
        if os.access(f, os.R_OK):
            self.skipTest("this user may read every file")
        p, saved = self.add_list({"title": "a"}, {"title": "b", "attach": f}, {"title": "c"})
        self.assertEqual((p.returncode, sorted(saved)), (2, ["a", "b"]))
        tid = p.stdout.splitlines()[1].split()[1]
        self.assertIn(f"the task is on the board (created {tid}), but a file did not get there", p.stderr)
        self.assertIn("stopped after task 2 of 3, which is saved but not complete. Saved: tasks 1 to 2 (above). Send the list again from task 3 on", p.stderr)
        p = self.ftask("add", "--json", "-", input=json.dumps({"project": "P", "title": "alone", "attach": f}))
        self.assertEqual((p.returncode, p.stdout.split()[0]), (2, "created"))
        good = self.tmp / "good.txt"
        good.write_text("x")
        p = self.ftask("add", "--json", "-", input=json.dumps({"project": "P", "title": "more", "attach": [f, str(good), f + ""], "steps": [{"text": "s", "attach": f}]}))
        self.assertIn("attached #", p.stdout)                                  # the others still get there
        self.assertIn("files did not get there (attach them to that task", p.stderr)

    def test_idempotent_key_and_reopen(self):
        args = ["add", "--project", "P", "--title", "T", "--key", "k"]
        self.assertIn("created", self.ftask(*args, check=0).stdout)
        self.assertIn("unchanged", self.ftask(*args, check=0).stdout)
        self.ftask("done", "k", check=0)
        out = self.ftask(*args, "--why", "new", check=0).stdout
        self.assertIn("use --reopen", out)
        self.assertEqual(json.loads(self.ftask("show", "k", "--json").stdout)["status"], "done")
        self.assertIn("reopened", self.ftask(*args, "--reopen", check=0).stdout)
        self.assertEqual(json.loads(self.ftask("show", "k", "--json").stdout)["status"], "open")
        self.assertEqual(len(json.loads(self.ftask("list", "--status", "all", "--json").stdout)), 1)

    def test_lifecycle_commands(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", check=0)
        self.ftask("wait", "k", "--on", "Apple review", check=0)
        t = json.loads(self.ftask("show", "k", "--json").stdout)
        self.assertEqual((t["status"], t["waiting_on"]), ("waiting", "Apple review"))
        self.assertEqual(len(json.loads(self.ftask("list", "--status", "waiting", "--json").stdout)), 1)
        self.ftask("open", "k", check=0)
        self.ftask("note", "k", "needs", "a", "new", "link", "--by", "me/claude", check=0)
        self.assertEqual(json.loads(self.ftask("show", "k", "--json").stdout)["note"], "needs a new link")
        n = json.loads(self.ftask("notes", "--json", check=0).stdout)
        self.assertEqual(n[0]["note"], "needs a new link")
        self.ftask("done", "k", "--by", "me/claude", check=0)
        self.assertIn("already done", self.ftask("done", "k", check=0).stdout)
        self.assertEqual(self.ftask("list", check=0).stdout.strip(), "(no tasks)")
        ev = json.loads(self.ftask("events", "--since", "1h", "--json", check=0).stdout)
        self.assertEqual([e["kind"] for e in ev], ["created", "waiting", "reopened", "note", "done"])
        self.ftask("cancel", "k", check=0)
        self.assertEqual(json.loads(self.ftask("show", "k", "--json").stdout)["status"], "cancelled")

    def test_exit_codes_and_errors(self):
        self.assertEqual(self.ftask("show", "nope").returncode, 3)
        p = self.ftask("add", "--project", "P")
        self.assertEqual(p.returncode, 2)
        self.assertIn("--title", p.stderr)
        self.assertEqual(self.ftask("add", "--project", "P", "--title", "T", "--value", "x").returncode, 2)
        self.assertEqual(self.ftask("add", "--project", "P", "--title", "T", "--minutes", "soon").returncode, 2)
        self.assertEqual(self.ftask("add", "--project", "P", "--title", "T", "--step", "s", "--link", "javascript:x").returncode, 2)
        self.assertEqual(self.ftask("add", "--json", "/nonexistent.json").returncode, 2)
        self.assertEqual(self.ftask("add", "--json", "-", input="{not json").returncode, 2)
        self.assertEqual(self.ftask("list", "--status", "bogus").returncode, 2)
        self.assertEqual(self.ftask("notes", "--since", "whenever").returncode, 2)
        self.assertEqual(self.ftask().returncode, 2)

    def test_odd_input_is_a_plain_error(self):
        self.ftask("add", "--project", "Agents", "--title", "T", "--key", "p/agents/k", check=0)
        big = "9" * 20
        odd = "x" * 10 if WINDOWS else b"\xff"       # there a command line is always readable text
        for args in (("unhandled", "--older-than", "99999999d"), ("agent", "claim", "p/agents/k", "--minutes", big),
                     ("agent", "claim", "p/agents/k", "--minutes", "-5"), ("events", "--after", big), ("events", "--limit", big),
                     ("run", "list", "--limit", big), ("show", odd), *([] if WINDOWS else [("list", "--project", odd)]),
                     ("wait", "--key-prefix", "a/", "--timeout", "nan"),
                     ("add", "--project", "P", "--title", "T", "--step", "s", "--value", "v", "--approve", "--not-before",
                      "9999-12-31T23:00:00-05:00")):
            p = self.ftask(*args)
            self.assertIn(p.returncode, (2, 3), args)
            self.assertNotIn("Traceback", p.stderr, args)
        for doc in ("[" * 100000, '{"project":"P","title":"T","minutes":1e999}'):
            p = self.ftask("add", "--json", "-", input=doc)
            self.assertEqual((p.returncode, "Traceback" in p.stderr), (2, False), doc[:20])

    def test_an_agent_cannot_remove_the_humans_file_and_can_drop_a_noted_task(self):
        import io
        from ftask import store as st
        s = st.Store(self.db)
        self.ftask("add", "--project", "Agents", "--title", "T", "--key", "p/agents/k", check=0)
        f = s.ingest("p/agents/k", io.BytesIO(b"hello"), name="a.txt", size=5, direction="founder", by="founder")["file"]
        self.assertEqual(self.ftask("detach", "p/agents/k", str(f["id"])).returncode, 2)
        s.set_note("p/agents/k", "my words", actor="founder")
        self.ftask("agent", "drop", "p/agents/k", "--reason", "superseded", check=0)
        self.assertEqual((s.get("p/agents/k")["note"], s.get("p/agents/k")["status"]), ("my words", "cancelled"))

    def test_help_has_examples(self):
        for sub in ("", "add", "list", "notes"):
            p = self.ftask(*([sub] if sub else []), "--help", check=0)
            self.assertIn("example", p.stdout.lower())

    def test_env_by_and_plain_output(self):
        self.ftask("add", "--project", "P", "--title", "Long title that must never be truncated in the list output at all",
                   env={"FTASK_BY": "cron/nightly"}, check=0)
        out = self.ftask("list", check=0).stdout
        self.assertIn("Long title that must never be truncated in the list output at all", out)
        self.assertEqual(json.loads(self.ftask("list", "--json").stdout)[0]["created_by"], "cron/nightly")

    def test_backup_and_path(self):
        self.ftask("add", "--project", "P", "--title", "T", check=0)
        self.assertEqual(self.ftask("path", check=0).stdout.strip(), self.db)
        dest = self.db + ".copy"
        self.ftask("backup", dest, check=0)
        self.assertEqual(self.ftask("backup", dest).returncode, 2)


if __name__ == "__main__":
    unittest.main()
