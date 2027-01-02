import contextlib
import sys
import errno
import hashlib
import http.client
import io
import json
import os
import socket
import sqlite3
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import quote
from unittest import mock

from helpers import TempDbCase, PRIVATE, WINDOWS
from ftask import files as fs
from ftask import redact
from ftask import server
from ftask import store as st


class SanitizeTests(unittest.TestCase):
    def test_names_are_single_safe_components(self):
        cases = {
            "../../etc/passwd": "passwd",
            "..\\..\\evil.exe": "evil.exe",
            "/abs/path/file.txt": "file.txt",
            "": "file",
            "..": "file",
            ".": "file",
            ".hidden": "hidden",
            "a\x00b\nc.txt": "a_b_c.txt",
            "report.pdf": "report.pdf",
            "na\u202eme.txt": "na_me.txt",
            "C:\\Users\\x\\clip.mp4": "clip.mp4",
            "dir/": "file",
        }
        for raw, want in cases.items():
            self.assertEqual(fs.sanitize_name(raw), want, raw)

    def test_long_names_keep_extension_and_fit(self):
        out = fs.sanitize_name("é" * 400 + ".mp4")
        self.assertLessEqual(len(out.encode()), fs.MAX_NAME_BYTES)
        self.assertTrue(out.endswith(".mp4"))
        out.encode("utf-8")

    def test_mime(self):
        self.assertEqual(fs.guess_mime("a.pdf"), "application/pdf")
        self.assertEqual(fs.guess_mime("a.weird123", "video/x-foo"), "video/x-foo")
        self.assertEqual(fs.guess_mime("a.weird123", "bad type"), "application/octet-stream")


class StoreFileTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.t = self.s.upsert({"project": "P", "title": "T", "key": "p/t", "steps": [
            {"text": "a"}, {"text": "b", "upload": True, "accept": "video/*,.csv", "label": "Recording"}]})["task"]

    def src(self, name, data=b"hello"):
        p = self.tmp / "src" / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(data)
        return str(p)

    def test_step_fields_validated(self):
        t = self.s.get("p/t")
        self.assertEqual(t["steps"][1], {"text": "b", "upload": True, "accept": "video/*,.csv", "label": "Recording"})
        self.assertEqual(t["steps"][0], {"text": "a"})  # existing shape untouched
        for bad in ({"text": "x", "accept": ".csv"},  # accept without upload
                    {"text": "x", "upload": True, "accept": "not a type"},
                    {"text": "x", "upload": "yes"}):
            with self.assertRaises(st.ValidationError):
                self.s.upsert({"project": "P", "title": "bad", "steps": [bad]})

    def test_attach_copies_hashes_and_logs(self):
        data = os.urandom(300_000)
        r = self.s.attach_path("p/t", self.src("cover.pdf", data), label="Cover", by="p/claude")
        f = r["file"]
        self.assertEqual((r["action"], f["name"], f["size"], f["direction"], f["mime"]),
                         ("created", "cover.pdf", len(data), "agent", "application/pdf"))
        self.assertEqual(f["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(Path(f["path"]).read_bytes(), data)
        self.assertTrue(f["path"].startswith(str(self.data_dir / "files" / self.t["id"]) + os.sep))
        self.assertEqual(oct(os.stat(f["path"]).st_mode & 0o777), oct(PRIVATE))
        ev = self.s.task_events("p/t")[-1]
        self.assertEqual((ev["kind"], ev["actor"], ev["detail"]["file_id"], ev["detail"]["path"]),
                         ("attached", "p/claude", f["id"], f["path"]))
        self.assertEqual(self.s.get("p/t")["files"][0]["id"], f["id"])

    def test_reattach_same_is_noop_changed_replaces_in_place(self):
        a = self.s.attach_path("p/t", self.src("x.txt", b"one"))
        b = self.s.attach_path("p/t", self.src("x.txt", b"one"))
        self.assertEqual((b["action"], b["file"]["id"]), ("unchanged", a["file"]["id"]))
        c = self.s.attach_path("p/t", self.src("x.txt", b"two"))
        self.assertEqual(c["action"], "replaced")
        self.assertEqual(c["file"]["path"], a["file"]["path"])  # same path: the name the human picks never changes
        self.assertEqual(Path(c["file"]["path"]).read_bytes(), b"two")
        self.assertEqual(len(self.s.list_files("p/t")), 1)
        # same name on another step is a different file
        d = self.s.attach_path("p/t", self.src("x.txt", b"two"), step_index=0)
        self.assertEqual(d["action"], "created")
        self.assertNotEqual(d["file"]["path"], c["file"]["path"])
        self.assertTrue(d["file"]["path"].endswith("x (2).txt"))

    def kept(self):
        """What the board serves for x.txt, whether its record agrees, and every file in the store."""
        f, = self.s.list_files("p/t")
        d, h, _ = self.s.open_file(f["id"])
        with h:
            body = h.read()
        return body, hashlib.sha256(body).hexdigest() == f["sha256"], sorted(p.name for p in (self.data_dir / "files").rglob("*") if p.is_file())

    def test_a_replacement_the_database_refuses_leaves_the_old_file(self):
        self.s.attach_path("p/t", self.src("x.txt", b"one"))
        for auto in (True, False):                            # SQLite may end the transaction itself, or leave it open
            for links in (True, False):                       # False: Windows, and disks that cannot give a file two names
                with self.subTest(auto=auto, links=links), contextlib.ExitStack() as more:
                    def full(tx, et, ev, tb, real=st._Tx.__exit__):
                        if et is not None:
                            return real(tx, et, ev, tb)
                        if auto:
                            tx.conn.execute("ROLLBACK")
                        raise sqlite3.OperationalError("database or disk is full")
                    more.enter_context(mock.patch.object(st._Tx, "__exit__", full))
                    if not links:
                        more.enter_context(mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links here")))
                    with self.assertRaises(sqlite3.OperationalError):
                        self.s.attach_path("p/t", self.src("x.txt", b"two"))
                self.assertEqual(self.kept(), (b"one", True, ["x.txt"]))

    def test_a_replacement_works_without_hard_links_and_leaves_nothing_behind(self):
        for links in (True, False):
            for body in (b"one", b"two", b"three"):
                with contextlib.ExitStack() as more:
                    if not links:
                        more.enter_context(mock.patch.object(os, "link", side_effect=OSError(errno.EPERM, "no links here")))
                    self.s.attach_path("p/t", self.src("x.txt", body))
                self.assertEqual(self.kept(), (body, True, ["x.txt"]))

    def test_a_replacement_the_disk_refuses_halfway_leaves_the_old_file(self):
        self.s.attach_path("p/t", self.src("x.txt", b"one"))
        real = os.replace

        def refuse(src, dst):                                 # only the new file cannot take the place of the old one
            if not str(src).endswith(".old") and str(dst).endswith("x.txt"):
                raise OSError(errno.EIO, "no")
            return real(src, dst)
        for link in (os.link, mock.Mock(side_effect=OSError(errno.EPERM, "no links here"))):
            with mock.patch.object(os, "link", link), mock.patch.object(os, "replace", refuse), self.assertRaises(OSError):
                self.s.attach_path("p/t", self.src("x.txt", b"two"))
            self.assertEqual(self.kept(), (b"one", True, ["x.txt"]))

    def test_two_replacements_refused_at_once_leave_the_old_file(self):
        self.s.attach_path("p/t", self.src("x.txt", b"one"))
        real_exit, real_back = st._Tx.__exit__, st.Store._put_back
        for first_back in ("the first", "the second"):
            late = []

            def refused(body, then):
                def full(tx, et, ev, tb):
                    if et is not None:
                        return real_exit(tx, et, ev, tb)
                    tx.conn.execute("ROLLBACK")
                    then()
                    raise sqlite3.OperationalError("database or disk is full")
                with mock.patch.object(st._Tx, "__exit__", full), self.assertRaises(sqlite3.OperationalError):
                    self.s.attach_path("p/t", self.src("x.txt", body))

            def second():                                     # it begins before the first has put anything back
                if first_back == "the second":
                    return refused(b"three", lambda: None)
                with mock.patch.object(st.Store, "_put_back", staticmethod(lambda c, *a: late.append(a))):
                    refused(b"three", lambda: None)
            refused(b"two", second)
            for a in late:
                c = self.s._conn()
                real_back(c, *a)
                c.close()
            with self.subTest(first_back=first_back):
                self.assertEqual(self.kept(), (b"one", True, ["x.txt"]))

    def test_a_file_edited_in_the_store_comes_back_as_it_was(self):
        path = Path(self.s.attach_path("p/t", self.src("x.txt", b"one"))["file"]["path"])
        path.write_bytes(b"edited by hand")
        mode = os.stat(path).st_mode

        def full(tx, et, ev, tb):
            tx.conn.execute("ROLLBACK")
            raise sqlite3.OperationalError("database or disk is full")
        for link in (os.link, mock.Mock(side_effect=OSError(errno.EPERM, "no links here"))):
            with mock.patch.object(os, "link", link), mock.patch.object(st._Tx, "__exit__", full), self.assertRaises(sqlite3.OperationalError):
                self.s.attach_path("p/t", self.src("x.txt", b"two"))
            self.assertEqual((path.read_bytes(), os.stat(path).st_mode, os.listdir(path.parent)), (b"edited by hand", mode, ["x.txt"]))

    def test_the_old_file_is_there_until_the_new_one_takes_its_place(self):
        self.s.attach_path("p/t", self.src("x.txt", b"one"))
        real, seen = st.osdep.replace, []

        def look(src, dst):
            seen.append(Path(dst).read_bytes())
            return real(src, dst)
        for link in (os.link, mock.Mock(side_effect=OSError(errno.EPERM, "no links here"))):
            with mock.patch.object(os, "link", link), mock.patch.object(st.osdep, "replace", look):
                self.s.attach_path("p/t", self.src("x.txt", b"two" if not seen else b"three"))
        self.assertEqual(seen, [b"one", b"two"])

    def test_a_replacement_that_was_recorded_stays_when_the_hooks_are_interrupted(self):
        self.s.attach_path("p/t", self.src("x.txt", b"one"))
        with mock.patch("ftask.hooks.after_commit", side_effect=KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt):
            self.s.attach_path("p/t", self.src("x.txt", b"two"))
        self.assertEqual(self.kept(), (b"two", True, ["x.txt"]))

    def test_a_failed_replacement_never_undoes_one_another_process_made_since(self):
        self.s.attach_path("p/t", self.src("x.txt", b"one"))
        real = st._Tx.__exit__

        def full(tx, et, ev, tb):
            tx.conn.execute("ROLLBACK")
            with mock.patch.object(st._Tx, "__exit__", real):
                self.s.attach_path("p/t", self.src("x.txt", b"three"))
            raise sqlite3.OperationalError("database or disk is full")
        with mock.patch.object(st._Tx, "__exit__", full), self.assertRaises(sqlite3.OperationalError):
            self.s.attach_path("p/t", self.src("x.txt", b"two"))
        self.assertEqual(self.kept(), (b"three", True, ["x.txt"]))

    def test_step_must_exist(self):
        with self.assertRaises(st.ValidationError):
            self.s.attach_path("p/t", self.src("a"), step_index=5)

    def test_attach_rejects_missing_and_directories(self):
        with self.assertRaises(st.ValidationError):
            self.s.attach_path("p/t", str(self.tmp / "nope"))
        with self.assertRaises(st.ValidationError):
            self.s.attach_path("p/t", str(self.tmp))

    def test_remove_deletes_file_row_and_logs(self):
        f = self.s.attach_path("p/t", self.src("gone.txt"))["file"]
        self.s.remove_file(f["id"], ref="p/t", actor="x")
        self.assertFalse(os.path.exists(f["path"]))
        self.assertFalse((self.data_dir / "files" / self.t["id"]).exists())  # empty dir tidied
        self.assertEqual(self.s.list_files("p/t"), [])
        self.assertEqual(self.s.task_events("p/t")[-1]["kind"], "detached")
        with self.assertRaises(st.NotFound):
            self.s.remove_file(f["id"])
        other = self.s.upsert({"project": "P", "title": "other"})["task"]
        g = self.s.attach_path("p/t", self.src("keep.txt"))["file"]
        with self.assertRaises(st.NotFound):  # wrong task
            self.s.remove_file(g["id"], ref=other["id"])

    def test_symlinked_stored_file_is_never_served_or_followed(self):
        f = self.s.attach_path("p/t", self.src("a.txt", b"safe"))["file"]
        secret = self.tmp / "secret.txt"
        secret.write_text("TOP SECRET")
        os.unlink(f["path"])
        os.symlink(secret, f["path"])
        with self.assertRaises(st.NotFound):
            self.s.open_file(f["id"])
        self.s.remove_file(f["id"])
        self.assertTrue(secret.exists())  # only the link was removed

    def test_symlinked_task_dir_refused(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        root = self.data_dir / "files"
        root.mkdir(parents=True, exist_ok=True)
        os.symlink(elsewhere, root / self.t["id"])
        with self.assertRaises(st.StorageError):
            self.s.attach_path("p/t", self.src("a.txt"))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_disk_full_mid_write_cleans_up(self):
        class Boom:
            n = 0

            def read(self, n):
                Boom.n += 1
                if Boom.n > 2:
                    raise OSError(errno.ENOSPC, "No space left on device")
                return b"x" * 1000

        with self.assertRaises(st.StorageError) as cm:
            self.s.ingest("p/t", Boom(), name="big.bin", by="founder", direction="founder")
        self.assertIn("disk is full", str(cm.exception))
        d = self.data_dir / "files" / self.t["id"]
        self.assertEqual(list(d.iterdir()) if d.exists() else [], [])
        self.assertEqual(self.s.list_files("p/t"), [])

    def test_disk_full_when_the_file_gets_its_name(self):
        d = self.data_dir / "files" / self.t["id"]
        self.s.attach_path("p/t", self.src("a.txt", b"first"))
        with mock.patch.object(fs.osdep, "replace", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            for name, body in (("b.txt", b"new"), ("a.txt", b"second")):            # a new one, and one that takes the place of another
                with self.subTest(name), self.assertRaises(st.StorageError) as cm:
                    self.s.attach_path("p/t", self.src(name, body))
                self.assertIn("disk is full", str(cm.exception))
        self.assertEqual([(p.name, p.read_bytes()) for p in d.iterdir()], [("a.txt", b"first")])       # no empty file under the name, no leftover
        self.assertEqual([f["name"] for f in self.s.list_files("p/t")], ["a.txt"])
        self.assertEqual(self.s.attach_path("p/t", self.src("b.txt", b"new"))["file"]["name"], "b.txt")

    def test_not_enough_space_up_front(self):
        with mock.patch.object(fs, "free_space", return_value=1000):
            with self.assertRaises(st.StorageError) as cm:
                self.s.attach_path("p/t", self.src("a.txt"))
        self.assertIn("not enough disk space", str(cm.exception))

    def test_json_add_attach_and_upload_steps(self):
        a, b = self.src("one.csv", b"a,b\n1,2\n"), self.src("two.png", b"\x89PNG")
        doc = {"project": "P", "title": "J", "key": "p/j", "attach": a, "upload": True, "accept": ".csv",
               "upload_label": "Export", "notify_cmd": "true", "steps": [
                   {"text": "s1", "attach": [b]}, {"text": "s2", "upload": True, "accept": "image/*"}]}
        r = self.s.upsert(doc, actor="agent")
        self.assertEqual(len(r["attached"]), 2)
        files = self.s.list_files("p/j")
        self.assertEqual(sorted((f["name"], f["step"] or 0) for f in files), [("one.csv", 0), ("two.png", 1)])
        t = r["task"]
        self.assertEqual((t["upload"], t["accept"], t["upload_label"], t["notify_cmd"]), (True, ".csv", "Export", "true"))
        self.assertNotIn("attach", t["steps"][0])
        again = self.s.upsert(doc, actor="agent")
        self.assertEqual(again["action"], "unchanged")
        self.assertEqual([a["action"] for a in again["attached"]], ["unchanged", "unchanged"])
        self.assertEqual(len(self.s.list_files("p/j")), 2)
        with self.assertRaises(st.ValidationError):
            self.s.upsert({"project": "P", "title": "x", "steps": [{"text": "s", "attach": "/no/such/file"}]})
        self.assertEqual(len(self.s.list(("open",), None)), 2)  # the failed add created nothing

    def test_migration_from_v1_keeps_tasks(self):
        import sqlite3
        path = str(self.tmp / "old.db")
        c = sqlite3.connect(path)
        for stmt in st._split_sql(st.MIGRATIONS[0]):
            c.execute(stmt)
        c.execute("PRAGMA user_version=1")
        c.execute("INSERT INTO tasks(id,key,project,title,steps,steps_done,note,created_at,updated_at) "
                  "VALUES ('abc234','k','P','Old','[{\"text\":\"s\"}]','[0]','n','2026-01-01T00:00:00.000Z','2026-01-01T00:00:00.000Z')")
        c.execute("INSERT INTO events(task_id,at,actor,kind) VALUES ('abc234','2026-01-01T00:00:00.000Z','a','created')")
        c.commit()
        c.close()
        s2 = st.Store(path)
        t = s2.get("abc234")
        self.assertEqual((t["title"], t["steps"], t["steps_done"], t["note"], t["files"], t["upload"]),
                         ("Old", [{"text": "s"}], [0], "n", [], False))
        self.assertEqual(len(s2.task_events("abc234")), 1)
        c = sqlite3.connect(path)
        self.assertEqual(c.execute("PRAGMA user_version").fetchone()[0], len(st.MIGRATIONS))


class CliFileTests(TempDbCase):
    def test_attach_files_detach_roundtrip(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "p/t", "--step", "one", "--step", "two", check=0)
        f = self.tmp / "My Cover.pdf"
        f.write_bytes(b"%PDF-1.4 fake")
        p = self.ftask("attach", "p/t", str(f), "--step", "2", "--label", "Cover file", "--by", "p/claude", check=0)
        self.assertIn("attached #1 My Cover.pdf", p.stdout)
        out = json.loads(self.ftask("files", "p/t", "--json", check=0).stdout)
        self.assertEqual(len(out), 1)
        e = out[0]
        self.assertEqual((e["name"], e["step"], e["step_index"], e["direction"], e["label"], e["uploaded_by"], e["mime"]),
                         ("My Cover.pdf", 2, 1, "agent", "Cover file", "p/claude", "application/pdf"))
        self.assertTrue(os.path.isabs(e["path"]))
        self.assertEqual(Path(e["path"]).read_bytes(), b"%PDF-1.4 fake")
        human = self.ftask("files", "p/t", check=0).stdout
        self.assertIn(e["path"], human)
        self.assertIn("agent -> human step 2", human)
        self.assertIn(e["path"], self.ftask("show", "p/t", check=0).stdout)
        self.assertEqual(self.ftask("attach", "p/t", str(f), "--step", "2", "--label", "Cover file", check=0)
                         .stdout.splitlines()[0].split(" #")[0], "already attached, unchanged")
        self.ftask("detach", "p/t", "1", "--by", "p/claude", check=0)
        self.assertFalse(os.path.exists(e["path"]))
        self.assertEqual(self.ftask("files", "p/t", check=0).stdout.strip(), "(no files)")
        self.ftask("detach", "p/t", "1", check=3)
        self.ftask("attach", "p/t", str(self.tmp / "missing.bin"), check=2)
        self.ftask("attach", "p/t", str(f), "--step", "9", check=2)
        self.ftask("files", check=2)

    def test_add_flags_and_json_for_upload_steps(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "p/t", "--upload", "--accept", ".zip",
                   "--label", "Archive", "--step", "Record", "--step", "Attach it", "--upload",
                   "--accept", "video/*,.csv", "--label", "Screen recording", check=0)
        t = json.loads(self.ftask("show", "p/t", "--json", check=0).stdout)
        self.assertEqual((t["upload"], t["accept"], t["upload_label"]), (True, ".zip", "Archive"))
        self.assertEqual(t["steps"], [{"text": "Record"}, {"text": "Attach it", "upload": True,
                                                            "accept": "video/*,.csv", "label": "Screen recording"}])
        a = self.tmp / "a.txt"
        a.write_text("x")
        doc = {"project": "P", "title": "J", "key": "p/j", "steps": [{"text": "s", "upload": True, "attach": str(a)}]}
        out = self.ftask("add", "--json", "-", input=json.dumps(doc), check=0).stdout
        self.assertIn("attached #1 a.txt", out)
        self.ftask("add", "--project", "P", "--title", "x", "--accept", "nonsense", check=2)

    def test_old_wait_on_still_marks_waiting(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", check=0)
        self.ftask("wait", "k", "--on", "Apple review", check=0)
        self.assertEqual(json.loads(self.ftask("show", "k", "--json").stdout)["status"], "waiting")
        self.ftask("wait", "k", "--on", "x", "--for", "done", check=2)
        self.ftask("wait", check=2)


class StepOfAFileTests(TempDbCase):
    """A file he sends says which step it is for by the mark the page got with that step (redact.step_mark)."""
    ONE, TWO = ({"text": "Send a picture", "upload": True, "label": x} for x in ("Front", "Back"))

    def setUp(self):
        super().setUp()
        self.store = st.Store(self.db)
        self.put([self.ONE])

    def put(self, steps):
        self.store.upsert({"project": "P", "title": "T", "key": "p/t", "steps": steps}, actor="agent")
        self.steps = self.store.get("p/t")["steps"]

    def where(self, mark, which=".1.1"):
        return st.marked_step(self.steps, mark + which)

    def test_the_step_is_found_where_it_is_now(self):
        one = redact.step_mark(self.steps[0])
        for steps, to in (([self.ONE], 0), (["Read it", self.ONE], 1), ([self.TWO, self.ONE], 1), ([self.TWO, self.ONE, "Pay"], 1),
                          ("Read it, Look at it".split(", ") + [self.ONE], 2)):
            self.put(steps)
            self.assertEqual(self.where(one), to, steps)
        self.put(["A", "B", "Shop A", self.ONE, "Shop B", self.ONE])
        among = redact.list_mark(self.steps)
        self.assertEqual([self.where(one[:16], f"{w}.{among}") for w in (".1.2", ".2.2")], [3, 5], "two the same: in their order")

    def page_mark(self, at):
        """The mark that the page sends for a file chosen at step `at` (ui.html, fileMark)."""
        steps = [dict(s) for s in self.steps]
        redact.mark_steps(steps)
        s, marks = steps[at], [x.get("mark", "") for x in steps]
        same = [i for i, m in enumerate(marks) if m[:16] == s["mark"][:16]]
        alone = sum(m[16:] == s["mark"][16:] for m in marks) == 1
        return ".".join([s["mark"] if alone else s["mark"][:16], str(same.index(at) + 1), str(len(same))] + ([s["among"]] if "among" in s else []))

    def test_steps_that_say_the_same_are_told_apart_by_what_stands_around_them(self):
        one, near = self.ONE, dict(self.ONE, text="Please send the picture")
        self.put(["For Martin", dict(one, text="Send picture"), "For Marvin", near])      # the same but for small words
        mark = self.page_mark(1)
        self.put(["For Marvin", dict(one, text="Send picture"), "For Martin", near])
        with self.assertRaises(st.StepChanged):
            self.where(mark, "")
        for name, after in (("they change places", ["For Marvin", one, "For Martin", one]), ("another name", ["For Ann", one, "For Marvin", one]),
                            ("one goes", ["For Marvin", one]), ("one more", ["For Ann", one, "For Martin", one, "For Marvin", one]),
                            ("named below them", [one, "For Marvin", one, "For Martin"])):
            self.put([one, "For Martin", one, "For Marvin"] if name == "named below them" else ["For Martin", one, "For Marvin", one])
            for at in [i for i, s in enumerate(self.steps) if s.get("upload")]:
                with self.subTest(name, at=at):
                    before, mark = self.steps, self.page_mark(at)
                    self.assertEqual(self.where(mark, ""), at)
                    self.put(after)
                    with self.assertRaises(st.StepChanged):
                        self.where(mark, "")
                    self.put(before)
        with self.assertRaisesRegex(st.StepChanged, "reload the page"):      # a page from before this mark was there
            self.where(self.page_mark(0).rpartition(".")[0], "")

    def test_a_name_in_the_brief_alone_tells_steps_apart_too(self):
        who = lambda name, **k: dict({"text": "Send a picture", "brief": {"facts": [["Person", name]]}}, **k)
        for name, steps, at in (("on the steps themselves", [who("Martin", upload=True), who("Marvin", upload=True)], 0),
                                ("above them", [who("Martin"), self.ONE, who("Marvin"), self.ONE], 1)):
            with self.subTest(name):
                self.put(steps)
                mark = self.page_mark(at)
                self.assertEqual(self.where(mark, ""), at)
                self.put(steps[len(steps) // 2:] + steps[:len(steps) // 2])
                with self.assertRaises(st.StepChanged):
                    self.where(mark, "")

    def test_a_file_on_its_way_goes_where_one_that_was_there_already_goes(self):
        one, two, case = self.ONE, self.TWO, self
        near = dict(one, text="Send picture")
        names = ["For Martin", one, "For Marvin", one]
        for name, before, after, at, to in (
                ("the two change places", names, ["For Marvin", one, "For Martin", one], 1, None),
                ("the two change places, named below", [one, "For Martin", one, "For Marvin"], [one, "For Marvin", one, "For Martin"], 0, None),
                ("the names change places over nearly the same words", ["For Martin", near, "For Marvin", one], ["For Marvin", near, "For Martin", one], 1, None),
                ("one more like it, named below", [one, "For Martin"], [one, "For Marvin", one, "For Martin"], 0, None),
                ("one more above two the same", names, ["Read it"] + names, 3, None),
                ("one more above", ["For Martin", one], ["Read it", "For Martin", one], 1, 2),
                ("the names change", names, ["For Marvin", one, "For Ann", one], 1, None),
                ("nothing changes", names, names, 3, 3),
                ("alone, and moved", [one, two], [two, one], 0, 1),
                ("another link", [one], [dict(one, link="https://a.example")], 0, None),
                ("no file asked for any more", [{"text": "Send it", "upload": True}], ["Send it"], 0, None)):
            with self.subTest(name):
                self.put(before)
                for f in self.store.list_files("p/t"):
                    self.store.remove_file(f["id"], actor="founder")
                mark = self.page_mark(at)

                class Slow(io.BytesIO):
                    def read(self, n=-1):
                        case.put(after)
                        return super().read(n)
                send = lambda: self.store.ingest("p/t", Slow(b"abc"), name="a.txt", size=3, step_index=at, step_mark=mark, direction="founder", by="founder")
                if to is None:
                    self.assertRaises(st.StepChanged, send)
                    self.assertEqual(self.store.list_files("p/t"), [])
                else:
                    self.assertEqual(send()["file"]["step_index"], to)

    def test_the_mark_of_the_list_is_the_same_on_air_and_says_nothing(self):
        self.put(["For Martin", self.ONE, "For Marvin", self.ONE, self.TWO])
        self.assertEqual(st.twins(self.steps), {1, 3})
        t = self.store.get("p/t")
        air = redact.mask_payload(t)["steps"]
        self.assertEqual([s.get("among") for s in air], [None, redact.list_mark(t["steps"]), None, redact.list_mark(t["steps"]), None])
        redact.mark_steps(t["steps"])                          # as the list for the page has them, before it is masked
        self.assertEqual([s.get("among") for s in redact.mask_payload(t)["steps"]], [s.get("among") for s in air])

    def test_a_step_that_is_gone_or_cannot_be_told_from_another_is_refused(self):
        one = redact.step_mark(self.steps[0])
        for steps in ([], ["Read it"], [self.TWO], [self.ONE, self.ONE], *([dict(self.ONE, **{k: v})] for k, v in (("link", "https://a.example"), ("value", "INV-2042"), ("accept", ".csv"), ("choices", ["Yes", "No"])))):
            self.put(steps)
            with self.assertRaises(st.StepChanged):
                self.where(one)
        self.put([{"text": "Send it"}, {"text": "Send it", "upload": True}])
        self.assertEqual(self.where(redact.step_mark(self.steps[1])), 1, "a step that asks for no file does not count")
        self.put([self.TWO])
        with self.assertRaises(st.StepChanged):
            self.where(one[:16])                               # he saw two with these words: only the very same step will do

    def test_a_step_that_goes_while_the_file_is_on_its_way_leaves_nothing_behind(self):
        mark, case = redact.step_mark(self.steps[0]) + ".1.1", self

        class Slow(io.BytesIO):
            def read(self, n=-1):
                case.put(["Read it"])
                return super().read(n)
        with self.assertRaises(st.StepChanged):
            self.store.ingest("p/t", Slow(b"abc"), name="a.txt", size=3, step_index=0, step_mark=mark, direction="founder", by="founder")
        self.assertEqual(self.store.list_files("p/t"), [])
        self.assertEqual([p for p in self.store.files_root().rglob("*") if p.is_file()], [])

    def goes(self, before, after, at=0, **attach):
        """Where a file of theirs on step `at` is (its number from 0, None: under Files) after the agent has sent the steps again."""
        self.store.upsert({"project": "P", "title": "T", "key": "p/g", "steps": []}, actor="agent")
        for f in self.store.get("p/g")["files"]:
            self.store.remove_file(f["id"], actor="agent" if f["direction"] == "agent" else "founder")
        self.store.upsert({"project": "P", "title": "T", "key": "p/g", "steps": before}, actor="agent")
        self.store.ingest("p/g", io.BytesIO(b"abc"), name="mine.txt", size=3, step_index=at, direction="founder", by="founder")
        self.store.upsert({"project": "P", "title": "T", "key": "p/g", "steps": after}, actor="agent")
        return self.store.list_files("p/g")[0]["step_index"]

    def test_a_file_that_is_there_already_goes_along_with_its_step(self):
        one, two = self.ONE, self.TWO
        for name, before, after, at, to in (
                ("a step more above", [one], ["Read it", one], 0, 1),
                ("one less above", ["Read it", one], [one], 1, 0),
                ("the two change places", [one, two], [two, one], 0, 1),
                ("another file asked for above", [one], [two, one], 0, 1),
                ("two the same: the first", ["A", one, "B", one], ["Read it", "A", one, "B", one], 1, 2),
                ("two the same: the second", ["A", one, "B", one], ["Read it", "A", one, "B", one], 3, 4),
                ("two the same, one more above: by the step above it", ["Ann", one], ["Bob", one, "Ann", one], 1, 3),
                ("two the same change places", ["Ann", one, "Bob", one], ["Bob", one, "Ann", one], 1, 3),
                ("nothing above it changes", ["A", one], ["B", one, "C"], 1, 1),
                ("one more the same below", [one], [one, one], 0, 0),
                ("two under other names: each by its name", ["Martin", one, "Marvin", one], ["Marvin", one, "Ann", one], 3, 1),
                ("four in a row, one more above: the third", [one] * 4, ["Read it", *[one] * 4], 2, 3),
                ("two in a row under a name", ["Ann", one, one], ["Read it", "Ann", one, one], 2, 3),
                ("the first of two, a name put above it", [one, "Bob", one], ["Ann", one, "Bob", one], 0, 1),
                ("the same step above both, another word below", ["Open it", one, "Open it", one, "Bye"], ["Open it", one, "Open it", one, "Bye now"], 3, 3),
                ("the same step above both, one more on top", ["Open it", one, "Open it", one], ["Read it", "Open it", one, "Open it", one], 1, 2),
                ("parts below names, one more on top", ["Martin", "Front", one, "Back", one, "Marvin", "Front", one, "Back", one], ["Read it", "Martin", "Front", one, "Back", one, "Marvin", "Front", one, "Back", one], 9, 10),
                ("parts below names change places", ["Martin", "Front", one, "Back", one, "Marvin", "Front", one, "Back", one], ["Marvin", "Front", one, "Back", one, "Martin", "Front", one, "Back", one], 4, 9),
                ("a small word in the name", ["For Martin", one, "For Marvin", one], ["For Martin, please", one, "For Marvin", one], 1, 1),
                ("the sorts of file in another order", [dict(one, accept=".pdf,.csv")], [dict(one, accept=".csv, .pdf")], 0, 0),
                ("a step more below", [one], [one, "Thanks"], 0, 0)):
            with self.subTest(name):
                self.assertEqual(self.goes(before, after, at), to)

    def test_a_reworded_step_keeps_its_file(self):
        one, two, new = self.ONE, self.TWO, dict(self.ONE, text="Please, send a picture:")
        for name, before, after, at, to in (
                ("at its place", [one], [new], 0, 0),
                ("a step more above", [one, "Pay"], ["Read it", new, "Pay"], 0, 1),
                ("a step more above, alone", [one], ["Read it", new], 0, 1),
                ("another label", [one, "Pay"], [dict(one, label="the front"), "Pay"], 0, 0),
                ("both reworded", [one, self.TWO], [new, dict(self.TWO, text="Please send a picture")], 1, 1),
                ("small words, and a step more below", [one], [new, "Tell me"], 0, 0),
                ("both reworded, and they change places", [one, two], [dict(two, text="Please send a picture"), new], 0, 1)):
            with self.subTest(name):
                self.assertEqual(self.goes(before, after, at), to)

    def test_a_file_never_stands_for_something_it_was_not_given_for(self):
        one, other, bill = self.ONE, {"text": "Send the invoice", "upload": True}, {"text": "Send the invoice of 2025", "upload": True}
        for name, before, after, at in (
                ("the step went", ["Read it", one], ["Read it"], 1),
                ("the step went, another is at its number", [one, "Pay"], ["Pay"], 0),
                ("another file is asked for elsewhere", [one, "Pay"], ["Pay", other], 0),
                ("two others are asked for in its place", [one], [other, self.TWO], 0),
                ("another one is asked for in its place", [one], [other], 0),
                ("the front, not the back", [one], [self.TWO], 0),
                *((x + " / " + y, ["Read it", {"text": x, "upload": True}], [{"text": y, "upload": True}], 1) for x, y in (
                    ("Upload the bank statement for January", "Upload the bank statement for February"), ("Upload the photograph of the left side", "Upload the photograph of the right side"),
                    ("Upload your passport", "Upload your passport photo"), ("Upload the invoice", "Upload the credit note for the invoice"), ("Upload the signed form", "Upload the unsigned form"),
                    ("Upload the invoice for Martin", "Upload the invoice for Marvin"), ("Upload the invoice for Johnson", "Upload the invoice for Johnston"), ("Upload the employer contract", "Upload the employee contract"))),
                ("another name, at the same place", [{"text": "Upload the invoice for Martin", "upload": True}], [{"text": "Upload the invoice for Marvin", "upload": True}], 0),
                *((x + " / " + y, [{"text": x, "upload": True}], [{"text": y, "upload": True}], 0) for x, y in (
                    ("Upload the invoice for Martin", "Upload the invoice"), ("Upload the invoice", "Upload the invoice for Marvin"), ("Upload the form, signed", "Upload the form, not signed"),
                    ("Upload the letter from Martin to Marvin", "Upload the letter from Marvin to Martin"), ("Upload the letter from Ann to Bob, copy to Ann", "Upload the letter from Ann to Bob, copy"),
                    ("Upload plan A", "Upload plan"), ("Upload the NOW TV bill", "Upload the TV bill"), ("Upload the bill of .5", "Upload the bill of 5"), ("Upload plan a for Martin", "Upload plan for Martin"), ("Upload the passport of An Nguyen", "Upload the passport of Nguyen"), ("Upload the 6' pipe", "Upload the 6\" pipe"), ("Upload the first invoice", "Upload the invoice"), ("Upload the invoice of 12.50", "Upload the invoice of 1250"), ("Upload the C# test", "Upload the C test"),
                    ("\u0930\u093e\u092e \u0915\u093e \u092c\u093f\u0932", "\u0930\u092e\u093e \u0915\u093e \u092c\u093f\u0932"), ("\u0e1a\u0e34\u0e25 \u0e01\u0e34\u0e48\u0e07", "\u0e1a\u0e34\u0e25 \u0e01\u0e34\u0e49\u0e07"),
                    ("Upload the bill of M\u0308x", "Upload the bill of Mx"), ("Upload the bill of Wei\u00df", "Upload the bill of Weiss"))),
                *((f"another {k}", [dict(other, **{k: x})], [dict(other, **{k: y})], 0) for k, x, y in (
                    ("value", "INV-2041", "INV-2042"), ("link", "https://a.example/INV-2041", "https://a.example/INV-2042"), ("accept", ".pdf", ".csv"), ("choices", ["2025", "2026"], ["Martin", "Marvin"]))),
                ("the same step under another name", ["Martin", one, "Marvin", one], ["Marvin", one, "Ann", one], 1),
                ("the same, with one left", ["Martin", one, "Marvin", one], ["Ann", one], 1),
                ("the same, another name in the first place", ["Martin", one, "Marvin", one], ["Ann", one, "Marvin", one], 1),
                ("the same, a name two steps above", ["Martin", "Read it", one, "Marvin", "Read it", one], ["Marvin", "Read it", one, "Ann", "Read it", one], 2),
                ("a part below a name", ["Martin", "Front", one, "Back", one], ["Marvin", "Front", one, "Back", one], 4),
                ("the first of two with no name, both named now", [one, "Bob", one], ["Ann", one, "Carl", one], 0),
                ("two that differ in small words, under another name", ["Martin", one, "Marvin", dict(one, text="Please send a picture")], ["Marvin", one, "Ann", dict(one, text="Please send a picture")], 1),
                ("no name above the first, the name of the second above the one left", [one, "For Marvin", one], ["For Marvin", "Sharp please", one], 0),
                ("the same, with a step below", [one, "For Marvin", one, "Bye"], ["For Marvin", "Sharp please", one, "Bye"], 0),
                ("the same step above both, the name of the second above the one left", ["Photo", one, "For Marvin", "Photo", one], ["For Marvin", "No glasses", "Photo", one], 1),
                ("no name above the first, another name above the one left", [one, "For Marvin", one], ["For Zed", one], 0),
                ("a text to approve now", [{"text": "The contract", "upload": True}], [{"text": "The contract", "approve": True, "value": "I agree"}], 0),
                ("a question now", [{"text": "The contract", "upload": True}], [{"text": "The contract", "choices": ["Yes", "No"]}], 0),
                ("two in a row under another name", ["Martin", one, one], ["Ann", one, one], 2),
                ("one with no name, then two with names", [one], ["Ann", one, "Bob", one], 0),
                ("the same, reworded, under another name", ["Martin", one, "Marvin", one], ["Marvin", one, "Ann", dict(one, text="Please send a picture")], 1),
                ("another year", [bill], [dict(bill, text="Send the invoice of 2026")], 0),
                ("no file is asked for in its place", [one], ["Pick a date"], 0)):
            with self.subTest(name):
                self.assertIsNone(self.goes(before, after, at))

    def test_the_agents_file_goes_along_too_and_is_not_attached_twice(self):
        src = self.tmp / "cover.pdf"
        src.write_bytes(b"cover")
        look = {"text": "Look at the cover", "attach": str(src)}
        self.put([look])
        r = self.store.upsert({"project": "P", "title": "T", "key": "p/t", "steps": ["Read it", look]}, actor="agent")
        self.assertEqual([a["action"] for a in r["attached"]], ["unchanged"])
        self.assertEqual([f["step_index"] for f in self.store.list_files("p/t")], [1])

    def test_a_newer_file_of_the_agent_takes_the_place_of_the_old_one_whatever_became_of_the_step(self):
        old, new = self.tmp / "1" / "c.pdf", self.tmp / "2" / "c.pdf"
        for f in (old, new):
            f.parent.mkdir()
            f.write_bytes(f.parent.name.encode())
        look = lambda text, f: {"text": text, "attach": str(f)}      # noqa: E731
        self.put([look("Look at the cover", old)])
        for steps, at in (([look("Check this one", new), "Then tell me"], 0), (["Then tell me"], None), (["Then tell me", look("Check this one", new)], 1), (["Read it", look("What now?", new)], 1)):
            self.put(steps)
            files = self.store.list_files("p/t")
            self.assertEqual([f["step_index"] for f in files], [at], steps)
        self.assertEqual(files[0]["sha256"], st.text_sha256("2"))

    def test_two_files_of_one_name_are_not_taken_for_each_other(self):
        for n in "12":
            (self.tmp / n).mkdir()
            (self.tmp / n / "shot.png").write_bytes(n.encode())
        front, back = ({"text": x, "attach": str(self.tmp / n / "shot.png")} for x, n in (("Look at the front", "1"), ("Look at the back", "2")))
        mail = {"text": "Approve this", "approve": True, "value": "Hello"}
        self.put([mail, front, back])
        self.store.set_approval("p/t", 0, "as_written", actor="founder")
        ids = [f["id"] for f in self.store.list_files("p/t")]
        self.put([mail])
        self.put([mail, front, back])      # taken up again, each at its own step: nothing in what was approved has changed
        self.assertEqual([(f["id"], f["step_index"]) for f in self.store.list_files("p/t")], [(ids[0], 1), (ids[1], 2)])
        self.assertEqual(self.store.get("p/t")["answers"][0]["decision"], "as_written")
        self.put([mail, back])
        self.put([mail, back, {"text": "Sign the lease", "attach": str(self.tmp / "2" / "shot.png")}])
        self.assertEqual(len(self.store.list_files("p/t")), 3)     # the front is still there, under Files

    def test_a_tick_goes_with_the_file_when_the_label_names_another_one(self):
        ask = lambda who, **more: [{"text": "Upload the invoice", "upload": True, "label": who, **more}]      # noqa: E731
        self.put(ask("Martin"))
        self.store.ingest("p/t", io.BytesIO(b"abc"), name="mine.txt", size=3, step_index=0, direction="founder", by="founder")
        self.store.set_step("p/t", 0, True, actor="founder")
        self.store.upsert({"project": "P", "title": "Another title", "key": "p/t", "steps": ask("Martin")}, actor="agent")
        self.assertEqual((self.store.get("p/t")["steps_done"], self.store.list_files("p/t")[0]["step_index"]), ([0], 0))
        self.put(ask("Marvin"))
        self.assertEqual((self.store.get("p/t")["steps_done"], self.store.list_files("p/t")[0]["step_index"]), ([], None))

    def test_a_tick_goes_with_the_file_when_the_value_the_link_or_the_name_above_is_another(self):
        bill = lambda **more: {"text": "Upload the invoice", "upload": True, **more}      # noqa: E731
        for before, after, at in (([bill(value="INV-2041")], [bill(value="INV-2042")], 0), ([bill(link="https://a.example/1")], [bill(link="https://a.example/2")], 0),
                                  (["Martin", bill(), "Marvin", bill()], ["Marvin", bill(), "Ann", bill()], 1)):
            with self.subTest(after=after):
                self.assertEqual(self.goes(before, before, at), at)
                self.store.set_step("p/g", at, True, actor="founder")
                self.store.upsert({"project": "P", "title": "T", "key": "p/g", "steps": after}, actor="agent")
                t = self.store.get("p/g")
                self.assertEqual((t["steps_done"], [f["step_index"] for f in t["files"]]), ([], [None]))

    def test_a_tick_does_not_stay_on_a_text_to_approve_that_was_a_file(self):
        self.assertEqual(self.goes([{"text": "The contract", "upload": True}], [{"text": "The contract", "upload": True}]), 0)
        self.store.set_step("p/g", 0, True, actor="founder")
        self.store.upsert({"project": "P", "title": "T", "key": "p/g", "steps": [{"text": "The contract", "approve": True, "value": "I agree"}]}, actor="agent")
        self.assertEqual(self.store.get("p/g")["steps_done"], [])

    def test_the_agents_file_follows_a_loosely_reworded_step(self):
        for before, after, at, to in ((["Read this letter"], ["Check the total", "Read letter"], 0, 1), (["Look at a cover"], ["Pay", "Look at the cover"], 0, 1),
                                      (["Pay", "Read the first draft"], ["Read the draft", "Pay", "Bye"], 1, 0),
                                      (["Get sign-off form", "x", "y"], ["Open page", "x", "Get sign off form", "z"], 0, 2)):
            self.assertEqual(st._file_places(*[[{"text": x} for x in xs] for xs in (before, after)], agent=True)[at], to, after)

    def test_the_agents_file_follows_a_step_whose_typing_slip_was_put_right(self):
        for before, after, at, to in ((["Read the pasport", "Pay"], ["Read the receipt", "Pay", "Read the passport"], 0, 2),
                                      (["Pay", "Open the recieved letter"], ["Open the received letter", "Pay", "Bye"], 1, 0),
                                      # a word with a capital can be a name, a number or a short word another one: not a slip, so it goes by its place
                                      (["Read Martin's contract", "Pay"], ["Read Martin's new contract", "Pay", "Read Marvin's contract"], 0, 0),
                                      (["Read page a12345", "Pay"], ["Read the receipt", "Pay", "Read page a12346"], 0, 0),
                                      (["Read the form", "Pay"], ["Read the receipt", "Pay", "Read the farm"], 0, 0),
                                      # the word is still there: another word, not a slip
                                      (["Check the contract", "Pay"], ["Check the signed contract", "Pay", "Check the contact"], 0, 0),
                                      # two that it could be: not one of them
                                      (["Read the pasport", "Pay"], ["Read the receipt", "Pay", "Read the passport", "Read the pasporta"], 0, 0)):
            steps = [[{"text": x} for x in xs] for xs in (before, after)]
            self.assertEqual(st._file_places(*steps, agent=True)[at], to, after)
        slip = [[{"text": x, "upload": True}, {"text": "Pay"}] for x in ("Send the pasport", "Send the passport")]
        self.assertIsNone(st._file_places(*slip)[0])      # the human's own file: under Files, as before

    def test_a_file_taken_up_again_is_news_to_an_open_board(self):
        src = self.tmp / "cover.pdf"
        src.write_bytes(b"cover")
        self.put(["Read it", {"text": "Look at the cover", "attach": str(src)}])
        self.put(["Read it"])
        self.put(["Read it", "Is this fine?"])
        fid, seen = self.store.list_files("p/t")[0]["id"], self.store.version()
        r = self.store.attach_path("p/t", str(src), step_index=1, by="agent")
        self.assertEqual((r["action"], r["file"]["id"], r["file"]["step_index"]), ("moved", fid, 1))
        self.assertGreater(self.store.version(), seen)
        last = self.store.task_events("p/t")[-1]
        self.assertEqual((last["kind"], last["detail"]["files_moved"]), ("updated", {str(fid): 2}))
        self.assertIn(f"#{fid} to step 2", self.ftask("show", "p/t").stdout)
        seen = self.store.version()
        self.assertEqual(self.store.attach_path("p/t", str(src), step_index=1, by="agent")["action"], "unchanged")
        self.assertEqual(self.store.version(), seen)
        self.put(["Read it"])
        self.put(["Read it", "Is this fine?"])
        self.assertIn("already attached, now at step 2", self.ftask("attach", "p/t", str(src), "--step", "2").stdout)
        self.put(["Read it"])
        again = {"project": "P", "title": "T", "key": "p/t", "steps": ["Read it", {"text": "Look", "attach": str(src)}]}
        self.assertIn("(now at step 2)", self.ftask("add", "--json", "-", input=json.dumps(again)).stdout)

    def test_a_step_that_asks_for_the_file_of_somebody_else_now_is_news(self):
        one = self.ONE
        for steps, news in ((["Marvin", one, "Ann", one], True), (["Read it", "Martin", one, "Marvin", one], False), (["Marvin", one], False)):
            with self.subTest(steps):
                self.put([])
                self.put(["Martin", one, "Marvin", one])
                self.store.ingest("p/t", io.BytesIO(b"abc"), name="mine.txt", size=3, step_index=1, direction="founder", by="founder")
                self.put(steps)
                self.assertEqual(bool(self.store.task_events("p/t")[-1]["detail"].get("asks")), news)

    def test_a_plain_step_whose_file_went_is_no_news_and_a_tick_that_went_is(self):
        news = lambda: bool(self.store.task_events("p/g")[-1]["detail"].get("asks"))      # noqa: E731
        self.assertIsNone(self.goes(["Read it", "Pay"], ["Look", "Pay"], 0))
        self.assertFalse(news())
        one, two = (["Ann", self.ONE, "Bob", self.ONE], ["Ann", self.ONE, "Zed", self.ONE])
        self.goes(one, one, 1)
        self.store.set_step("p/g", 3, True, actor="founder")
        self.store.upsert({"project": "P", "title": "T", "key": "p/g", "steps": two}, actor="agent")
        self.assertEqual((self.store.get("p/g")["steps_done"], news()), ([], True))

    def test_long_steps_are_compared_at_once(self):
        long = lambda n: [{"text": f"{i} " + f"word{n} " * 300, "upload": True} for i in range(60)]      # noqa: E731
        at = time.process_time()
        st._file_places(long(1), long(2))
        same = [{"text": "Send it", "value": "x" * 9000, "upload": True}] * 100
        self.assertEqual(st._file_places(same, [{"text": "Read it"}, *same]), {i: i + 1 for i in range(100)})
        self.assertLess(time.process_time() - at, 5)

    def test_the_agents_file_stays_at_a_step_with_quite_other_words(self):
        self.put(["Look at the cover", "Pay"])
        (self.tmp / "c.pdf").write_bytes(b"c")
        self.store.attach_path("p/t", str(self.tmp / "c.pdf"), step_index=0, by="agent")
        for steps, at in ((["Is this fine?", "Pay"], 0), (["Read", "Is this fine?", "Pay"], 1), (["Pay"], None)):
            self.put(steps)
            self.assertEqual([f["step_index"] for f in self.store.list_files("p/t")], [at], steps)

    def test_the_history_says_where_the_files_went(self):
        a, b = (self.store.ingest("p/t", io.BytesIO(b"abc"), name=n, size=3, step_index=0, direction="founder", by="founder")["file"]["id"] for n in ("a.txt", "b.txt"))
        moved = lambda: self.store.task_events("p/t")[-1]["detail"].get("files_moved")
        self.put(["Read it", self.ONE])
        self.assertEqual(moved(), {str(a): 2, str(b): 2})
        self.put(["Read this", self.ONE])
        self.assertIsNone(moved())
        self.put(["Read this"])
        self.assertEqual(moved(), {str(a): None, str(b): None})
        out = self.ftask("show", "p/t").stdout
        self.assertIn(f"#{a} to step 2", out)
        self.assertIn(f"#{a} under Files", out)


class HttpUploadTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.start()

    def start(self, **kw):
        self.srv = server.make_server(self.db, "127.0.0.1", 0, **kw)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)
        self.store = self.srv.app.store
        self.sign_in()
        self.t = self.store.upsert({"project": "P", "title": "T", "key": "k", "steps": [
            {"text": "a"}, {"text": "up", "upload": True}]}, actor="agent")["task"]

    def _stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def up(self, body, name="clip.mp4", step=None, ref=None, headers=None, query=None, token=True, host=None,
           ctype="application/octet-stream", length=True):
        q = query if query is not None else "name=" + quote(name) + ("" if step is None else f"&step={step}")
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        h = {"Host": host or f"localhost:{self.port}", "Content-Type": ctype}
        if token:
            h["X-CSRF-Token"] = self.srv.app.token
        if length and isinstance(body, bytes):
            h["Content-Length"] = str(len(body))
        h.update(headers or {})
        c.request("POST", f"/api/tasks/{ref or self.t['id']}/upload?{q}", body=body, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, (json.loads(raw) if raw[:1] == b"{" else raw)

    def get(self, path, method="GET", headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, headers={"Host": f"localhost:{self.port}", **(headers or {})})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, r, raw

    def test_upload_download_roundtrip(self):
        data = os.urandom(200_000)
        s, j = self.up(data, name="My Clip.mp4", step=1)
        self.assertEqual(s, 200, j)
        f = j["file"]
        self.assertEqual((f["name"], f["size"], f["direction"], f["step_index"], f["mime"], f["uploaded_by"]),
                         ("My Clip.mp4", len(data), "founder", 1, "video/mp4", "founder"))
        self.assertEqual(f["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(Path(f["path"]).read_bytes(), data)
        ev = self.store.task_events("k")[-1]
        self.assertEqual((ev["kind"], ev["actor"]), ("upload", "founder"))
        snap = json.loads(self.get("/api/tasks")[2])
        self.assertEqual(snap["tasks"][0]["files"][0]["id"], f["id"])
        s, r, body = self.get(f"/api/files/{f['id']}/download")
        self.assertEqual(s, 200)
        self.assertEqual(body, data)
        self.assertEqual(r.getheader("Content-Type"), "video/mp4")
        self.assertTrue(r.getheader("Content-Disposition").startswith("attachment;"))
        self.assertIn("My%20Clip.mp4", r.getheader("Content-Disposition"))
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        s, r, body = self.get(f"/api/files/{f['id']}/download", method="HEAD")
        self.assertEqual((s, body, r.getheader("Content-Length")), (200, b"", str(len(data))))

    def test_agent_file_download_has_type_and_attachment(self):
        p = self.tmp / "doc.html"
        p.write_text("<script>alert(1)</script>")
        f = self.store.attach_path("k", str(p))["file"]
        s, r, body = self.get(f"/api/files/{f['id']}/download")
        self.assertEqual((s, r.getheader("Content-Type")), (200, "text/html"))
        self.assertTrue(r.getheader("Content-Disposition").startswith("attachment;"))
        self.assertIn("sandbox", r.getheader("Content-Security-Policy"))

    def test_view_plays_media_inline_with_ranges(self):
        data = os.urandom(50_000)
        f = self.up(data, name="voice.mp3", step=1)[1]["file"]
        s, r, body = self.get(f"/api/files/{f['id']}/view")
        self.assertEqual((s, body), (200, data))
        self.assertTrue(r.getheader("Content-Disposition").startswith("inline;"))
        self.assertEqual(r.getheader("Accept-Ranges"), "bytes")
        self.assertIn("sandbox", r.getheader("Content-Security-Policy"))
        s, r, body = self.get(f"/api/files/{f['id']}/view", headers={"Range": "bytes=100-199"})
        self.assertEqual((s, body, r.getheader("Content-Range")), (206, data[100:200], f"bytes 100-199/{len(data)}"))
        s, r, body = self.get(f"/api/files/{f['id']}/view", headers={"Range": "bytes=-10"})
        self.assertEqual((s, body), (206, data[-10:]))
        s, r, body = self.get(f"/api/files/{f['id']}/view", headers={"Range": f"bytes={len(data)}-"})
        self.assertEqual(s, 416)

    def test_view_never_inlines_script_capable_types(self):
        for name, body in (("doc.html", "<script>alert(1)</script>"), ("pic.svg", "<svg onload='alert(1)'/>")):
            p = self.tmp / name
            p.write_text(body)
            f = self.store.attach_path("k", str(p))["file"]
            s, r, _ = self.get(f"/api/files/{f['id']}/view", headers={"Range": "bytes=0-3"})
            self.assertEqual(s, 200)  # no ranges, no inline
            self.assertTrue(r.getheader("Content-Disposition").startswith("attachment;"))
            self.assertIn("sandbox", r.getheader("Content-Security-Policy"))

    def test_csrf_origin_host_content_type_enforced(self):
        n0 = len(self.store.list_files("k"))
        self.assertEqual(self.up(b"x", token=False)[0], 403)
        self.assertEqual(self.up(b"x", headers={"X-CSRF-Token": "wrong"})[0], 403)
        self.assertEqual(self.up(b"x", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.up(b"x", headers={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.up(b"x", host="evil.example")[0], 403)
        self.assertEqual(self.up(b"x", ctype="application/json")[0], 415)
        self.assertEqual(self.up(b"x", ctype="text/plain")[0], 415)
        self.assertEqual(len(self.store.list_files("k")), n0)
        self.assertEqual(self.up(b"x", headers={"Origin": f"http://localhost:{self.port}"})[0], 200)

    def test_traversal_attempts_stay_inside_the_store(self):
        root = self.data_dir / "files"
        for name in ("../../evil.txt", "..%2F..%2Fevil2.txt", "%2e%2e/%2e%2e/evil3.txt", "..\\..\\evil4.txt",
                     "/etc/cron.d/evil5", "a/b/c.txt"):
            s, j = self.up(b"data", query="name=" + name)
            self.assertEqual(s, 200, (name, j))
            real = Path(j["file"]["path"]).resolve()
            self.assertEqual(real.parent, (root / self.t["id"]).resolve(), name)
        found = {p.name for p in self.data_dir.rglob("*") if p.is_file() and p.suffix in (".txt", "")}
        self.assertFalse(any((self.tmp / n).exists() for n in ("evil.txt", "evil2.txt")))
        self.assertFalse((Path("/etc/cron.d/evil5")).exists())
        # task ref and file id traversal
        self.assertEqual(self.up(b"x", ref="..%2F..%2Fx")[0], 404)
        self.assertEqual(self.get("/api/files/..%2Ftasks/download")[0], 404)
        self.assertEqual(self.get("/api/files/9999/download")[0], 404)
        # a database row pointing outside the store must not be served
        import sqlite3
        c = sqlite3.connect(self.db)
        c.execute("UPDATE files SET stored_path='../../../../etc/passwd' WHERE id=1")
        c.commit()
        c.close()
        self.assertEqual(self.get("/api/files/1/download")[0], 404)

    def test_bad_requests(self):
        self.assertEqual(self.up(b"x", query="")[0], 400)                   # no name
        self.assertEqual(self.up(b"x", name="a", step=7)[0], 400)           # step out of range
        self.assertEqual(self.up(b"x", query="name=a&step=zz")[0], 400)
        sock = socket.create_connection(("127.0.0.1", self.port))                  # chunked: refused
        sock.sendall((f"POST /api/tasks/{self.t['id']}/upload?name=a HTTP/1.1\r\nHost: localhost:{self.port}\r\n"
                      f"Content-Type: application/octet-stream\r\nX-CSRF-Token: {self.srv.app.token}\r\n"
                      f"X-Ftask-Session: {self.session_token}\r\nTransfer-Encoding: chunked\r\n\r\n1\r\nx\r\n0\r\n\r\n").encode())
        self.assertIn(b" 400 ", sock.recv(200).split(b"\r\n")[0])
        sock.close()
        self.assertEqual(self.up(b"", name="empty.txt")[0], 200)            # empty files are fine

    def test_size_limit_and_disk_full_give_clear_errors(self):
        self._stop()
        self.addCleanup(lambda: None)
        self.start(max_upload=1000)
        s, j = self.up(b"x" * 1001)
        self.assertEqual(s, 413)
        self.assertIn("too large", j["error"])
        self.assertEqual(self.up(b"x" * 1000)[0], 200)
        cfg = json.loads(self.get("/api/config")[2])
        self.assertEqual(cfg["max_upload"], 1000)
        with mock.patch.object(fs, "free_space", return_value=10):
            s, j = self.up(b"abc", name="d.bin")
        self.assertEqual(s, 507)
        self.assertIn("not enough disk space", j["error"])
        d = self.data_dir / "files" / self.t["id"]
        self.assertFalse([p for p in d.iterdir() if p.name.startswith(".incoming")])

    def test_truncated_upload_leaves_nothing_behind(self):
        n0 = len(self.store.list_files("k"))
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall((f"POST /api/tasks/{self.t['id']}/upload?name=cut.bin HTTP/1.1\r\nHost: localhost:{self.port}\r\n"
                   f"Content-Type: application/octet-stream\r\nX-CSRF-Token: {self.srv.app.token}\r\n"
                   f"Content-Length: 100000\r\n\r\n").encode() + b"x" * 500)
        s.close()
        d = self.data_dir / "files" / self.t["id"]
        from helpers import eventually
        eventually(lambda: not d.exists() or not list(d.iterdir()))
        self.assertEqual(len(self.store.list_files("k")), n0)

    def test_founder_remove_via_api(self):
        f = self.up(b"abc", name="mine.txt")[1]["file"]
        agent = self.store.attach_path("k", str(self._src("agent.txt")))["file"]
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)

        def post(path, token=True):
            h = {"Host": f"localhost:{self.port}", "Content-Type": "application/json"}
            if token:
                h["X-CSRF-Token"] = self.srv.app.token
            c.request("POST", path, body="{}", headers=h)
            r = c.getresponse()
            return r.status, json.loads(r.read())
        self.assertEqual(post(f"/api/files/{f['id']}/remove", token=False)[0], 403)
        self.assertEqual(post(f"/api/files/{agent['id']}/remove")[0], 400)   # the agent's own files stay
        self.assertEqual(post(f"/api/files/{f['id']}/remove")[0], 200)
        self.assertFalse(os.path.exists(f["path"]))
        self.assertEqual(post(f"/api/files/{f['id']}/remove")[0], 404)
        self.assertEqual(self.store.task_events("k")[-1]["kind"], "detached")

    def _src(self, name):
        p = self.tmp / name
        p.write_bytes(b"agent data")
        return p

    @unittest.skipIf(WINDOWS, "no way to read the peak memory there")
    def test_large_upload_is_streamed_not_buffered(self):
        size = 160 * 1024 * 1024
        if os.environ.get("FTASK_BIG_TEST"):
            size = 2 * 1024 ** 3 + 123456  # just over 2 GiB
        self._stop()
        self.start(max_upload=3 * 1024 ** 3)
        chunk = (b"0123456789abcdef" * 65536)  # 1 MiB
        want = hashlib.sha256()
        sent = 0
        parts = []
        while sent < size:
            piece = chunk[: min(len(chunk), size - sent)]
            parts.append(len(piece))
            sent += len(piece)
        pieces = (chunk[:n] for n in parts)
        for n in parts:
            want.update(chunk[:n])
        import resource
        rss0 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # KiB
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=600)
        c.request("POST", f"/api/tasks/{self.t['id']}/upload?name=big.bin", body=pieces, headers={
            "Host": f"localhost:{self.port}", "Content-Type": "application/octet-stream",
            "X-CSRF-Token": self.srv.app.token, "Content-Length": str(size)})
        r = c.getresponse()
        j = json.loads(r.read())
        self.assertEqual(r.status, 200, j)
        rss1 = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        self.assertEqual(j["file"]["size"], size)
        self.assertEqual(j["file"]["sha256"], want.hexdigest())
        self.assertEqual(os.path.getsize(j["file"]["path"]), size)
        unit = 1024 if sys.platform == "darwin" else 1           # bytes there, KiB elsewhere
        self.assertLess((rss1 - rss0) / unit, 60 * 1024, "server buffered the upload in memory")  # KiB


if __name__ == "__main__":
    unittest.main()
