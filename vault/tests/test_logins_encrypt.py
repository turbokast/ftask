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
        for n in lg.KEY_FILES:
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
        self.assertTrue(all((lost / f).exists() for f in lg.KEY_FILES))
        self.assertTrue((lost / self.vault.FOLDER / "ops@some-key.json").exists())
        self.assertEqual(self.vault.list_meta(), [])
        if os.name != "nt":  # test_windows.py reads the access list instead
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
        self.assertTrue(all((self.dir / f).exists() for f in lg.KEY_FILES))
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


class CutOffTest(ChipCase):
    """new-key killed at any point: the next run finishes it, and nothing saved in between is lost."""

    def ready(self):
        from ftask_vault import vault
        lg.encrypt_store()
        lg.save("pph", url="https://example.org/", username="u", password=SECRET)
        vault.save("ops/one", "value-number-one")
        vault.save("ops/two", "value-number-two")
        lg._key_cache.clear()
        self.chip.key = None
        return vault

    def test_every_point(self):
        for stop in range(1, 12):
            with self.subTest(stop=stop):
                self.tearDown()
                self.setUp()
                vault = self.ready()
                left = [stop]

                def dying(real):
                    def f(*a, **k):
                        left[0] -= 1
                        if left[0] == 0:
                            raise KeyboardInterrupt
                        return real(*a, **k)
                    return f
                with mock.patch.object(lg, "_chip_answers", lambda: None):
                    try:
                        with mock.patch.object(os, "rename", dying(os.rename)), mock.patch.object(lg, "_write_stale", dying(lg._write_stale)), \
                                mock.patch.object(lg, "_seal_new_key", dying(self.chip.seal)), mock.patch.object(os, "rmdir", side_effect=OSError):
                            lg.new_key()
                    except KeyboardInterrupt:
                        lg._key_cache.clear()
                        if self.chip.key is not None and lg.encrypted_store(self.dir):
                            vault.save("ops/later", "saved-in-between")
                        r = lg.new_key()
                        self.assertNotIn("unfinished", r)
                    lg._key_cache.clear()
                    data = lg._stale(self.dir)
                    self.assertEqual((data["logins"], [x["name"] for x in data["secrets"]]), (["pph"], ["ops/one", "ops/two"]))
                    lost = self.dir / data["lost_folder"]
                    self.assertTrue(all((lost / f).exists() for f in lg.KEY_FILES))
                    self.assertEqual(sorted(os.listdir(lost / "values")), ["ops@one.json", "ops@two.json"])
                    for m in vault.list_meta():
                        self.assertEqual((m["name"], vault._load_value(m["name"])), ("ops/later", "saved-in-between"))
                    with self.assertRaisesRegex(lg.LoginError, "still opens"):
                        lg.new_key()


