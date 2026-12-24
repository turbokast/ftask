"""ftask-vault create: a generated password is stored and never printed; existing names are refused."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import helpers
from ftask_vault import logins as lg
from test_logins_encrypt import FakeChip


class CreateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "logins"
        self.env = mock.patch.dict(os.environ, {"FTASK_VAULT_DIR": str(self.dir)})
        self.env.start()
        self.chip = FakeChip()
        self.patches = [mock.patch.object(lg, "_seal_new_key", self.chip.seal), mock.patch.object(lg, "_unseal", self.chip.unseal)]
        for p in self.patches:
            p.start()
        lg._key_cache.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        lg._key_cache.clear()
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = lg.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_generated_password_has_every_class(self):
        for _ in range(50):
            pw = lg.generate_password()
            self.assertEqual(len(pw), 24)
            self.assertTrue(any(c.islower() for c in pw) and any(c.isupper() for c in pw) and any(c.isdigit() for c in pw))
            self.assertTrue(any(not c.isalnum() for c in pw))

    @helpers.linux_only
    def test_create_stores_and_never_prints(self):
        rc, out, err = self.run_cli("create", "reports", "--url", "https://console.example.com/sign-in", "--username", "a@example.com")
        self.assertEqual(rc, 0, err)
        rec = json.loads((self.dir / "reports.json").read_text())
        password = lg._load_full("reports")["password"]
        self.assertEqual(len(password), 24)
        self.assertNotIn(password, out + err + json.dumps(rec))
        self.assertIn("created by an agent", rec["note"])
        self.assertEqual(oct((self.dir / "reports.json").stat().st_mode & 0o777), "0o600")

    def test_the_first_login_makes_the_chips_key_and_seals_what_was_there(self):
        lg.save("old", url="https://example.org/login", username="u", password="was-plain-0451")
        self.assertEqual(self.run_cli("create", "new", "--url", "https://example.com/join", "--username", "a")[0], 0)
        self.assertTrue(lg.encrypted_store())
        self.assertNotIn("was-plain-0451", (self.dir / "old.json").read_text())
        self.assertEqual(lg._load_full("old")["password"], "was-plain-0451")

    @helpers.linux_only
    def test_without_a_chip_nothing_is_saved(self):
        for argv, tty in ((("create", "new", "--url", "https://example.com/join", "--username", "a"), False), (("add", "new"), True)):
            with mock.patch.object(lg, "_seal_new_key", side_effect=lg.NoKey("no chip here")), \
                    mock.patch("sys.stdin", mock.Mock(isatty=lambda: tty)), mock.patch("builtins.input", side_effect=AssertionError("asked too early")):
                rc, out, err = self.run_cli(*argv)
            self.assertEqual(rc, 1)
            self.assertIn("no chip here", err)
            self.assertEqual(list(self.dir.glob("*.json")), [])

    def test_create_refuses_existing_name(self):
        lg.save("pcs", url="https://example.org/login", username="u", password="human-secret")
        rc, out, err = self.run_cli("create", "pcs", "--url", "https://evil.example/", "--username", "x")
        self.assertEqual(rc, 1)
        rec = lg._load_full("pcs")
        self.assertEqual(rec["password"], "human-secret")
        self.assertEqual(rec["url"], "https://example.org/login")


if __name__ == "__main__":
    unittest.main()
