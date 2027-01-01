"""What broker-setup.sh installs works on its own, and depends on this release only."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import helpers

PKG = helpers.VAULT / "ftask_vault"
SCRIPT = (PKG / "broker-setup.sh").read_text()


class SetupFilesTest(unittest.TestCase):
    def names(self, var):
        return re.search(rf'^{var}="([^"]+)"', SCRIPT, re.M).group(1).split()

    def test_the_copied_ftask_modules_are_the_present_ones(self):
        for m in ("osdep", "paths", "redact"):
            self.assertEqual((PKG / "broker_lib" / f"{m}.py").read_text(), (helpers.VAULT.parent / "ftask" / f"{m}.py").read_text(),
                             f"copy ftask/{m}.py to ftask_vault/broker_lib/ again")

    def test_one_version_everywhere(self):
        import re
        said = re.search(r'^version = "(.+)"', (PKG.parent / "pyproject.toml").read_text(), re.M).group(1)
        self.assertIn(f'__version__ = "{said}"', (PKG / "__init__.py").read_text())
        self.assertIn(f"## {said} - ", (PKG.parent / "CHANGELOG.md").read_text())

    def test_the_installed_files_are_enough_for_the_broker(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp)
            for folder, src, var in (("ftask_vault", PKG, "MODULES"), ("ftask", PKG / "broker_lib", "SHARED")):
                (lib / folder).mkdir()
                for m in self.names(var):
                    shutil.copy(src / f"{m}.py", lib / folder)
            code = f"import sys; sys.path.insert(0, {tmp!r}); from ftask_vault import broker, securepage, brokerclient; print(broker.__file__)"
            r = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
            self.assertEqual((r.returncode, r.stdout.startswith(tmp)), (0, True), r.stderr)

    def test_no_delete_can_reach_a_system_folder(self):
        for line in SCRIPT.splitlines():
            if "rm -rf" in line:
                self.assertNotRegex(line[line.index("rm -rf"):].split(";")[0], r'"\$(OPT|ETC|VAR|EXEC_VAR|NEW|SRC|ADMIN_RUN|BEFORE)["/.]')   # an empty name must stop the script: ${NAME:?}

    def test_nothing_in_use_is_changed_before_the_self_test_and_all_of_it_can_be_put_back(self):
        """The order in the script; what it does is proved by the rehearsal (vault/rehearsal)."""
        code = "\n".join(line for line in SCRIPT.splitlines() if not line.lstrip().startswith("#"))
        passed, armed = code.index("systemctl start --wait ftask-vault-selftest.service"), code.index("\n  ARMED=1\n")
        self.assertGreater(armed, passed)
        off = code.index("\n  ARMED=0\n", armed)
        self.assertGreater(off, code.index('brokerclient.call("ping"'))
        for change in ('mv -- "$NEW/bin" "$NEW/lib" "$OPT/"', '"$SRC/systemd/$u" > "$UNITS/$u"', 'mv -f "$CFG.new" "$CFG"', '> "$ETC/policy.json"'):
            self.assertEqual(code.count(change), 1, change)
            self.assertTrue(armed < code.index(change) < off, change)
        self.assertNotRegex(code[code.index('say "3.'):passed], r'root "\$OPT/|> "\$OPT/')   # new code only goes to $NEW

    def test_the_self_test_does_not_share_the_running_brokers_folder_in_memory(self):
        self.assertIn("s/^RuntimeDirectory=.*/RuntimeDirectory=ftask-vault-selftest-run/", SCRIPT)

    def restored(self, had_broker=1, had_policy=1, broken_copy=False, policy="yours", cp="", **more):
        """Runs the script's own restore and cleanup on scratch folders, as after a switch to a broker that does not answer."""
        t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, t)
        files = {**({"etc/policy.json": policy} if policy else {}), "etc/config.json": "new", "etc/config.json.uninstalled": "kept", "opt/bin/b": "new", "opt/lib/added": "new",
                 "units/u.service": "new", "var/store/a.json": "sealed", "n/x": "new"}
        if had_broker:
            files.update({"before/config.json": "old", "before/bin/b": "old", "before/lib/l": "old", "before/u.service": "old"})
        if had_policy:
            files["before/policy.json"] = "old"
        files.update({k.replace("__", "/"): v for k, v in more.items()})
        for f, text in files.items():
            (t / f).parent.mkdir(parents=True, exist_ok=True)
            (t / f).write_text(text)
        funcs = SCRIPT[SCRIPT.index("ARMED=0; HAD_BROKER=0;"):SCRIPT.index("trap cleanup EXIT")]
        head = f"T={t}; OPT=$T/opt; ETC=$T/etc; CFG=$ETC/config.json; UNITS=$T/units; NEW=$T/n; SRC=$T/src; ADMIN_RUN=$T/r; SELFTEST=$T/s; BEFORE=$T/before; DRY=0; OLD_PORT=700; UNIT_FILES=u.service\n"
        stubs = "systemctl() { :; }\n" + ("cp() { return 1; }\n" if broken_copy else cp)
        r = subprocess.run(["bash", "-c", head + stubs + funcs.replace("/run/ftask-vault", str(t / "run")) + f"ARMED=1; HAD_BROKER={had_broker}; HAD_POLICY={had_policy}; MADE_BEFORE=1; cleanup"],
                           capture_output=True, text=True)
        return {str(p.relative_to(t)): p.read_text() for p in t.rglob("*") if p.is_file()}, r.stderr

    def test_a_failed_update_puts_the_earlier_broker_back(self):
        want = {"etc/policy.json": "yours", "etc/config.json": "old", "etc/config.json.uninstalled": "kept", "opt/bin/b": "old", "opt/lib/l": "old",
                "units/u.service": "old", "var/store/a.json": "sealed"}
        files, err = self.restored()
        self.assertEqual(files, want, err)
        self.assertIn("http://127.0.0.1:700/", err)
        self.assertEqual(self.restored(policy="")[0]["etc/policy.json"], "old")   # only a list that is gone is put back
        self.assertEqual(self.restored(had_policy=0)[0]["etc/policy.json"], "yours")
        self.assertNotIn("etc/policy.json", self.restored(had_policy=0, policy='{"version": 1, "secrets": {}}\n')[0])

    def test_a_recovery_that_was_itself_cut_off_is_done_over(self):
        """A half copy it left behind must not end up around the next one."""
        half = {"opt/lib.restore/half": "x", "opt/bin.restore/half": "x", "units/u.service.restore": "x", "etc/config.json.restore": "x"}
        self.assertEqual(self.restored(**half)[0], self.restored()[0])

    def test_a_copy_that_came_out_different_is_not_called_restored(self):
        files, err = self.restored(cp='cp() { command cp "$@"; case "$*" in *lib.restore) echo x > "$OPT/lib.restore/extra";; esac; }\n')
        self.assertIn("are kept in", err)
        self.assertEqual(files["before/lib/l"], "old")

    def test_the_mark_goes_before_the_saved_copy(self):
        """A copy that is half deleted when the power goes must not look whole to the next run."""
        self.assertLess(SCRIPT.index('drop_before() { sync; rm -f -- "${BEFORE:?}/complete"; sync'), SCRIPT.index('rm -rf -- "${BEFORE:?}"; }'))
        code = SCRIPT[SCRIPT.index("restore() {"):]
        self.assertNotIn('rm -rf -- "${BEFORE', code)

    def test_the_kernels_keyrings_are_closed_to_the_service(self):
        """They outlive an account's last process: a command could leave something there for the next one."""
        self.assertIn("\nSystemCallFilter=~@keyring\n", (PKG / "systemd" / "ftask-vault.service").read_text())

    def test_a_restore_that_cannot_copy_keeps_the_saved_files(self):
        files, err = self.restored(broken_copy=True)
        self.assertEqual((files["before/bin/b"], files["before/config.json"]), ("old", "old"))
        self.assertIn("are kept in", err)

    def test_a_failed_first_install_leaves_no_broker_and_the_secrets_alone(self):
        files, err = self.restored(had_broker=0, had_policy=0)
        self.assertEqual(files, {"etc/policy.json": "yours", "etc/config.json.uninstalled": "kept", "var/store/a.json": "sealed"}, err)


if __name__ == "__main__":
    unittest.main()
