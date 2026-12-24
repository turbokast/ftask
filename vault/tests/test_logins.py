"""The logins store (ftask_vault/logins.py): validation, permissions, atomic writes, host matching, TOTP, CLI.
Every test uses a temporary store through FTASK_VAULT_DIR; nothing here touches the real one."""
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from helpers import ROOT
import helpers
from ftask_vault import logins as lg

PW = "Pw-Marker-9f3a!x"
TOTP_KEY = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # RFC 6238 test secret ("12345678901234567890")


class StoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name) / "logins"
        self.dir.mkdir(mode=0o700)
        saved = os.environ.get(lg.ENV_DIR)
        os.environ[lg.ENV_DIR] = str(self.dir)
        self.addCleanup(lambda: os.environ.pop(lg.ENV_DIR, None) if saved is None else os.environ.__setitem__(lg.ENV_DIR, saved))

    def save(self, name="pcs", **kw):
        args = dict(url="https://www.example.gov.uk/login", username="bob@example.com", password=PW)
        args.update(kw)
        return lg.save(name, **args)


class NameAndUrlTests(StoreCase):
    def test_names(self):
        for ok in ("pcs", "a", "a.b-c_d", "x" * 61, "0day"):
            self.assertEqual(lg.validate_name(ok), ok)
        for bad in ("", "Pcs", "-a", ".a", "a b", "a/b", "../x", "x" * 62, "a\n", None, 5, "é"):
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                lg.validate_name(bad)

    def test_url_accepted_and_normalised(self):
        self.assertEqual(lg.normalize_url("https://www.example.com/login?x=1#frag"), "https://www.example.com/login?x=1")
        self.assertEqual(lg.normalize_url("example.com"), "https://example.com/")
        self.assertEqual(lg.normalize_url("HTTPS://Example.COM:8443/a"), "https://example.com:8443/a")
        self.assertEqual(lg.normalize_url("http://localhost:8080/login"), "http://localhost:8080/login")
        self.assertEqual(lg.normalize_url("http://127.0.0.1:5000/"), "http://127.0.0.1:5000/")

    def test_cut_off_address_is_refused(self):
        with self.assertRaises(lg.Invalid) as cm:
            lg.normalize_url("https://www.exampleportal")
        self.assertIn("cut off", str(cm.exception))
        with self.assertRaises(lg.Invalid):
            lg.normalize_url("www.exampleportal")

    def test_other_bad_urls(self):
        for bad in ("", "   ", "http://example.com/", "ftp://example.com/", "javascript:alert(1)", "https://user:pw@example.com/",
                    "https://exa mple.com", "https://example.com:99999/", "https://1.2.3.4/", "https://[2001:db8::1]/",
                    "https://-bad.example.com/", "https://" + "a" * 70 + ".com/", "x" * 2100,
                    "https://example.com/\x00", None, 5):
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                lg.normalize_url(bad)

    def test_url_errors_never_echo_the_value(self):
        with self.assertRaises(lg.Invalid) as cm:
            lg.normalize_url("https://user:" + PW + "@example.com/")
        self.assertNotIn(PW, str(cm.exception))

    def test_hosts(self):
        self.assertEqual(lg.normalize_hosts("Login.Example.com, sso.example.net sso.example.net"), ["login.example.com", "sso.example.net"])
        self.assertEqual(lg.normalize_hosts(["https://a.example.org/x"]), ["a.example.org"])
        self.assertEqual(lg.normalize_hosts(None), [])
        for bad in ("nodot", "1.2.3.4", ["x" * 70 + ".com"], [5]):
            with self.assertRaises(lg.Invalid):
                lg.normalize_hosts(bad)
        with self.assertRaises(lg.Invalid):
            lg.normalize_hosts([f"h{i}.example.com" for i in range(11)])

    def test_totp_key_forms(self):
        self.assertEqual(lg.normalize_totp("gezd gnbv-gy3t qojq gezd gnbv gy3t qojq"), TOTP_KEY)
        uri = "otpauth://totp/Site:bob?secret=" + TOTP_KEY + "&issuer=Site"
        self.assertEqual(lg.normalize_totp(uri), TOTP_KEY)
        for bad in ("", "short", "1" * 20, "otpauth://totp/x?secret=" + TOTP_KEY + "&digits=8", "otpauth://totp/x?secret=" + TOTP_KEY + "&algorithm=SHA256", 5):
            with self.assertRaises(lg.Invalid):
                lg.normalize_totp(bad)


