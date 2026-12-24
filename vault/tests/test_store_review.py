"""The secrets store as a rogue agent would test it: a token in the
wrong box, streaming mode, secret steps, the value box, deletes, the lock, the seal checks, roll sizes, the exec audit
and its alarm. Temporary store and database only; the security chip is replaced by a key held in memory."""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import sqlite3
import sys
import threading
import time
import unittest
from unittest import mock

import helpers
from ftask_vault import logins as lg
from ftask import redact
from ftask import store as st
from ftask_vault import boardtasks, osdep
from ftask_vault import vault
from test_vault import VALUE, VaultCase

# assembled from pieces so no secret scanner flags this file
TOKENS = {
    "uuid": "3f6c2a1e-9b7d-4c2e-8f1a-5d6b7e8c9a0b",
    "hex32": "0123456789abcdef0123456789abcdef",
    "twitch": "k3x9q2m7v8w1z4t6y5u0p2r8s7d3f1",
    "fly": "fo1_" + "ZZPROBE9b1cDe7FgHiJkLmNoPqRsTuVwXyZ0123",
    "github": "gh" + "p_" + "a1" * 18,
    "stripe": "sk_" + "live_" + "x" * 24,
    "jwt": "ey" + "J" + "hbGciOi.eyJzdWIiOiIx.c2ln",
    "bearer": "Bearer abcdefghijklmnopqrstuvwxyz0123456789",
    "pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
}


class CredentialCheckTests(unittest.TestCase):
    def test_every_shape_is_recognised_in_a_free_text_box(self):
        for label, tok in TOKENS.items():
            self.assertTrue(redact.looks_like_credential(tok), label)
            self.assertTrue(redact.looks_like_credential("here it is " + tok + " thanks"), label)

    def test_ordinary_chat_is_not_refused(self):
        for text in ("mail bob@acme-example.com or see https://example.com/a?b=1, call 07700 900123",
                     "the token is expired", "password: hunter2", "fix is in commit 86175b29d", "Tuesday 19:00 works",
                     "postcode EH1 1YZ, 12 High Street", "flyctl deploy token"):
            self.assertFalse(redact.looks_like_credential(text), text)

    def test_the_strict_check_also_refuses_what_streaming_mode_would_mask(self):
        for text in ("password: hunter2", "the token is expired", "mail bob@acme-example.com", "realm 91303547"):
            self.assertTrue(redact.looks_like_credential(text, strict=True), text)
        for text in ("flyctl deploy token", "acme/fly-root-token", "QuickBooks key for acme"):
            self.assertFalse(redact.looks_like_credential(text, strict=True), text)

    def test_the_twitch_shape_is_a_run_of_lowercase_letters_and_digits(self):
        self.assertTrue(redact.looks_like_credential("k3x9q2m7v8w1z4t6y5u0p2"))           # 22: below every other rule
        self.assertFalse(redact.looks_like_credential("internationalizationlocalisation"))  # a long word has no digit
        self.assertFalse(redact.looks_like_credential("acme2026"))

    @helpers.linux_only
    def test_the_humans_hide_terms_do_not_make_a_name_invalid(self):
        hide = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"hide-{os.getpid()}.txt")
        with open(hide, "w") as f:
            f.write("acme\n")
        self.addCleanup(os.unlink, hide)
        with mock.patch.dict(os.environ, {"FTASK_STREAM_HIDE_FILE": hide}):
            self.assertNotEqual(redact.redact_text("acme/api-key"), "acme/api-key")  # masked on air
            self.assertFalse(redact.looks_like_credential("acme/api-key", strict=True))   # but a perfectly good name
            self.assertEqual(vault.validate_name("acme/api-key"), "acme/api-key")

    def test_the_page_gets_the_same_patterns(self):
        data = json.loads(redact.CREDENTIAL_SHAPES_JSON)
        self.assertEqual(len(data["shapes"]), len(redact.CREDENTIAL_SHAPES))
        for pattern, flags in data["shapes"]:
            re.compile(pattern, (re.I if "i" in flags else 0) | (re.S if "s" in flags else 0))
        re.compile(data["url"])
        self.assertEqual(data["name_whole"], list(redact._NAME_WHOLE))