class HalfKeyTest(ChipCase):
    @helpers.linux_only
    def test_half_of_a_new_key_never_replaces_the_kept_old_one(self):
        lg.encrypt_store()
        lg.save("pph", url="https://example.org/", username="u", password=SECRET)
        for f in lg.KEY_FILES:
            (self.dir / f).write_bytes(b"old " + f.encode())
        lg._key_cache.clear()
        self.chip.key = None

        def half(d):
            (d / lg.KEY_PRIV).write_bytes(b"half")
            os.chmod(d / lg.KEY_PRIV, 0o600)
            os._exit(9)
        pid = os.fork()
        if not pid:
            with mock.patch.object(lg, "_chip_answers", lambda: None), mock.patch.object(lg, "_seal_new_key", half):
                lg.new_key()
            os._exit(1)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 9)
        with mock.patch.object(lg, "_chip_answers", lambda: None):
            r = lg.new_key()
        kept = {f.name: f.read_bytes() for f in (self.dir / r["lost_folder"]).iterdir() if f.is_file()}
        self.assertEqual(kept, {lg.KEY_PUB: b"old " + lg.KEY_PUB.encode(), lg.KEY_PRIV: b"old " + lg.KEY_PRIV.encode(), lg.KEY_PRIV + ".2": b"half"})
        self.assertEqual(r["logins"], ["pph"])

    def test_a_secret_cannot_be_saved_across_a_change_of_key(self):
        from ftask_vault import vault
        lg.encrypt_store()
        vault.save("ops/one", "value-number-one")
        lg._key_cache.clear()
        self.chip.key, real, seen = None, self.chip.seal, []

        def sealing(d):
            fd = os.open(self.dir / "values" / ".lock", os.O_RDWR)
            from ftask_vault import osdep
            seen.append(osdep.try_lock(fd))
            os.close(fd)
            return real(d)
        with mock.patch.object(lg, "_chip_answers", lambda: None), mock.patch.object(lg, "_seal_new_key", sealing):
            lg.new_key()
        self.assertEqual(seen, [False])

    def test_a_second_thread_gives_up_in_time(self):
        import threading
        lg.encrypt_store()
        out = []

        def other():
            try:
                with lg._locked(self.dir):
                    out.append("in")
            except lg.Busy:
                out.append("busy")
        with mock.patch.object(lg, "LOCK_WAIT", 0.1), lg._locked(self.dir):
            t = threading.Thread(target=other)
            t.start()
            t.join(5)
        self.assertEqual(out, ["busy"])


class FolderRaceTest(ChipCase):
    def test_another_process_makes_the_folder_first(self):
        from ftask_vault import osdep
        real = osdep.make_private_dir

        def beaten(p):
            real(p)
            raise FileExistsError
        with mock.patch.object(osdep, "make_private_dir", beaten):
            lg.encrypt_store()
        self.assertTrue(lg.encrypted_store(self.dir))


class KeyChangedTest(ChipCase):
    def test_a_write_that_began_under_the_old_key_is_refused(self):
        from ftask_vault import vault
        lg.encrypt_store()
        vault.save("ops/one", "value-number-one")
        real = vault._seal

        def slow(*a, **k):
            for f in lg.KEY_FILES:
                os.unlink(self.dir / f)
            self.chip.seal(self.dir)  # another process made a new key meanwhile
            return real(*a, **k)
        with mock.patch.object(vault, "_seal", slow), self.assertRaisesRegex(vault.Busy, "new key"):
            vault.save("ops/one", "value-number-two", replace=True)

    def test_a_cached_key_is_read_again_when_the_key_file_changed(self):
        lg.encrypt_store()
        first = lg._master_key(self.dir)
        for f in lg.KEY_FILES:
            os.unlink(self.dir / f)
        lg._key_cache[str(self.dir)] = first
        self.chip.key = os.urandom(32)
        for f in lg.KEY_FILES:
            (self.dir / f).write_bytes(b"another blob")
            os.chmod(self.dir / f, 0o600)
        self.assertEqual(lg._master_key(self.dir), self.chip.key)

    def test_a_replace_that_cannot_keep_the_old_value_changes_nothing(self):
        from ftask_vault import osdep, vault
        lg.encrypt_store()
        vault.save("ops/one", "value-number-one")
        with mock.patch.object(osdep, "link", side_effect=PermissionError(13, "in use")), self.assertRaisesRegex(lg.LoginError, "nothing was changed"):
            vault.save("ops/one", "value-number-two", replace=True)
        self.assertEqual(vault._load_value("ops/one"), "value-number-one")

    def test_after_ctrl_c_what_the_command_left_running_is_ended_too(self):
        from ftask_vault import osdep, vault
        for waits in (mock.Mock(return_value=0), mock.Mock(side_effect=[KeyboardInterrupt, 1])):
            proc, job = mock.Mock(wait=waits), mock.Mock()
            with mock.patch.object(osdep, "WINDOWS", True):
                vault._interrupted(proc, job)
            job.kill.assert_called()


if __name__ == "__main__":
    unittest.main()