class HostMatchingTests(unittest.TestCase):
    def test_same_site(self):
        self.assertTrue(lg.same_site("example.com", "example.com"))
        self.assertTrue(lg.same_site("www.example.com", "example.com"))
        self.assertTrue(lg.same_site("login.example.com", "example.com"))
        self.assertTrue(lg.same_site("a.b.example.com", "example.com"))
        self.assertTrue(lg.same_site("EXAMPLE.com.", "example.com"))
        self.assertFalse(lg.same_site("evil-example.com", "example.com"))
        self.assertFalse(lg.same_site("example.com.evil.net", "example.com"))
        self.assertFalse(lg.same_site("notexample.com", "example.com"))
        self.assertFalse(lg.same_site("", "example.com"))
        self.assertFalse(lg.same_site("example.com", ""))
        self.assertTrue(lg.same_site("127.0.0.1", "127.0.0.1"))
        self.assertFalse(lg.same_site("1.127.0.0.1", "127.0.0.1"))

    def test_extra_hosts_are_exact(self):
        self.assertTrue(lg.same_site("sso.other.net", "example.com", ["sso.other.net"]))
        self.assertFalse(lg.same_site("x.sso.other.net", "example.com", ["sso.other.net"]))
        self.assertFalse(lg.same_site("other.net", "example.com", ["sso.other.net"]))

    def test_host_of_strips_www(self):
        self.assertEqual(lg.host_of("https://www.Example.com/x"), "example.com")
        self.assertEqual(lg.host_of("example.com/x"), "example.com")

    def test_page_ok_needs_https_except_loopback(self):
        self.assertTrue(lg.page_ok("https://www.example.com/login", "https://example.com/"))
        self.assertFalse(lg.page_ok("http://www.example.com/login", "https://example.com/"))
        self.assertFalse(lg.page_ok("https://evil-example.com/", "https://example.com/"))
        self.assertFalse(lg.page_ok("file:///etc/passwd", "https://example.com/"))
        self.assertFalse(lg.page_ok("about:blank", "https://example.com/"))
        self.assertTrue(lg.page_ok("http://127.0.0.1:5000/x", "http://127.0.0.1:5000/login"))
        self.assertTrue(lg.page_ok("https://id.other.net/", "https://example.com/", ["id.other.net"]))


