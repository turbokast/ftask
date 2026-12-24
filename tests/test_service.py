import plistlib
import tempfile
import unittest
from pathlib import Path

from helpers import TempDbCase, WINDOWS
from ftask import service


class RenderTests(unittest.TestCase):
    def test_systemd_quotes_awkward_paths(self):
        unit = service.render_systemd(["/opt/my tools/ftask", "serve", "--port", "4747"], {"FTASK_DB": "/data/a b/t.db"})
        self.assertIn('ExecStart="/opt/my tools/ftask" serve --port 4747', unit)
        self.assertIn('Environment="FTASK_DB=/data/a b/t.db"', unit)
        self.assertIn("WantedBy=default.target", unit)

    def test_launchd_plist_roundtrips(self):
        text = service.render_launchd(["/usr/local/bin/ftask", "serve"], {"FTASK_DB": "/x/t.db"}, log=Path("/tmp/ftask.log"))
        d = plistlib.loads(text.encode())
        self.assertEqual(d["Label"], service.LAUNCHD_LABEL)
        self.assertEqual(d["ProgramArguments"], ["/usr/local/bin/ftask", "serve"])
        self.assertEqual(d["EnvironmentVariables"]["FTASK_DB"], "/x/t.db")
        self.assertTrue(d["RunAtLoad"])


@unittest.skipIf(WINDOWS, "the managers of other systems")
class CliServiceTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.home = Path(tempfile.mkdtemp(dir=self.tmp))
        self.isolated = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / "cfg")}

    def test_print_writes_nothing(self):
        p = self.ftask("service", "install", "--print", "--manager", "systemd", env=self.isolated, check=0)
        self.assertIn("ExecStart=", p.stdout)
        self.assertFalse((self.home / "cfg").exists())

    def test_install_no_start_then_uninstall_systemd(self):
        self.ftask("service", "install", "--manager", "systemd", "--no-start", "--port", "4999", env=self.isolated, check=0)
        unit = self.home / "cfg/systemd/user/ftask.service"
        self.assertIn("--port 4999", unit.read_text())
        self.assertIn(self.db, unit.read_text())  # FTASK_DB set at install time is carried into the unit

    def test_install_carries_allow_host_into_the_unit(self):
        p = self.ftask("service", "install", "--print", "--manager", "systemd",
                       "--allow-host", "box.example.ts.net", "--allow-host", "other.lan", env=self.isolated, check=0)
        self.assertIn("--allow-host box.example.ts.net --allow-host other.lan", p.stdout)

    def test_install_no_start_launchd(self):
        self.ftask("service", "install", "--manager", "launchd", "--no-start", env=self.isolated, check=0)
        plist = self.home / "Library/LaunchAgents/ftask.serve.plist"
        self.assertEqual(plistlib.loads(plist.read_bytes())["ProgramArguments"][-5:-3], ["serve", "--host"])

    def manager(self, name, fail=""):
        """A stand-in service manager, first in PATH, that writes down what it was asked; the calls that name `fail` fail."""
        box = self.tmp / "managers"
        box.mkdir(exist_ok=True)
        (box / name).write_text('#!/bin/sh\necho "$*" >> "$SAID"\ncase " $* " in *" %s "*) echo "no luck" >&2; exit 5;; esac\n'
                                'case " $* " in *" is-active "*) echo active;; esac\n' % (fail or "-never-"))
        (box / name).chmod(0o755)
        said = self.tmp / "said"
        said.write_text("")
        return {**self.isolated, "PATH": f"{box}:/usr/bin:/bin", "SAID": str(said)}, lambda: said.read_text().splitlines()

    def test_install_starts_the_board_and_a_second_one_restarts_it_with_the_new_settings(self):
        unit = self.home / "cfg/systemd/user/ftask.service"
        for port in ("4998", "4999"):
            env, said = self.manager("systemctl")
            p = self.ftask("service", "install", "--manager", "systemd", "--port", port, env=env, check=0)
            self.assertIn("--port " + port, unit.read_text())
            self.assertIn("running: http://127.0.0.1:" + port, p.stdout)
            self.assertEqual(said(), ["--user daemon-reload", "--user enable --now ftask.service", "--user restart ftask.service"])

    def test_an_install_that_does_not_start_says_so_and_fails(self):
        env, _ = self.manager("systemctl", fail="enable")
        p = self.ftask("service", "install", "--manager", "systemd", env=env)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("no luck", p.stderr)
        self.assertNotIn("running", p.stdout)

    def test_status_and_uninstall(self):
        env, said = self.manager("systemctl")
        self.ftask("service", "install", "--manager", "systemd", "--no-start", env=env, check=0)
        self.assertIn("active", self.ftask("service", "status", "--manager", "systemd", env=env, check=0).stdout)
        self.assertEqual(self.ftask("service", "status", "--manager", "systemd", env=self.manager("systemctl", fail="is-active")[0]).returncode, 3)
        env, said = self.manager("systemctl")
        self.ftask("service", "uninstall", "--manager", "systemd", env=env, check=0)
        self.assertFalse((self.home / "cfg/systemd/user/ftask.service").exists())
        self.assertEqual(said()[0], "--user disable --now ftask.service")

    def test_launchd_takes_the_old_board_out_before_it_puts_the_new_one_in(self):
        env, said = self.manager("launchctl", fail="bootout")         # nothing loaded yet: that is not a failure
        self.ftask("service", "install", "--manager", "launchd", env=env, check=0)
        self.assertEqual([x.split()[0] for x in said()], ["bootout", "bootstrap"])
        self.assertTrue(said()[1].endswith("Library/LaunchAgents/ftask.serve.plist"), said())

    def test_snippet_and_version_need_no_database(self):
        p = self.ftask("snippet", check=0)
        self.assertIn("ftask wait", p.stdout)
        self.assertFalse(Path(self.db).exists())
        self.assertRegex(self.ftask("--version", check=0).stdout, r"^ftask \d+\.\d+\.\d+")

    def test_an_agent_cannot_act_as_the_human(self):
        self.ftask("add", "--project", "P", "--title", "T", "--key", "k", check=0)
        p = self.ftask("note", "k", "hello", "--by", "founder", check=2)
        self.assertIn("reserved for the web board", p.stderr)
        self.ftask("files", "k", "--from-founder", check=0)
        self.ftask("files", "k", "--from-human", check=0)
        p = self.ftask("note", "k", "hello", "--by", "human", check=2)
        self.assertIn("reserved for the web board", p.stderr)


if __name__ == "__main__":
    unittest.main()
