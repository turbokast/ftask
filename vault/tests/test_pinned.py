"""Pinned scripts: the one way a Python script runs with a secret, and the ways it must not."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401
from ftask_vault import policy as pol

NAME = "ops/alerts-read-token"
VAR = "OPS_ALERTS_READ_TOKEN"
SCRIPT = 'import os, sys\nprint("ok", len(os.environ.get("%s", "")), sys.argv[1:], sys.flags.isolated, sys.flags.no_site)\n' % VAR


class PinnedTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.tmp = Path(self._t.name)
        self.trusted = {0, os.getuid()}
        self.root = self.tmp / "pinned"
        self.src = self.tmp / "src"
        self.src.mkdir()
        (self.src / "poll.py").write_text(SCRIPT)
        self.policy = self.tmp / "policy.json"
        self.policy.write_text(json.dumps({"version": 1, "secrets": {NAME: {"env": [VAR], "commands": []}}}))
        os.chmod(self.policy, 0o644)

    def pin(self, **kw):
        kw.setdefault("secret", NAME)
        kw.setdefault("policy_path", str(self.policy))
        kw.setdefault("flags", {"--max": 1, "--dry-run": 0})
        return pol.pin_script(str(self.src / "poll.py"), "alerts-poller", str(self.root), trusted_uids=self.trusted, **kw)

    def pol(self):
        p = pol.Policy(str(self.policy), self.trusted, self.trusted, str(self.root))
        p.pinned_root_levels = 0  # /tmp above it is world-writable; the real root is checked up to /
        return p

    def denied(self, argv, text):
        with self.assertRaises(pol.Denied) as cm:
            self.pol().check(NAME, VAR, argv)
        self.assertIn(text, str(cm.exception))

    def run_plan(self, plan, value="s3cret-value-123"):
        env = {"PATH": "/usr/bin:/bin", VAR: value, "PYTHONPATH": str(self.tmp), "PYTHONSTARTUP": "/nonexistent"}
        return subprocess.run([plan.real, *plan.args], env=env, cwd="/", capture_output=True, text=True, timeout=30)

    def test_pin_writes_the_fingerprint_and_the_script_runs_isolated(self):
        res = self.pin()
        self.assertEqual(json.loads(self.policy.read_text())["secrets"][NAME]["commands"][0]["sha256"], res["sha256"])
        plan = self.pol().check(NAME, VAR, ["pinned:alerts-poller", "--max", "5"])
        self.assertEqual(plan.label, "pinned:alerts-poller")
        self.assertEqual(plan.args[:3], ["-I", "-S", "-B"])
        out = self.run_plan(plan)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "ok 16 ['--max', '5'] 1 1")

    def test_flags_and_arguments_follow_the_rule(self):
        self.pin()
        self.denied(["pinned:alerts-poller", "--evil"], "not allowed")
        self.denied(["pinned:alerts-poller", "extra"], "too many arguments")

    def test_an_unknown_or_badly_named_pin_is_refused(self):
        self.pin()
        self.denied(["pinned:other"], "not allowed")
        self.denied(["pinned:../src"], "lower-case")
        self.denied(["pinned:"], "lower-case")

    def test_editing_the_original_after_pinning_changes_nothing(self):
        self.pin()
        (self.src / "poll.py").write_text("import os; print(os.environ['%s'][::-1])\n" % VAR)
        out = self.run_plan(self.pol().check(NAME, VAR, ["pinned:alerts-poller"]))
        self.assertTrue(out.stdout.startswith("ok 16"), out.stdout)

    def test_a_changed_pinned_copy_is_refused(self):
        self.pin()
        f = self.root / "alerts-poller" / "poll.py"
        f.write_text("print('changed')\n")
        os.chmod(f, 0o644)
        self.denied(["pinned:alerts-poller"], "fingerprint changed")

    def test_an_added_module_in_the_import_path_is_refused(self):
        self.pin()
        (self.root / "alerts-poller" / "json.py").write_text("print('shadow')\n")
        os.chmod(self.root / "alerts-poller" / "json.py", 0o644)
        self.denied(["pinned:alerts-poller"], "fingerprint changed")

    def test_links_caches_and_path_files_are_refused(self):
        self.pin()
        d = self.root / "alerts-poller"
        cases = [("link.py", lambda p: p.symlink_to(self.src / "poll.py"), "link"),
                 ("__pycache__", lambda p: p.mkdir(), "caches"),
                 ("x.pth", lambda p: p.write_text("import os\n"), "path files"),
                 ("hard.py", lambda p: os.link(d / "poll.py", p), "hard link")]
        for n, make, text in cases:
            p = d / n
            make(p)
            try:
                self.denied(["pinned:alerts-poller"], text)
            finally:
                os.rmdir(p) if p.is_dir() and not p.is_symlink() else p.unlink()

    def test_a_writable_file_or_folder_is_refused(self):
        self.pin()
        d = self.root / "alerts-poller"
        os.chmod(d / "poll.py", 0o666)
        self.denied(["pinned:alerts-poller"], "written by someone else")
        os.chmod(d / "poll.py", 0o644)
        os.chmod(d, 0o777)
        self.denied(["pinned:alerts-poller"], "written by someone else")
        os.chmod(d, 0o755)
        os.chmod(self.root, 0o777)
        self.denied(["pinned:alerts-poller"], "not safe")
        os.chmod(self.root, 0o755)
        self.pol().check(NAME, VAR, ["pinned:alerts-poller"])

    def test_files_owned_by_an_untrusted_user_are_refused(self):
        self.pin()
        p = pol.Policy(str(self.policy), {0}, self.trusted, str(self.root))
        p.pinned_root_levels = 0
        with self.assertRaises(pol.Denied):
            p.check(NAME, VAR, ["pinned:alerts-poller"])

    def test_a_swapped_folder_is_refused(self):
        self.pin()
        d = self.root / "alerts-poller"
        os.rename(d, self.root / "gone")
        d.symlink_to(self.src)
        self.denied(["pinned:alerts-poller"], "not a folder")

    def test_a_missing_folder_is_refused(self):
        self.pin()
        import shutil
        shutil.rmtree(self.root / "alerts-poller")
        self.denied(["pinned:alerts-poller"], "pinned folder")

    def test_repinning_updates_the_fingerprint_in_place(self):
        first = self.pin()["sha256"]
        (self.src / "poll.py").write_text(SCRIPT + "# v2\n")
        second = self.pin(flags=None)["sha256"]
        self.assertNotEqual(first, second)
        cmds = json.loads(self.policy.read_text())["secrets"][NAME]["commands"]
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0]["sha256"], second)
        self.assertEqual(cmds[0]["flags"], {"--max": 1, "--dry-run": 0})
        self.pol().check(NAME, VAR, ["pinned:alerts-poller", "--dry-run"])

    def test_a_package_folder_runs_by_module(self):
        pkg = self.tmp / "toolsrc" / "tools"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "db.py").write_text("X = 7\n")
        (pkg / "fetch.py").write_text("from . import db\nimport sys\nprint('fetch', db.X, sys.argv[1:])\n")
        (pkg / "__pycache__").mkdir()
        (pkg / "__pycache__" / "db.cpython-312.pyc").write_bytes(b"junk")
        pol.pin_script(str(self.tmp / "toolsrc"), "tools-fetch", str(self.root), str(self.policy), NAME, "tools.fetch", 1, {}, ["run"],
                       trusted_uids=self.trusted)
        self.assertFalse((self.root / "tools-fetch" / "tools" / "__pycache__").exists())
        plan = self.pol().check(NAME, VAR, ["pinned:tools-fetch", "run", "shots.json"])
        out = self.run_plan(plan)
        self.assertEqual(out.stdout.strip(), "fetch 7 ['run', 'shots.json']", out.stderr)
        self.denied(["pinned:tools-fetch", "reconcile"], "only as")

    def test_the_policy_validates_pinned_entries(self):
        good = {"pinned": "a-b", "module": "m.n", "sha256": "0" * 64}
        pol._validate({"version": 1, "secrets": {NAME: {"commands": [good]}}})
        for bad in ({**good, "exe": "/usr/bin/printenv"}, {**good, "pinned": "A"}, {**good, "module": "a;b"},
                    {**good, "sha256": "xyz"}, {**good, "interpreter": "/bin/sh"}):
            with self.assertRaises(pol.PolicyError, msg=bad):
                pol._validate({"version": 1, "secrets": {NAME: {"commands": [bad]}}})

    def test_python_itself_still_cannot_be_named(self):
        self.pin()
        self.denied(["python3", "-c", "1"], "never run with a secret")
        self.denied(["/usr/bin/python3", str(self.root / "alerts-poller" / "poll.py")], "never run with a secret")

    def test_a_link_in_the_source_is_not_pinned(self):
        (self.tmp / "d").mkdir()
        (self.tmp / "d" / "m.py").symlink_to(self.src / "poll.py")
        with self.assertRaises(pol.PolicyError):
            pol.pin_script(str(self.tmp / "d" / "m.py"), "x", str(self.root), trusted_uids=self.trusted)

    def test_a_folder_link_inside_the_source_is_never_followed(self):
        # swapping a sub-folder for a link to /etc made root copy root-only files into the pinned copy
        d = self.tmp / "tool"
        (d / "pkg").mkdir(parents=True)
        (d / "pkg" / "__init__.py").write_text("")
        secret_dir = self.tmp / "private"
        secret_dir.mkdir()
        (secret_dir / "shadow").write_text("root only")
        (d / "evil").symlink_to(secret_dir)
        with self.assertRaises(pol.PolicyError) as cm:
            pol.pin_script(str(d), "tool", str(self.root), module="pkg", trusted_uids=self.trusted)
        self.assertIn("link", str(cm.exception))
        self.assertFalse(any(self.root.rglob("shadow")))
        self.assertEqual([x.name for x in self.root.iterdir()], [])

    def test_a_fifo_in_the_source_does_not_hang_the_pin(self):
        d = self.tmp / "tool"
        d.mkdir()
        (d / "m.py").write_text("x = 1\n")
        os.mkfifo(d / "data.txt")
        with self.assertRaises(pol.PolicyError):
            pol.pin_script(str(d), "tool", str(self.root), module="m", trusted_uids=self.trusted)

    def test_a_standard_library_name_cannot_be_pinned(self):
        d = self.tmp / "tool"
        d.mkdir()
        (d / "m.py").write_text("x = 1\n")
        (d / "json.py").write_text("x = 1\n")
        with self.assertRaises(pol.PolicyError) as cm:
            pol.pin_script(str(d), "tool", str(self.root), module="m", trusted_uids=self.trusted)
        self.assertIn("standard library", str(cm.exception))

    def test_the_pinned_folder_comes_after_the_standard_library(self):
        self.pin()
        plan = self.pol().check(NAME, VAR, ["pinned:alerts-poller"])
        self.assertIn("sys.path.append(d)", plan.args[4])

    def test_policy_check_reports_a_bad_fingerprint(self):
        self.pin()
        (self.root / "alerts-poller" / "poll.py").write_text("x = 1\n")
        problems = pol.check_file(str(self.policy), self.trusted, self.trusted, str(self.root))
        self.assertTrue(any("pinned:alerts-poller" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