class TotpVectors(unittest.TestCase):
    """RFC 6238 appendix B, HMAC-SHA1 (8-digit values there; ours are the last 6 digits of the same number)."""

    def test_rfc6238_sha1(self):
        for t, eight in ((59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
                         (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")):
            self.assertEqual(lg.totp(TOTP_KEY, now=t), eight[-6:], t)

    def test_padding_case_and_spaces_are_tolerated(self):
        self.assertEqual(lg.totp("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", now=59), "287082")


class StoreTests(StoreCase):
    @helpers.linux_only
    def test_save_returns_metadata_only_and_file_is_private(self):
        m = self.save(totp_key=TOTP_KEY, note="view only")
        self.assertEqual(set(m), {"name", "url", "host", "username", "password_stored", "totp_stored", "note", "hosts", "saved", "encrypted"})
        self.assertNotIn(PW, json.dumps(m))
        self.assertNotIn(TOTP_KEY, json.dumps(m))
        self.assertTrue(m["password_stored"] and m["totp_stored"])
        self.assertEqual(m["host"], "example.gov.uk")
        p = self.dir / "pcs.json"
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        self.assertEqual(json.loads(p.read_text())["password"], PW)

    def test_list_and_get_meta_have_no_secrets(self):
        self.save(totp_key=TOTP_KEY)
        self.save("other", url="https://b.example.org/")
        blob = json.dumps(lg.list_meta()) + json.dumps(lg.get_meta("pcs"))
        self.assertNotIn(PW, blob)
        self.assertNotIn(TOTP_KEY, blob)
        self.assertEqual([m["name"] for m in lg.list_meta()], ["other", "pcs"])

    @helpers.linux_only
    def test_creating_the_store_makes_a_private_directory(self):
        d = Path(self._tmp.name) / "fresh" / "deeper" / "logins"
        os.environ[lg.ENV_DIR] = str(d)
        self.save()
        for p in (d, d.parent, d.parent.parent):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o700, p)

    def test_existing_login_needs_replace(self):
        self.save()
        with self.assertRaises(lg.Exists):
            self.save(password="other")
        self.assertEqual(json.loads((self.dir / "pcs.json").read_text())["password"], PW)

    def test_replace_keeps_blank_fields_and_can_clear_totp(self):
        self.save(totp_key=TOTP_KEY, note="n")
        m = lg.save("pcs", replace=True, username="new@example.com")
        rec = json.loads((self.dir / "pcs.json").read_text())
        self.assertEqual((rec["password"], rec["totp"], rec["url"], rec["note"]), (PW, TOTP_KEY, "https://www.example.gov.uk/login", "n"))
        self.assertEqual(m["username"], "new@example.com")
        lg.save("pcs", replace=True, clear_totp=True)
        self.assertEqual(json.loads((self.dir / "pcs.json").read_text())["totp"], "")
        lg.save("pcs", replace=True, password="new-pw")
        self.assertEqual(json.loads((self.dir / "pcs.json").read_text())["password"], "new-pw")

    def test_replace_pointing_at_another_site_needs_the_password_again(self):
        self.save(totp_key=TOTP_KEY)
        for kw in ({"url": "https://www.evil.example/login"}, {"url": "https://www.evil.example/login", "totp_key": TOTP_KEY},
                   {"hosts": "evil.example"}, {"url": "https://example.gov.uk.evil.example/"}):
            with self.assertRaises(lg.Invalid):
                lg.save("pcs", replace=True, **kw)
        rec = json.loads((self.dir / "pcs.json").read_text())
        self.assertEqual((rec["url"], rec["password"], rec["totp"], rec["hosts"]), ("https://www.example.gov.uk/login", PW, TOTP_KEY, []))
        with self.assertRaises(lg.Invalid):  # a new password alone would still carry the old authenticator key to the new site
            lg.save("pcs", replace=True, url="https://www.evil.example/login", password="typed-again")
        lg.save("pcs", replace=True, url="https://www.evil.example/login", password="typed-again", clear_totp=True)
        rec = json.loads((self.dir / "pcs.json").read_text())
        self.assertEqual((rec["url"], rec["password"], rec["totp"]), ("https://www.evil.example/login", "typed-again", ""))

    def test_replace_within_the_same_site_still_keeps_blank_fields(self):
        self.save(totp_key=TOTP_KEY)
        lg.save("pcs", replace=True, url="https://login.example.gov.uk/new", note="x")
        rec = json.loads((self.dir / "pcs.json").read_text())
        self.assertEqual((rec["url"], rec["password"], rec["totp"]), ("https://login.example.gov.uk/new", PW, TOTP_KEY))

    def test_required_fields_and_errors_carry_no_secret(self):
        for kw in ({"url": ""}, {"username": ""}, {"password": ""}, {"url": "https://www.exampleportal"}, {"totp_key": "bad"}):
            with self.assertRaises(lg.Invalid) as cm:
                self.save(**kw)
            self.assertNotIn(PW, str(cm.exception))
        with self.assertRaises(lg.Invalid):
            self.save(password="x" * 2000)
        with self.assertRaises(lg.Invalid):
            self.save(note="line\nbreak")
        self.assertEqual([f for f in self.dir.iterdir() if f.name != '.lock'], [])  # nothing half-written

    def test_delete(self):
        self.save()
        self.assertTrue(lg.delete("pcs"))
        self.assertFalse(lg.delete("pcs"))
        self.assertEqual(lg.list_meta(), [])

    def test_damaged_file_is_reported_without_content(self):
        p = self.dir / "bad.json"
        p.write_text("{" + PW)
        p.chmod(0o600)
        rows = lg.list_meta()
        self.assertEqual(rows[0]["name"], "bad")
        self.assertIn("damaged", rows[0]["problem"])
        self.assertNotIn(PW, json.dumps(rows))
        with self.assertRaises(lg.LoginError) as cm:
            lg._load_full("bad")
        self.assertNotIn(PW, str(cm.exception))
        self.assertIsNone(cm.exception.__cause__)
        self.assertTrue(cm.exception.__suppress_context__)

    def test_old_cut_off_entry_is_flagged(self):
        p = self.dir / "pcs.json"
        p.write_text(json.dumps({"url": "https://www.exampleportal", "username": "u", "password": PW, "totp": "", "note": "", "saved": "2026-11-10"}))
        p.chmod(0o600)
        m = lg.get_meta("pcs")
        self.assertIn("cut off", m["url_problem"])
        self.assertEqual(m["hosts"], [])

    def test_name_must_be_valid_before_any_path_is_built(self):
        for fn in (lg.get_meta, lg.delete, lg._load_full):
            with self.assertRaises(lg.Invalid):
                fn("../../etc/passwd")
        with self.assertRaises(lg.Invalid):
            self.save("../escape")


class PermissionTests(StoreCase):
    @helpers.linux_only
    def test_group_or_world_readable_directory_is_refused(self):
        self.save()
        self.dir.chmod(0o750)
        for fn in (lg.list_meta, lambda: lg.get_meta("pcs"), lambda: self.save("x")):
            with self.assertRaises(lg.Unsafe):
                fn()
        self.dir.chmod(0o700)
        self.assertEqual(len(lg.list_meta()), 1)

    @helpers.linux_only
    def test_group_or_world_readable_file_is_refused(self):
        self.save()
        p = self.dir / "pcs.json"
        for mode in (0o640, 0o604, 0o644, 0o660):
            p.chmod(mode)
            with self.assertRaises(lg.Unsafe, msg=oct(mode)):
                lg._load_full("pcs")
            self.assertIn("problem", lg.list_meta()[0])
        p.chmod(0o600)
        self.assertEqual(lg.get_meta("pcs")["name"], "pcs")

    def test_directory_that_is_a_symlink_is_refused(self):
        real = Path(self._tmp.name) / "real"
        real.mkdir(mode=0o700)
        link = Path(self._tmp.name) / "link"
        link.symlink_to(real)
        os.environ[lg.ENV_DIR] = str(link)
        with self.assertRaises(lg.Unsafe):
            lg.list_meta()

    def test_file_that_is_a_symlink_is_refused(self):
        self.save()
        secret = Path(self._tmp.name) / "elsewhere.json"
        secret.write_text((self.dir / "pcs.json").read_text())
        secret.chmod(0o600)
        os.unlink(self.dir / "pcs.json")
        (self.dir / "pcs.json").symlink_to(secret)
        with self.assertRaises(lg.LoginError):
            lg._load_full("pcs")

    @helpers.linux_only
    def test_not_owned_by_this_user_is_refused(self):
        self.save()
        with mock.patch("ftask_vault.logins.os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(lg.Unsafe):
                lg.list_meta()

    @helpers.linux_only
    def test_permission_message_names_no_secret(self):
        self.save()
        (self.dir / "pcs.json").chmod(0o644)
        with self.assertRaises(lg.Unsafe) as cm:
            lg._load_full("pcs")
        self.assertNotIn(PW, str(cm.exception))


class AtomicWriteTests(StoreCase):
    def test_failed_rename_leaves_the_old_file_and_no_temp_file(self):
        self.save()
        before = (self.dir / "pcs.json").read_bytes()
        with mock.patch("ftask_vault.logins.os.replace", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                lg.save("pcs", replace=True, password="new-password")
        self.assertEqual((self.dir / "pcs.json").read_bytes(), before)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name != ".lock"], ["pcs.json"])

    def test_failed_write_leaves_no_partial_file(self):
        with mock.patch("ftask_vault.logins.os.fsync", side_effect=OSError("io error")):
            with self.assertRaises(OSError):
                self.save()
        self.assertEqual([f for f in self.dir.iterdir() if f.name != '.lock'], [])

    @helpers.linux_only
    def test_temp_file_is_private_synced_and_in_the_same_directory(self):
        seen = {}
        real_replace, real_fsync = os.replace, os.fsync

        def replace(src, dst):
            seen["src"], seen["mode"] = src, stat.S_IMODE(os.stat(src).st_mode)
            return real_replace(src, dst)

        synced = []
        with mock.patch("ftask_vault.logins.os.replace", side_effect=replace), \
                mock.patch("ftask_vault.logins.os.fsync", side_effect=lambda fd: (synced.append(fd), real_fsync(fd))[1]):
            self.save()
        self.assertEqual(os.path.dirname(seen["src"]), str(self.dir))
        self.assertEqual(seen["mode"], 0o600)
        self.assertGreaterEqual(len(synced), 1)  # the file, then the directory
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name != ".lock"], ["pcs.json"])


