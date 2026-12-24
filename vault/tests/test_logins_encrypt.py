"""Encryption at rest for the logins store. The TPM is replaced by a fake that keeps the key in memory, so these tests
prove the file format, the migration and the tamper checks; the real chip commands are exercised on the machine itself."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from ftask_vault import logins as lg

SECRET = "pw-MARKER-5f1e!"
TOTP = "JBSWY3DPEHPK3PXP"


class FakeChip:
    """Stands in for _seal_new_key/_unseal: the 'sealed' blobs on disk are just markers."""

    def __init__(self):
        self.key = None

    def seal(self, d):
        self.key = os.urandom(32)
        for n in (lg.KEY_PUB, lg.KEY_PRIV):
            fd = os.open(d / n, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, b"blob")
            os.close(fd)
        lg._key_cache[str(d)] = self.key
        return self.key

    def unseal(self, d, *a):
        if self.key is None:
            raise lg.NoKey("no chip")
        return self.key


class ChipCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "logins"
        self.chip = FakeChip()
        self.patches = [mock.patch.dict(os.environ, {"FTASK_VAULT_DIR": str(self.dir)}),
                        mock.patch.object(lg, "_seal_new_key", self.chip.seal),
                        mock.patch.object(lg, "_unseal", self.chip.unseal)]
        for p in self.patches:
            p.start()
        lg._key_cache.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        lg._key_cache.clear()
        self.tmp.cleanup()

    def raw(self, name):
        return (self.dir / f"{name}.json").read_text()


class EncryptTest(ChipCase):
    def test_migration_keeps_secrets_and_hides_them_on_disk(self):
        lg.save("pcs", url="https://example.org/login", username="u@example.org", password=SECRET, totp_key=TOTP, note="n")
        self.assertIn(SECRET, self.raw("pcs"))
        r = lg.encrypt_store()
        self.assertEqual((r["key_created"], r["encrypted"], r["problems"]), (True, ["pcs"], []))
        raw = self.raw("pcs")
        self.assertNotIn(SECRET, raw)
        self.assertNotIn(TOTP, raw)
        self.assertEqual(json.loads(raw)["v"], 2)
        full = lg._load_full("pcs")
        self.assertEqual((full["password"], full["totp"], full["url"]), (SECRET, TOTP, "https://example.org/login"))
        self.assertEqual(lg.encrypt_store()["already"], ["pcs"])

    def test_listing_needs_no_key(self):
        lg.save("pcs", url="https://example.org/login", username="u", password=SECRET)
        lg.encrypt_store()
        lg._key_cache.clear()
        self.chip.key = None  # chip unavailable
        m = lg.list_meta()[0]
        self.assertEqual((m["name"], m["host"], m["password_stored"], m["totp_stored"], m["encrypted"]),
                         ("pcs", "example.org", True, False, True))
        with self.assertRaises(lg.NoKey):
            lg._load_full("pcs")

    def test_new_saves_are_sealed_and_replace_works(self):
        lg.encrypt_store()
        lg.save("a", url="https://a.example/", username="u", password=SECRET)
        self.assertNotIn(SECRET, self.raw("a"))
        lg.save("a", username="u2", replace=True)  # blank password keeps the stored one
        self.assertEqual(lg._load_full("a")["password"], SECRET)
        self.assertEqual(lg._load_full("a")["username"], "u2")

    def test_editing_the_address_in_the_file_breaks_the_seal(self):
        lg.encrypt_store()
        lg.save("a", url="https://a.example/", username="u", password=SECRET)
        p = self.dir / "a.json"
        for field, value in (("url", "https://evil.example/"), ("hosts", ["evil.example"]), ("username", "x")):
            rec = json.loads(p.read_text())
            keep = rec[field]
            rec[field] = value
            p.write_text(json.dumps(rec))
            with self.assertRaises(lg.LoginError):
                lg._load_full("a")
            rec[field] = keep
            p.write_text(json.dumps(rec))
        self.assertEqual(lg._load_full("a")["password"], SECRET)

    def test_record_cannot_be_moved_to_another_name(self):
        lg.encrypt_store()
        lg.save("a", url="https://a.example/", username="u", password=SECRET)
        (self.dir / "b.json").write_text(self.raw("a"))
        os.chmod(self.dir / "b.json", 0o600)
        with self.assertRaises(lg.LoginError):
            lg._load_full("b")

    def test_plain_file_is_refused_once_the_store_is_encrypted(self):
        lg.encrypt_store()
        p = self.dir / "x.json"
        p.write_text(json.dumps({"url": "https://x.example/", "username": "u", "password": "p", "totp": "", "note": "", "saved": "", "hosts": []}))
        os.chmod(p, 0o600)
        with self.assertRaises(lg.LoginError):
            lg._load_full("x")

    def test_wrong_key_cannot_open(self):
        lg.encrypt_store()
        lg.save("a", url="https://a.example/", username="u", password=SECRET)
        lg._key_cache.clear()
        self.chip.key = os.urandom(32)
        with self.assertRaises(lg.LoginError):
            lg._load_full("a")

    def test_two_saves_of_the_same_secret_differ_on_disk(self):
        lg.encrypt_store()
        lg.save("a", url="https://a.example/", username="u", password=SECRET)
        one = json.loads(self.raw("a"))["enc"]["ct"]
        lg.save("a", password=SECRET, replace=True)
        self.assertNotEqual(one, json.loads(self.raw("a"))["enc"]["ct"])

    def test_cli_never_prints_the_secret(self):
        lg.save("pcs", url="https://example.org/login", username="u", password=SECRET)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(lg.main(["encrypt-store"]), 0)
            self.assertEqual(lg.main(["list"]), 0)
            self.assertEqual(lg.main(["show", "pcs"]), 0)
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())
        self.assertIn("encrypted", out.getvalue())


class NewKeyTest(unittest.TestCase):
    """`ftask-vault new-key`: the chip that sealed the key is gone (a new processor)."""

    tearDown = EncryptTest.tearDown

    def setUp(self):
        EncryptTest.setUp(self)
        p = mock.patch.object(lg, "_chip_answers", lambda: None)
        p.start()
        self.patches.append(p)
        lg.save("shop", url="https://www.example.com/site/login", username="me@example.com", password=SECRET, totp_key=TOTP)
        lg.encrypt_store()
        lg.save("made", url="https://www.example.org/login", username="me@example.com", password=SECRET,
                note=lg.AGENT_MADE + "2026-11-27 with a generated password.")
        from ftask_vault import vault
        self.vault = vault
        vault.save("ops/some-key", "value-MARKER-77", note="a key")

    def lose_the_chip(self):
        self.chip.key = None
        lg._key_cache.clear()

    def test_refuses_while_the_key_still_opens(self):
        with self.assertRaises(lg.LoginError) as cm:
            lg.new_key()
        self.assertIn("still opens", str(cm.exception))
        self.assertEqual(lg._load_full("shop")["password"], SECRET)
        self.assertFalse((self.dir / lg.STALE_FILE).exists())

    def test_new_key_keeps_the_list_and_moves_the_rest_aside(self):
        self.lose_the_chip()
        with self.assertRaises(lg.NoKey):
            lg._load_full("shop")
        r = lg.new_key()
        self.assertEqual(r["logins"], ["made", "shop"])
        self.assertEqual([x["name"] for x in r["secrets"]], ["ops/some-key"])
        lost = self.dir / r["lost_folder"]
        self.assertTrue((lost / lg.KEY_PUB).exists() and (lost / lg.KEY_PRIV).exists())
        self.assertTrue((lost / self.vault.FOLDER / "ops@some-key.json").exists())
        self.assertEqual(self.vault.list_meta(), [])
        self.assertEqual(os.stat(lost).st_mode & 0o777, 0o700)
        rows = {m["name"]: m for m in lg.list_meta()}
        self.assertTrue(rows["shop"]["needs_saving_again"] and rows["shop"]["had_totp"])
        self.assertFalse(rows["shop"]["password_stored"] or rows["shop"]["totp_stored"])
        self.assertEqual(rows["shop"]["username"], "me@example.com")
        with self.assertRaises(lg.LoginError) as cm:
            lg._load_full("shop")
        self.assertIn("saves it again", str(cm.exception))
        self.assertNotIsInstance(cm.exception, lg.NoKey)

    def test_saving_again_clears_the_mark_and_secrets_can_be_set_again(self):
        self.lose_the_chip()
        lg.new_key()
        with self.assertRaises(lg.Invalid):  # nothing of the old record is kept: a blank password is refused
            lg.save("shop", url="https://www.example.com/site/login", username="me@example.com", replace=True)
        m = lg.save("shop", url="https://www.example.com/site/login", username="me@example.com", password="new-pw-1", replace=True)
        self.assertNotIn("needs_saving_again", m)
        self.assertEqual(lg._load_full("shop")["password"], "new-pw-1")
        self.assertEqual(lg._load_full("shop")["totp"], "")
        self.assertFalse(lg.needs_saving_again("shop"))
        self.assertTrue(lg.needs_saving_again("made"))
        self.vault.save("ops/some-key", "value-2")
        self.assertEqual(self.vault._load_value("ops/some-key"), "value-2")

    def test_create_renews_only_an_agent_made_login_that_needs_saving_again(self):
        ns = lambda name: mock.Mock(name=name, url="https://www.example.org/login", username="me@example.com", note="", hosts="", length=24)
        a = ns("made"); a.name = "made"
        with self.assertRaises(lg.Exists):
            with redirect_stdout(io.StringIO()):
                lg.cmd_create(a)
        self.lose_the_chip()
        lg.new_key()
        b = ns("shop"); b.name = "shop"
        with self.assertRaises(lg.Exists):  # the human typed that one
            lg.cmd_create(b)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            lg.cmd_create(a)
        self.assertNotIn(lg._load_full("made")["password"], out.getvalue())
        self.assertNotEqual(lg._load_full("made")["password"], SECRET)
        self.assertFalse(lg.needs_saving_again("made"))

    def test_a_save_by_a_process_that_does_not_know_the_list_heals_itself(self):
        """The board kept running the old code for a while: it saved under the new key but left the name on the list."""
        self.lose_the_chip()
        lg.new_key()
        with mock.patch.object(lg, "_saved_again", lambda d, name: None):
            lg.save("shop", url="https://www.example.com/site/login", username="me@example.com", password="new-pw-2", replace=True)
        self.assertIn("shop", lg._stale(self.dir)["logins"])
        rows = {m["name"]: m for m in lg.list_meta()}
        self.assertNotIn("needs_saving_again", rows["shop"])
        self.assertTrue(rows["shop"]["password_stored"])
        self.assertTrue(rows["made"]["needs_saving_again"])
        self.assertNotIn("shop", lg._stale(self.dir)["logins"])
        self.assertEqual(lg._load_full("shop")["password"], "new-pw-2")

    def test_a_failed_seal_puts_the_old_key_back(self):
        self.lose_the_chip()
        def boom(d):
            raise lg.NoKey("the chip said no")
        with mock.patch.object(lg, "_seal_new_key", boom):
            with self.assertRaises(lg.NoKey):
                lg.new_key()
        self.assertTrue((self.dir / lg.KEY_PUB).exists() and (self.dir / lg.KEY_PRIV).exists())
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(lg.LOST_PREFIX)], [])
        self.assertFalse((self.dir / lg.STALE_FILE).exists())

    def test_list_names_what_is_left(self):
        self.lose_the_chip()
        lg.new_key()
        out = io.StringIO()
        with redirect_stdout(out):
            lg.main(["list"])
        self.assertIn("NEEDS SAVING AGAIN (had 2fa)", out.getvalue())
        self.assertIn("ops/some-key", out.getvalue())
        self.assertNotIn(SECRET, out.getvalue())


class BoardNeverAsksTheChipTest(ChipCase):
    def test_a_login_that_needs_saving_again_is_listed_without_the_key(self):
        from ftask_vault import boardpage
        lg.encrypt_store()
        lg.save("shop", url="https://example.com/login", username="u", password=SECRET)
        lg._write_stale(self.dir, {"since": "2026-01-01", "logins": ["shop"], "secrets": []})
        lg._key_cache.clear()
        with mock.patch.object(lg, "_unseal", side_effect=AssertionError("the board asked the chip")), \
                mock.patch.dict(os.environ, {"FTASK_VAULT_SOCKET": "off"}):
            page = boardpage.board_page("", {})[1]
        self.assertIn("needs saving again", page)
        self.assertEqual(lg._key_cache, {})


if __name__ == "__main__":
    unittest.main()