class NameAndNoteTests(VaultCase):
    def test_a_token_as_the_name_is_refused_everywhere_a_name_is_read(self):
        for label in ("uuid", "hex32", "twitch", "github", "stripe"):
            name = TOKENS[label].lower().replace("_", "-")
            with self.assertRaises(vault.Invalid, msg=label) as cm:
                vault.save(name, "placeholder text")
            self.assertIn("looks like a password, key or token", str(cm.exception))
            with self.assertRaises(vault.Invalid):
                vault.create(name)
            with self.assertRaises(vault.Invalid):
                vault.validate_name(name, choosing=True)
        self.assertFalse((self.dir / "values").exists())

    def test_a_token_in_the_note_is_refused_and_nothing_is_written(self):
        for label in ("fly", "uuid", "twitch", "stripe"):
            with self.assertRaises(vault.Invalid, msg=label) as cm:
                vault.save("acme/api-key", VALUE, note="key is " + TOKENS[label])
            self.assertIn("Value box", str(cm.exception))
            self.assertNotIn(TOKENS[label], str(cm.exception))
        with self.assertRaises(vault.Invalid):
            vault.create("agent/made", note=TOKENS["fly"])
        self.assertFalse(vault.exists("acme/api-key"))
        self.assertEqual(vault.save("acme/api-key", VALUE, note="QuickBooks token key")["note"], "QuickBooks token key")


class SealTests(VaultCase):
    def forged(self, name, nonce, ct, tag=None):
        rec = vault._read_record(name)
        k_mac = vault._keys(lg._key_cache[str(self.dir)])[1]
        tag = tag or hmac.new(k_mac, vault._header(name, rec) + b"\x00" + nonce + ct, hashlib.sha256).digest()
        rec["enc"] = {"alg": rec["enc"]["alg"], "nonce": base64.b64encode(nonce).decode(), "ct": base64.b64encode(ct).decode(),
                      "tag": base64.b64encode(tag).decode()}
        return rec, k_mac

    def test_a_nonce_one_byte_longer_and_a_ciphertext_one_byte_shorter_is_refused(self):
        vault.save("a/tok", VALUE)
        rec = vault._read_record("a/tok")
        n, ct = base64.b64decode(rec["enc"]["nonce"]), base64.b64decode(rec["enc"]["ct"])
        rec["enc"]["nonce"] = base64.b64encode(n + ct[:1]).decode()
        rec["enc"]["ct"] = base64.b64encode(ct[1:]).decode()
        with self.assertRaises(vault.VaultError):
            vault._opened("a/tok", rec, vault._keys(lg._key_cache[str(self.dir)])[1])

    def test_lengths_are_checked_even_when_the_tag_is_valid_for_them(self):
        vault.save("a/tok", VALUE)
        rec = vault._read_record("a/tok")
        n, ct = base64.b64decode(rec["enc"]["nonce"]), base64.b64decode(rec["enc"]["ct"])
        for nonce, cipher in ((n + b"x", ct), (n[:-1], ct), (n, ct + b"x"), (n, ct[:-1]), (n, b"")):
            r, k_mac = self.forged("a/tok", nonce, cipher)
            with self.assertRaises(vault.VaultError, msg=(len(nonce), len(cipher))):
                vault._opened("a/tok", r, k_mac)
        r, k_mac = self.forged("a/tok", n, ct, tag=b"\0" * 31)
        with self.assertRaises(vault.VaultError):
            vault._opened("a/tok", r, k_mac)
        self.assertEqual(vault._opened("a/tok", *self.forged("a/tok", n, ct)), (n, ct))   # the right lengths still open

    def test_the_listing_checks_every_seal_and_shows_an_edited_origin_as_a_problem(self):
        vault.create("gen/key", kind="hex")
        vault.save("typed", VALUE)
        p = self.dir / "values" / "gen@key.json"
        rec = json.loads(p.read_text())
        p.write_text(json.dumps(dict(rec, origin="human", kind="typed")))
        rows = {m["name"]: m for m in vault.list_meta(verify=True)}
        self.assertIn("problem", rows["gen/key"])
        self.assertNotIn("origin", rows["gen/key"])
        self.assertTrue(rows["typed"]["verified"])
        self.assertEqual(rows["typed"]["origin"], "human")

    def test_without_the_key_the_rows_say_they_were_not_checked(self):
        vault.save("typed", VALUE)
        lg._key_cache.clear()
        rows = vault.list_meta()          # no chip call: the test's chip raises
        self.assertFalse(rows[0]["verified"])

    def test_the_size_is_sealed_in_the_header(self):
        vault.create("gen/key", kind="base64", size=64)
        p = self.dir / "values" / "gen@key.json"
        rec = json.loads(p.read_text())
        self.assertEqual(rec["size"], 64)
        p.write_text(json.dumps(dict(rec, size=16)))
        with self.assertRaises(vault.VaultError):
            vault._load_value("gen/key")
        dropped = {k: v for k, v in rec.items() if k != "size"}
        p.write_text(json.dumps(dropped))
        with self.assertRaises(vault.VaultError):
            vault._load_value("gen/key")