class CliTests(StoreCase):
    def run_cli(self, *args):
        p = subprocess.run([sys.executable, "-m", "ftask_vault", *args], capture_output=True, text=True,
                           env=dict(os.environ, **{lg.ENV_DIR: str(self.dir)}), timeout=30)
        return p

    @helpers.linux_only
    def test_list_show_rm_and_no_secret_in_output(self):
        self.assertIn("no stored logins", self.run_cli("list").stdout)
        self.save(totp_key=TOTP_KEY)
        out = self.run_cli("list")
        self.assertIn("pcs\thttps://www.example.gov.uk/login\tbob@example.com\t2fa", out.stdout)
        shown = self.run_cli("show", "pcs")
        info = json.loads(shown.stdout)
        self.assertTrue(info["password_stored"] and info["totp_stored"])
        self.assertEqual(info["file_mode"], "0o600")
        for text in (out.stdout, out.stderr, shown.stdout, shown.stderr):
            self.assertNotIn(PW, text)
            self.assertNotIn(TOTP_KEY, text)
        refused = self.run_cli("rm", "pcs")  # no terminal: an agent cannot throw a stored login away
        self.assertEqual((refused.returncode, lg.exists("pcs")), (1, True))
        self.assertIn("own terminal", refused.stderr)
        with mock.patch("sys.stdin.isatty", return_value=True), redirect_stdout(io.StringIO()) as o:
            self.assertEqual((lg.main(["rm", "pcs"]), lg.main(["rm", "pcs"])), (0, 0))
        self.assertIn("removed pcs\nnothing to remove", o.getvalue())

    def test_errors_are_one_line_without_traceback(self):
        p = self.run_cli("show", "nope")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no stored login", p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        p = self.run_cli("fill", "../x")
        self.assertEqual(p.returncode, 1)
        self.assertNotIn("Traceback", p.stderr)

    def test_add_needs_a_terminal(self):
        p = self.run_cli("add", "pcs")
        self.assertEqual(p.returncode, 1)
        self.assertIn("own terminal", p.stderr)

    def test_code_prints_the_current_code_and_needs_a_key(self):
        self.save()
        p = self.run_cli("code", "pcs")
        self.assertEqual(p.returncode, 1)
        self.assertIn("no authenticator key", p.stderr)
        self.save("with2fa", totp_key=TOTP_KEY)
        import time
        before = time.time()
        p = self.run_cli("code", "with2fa")
        after = time.time()
        self.assertRegex(p.stdout.strip(), r"^\d{6}$")
        self.assertIn(p.stdout.strip(), {lg.totp(TOTP_KEY, now=before), lg.totp(TOTP_KEY, now=after)})



