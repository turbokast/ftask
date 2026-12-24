"""The nightly backup: `ftask backup --rotate DIR --keep N`."""
import unittest
import os
import sqlite3
import time
from pathlib import Path
from unittest import mock

from helpers import TempDbCase, PRIVATE, WINDOWS
from ftask import store as st


class PlainBackupTests(TempDbCase):
    def test_the_copy_is_private_and_never_goes_through_a_link_or_over_a_file(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "keep me", "key": "k"}, actor="agent")
        old = os.umask(0o022)
        try:
            p = s.backup(self.tmp / "copy.db")
        finally:
            os.umask(old)
        self.assertEqual(os.stat(p).st_mode & 0o777, PRIVATE)
        c = sqlite3.connect(p)
        self.assertEqual(c.execute("SELECT title FROM tasks").fetchone()[0], "keep me")
        c.close()
        (self.tmp / "link.db").symlink_to(self.tmp / "elsewhere.db")
        for dest in ("copy.db", "link.db"):
            with self.assertRaises(st.ValidationError):
                s.backup(self.tmp / dest)
        self.assertFalse((self.tmp / "elsewhere.db").exists())

    @unittest.skipIf(WINDOWS, "an open file cannot be swapped there")
    def test_a_file_swapped_in_while_it_is_written_gets_nothing(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "private-words", "key": "k"}, actor="agent")
        dest, theirs, real = self.tmp / "copy.db", self.tmp / "theirs", os.open
        theirs.write_bytes(b"")
        os.chmod(theirs, 0o666)

        def swap(path, flags, *a, **kw):           # somebody who may write in this folder, right after the file is made
            fd = real(path, flags, *a, **kw)
            if os.fspath(path) == str(dest) and flags & os.O_CREAT:
                os.replace(theirs, dest)
            return fd
        with mock.patch.object(st.os, "open", swap), self.assertRaises(st.FtaskError):
            s.backup(dest)
        self.assertEqual(dest.read_bytes(), b"")    # theirs: nothing written to it, and not ours to delete
        self.assertEqual([p.name for p in self.db_dir().iterdir() if "backup" in p.name], [])

    def test_a_failed_copy_leaves_nothing_behind(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "T", "key": "k"}, actor="agent")
        with mock.patch.object(st.os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            s.backup(self.tmp / "copy.db")
        self.assertFalse((self.tmp / "copy.db").exists())
        self.assertEqual([p.name for p in self.db_dir().iterdir() if "backup" in p.name], [])

    @unittest.skipIf(WINDOWS, "folders have no such modes there")
    def test_it_is_not_put_together_where_others_can_write(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "T", "key": "k"}, actor="agent")
        seen, real = [], st.tempfile.TemporaryDirectory

        def spy(*a, **kw):
            seen.append(kw.get("dir"))
            return real(*a, **kw)
        with mock.patch.object(st.tempfile, "TemporaryDirectory", spy):
            for i, (mode, want) in enumerate(((0o700, self.db_dir()), (0o777, None), (0o770, None))):
                os.chmod(self.db_dir(), mode)
                s.backup(self.tmp / f"c{i}.db")
                self.assertEqual(seen[-1], want, oct(mode))

    def test_what_a_killed_backup_left_is_cleared_after_a_day(self):
        s = st.Store(self.db)
        s.upsert({"project": "P", "title": "T", "key": "k"}, actor="agent")
        old, new = (self.db_dir() / (st.STAGE_PREFIX + n) for n in ("old", "new"))
        for d in (old, new):
            d.mkdir()
            (d / "copy.db").write_bytes(b"x")
        os.utime(old, (time.time() - 90000,) * 2)
        s.backup(self.tmp / "copy.db")
        self.assertEqual((old.exists(), new.exists()), (False, True))     # the new one may be a backup still running

    def db_dir(self):
        return Path(self.db).parent


class BackupRotateTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "keep me", "key": "k"}, actor="agent")
        self.dir = self.tmp / "backups"

    def test_writes_a_checked_private_copy(self):
        r = self.s.backup_rotate(self.dir, keep=3)
        c = sqlite3.connect(r["path"])
        try:
            self.assertEqual(c.execute("SELECT title FROM tasks").fetchone()[0], "keep me")
        finally:
            c.close()
        self.assertEqual(os.stat(r["path"]).st_mode & 0o777, PRIVATE)
        self.assertEqual(os.stat(self.dir).st_mode & 0o777, 0o777 if WINDOWS else 0o700)
        self.assertEqual(r["removed"], [])

    def test_keeps_only_the_newest_and_never_touches_other_files(self):
        other = self.dir / "notes.txt"
        self.dir.mkdir()
        other.write_text("mine")
        for name in ("tasks-20260101T000000Z.db", "tasks-20260102T000000Z.db", "tasks-20260103T000000Z.db"):
            (self.dir / name).write_bytes(b"")
        r = self.s.backup_rotate(self.dir, keep=2)
        left = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(len([n for n in left if n.startswith("tasks-")]), 2)
        self.assertIn("notes.txt", left)
        self.assertIn(os.path.basename(r["path"]), left)
        self.assertEqual(len(r["removed"]), 2)

    def test_keep_must_be_positive(self):
        with self.assertRaises(st.ValidationError):
            self.s.backup_rotate(self.dir, keep=0)

    def test_cli(self):
        out = self.ftask("backup", "--rotate", str(self.dir), "--keep", "5", check=0).stdout
        self.assertTrue(out.strip().endswith(".db"))
        self.assertTrue(os.path.exists(out.strip()))