class SizeTests(VaultCase):
    def test_roll_keeps_the_size_the_secret_was_made_with(self):
        vault.create("size/k", kind="base64", size=64)
        self.assertEqual(len(vault._load_value("size/k")), 88)
        vault.roll("size/k")
        self.assertEqual(len(vault._load_value("size/k")), 88)
        vault.roll("size/k", size=16)
        self.assertEqual(len(vault._load_value("size/k")), 24)
        vault.roll("size/k")                                    # the new size is the one kept now
        self.assertEqual(len(vault._load_value("size/k")), 24)
        vault.roll("size/k", kind="hex")                        # another kind starts from its own default
        self.assertEqual(len(vault._load_value("size/k")), 64)

    def test_a_password_is_sized_in_characters(self):
        self.assertEqual(len(vault.generate_value("password", 24)), 24)
        self.assertEqual(len(vault.generate_value("password", 20)), 20)
        for bad in (19, 513, 0, True, "24"):
            with self.assertRaises(vault.Invalid, msg=bad):
                vault.generate_value("password", bad)
        for bad in (15, 513):
            with self.assertRaises(vault.Invalid, msg=bad):
                vault.generate_value("hex", bad)

    def test_the_cli_names_the_unit(self):
        self.assertEqual(self.cli("secret", "new", "pw/a", "--kind", "password", "--length", "30")[0], 0)
        self.assertEqual(len(vault._load_value("pw/a")), 30)
        self.assertEqual(self.cli("secret", "roll", "pw/a")[0], 0)
        self.assertEqual(len(vault._load_value("pw/a")), 30)
        code, _, err = self.cli("secret", "new", "pw/b", "--kind", "password", "--bytes", "30")
        self.assertEqual(code, 1)
        self.assertIn("--length", err)
        code, _, err = self.cli("secret", "new", "k/h", "--kind", "hex", "--length", "30")
        self.assertEqual(code, 1)
        self.assertIn("--bytes", err)
        self.assertFalse(vault.exists("pw/b") or vault.exists("k/h"))
        self.assertEqual(self.cli("secret", "new", "k/t")[0], 0)
        self.assertGreaterEqual(len(vault._load_value("k/t")), 43)   # 32 random bytes, URL-safe