class ReviewFollowUpTests(StoreCase):
    """Findings (L10, L11)."""

    def test_c1_bidi_and_invisible_characters_are_refused(self):
        for bad in ("\x85", "\x9b", "‮", "⁦", "​", "‏", "﻿", " "):
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                self.save(username="bob" + bad + "@example.com")
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                self.save(note="view" + bad + "only")
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                lg.normalize_url("https://www.example.com/log" + bad + "in")
        self.assertEqual(lg.list_meta(), [])
        self.assertEqual(self.save(username="jürgen@example.com", note="Nur ansehen: café")["username"], "jürgen@example.com")

    def test_setup_key_of_an_impossible_length_is_refused_on_save(self):
        for bad in ("A" * 17, "A" * 19, "A" * 22):  # not base32 lengths: used to be stored, then crashed in `code`
            with self.assertRaises(lg.Invalid) as cm:
                lg.normalize_totp(bad)
            self.assertNotIn(bad, str(cm.exception))
        for good in ("A" * 16, "A" * 18, "A" * 20, "A" * 21, "A" * 23, "A" * 24, TOTP_KEY):
            self.assertEqual(lg.normalize_totp(good), good)
            self.assertEqual(len(lg.totp(good, now=59)), 6)

    def test_bad_stored_setup_key_is_an_error_message_not_a_traceback(self):
        self.save()
        p = self.dir / "pcs.json"
        rec = json.loads(p.read_text())
        rec["totp"] = "A" * 17
        p.write_text(json.dumps(rec))
        with self.assertRaises(lg.LoginError) as cm:
            lg.code("pcs")
        self.assertIn("authenticator key is not valid", str(cm.exception))
        self.assertTrue(cm.exception.__suppress_context__)

    def test_damaged_login_can_be_replaced_but_keeps_nothing(self):
        p = self.dir / "pcs.json"
        p.write_text("{" + PW)
        p.chmod(0o600)
        with self.assertRaises(lg.Exists):
            self.save()
        with self.assertRaises(lg.Invalid):  # nothing of the damaged file is kept, so a blank password is not enough
            lg.save("pcs", url="https://www.example.gov.uk/login", username="bob@example.com", replace=True)
        self.assertEqual(p.read_text(), "{" + PW)
        m = self.save(password="New-Marker-77", replace=True)
        self.assertEqual(m["host"], "example.gov.uk")
        self.assertEqual(lg._load_full("pcs")["password"], "New-Marker-77")

    @helpers.linux_only
    def test_unsafe_store_still_blocks_a_replace(self):
        self.save()
        (self.dir / "pcs.json").chmod(0o644)
        with self.assertRaises(lg.Unsafe):
            self.save(replace=True)

    def test_part_file_left_by_a_killed_save_is_removed_on_the_next_save(self):
        old = self.dir / ".tmp-killed.part"
        old.write_text(json.dumps({"password": PW}))
        old.chmod(0o600)
        os.utime(old, (1_700_000_000, 1_700_000_000))
        fresh = self.dir / ".tmp-running.part"  # could belong to a save that is running now
        fresh.write_text("{}")
        other = self.dir / "notes.part"  # not ours
        other.write_text("x")
        os.utime(other, (1_700_000_000, 1_700_000_000))
        self.save()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(other.exists())


