"""The key sealed with the human's passphrase as its authorisation (ftask_vault/tpmauth.py), against a stand-in for the tpm2 tools
that behaves like the chip: an object sealed with an authorisation opens only with that authorisation, and the authorisation is never on a command line."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from ftask_vault import logins as lg
from ftask_vault import tpmauth


class FakeChip:
    def __init__(self):
        self.objects = {}
        self.argvs = []
        self.n = 0

    def __call__(self, args, stdin=None):
        self.argvs.append(list(args))
        tool = args[0]
        opt = lambda flag: args[args.index(flag) + 1]
        auth = lambda: Path(opt("-p")[5:]).read_bytes() if "-p" in args else b""
        if tool == "tpm2_getcap":
            return b""  # says nothing about its counters
        if tool == "tpm2_createprimary":
            Path(opt("-c")).write_bytes(b"primary")
            return b""
        if tool == "tpm2_create":
            self.n += 1
            ident = f"obj{self.n}".encode()
            self.objects[ident] = (stdin, auth())
            Path(opt("-u")).write_bytes(ident)
            Path(opt("-r")).write_bytes(b"priv" + ident)
            return b""
        if tool == "tpm2_load":
            Path(opt("-c")).write_bytes(Path(opt("-u")).read_bytes())
            return b""
        if tool == "tpm2_unseal":
            key, want = self.objects[Path(opt("-c")).read_bytes()]
            if auth() != want:
                raise lg.NoKey("the security chip refused (tpm2_unseal exit 1)")
            return key
        raise AssertionError(tool)


class TpmAuthTest(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.addCleanup(self._t.cleanup)
        self.d = Path(self._t.name) / "store"
        self.d.mkdir(mode=0o700)
        self.chip = FakeChip()
        p = mock.patch.object(lg, "_tpm", self.chip)
        p.start()
        self.addCleanup(p.stop)
        self.auth = tpmauth.derive_auth("a long passphrase to test with", b"s" * 16)

    def test_the_key_opens_with_the_authorisation_and_not_without_or_with_another(self):
        key = tpmauth.seal_new_key(self.d, self.auth)
        self.assertEqual(len(key), 32)
        self.assertEqual(tpmauth.unseal(self.d, self.auth), key)
        with self.assertRaises(lg.NoKey):
            tpmauth.unseal(self.d, tpmauth.derive_auth("another passphrase entirely", b"s" * 16))
        with self.assertRaises(lg.NoKey):
            tpmauth.unseal(self.d, b"")

    def test_the_authorisation_never_appears_on_a_command_line(self):
        tpmauth.seal_new_key(self.d, self.auth)
        tpmauth.unseal(self.d, self.auth)
        for argv in self.chip.argvs:
            for a in argv:
                self.assertNotIn(self.auth, a.encode(errors="ignore"))
                self.assertNotIn(self.auth.hex(), a)
        self.assertTrue(any(a.startswith("file:") for argv in self.chip.argvs for a in argv))

    def test_the_blobs_are_private_files_and_no_leftovers_remain(self):
        tpmauth.seal_new_key(self.d, self.auth)
        self.assertEqual(sorted(os.listdir(self.d)), [lg.KEY_PRIV, lg.KEY_PUB])
        self.assertEqual(oct(os.stat(self.d / lg.KEY_PUB).st_mode & 0o777), "0o600")

    def test_a_failed_proof_unseal_removes_the_new_blobs(self):
        real = self.chip.__call__

        def broken(args, stdin=None):
            if args[0] == "tpm2_unseal":
                return b"x" * 32
            return real(args, stdin)
        with mock.patch.object(lg, "_tpm", broken):
            with self.assertRaises(lg.NoKey):
                tpmauth.seal_new_key(self.d, self.auth)
        self.assertEqual(os.listdir(self.d), [])

    def test_the_check_and_the_chip_authorisation_use_different_salts(self):
        a = tpmauth.derive_auth("same passphrase 12345", b"1" * 16)
        b = tpmauth.derive_auth("same passphrase 12345", b"2" * 16)
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 32)

    def test_the_setup_selftest_passes_on_a_chip_that_enforces_the_authorisation_and_fails_on_one_that_does_not(self):
        from ftask_vault import broker as bk
        cfg = bk.Config({"state_dir": str(self.d.parent / "state")})
        (self.d.parent / "state").mkdir(mode=0o700)
        self.assertEqual(bk._tpm_selftest(cfg), 0)
        self.assertEqual(os.listdir(cfg.state), [])
        real = self.chip.__call__

        def lax(args, stdin=None):
            if args[0] == "tpm2_unseal":
                return self.chip.objects[Path(args[args.index("-c") + 1]).read_bytes()][0]
            return real(args, stdin)
        with mock.patch.object(lg, "_tpm", lax):
            with self.assertRaises(bk.BrokerError):
                bk._tpm_selftest(cfg)
        self.assertEqual(os.listdir(cfg.state), [])


class TriesLeftTest(unittest.TestCase):
    """A real chip locks after 3 wrong tries, for every saved login. The self-test must know how many are left."""

    def left(self, text):
        with mock.patch.object(lg, "_tpm", return_value=text.encode()):
            return tpmauth.tries_left()

    def test_reads_the_chips_counters(self):
        t = "  inLockout:                 %d\nTPM2_PT_LOCKOUT_COUNTER: 0x%x\nTPM2_PT_MAX_AUTH_FAIL: 0x3\n"
        self.assertEqual([self.left(t % (0, n)) for n in (0, 1, 2, 3, 9)], [3, 2, 1, 0, 0])
        self.assertEqual(self.left(t % (1, 0)), 0)
        self.assertIsNone(self.left("something else"))
        with mock.patch.object(lg, "_tpm", side_effect=lg.NoKey("no chip")):
            self.assertIsNone(tpmauth.tries_left())

    def test_the_self_test_stops_before_it_could_lock_the_chip(self):
        from ftask_vault import broker as bk
        with mock.patch.object(tpmauth, "tries_left", return_value=1), mock.patch.object(tpmauth, "seal_new_key") as seal:
            with self.assertRaises(bk.BrokerError) as cm:
                bk._tpm_selftest(mock.Mock())
        self.assertIn("wait an hour", str(cm.exception))
        seal.assert_not_called()


if __name__ == "__main__":
    unittest.main()