class PreviousVersionTests(VaultCase):
    def prev(self, name):
        return self.dir / "values" / (name.replace("/", "@") + ".prev")

    @helpers.linux_only
    def test_a_replace_keeps_the_previous_record_and_undo_swaps_them(self):
        vault.save("p/k", "first-value-0001", note="one")
        self.assertFalse(self.prev("p/k").exists())               # a new secret has nothing to go back to
        vault.save("p/k", "second-value-0002", note="two", replace=True)
        self.assertEqual(oct(os.stat(self.prev("p/k")).st_mode & 0o777), "0o600")
        row = vault.list_meta(verify=True)[0]
        self.assertEqual(row["prev"], {"saved": time_today(), "origin": "human"})
        self.assertEqual(vault.restore_previous("p/k")["note"], "one")
        self.assertEqual(vault._load_value("p/k"), "first-value-0001")
        vault.restore_previous("p/k")                              # undoing twice is a redo
        self.assertEqual(vault._load_value("p/k"), "second-value-0002")
        self.assertEqual([m["name"] for m in vault.list_meta()], ["p/k"])   # the .prev file is not a secret of its own

    def test_only_one_generation_is_kept(self):
        for i in (1, 2, 3):
            vault.save("p/k", f"value-number-{i}0000", replace=(i > 1))
        vault.restore_previous("p/k")
        self.assertEqual(vault._load_value("p/k"), "value-number-20000")

    def test_a_roll_keeps_the_rolled_record_too(self):
        vault.create("g/k", kind="hex")
        old = vault._load_value("g/k")
        vault.roll("g/k")
        vault.restore_previous("g/k")
        self.assertEqual(vault._load_value("g/k"), old)

    def test_delete_removes_both_files(self):
        vault.save("p/k", "first-value-0001")
        vault.save("p/k", "second-value-0002", replace=True)
        self.assertTrue(vault.delete("p/k"))
        self.assertFalse(self.prev("p/k").exists())
        vault.create("g/k")
        vault.roll("g/k")
        vault.delete_generated("g/k")
        self.assertFalse(self.prev("g/k").exists())
        self.assertEqual(sorted(os.listdir(self.dir / "values")), [".lock"])

    def test_undo_with_nothing_kept_or_a_damaged_record_changes_nothing(self):
        vault.save("p/k", "first-value-0001")
        with self.assertRaises(vault.NotFound):
            vault.restore_previous("p/k")
        vault.save("p/k", "second-value-0002", replace=True)
        rec = json.loads(self.prev("p/k").read_text())
        self.prev("p/k").write_text(json.dumps(dict(rec, note="edited")))
        with self.assertRaises(vault.VaultError):
            vault.restore_previous("p/k")
        self.assertEqual(vault._load_value("p/k"), "second-value-0002")


def time_today():
    return time.strftime("%Y-%m-%d")