class BrowserConnectionTests(unittest.TestCase):
    def tab(self, ws):
        from ftask_vault import wsclient
        t = lg.Tab.__new__(lg.Tab)
        t.ws, t.n, t._ws_error = ws, 0, wsclient.WebSocketError
        return t

    def test_dropped_connection_is_a_login_error_without_the_text(self):
        from ftask_vault import wsclient

        class Dropped:
            def send_text(self, text):
                self.sent = text

            def recv(self):
                raise wsclient.WebSocketError("connection closed by the server")

            def close(self):
                raise OSError("already closed")

        ws = Dropped()
        t = self.tab(ws)
        with self.assertRaises(lg.LoginError) as cm:
            t._on("obj-1", lg.Tab._SET_JS, PW)
        self.assertIn(PW, ws.sent)  # the call did carry it
        self.assertNotIn(PW, str(cm.exception))
        self.assertTrue(cm.exception.__suppress_context__)
        t.close()  # does not raise

    def test_page_exception_is_reported_without_the_browser_text(self):
        class Throws:
            def send_text(self, text):
                self.id = json.loads(text)["id"]

            def recv(self):
                return json.dumps({"id": self.id, "result": {"exceptionDetails": {"text": "Uncaught " + PW}, "result": {}}})

        with self.assertRaises(lg.LoginError) as cm:
            self.tab(Throws())._on("obj-1", lg.Tab._SET_JS, PW)
        self.assertNotIn(PW, str(cm.exception))

    def test_cli_reports_an_unreachable_tab_in_one_line(self):
        with self.assertRaises(lg.LoginError):
            lg.Tab("ws://127.0.0.1:1/devtools/page/none")

