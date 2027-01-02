"""A wrong name for FTASK_DB stops ftask instead of using the usual board: a test meant for another database landed there."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

from helpers import FTASK, TempDbCase


class DbSettingTests(TempDbCase):
    """The "usual board" is a home of the test's own: on code without the check these write there, never to the real one."""

    def setUp(self):
        super().setUp()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.usual = (self.home / "Library/Application Support" if sys.platform == "darwin" else self.home / "data") / "ftask" / "tasks.db"

    def run_ftask(self, *args, **env):
        base = {k: v for k, v in os.environ.items() if not k.upper().startswith(("FTASK", "FOUNDER"))}
        base.update(HOME=str(self.home), USERPROFILE=str(self.home), LOCALAPPDATA=str(self.home / "data"), APPDATA=str(self.home / "conf"),
                    XDG_DATA_HOME=str(self.home / "data"), XDG_CONFIG_HOME=str(self.home / "conf"), **env)
        return subprocess.run([sys.executable, FTASK, *args], capture_output=True, text=True, env=base, timeout=60)

    def add(self, **env):
        return self.run_ftask("add", "--project", "P", "--title", "T", **env)

    def boards(self):
        return sorted(self.home.rglob("tasks.db"))

    def test_a_wrong_name_is_refused_and_nothing_is_written(self):
        for name in ("FOUNDER_TASKS_DB", "FTASK_DATABASE", "FTASK_DB_PATH", "FTASKS_DB", "FTASK_DATA_DIR", "ftask_database", "FTASKDB", "FTASK_DBPATH", "FTASK_SQLITE",
                     "FTASK_TASKS_DB", "FTASK_TEST_DB", "FTASK_SQLITE_DB", "FTASK_DB_LOCATION"):
            with self.subTest(name):
                p = self.add(**{name: str(self.tmp / "other.db")})
                self.assertEqual((p.returncode, p.stdout), (2, ""), p.stderr)
                self.assertIn(name.upper(), p.stderr.upper())
                self.assertIn("the setting is FTASK_DB", p.stderr)
                self.assertEqual(self.boards(), [])
                self.assertFalse((self.tmp / "other.db").exists())

    def test_the_right_name_or_a_path_given_wins(self):
        good, wrong = str(self.tmp / "good.db"), {"FTASK_DATABASE": str(self.tmp / "other.db")}
        self.assertEqual(self.add(FTASK_DB=good, **wrong).returncode, 0)
        self.assertEqual(self.run_ftask("--db", good, "add", "--project", "P", "--title", "U", **wrong).returncode, 0)
        self.assertTrue(Path(good).exists())
        self.assertEqual(self.boards(), [])

    def test_other_settings_and_an_empty_wrong_name_change_nothing(self):
        p = self.add(FTASK_BY="x/claude", FTASK_LINES="", FTASK_DATABASE="", FTASK_MAX_DB_BYTES="5", FTASK_PROJECT="P", FTASK_SEND_DIR="x", FTASK_WRITE_DIR="x",
                     APP_DATABASE_URL="x", REPLY_WATCH_FTASK_DB="x", FTASK_HOOKS_DIR=str(self.hooks_dir))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(self.usual.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "prints what Linux would install")
    def test_the_start_up_service_is_not_set_up_for_the_wrong_board(self):
        p = self.run_ftask("service", "install", "--print", FTASK_DATABASE=str(self.tmp / "other.db"))
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertIn("the setting is FTASK_DB", p.stderr)


if __name__ == "__main__":
    unittest.main()