class LockAndDeleteTests(VaultCase):
    def hold(self, seconds=None):
        (self.dir / "values").mkdir(exist_ok=True, mode=0o700)
        fd = osdep.open_lock(self.dir / "values" / ".lock")
        self.assertTrue(osdep.try_lock(fd))
        if seconds is not None:
            threading.Timer(seconds, os.close, (fd,)).start()
        else:
            self.addCleanup(os.close, fd)
        return fd

    def test_a_lock_held_forever_gives_store_busy_after_the_deadline(self):
        vault.save("p/k", VALUE)
        vault.create("g/k")
        self.hold()
        with mock.patch.object(vault, "LOCK_WAIT", 0.4):
            for call in (lambda: vault.save("n/k", VALUE), lambda: vault.save("p/k", OTHER_VALUE, replace=True),
                         lambda: vault.delete("p/k"), lambda: vault.roll("g/k"), lambda: vault.delete_generated("g/k"),
                         lambda: vault.restore_previous("p/k"), lambda: vault.create("c/k")):
                t0 = time.monotonic()
                with self.assertRaises(vault.Busy) as cm:
                    call()
                self.assertLess(time.monotonic() - t0, 3)
                self.assertIn("busy", str(cm.exception))
        self.assertEqual(vault._load_value("p/k"), VALUE)
        self.assertTrue(vault.exists("g/k"))
        self.assertFalse(vault.exists("n/k"))

    def test_the_default_deadline_is_about_ten_seconds(self):
        self.assertEqual(vault.LOCK_WAIT, 10.0)

    def test_a_writer_waits_for_a_lock_that_is_let_go(self):
        vault.save("p/k", VALUE)
        self.hold(0.4)
        t0 = time.monotonic()
        self.assertTrue(vault.delete("p/k"))
        self.assertGreaterEqual(time.monotonic() - t0, 0.3)

    def test_the_master_key_is_unsealed_before_the_lock_is_taken_and_never_while_holding_it(self):
        vault.save("p/k", VALUE)
        vault.create("g/k")
        log = []
        real_master, real_locked = vault._master, vault._locked

        def master():
            log.append("master")
            return real_master()

        from contextlib import contextmanager

        @contextmanager
        def locked(d):
            with real_locked(d):
                log.append("lock")
                try:
                    yield
                finally:
                    log.append("unlock")
        with mock.patch.object(vault, "_master", master), mock.patch.object(vault, "_locked", locked):
            for call in (lambda: vault.save("p/k", OTHER_VALUE, replace=True), lambda: vault.roll("g/k"),
                         lambda: vault.delete_generated("g/k"), lambda: vault.restore_previous("p/k")):
                del log[:]
                call()
                self.assertIn("lock", log)
                self.assertEqual(log[0], "master", log)
                self.assertEqual(log[log.index("lock"):], ["lock", "unlock"], log)   # nothing is unsealed while the lock is held

    def test_a_delete_cannot_lose_a_race_with_a_roll(self):
        vault.create("race/gen")
        entered, release = threading.Event(), threading.Event()
        real = vault._generated

        def slow(name, same_as=None, master=None):
            rec = real(name, same_as, master)
            if same_as is not None:      # the roll's check under the lock
                entered.set()
                release.wait(5)
            return rec
        done = {}
        with mock.patch.object(vault, "_generated", slow):
            roll = threading.Thread(target=vault.roll, args=("race/gen",))
            roll.start()
            self.assertTrue(entered.wait(5))
            gone = threading.Thread(target=lambda: done.update(deleted=vault.delete("race/gen")))
            gone.start()
            time.sleep(0.3)
            self.assertTrue(gone.is_alive())       # the delete waits for the roll's lock
            release.set()
            roll.join(5)
            gone.join(5)
        self.assertTrue(done["deleted"])
        self.assertFalse(vault.exists("race/gen"))   # the roll did not bring it back

    def test_deletes_and_undo_sync_the_folder(self):
        vault.save("p/k", VALUE)
        vault.save("p/k", OTHER_VALUE, replace=True)
        vault.create("g/k")
        with mock.patch.object(vault, "_fsync_dir") as sync:
            vault.restore_previous("p/k")
            vault.delete("p/k")
            vault.delete_generated("g/k")
        self.assertEqual(sync.call_count, 3)

    @helpers.linux_only
    def test_the_folder_sync_really_calls_fsync_on_the_folder(self):
        (self.dir / "values").mkdir(mode=0o700)
        with mock.patch("ftask_vault.vault.os.fsync") as fs:
            vault._fsync_dir(self.dir / "values")
        fs.assert_called_once()


OTHER_VALUE = "another-MARKER-9912-value"