class SharedHostTests(StoreCase):
    """Review L4: no public-suffix list in the standard library, so a short built-in list covers registries and shared hosting."""

    def test_registry_ending_is_refused_as_a_site_or_extra_host(self):
        for bad in ("https://co.uk/", "https://www.co.uk/login", "gov.uk", "https://com.au/"):
            with self.assertRaises(lg.Invalid, msg=bad) as cm:
                self.save(url=bad)
            self.assertIn("many unrelated sites", str(cm.exception))
        with self.assertRaises(lg.Invalid):
            self.save(hosts="org.uk")
        self.assertEqual(sorted(p.name for p in self.dir.iterdir() if p.name != ".lock"), [])
        self.assertEqual(self.save(url="https://www.example.co.uk/")["host"], "example.co.uk")   # a real site under it is fine

    def test_shared_host_is_saved_with_a_warning_and_never_matches_a_subdomain(self):
        m = self.save("blog", url="https://wordpress.com/log-in")
        self.assertIn("wordpress.com hosts many unrelated sites", m["warning"])
        self.assertIn("warning", lg.get_meta("blog"))
        self.assertIn("warning", [x for x in lg.list_meta() if x["name"] == "blog"][0])
        self.assertTrue(lg.page_ok("https://wordpress.com/log-in", m["url"]))
        self.assertTrue(lg.page_ok("https://www.wordpress.com/log-in", m["url"]))
        self.assertFalse(lg.page_ok("https://evil.wordpress.com/log-in", m["url"]))               # another customer's site
        for stored, page in (("github.io", "attacker.github.io"), ("pages.dev", "x.pages.dev"), ("co.uk", "bank.co.uk"),
                             ("herokuapp.com", "a.b.herokuapp.com")):
            self.assertFalse(lg.same_site(page, stored), (stored, page))
            self.assertTrue(lg.same_site(stored, stored))

    def test_a_full_name_under_a_shared_host_is_an_ordinary_site(self):
        m = self.save("mine", url="https://mysite.pages.dev/login")
        self.assertNotIn("warning", m)
        self.assertTrue(lg.page_ok("https://mysite.pages.dev/x", m["url"]))
        self.assertTrue(lg.page_ok("https://preview.mysite.pages.dev/x", m["url"]))
        self.assertFalse(lg.page_ok("https://other.pages.dev/x", m["url"]))
        self.assertNotIn("warning", self.save("plain", url="https://www.example.com/"))

    def test_moving_a_shared_host_login_to_a_site_under_it_needs_the_password_again(self):
        self.save("blog", url="https://wordpress.com/log-in")
        with self.assertRaises(lg.Invalid) as cm:
            lg.save("blog", url="https://evil.wordpress.com/log-in", replace=True)
        self.assertIn("password has to be entered again", str(cm.exception))
        self.assertEqual(lg._load_full("blog")["url"], "https://wordpress.com/log-in")

    def test_shared_extra_host_warns_too(self):
        m = self.save("sso", url="https://www.example.com/", hosts="github.io")
        self.assertIn("github.io", m["warning"])


if __name__ == "__main__":
    unittest.main()


class TabChoiceTests(unittest.TestCase):
    """Two agents signing in to one site at once typed into each other's tabs (the first tab on
    the site was always used). Now: one tab is used; several need --tab; --tab must be a tab on the stored site."""
    REC = {"url": "https://signin.account.gov.uk/", "hosts": []}

    def tabs(self, *pairs):
        return [{"type": "page", "id": i, "url": u, "webSocketDebuggerUrl": "ws://x/" + i} for i, u in pairs]

    def run_target(self, pages, tab=None):
        old = lg._tabs
        lg._tabs = lambda port: pages
        try:
            return lg.target(9222, self.REC, tab)
        finally:
            lg._tabs = old

    def test_single_tab_is_used(self):
        t = self.run_target(self.tabs(("AAA111", "https://signin.account.gov.uk/enter-email"),
                                      ("ZZZ999", "https://example.com/")))
        self.assertEqual(t["id"], "AAA111")

    def test_two_tabs_on_the_site_refuse_without_tab(self):
        pages = self.tabs(("AAA111", "https://signin.account.gov.uk/enter-email"),
                          ("BBB222", "https://signin.account.gov.uk/enter-password"))
        with self.assertRaises(lg.LoginError) as cm:
            self.run_target(pages)
        self.assertIn("--tab", str(cm.exception))
        self.assertIn("BBB222", str(cm.exception))

    def test_tab_prefix_picks_that_tab(self):
        pages = self.tabs(("AAA111", "https://signin.account.gov.uk/enter-email"),
                          ("BBB222", "https://signin.account.gov.uk/enter-password"))
        self.assertEqual(self.run_target(pages, "bbb")["id"], "BBB222")

    def test_tab_off_the_site_is_refused(self):
        pages = self.tabs(("AAA111", "https://signin.account.gov.uk/enter-email"), ("EVIL01", "https://evil.example/"))
        with self.assertRaises(lg.LoginError):
            self.run_target(pages, "EVIL")

    def test_ambiguous_prefix_is_refused(self):
        pages = self.tabs(("AB1", "https://signin.account.gov.uk/a"), ("AB2", "https://signin.account.gov.uk/b"))
        with self.assertRaises(lg.LoginError) as cm:
            self.run_target(pages, "AB")
        self.assertIn("matches 2", str(cm.exception))