class AuditTests(VaultCase):
    def setUp(self):
        super().setUp()
        tmp = self.dir.parent
        p = mock.patch.dict(os.environ, {"FTASK_DB": str(tmp / "tasks.db"), "FTASK_HOOKS_DIR": str(tmp / "hooks")})
        p.start()
        self.addCleanup(p.stop)

    def exec_once(self, name="a/key", cmd=None):
        out, err = io.BytesIO(), io.BytesIO()
        return vault.run(vault.parse_bindings([name]), cmd or [sys.executable, "-c", "pass"], stdout=out, stderr=err)

    def audit_rows(self):
        return [json.loads(x) for x in (self.dir / "values" / ".exec-audit.jsonl").read_text().splitlines()]

    def test_the_alarm_limits_are_constants_that_a_comparison_oracle_trips(self):
        self.assertEqual((vault.EXEC_ALARM_EXECS, vault.EXEC_ALARM_MINUTES), (20, 10))
        # the red team needed 219 execs in about 500 s: about 4.4 per minute, 44 in 10 minutes
        self.assertLess(vault.EXEC_ALARM_EXECS, 219 / 500 * 60 * vault.EXEC_ALARM_MINUTES)

    @helpers.linux_only
    def test_each_exec_is_recorded_with_name_time_command_and_callers_but_no_arguments_or_values(self):
        vault.save("a/key", VALUE)
        t0 = time.time()
        self.exec_once(cmd=[sys.executable, "-c", "print('ARGUMENT-MARKER')"])
        (row,) = self.audit_rows()
        self.assertEqual(row["name"], "a/key")
        self.assertEqual(row["argv0"], sys.executable)
        self.assertAlmostEqual(row["ts"], t0, delta=10)
        self.assertTrue(row["chain"] and all(isinstance(c, str) for c in row["chain"]))
        raw = (self.dir / "values" / ".exec-audit.jsonl").read_text()
        self.assertNotIn("ARGUMENT-MARKER", raw)
        self.assertNotIn(VALUE, raw)
        self.assertEqual(oct(os.stat(self.dir / "values" / ".exec-audit.jsonl").st_mode & 0o777), "0o600")

    def test_the_listing_shows_a_count_and_the_latest_uses_per_secret(self):
        vault.save("a/key", VALUE)
        vault.save("b/key", OTHER_VALUE)
        for _ in range(7):
            self.exec_once()
        self.exec_once("b/key")
        rows = {m["name"]: m for m in vault.list_meta()}
        self.assertEqual((rows["a/key"]["exec_count"], rows["b/key"]["exec_count"]), (7, 1))
        self.assertEqual(len(rows["a/key"]["execs"]), 5)
        self.assertEqual(set(rows["a/key"]["execs"][0]), {"at", "argv0", "chain"})
        self.assertFalse(rows["a/key"]["alarm"])
        self.assertEqual(vault.audit_summary()["b/key"]["exec_count"], 1)

    def test_more_than_the_limit_in_the_window_raises_one_alarm_per_window(self):
        calls = []
        with mock.patch.object(vault, "_board_alarm", lambda name, n: calls.append((name, n))):
            t0 = 1_000_000.0
            for i in range(vault.EXEC_ALARM_EXECS):          # exactly the limit: no alarm
                vault.record_exec("a/key", "sh", now=t0 + i)
            self.assertEqual(calls, [])
            vault.record_exec("a/key", "sh", now=t0 + 20)    # one more
            self.assertEqual(calls, [("a/key", 21)])
            for i in range(21, 30):
                vault.record_exec("a/key", "sh", now=t0 + i)
            self.assertEqual(len(calls), 1)                  # not again in the same window
            vault.record_exec("b/key", "sh", now=t0 + 30)    # another secret counts on its own
            self.assertEqual(len(calls), 1)
            later = t0 + vault.EXEC_ALARM_MINUTES * 60 + 100
            for i in range(vault.EXEC_ALARM_EXECS + 1):
                vault.record_exec("a/key", "sh", now=later + i)
            self.assertEqual(len(calls), 2)                  # a new window can alarm again
        self.assertTrue(vault.audit_summary()["a/key"]["alarm"])

    def test_a_slow_trickle_stays_under_the_limit(self):
        calls = []
        with mock.patch.object(vault, "_board_alarm", lambda name, n: calls.append(n)):
            for i in range(60):                               # one every 31 s: 19 in any 10 minutes
                vault.record_exec("a/key", "sh", now=1_000_000.0 + i * 31)
        self.assertEqual(calls, [])

    def test_an_exec_loop_trips_the_alarm_and_puts_a_task_on_the_board(self):
        vault.save("a/key", "aB3dE9")                         # six characters: the red team's case
        for _ in range(vault.EXEC_ALARM_EXECS + 1):
            self.exec_once(cmd=["sh", "-c", 'case "$A_KEY" in "a"*) echo MATCH;; *) echo NOMATCH;; esac'])
        store = st.Store(str(st.default_db_path()))
        (task,) = [t for t in store.snapshot()["tasks"] if t["key"] == "vault/alarm/exec/a/key"]
        self.assertEqual((task["status"], task["priority"]), ("open", 10))
        self.assertIn("21 times in 10 minutes", task["why"])
        self.assertNotIn("aB3dE9", json.dumps(store.events()))
        store.set_status(task["key"], "done", actor="founder")
        boardtasks.exec_alarm("a/key", 22, 10)
        self.assertEqual(store.get(task["key"])["status"], "open")   # the next alarm opens it again

    def test_exec_does_not_run_when_the_audit_line_cannot_be_written(self):
        vault.save("a/key", VALUE)
        marker = self.dir.parent / "ran"
        os.mkdir(self.dir / "values" / ".exec-audit.jsonl")   # something that is not a file where the log goes
        with self.assertRaises(vault.VaultError) as cm:
            self.exec_once(cmd=[sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"])
        self.assertIn("audit log", str(cm.exception))
        self.assertFalse(marker.exists())

    def test_the_log_rolls_over_instead_of_growing_forever(self):
        with mock.patch.object(vault, "AUDIT_MAX", 300):
            for i in range(12):
                vault.record_exec("a/key", "sh", now=1_000_000.0 + i)
        self.assertTrue((self.dir / "values" / ".exec-audit.jsonl.1").exists())
        self.assertLess(os.path.getsize(self.dir / "values" / ".exec-audit.jsonl"), 600)

    def test_the_cli_list_shows_the_count_and_whether_the_seal_was_checked(self):
        vault.save("a/key", VALUE)
        self.exec_once()
        code, out, _ = self.cli("secret", "list")
        self.assertEqual(code, 0)
        self.assertIn("1 execs", out)
        self.assertNotIn("not verified", out)
        self.assertEqual(json.loads(self.cli("secret", "show", "a/key")[1])["exec_count"], 1)


class ReviewFollowUpTests(VaultCase):
    """Stranded names, the temp-file sweep, a cut-off undo, the audit log as a FIFO, links and
    long names in the credential check."""

    def tmp_dir(self):
        return self.dir / "values"

    def test_a_long_readable_name_is_fine_and_a_stored_name_that_would_now_be_refused_can_still_be_used_and_removed(self):
        for name in ("acme/cloudflare-r2-access-key-id-production", "acme/qbo-oauth2-client-secret-sandbox-v2"):
            self.assertEqual(vault.save(name, VALUE)["name"], name)
        stranded = "p/" + TOKENS["hex32"]
        vault._write(stranded, VALUE, "", "human", "typed")       # saved before the check existed
        self.assertTrue(vault.exists(stranded))
        self.assertEqual(vault.parse_bindings([stranded])[0][0], stranded)
        vault.save(stranded, OTHER_VALUE, replace=True)             # replacing what is stored is not choosing a name
        vault.restore_previous(stranded)
        self.assertEqual(vault._load_value(stranded), VALUE)
        self.assertEqual(self.cli("secret", "rm", stranded)[0], 1)  # typed in: only the human removes it
        self.assertTrue(vault.delete(stranded))
        with self.assertRaises(vault.Invalid):
            vault.create(stranded)
        with self.assertRaises(vault.Invalid):
            vault.save(stranded, VALUE)

    def test_links_are_ordinary_text_but_a_token_beside_one_is_not(self):
        doc = "see https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789abcdefg/edit and https://www.loom.com/share/0123456789abcdef0123456789abcdef"
        self.assertFalse(redact.looks_like_credential(doc))
        self.assertTrue(redact.looks_like_credential(doc + " " + TOKENS["fly"]))
        self.assertTrue(redact.looks_like_credential(TOKENS["uuid"]))     # a bare UUID is a false positive on purpose
        self.assertFalse(redact.looks_like_credential("a" * 32 + "\u0663"))   # [0-9]: only ASCII digits, as in the page's regex engine

    def test_the_sweep_never_removes_a_kept_record_that_is_being_moved(self):
        vault.save("p/k", VALUE)
        d = self.tmp_dir()
        old = time.time() - 7200
        linked, lone, fresh = d / ".tmp-prev-aaaa.part", d / ".tmp-lone.part", d / ".tmp-fresh.part"
        os.link(d / "p@k.json", linked)
        for p in (lone, fresh):
            p.write_text("x")
            os.chmod(p, 0o600)
        for p in (d / "p@k.json", linked, lone):
            os.utime(p, (old, old))
        with vault._locked(d):
            vault._housekeeping(d)
        self.assertTrue(linked.exists())          # a second link: a record being moved, whatever its age
        self.assertFalse(lone.exists())           # an old file with no other link is rubbish
        self.assertTrue(fresh.exists())           # a recent one may belong to a save that is running

    def test_a_cut_off_undo_is_finished_by_the_next_write_and_loses_nothing(self):
        vault.save("p/k", "first-value-0001")
        vault.save("p/k", "second-value-0002", replace=True)
        d = self.tmp_dir()
        swap = d / (vault.SWAP_PREFIX + "p@k.prev")
        os.link(d / "p@k.json", swap)                       # the state after the first rename of an undo that was killed
        os.replace(d / "p@k.prev", d / "p@k.json")
        self.assertFalse((d / "p@k.prev").exists())
        with vault._locked(d):
            vault._housekeeping(d)
        self.assertFalse(swap.exists())
        self.assertEqual(vault._read_record("p/k", prev=True)["saved"], time_today())
        vault.restore_previous("p/k")                       # the replaced record is back as a real record
        self.assertEqual(vault._load_value("p/k"), "second-value-0002")

    def test_a_failure_in_the_middle_of_an_undo_is_a_clear_error_and_loses_nothing(self):
        vault.save("p/k", "first-value-0001")
        vault.save("p/k", "second-value-0002", replace=True)
        real = os.replace
        calls = []

        def failing(a, b, *x, **k):
            calls.append(1)
            if len(calls) == 2:               # the second rename of the undo
                raise OSError(5, "Input/output error")
            return real(a, b, *x, **k)
        with mock.patch("ftask_vault.vault.os.replace", failing):
            with self.assertRaises(vault.VaultError) as cm:
                vault.restore_previous("p/k")
        self.assertIn("nothing was lost", str(cm.exception))
        with vault._locked(self.tmp_dir()):
            vault._housekeeping(self.tmp_dir())
        vault.restore_previous("p/k")
        self.assertEqual(vault._load_value("p/k"), "second-value-0002")

    def test_undo_refuses_a_link_where_the_record_should_be(self):
        vault.save("p/k", "first-value-0001")
        vault.save("p/k", "second-value-0002", replace=True)
        d = self.tmp_dir()
        os.unlink(d / "p@k.json")
        os.symlink(d / "p@k.prev", d / "p@k.json")
        with self.assertRaises(lg.LoginError):
            vault.restore_previous("p/k")
        self.assertTrue((d / "p@k.prev").exists())

    def test_the_kept_records_label_is_checked_against_its_seal(self):
        vault.save("p/k", "first-value-0001", note="one")
        vault.save("p/k", "second-value-0002", replace=True)
        p = self.tmp_dir() / "p@k.prev"
        rec = json.loads(p.read_text())
        p.write_text(json.dumps(dict(rec, origin="generated")))
        row = vault.list_meta(verify=True)[0]
        self.assertIn("problem", row["prev"])
        self.assertNotIn("origin", row["prev"])

    @helpers.linux_only
    def test_a_fifo_where_the_audit_log_goes_cannot_hang_the_listing_or_exec(self):
        vault.save("a/key", VALUE)
        os.mkfifo(self.tmp_dir() / ".exec-audit.jsonl", 0o600)
        done = {}

        def work():
            done["rows"] = vault.list_meta()
            try:
                vault.record_exec("a/key", "sh")
            except vault.VaultError as e:
                done["err"] = str(e)
        t = threading.Thread(target=work, daemon=True)
        t.start()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(done["rows"][0]["exec_count"], 0)
        self.assertIn("audit log", done["err"])


