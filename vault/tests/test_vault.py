"""The secrets store (ftask_vault/vault.py). The TPM is replaced by a key held in memory and the store lives in a
temporary folder (FTASK_VAULT_DIR), so nothing here can touch the real store."""
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import helpers
from ftask_vault import logins as lg
from ftask_vault import vault

VALUE = "sk-MARKER-7c1d9e42aa/+=&x"


def no_chip(*a, **k):
    raise AssertionError("the real security chip must never be called from a test")


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "logins"
        os.makedirs(self.dir, 0o700)
        self.patches = [mock.patch.dict(os.environ, {"FTASK_VAULT_DIR": str(self.dir)}),
                        mock.patch.object(lg, "_seal_new_key", no_chip),
                        mock.patch.object(lg, "_unseal", no_chip),
                        mock.patch.object(lg, "_tpm", no_chip)]
        for p in self.patches:
            p.start()
        lg._key_cache.clear()
        self.assertEqual(vault.store_dir(), self.dir / "values")
        self.add_key()

    def add_key(self):
        for n in lg.KEY_FILES:
            (self.dir / n).write_bytes(b"blob")
            os.chmod(self.dir / n, 0o600)
        lg._key_cache[str(self.dir)] = os.urandom(32)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        lg._key_cache.clear()
        self.tmp.cleanup()

    def raw(self, name):
        return (self.dir / "values" / (name.replace("/", "@") + ".json")).read_text()

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = lg.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class StoreTest(VaultCase):
    @helpers.linux_only
    def test_saved_value_is_sealed_and_reads_back(self):
        m = vault.save("acme/api-key", VALUE, note="QuickBooks token key")
        self.assertEqual((m["name"], m["origin"], m["env"]), ("acme/api-key", "human", "ACME_API_KEY"))
        self.assertNotIn("value", m)
        raw = self.raw("acme/api-key")
        self.assertNotIn(VALUE, raw)
        self.assertNotIn("MARKER", raw)
        self.assertEqual(vault._load_value("acme/api-key"), VALUE)
        p = self.dir / "values" / "acme@api-key.json"
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.dir / "values").st_mode), 0o700)

    def test_no_sealed_key_means_nothing_is_written(self):
        for n in lg.KEY_FILES:
            os.unlink(self.dir / n)
        lg._key_cache.clear()
        with self.assertRaises(lg.NoKey):
            vault.save("a", VALUE)
        with self.assertRaises(lg.NoKey):
            vault.create("b")
        self.assertFalse((self.dir / "values").exists())

    def test_names(self):
        for bad in ("", "A", "a/", "/a", "a//b", "a/b/c/d", "../x", "a b", "a@b", "a/../b", 5, None):
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                vault.validate_name(bad)
        for good in ("a", "acme/api-key", "acme/metrics/token", "x.y_z-1"):
            self.assertEqual(vault.validate_name(good), good)

    def test_listing_shows_no_value_and_needs_no_key(self):
        vault.save("p/one", VALUE, note="n1")
        vault.create("two")
        lg._key_cache.clear()  # the patched chip would fail the test if listing asked for the key
        rows = vault.list_meta()
        self.assertEqual([r["name"] for r in rows], ["p/one", "two"])
        self.assertNotIn("MARKER", json.dumps(rows))
        self.assertEqual(lg.list_meta(), [])  # the logins list does not see the secrets folder

    def test_tampering_is_refused(self):
        vault.save("k", VALUE, note="old note")
        p = self.dir / "values" / "k.json"
        rec = json.loads(p.read_text())
        for field, new in (("note", "new note"), ("origin", "generated"), ("saved", "2020-01-01")):
            bad = dict(rec, **{field: new})
            p.write_text(json.dumps(bad))
            with self.assertRaises(vault.VaultError, msg=field) as cm:
                vault._load_value("k")
            self.assertNotIn("MARKER", str(cm.exception))
        swapped = dict(rec, name="other")
        (self.dir / "values" / "other.json").write_text(json.dumps(swapped))
        os.chmod(self.dir / "values" / "other.json", 0o600)
        with self.assertRaises(vault.VaultError):
            vault._load_value("other")
        p.write_text(json.dumps(rec))
        self.assertEqual(vault._load_value("k"), VALUE)

    def test_a_copied_file_under_another_name_does_not_open(self):
        vault.save("k", VALUE)
        src = self.dir / "values" / "k.json"
        dst = self.dir / "values" / "k2.json"
        dst.write_text(src.read_text())
        os.chmod(dst, 0o600)
        with self.assertRaises(vault.VaultError):
            vault._load_value("k2")

    @helpers.linux_only
    def test_loose_permissions_and_links_are_refused(self):
        vault.save("k", VALUE)
        p = self.dir / "values" / "k.json"
        os.chmod(p, 0o644)
        with self.assertRaises(lg.Unsafe):
            vault._load_value("k")
        os.chmod(p, 0o600)
        link = self.dir / "values" / "l.json"
        os.symlink(p, link)
        with self.assertRaises(lg.Unsafe):
            vault._load_value("l")

    def test_replace_must_be_explicit_and_keeps_the_note(self):
        vault.save("k", VALUE, note="keep me")
        with self.assertRaises(lg.Exists):
            vault.save("k", "another-value-123")
        m = vault.save("k", "another-value-123", replace=True)
        self.assertEqual(m["note"], "keep me")
        self.assertEqual(vault._load_value("k"), "another-value-123")

    def test_create_never_returns_the_value_and_refuses_an_existing_name(self):
        m = vault.create("gen/key", kind="base64", size=32, note="app key")
        v = vault._load_value("gen/key")
        self.assertEqual(len(v), 44)
        self.assertNotIn(v, json.dumps(m))
        with self.assertRaises(lg.Exists):
            vault.create("gen/key")
        vault.save("typed", VALUE)
        with self.assertRaises(lg.Exists):
            vault.create("typed")
        self.assertEqual(vault._load_value("typed"), VALUE)

    def test_roll_changes_generated_values_only(self):
        vault.create("gen", kind="hex")
        before = vault._load_value("gen")
        m = vault.roll("gen")
        after = vault._load_value("gen")
        self.assertNotEqual(before, after)
        self.assertEqual((m["origin"], m["kind"], len(after)), ("generated", "hex", 64))
        vault.save("typed", VALUE)
        with self.assertRaises(lg.Invalid):
            vault.roll("typed")
        self.assertEqual(vault._load_value("typed"), VALUE)
        with self.assertRaises(lg.NotFound):
            vault.roll("missing")

    def test_generated_kinds(self):
        self.assertEqual(len(vault.generate_value("hex", 16)), 32)
        self.assertRegex(vault.generate_value("token", 32), r"^[A-Za-z0-9_-]{40,}$")
        self.assertGreaterEqual(len(vault.generate_value("password", 24)), 24)
        for kind, n in (("nope", 32), ("hex", 8), ("hex", 100000)):
            with self.assertRaises(lg.Invalid):
                vault.generate_value(kind, n)

    def test_a_write_that_must_not_replace_never_overwrites_a_file_that_appeared_since(self):
        vault.save("k", VALUE)
        with mock.patch.object(vault, "exists", return_value=False):  # the other writer got in after the caller looked
            with self.assertRaises(lg.Exists):
                vault.save("k", "another-value-123")
            with self.assertRaises(lg.Exists):
                vault.create("k")
        self.assertEqual(vault._load_value("k"), VALUE)
        self.assertEqual(sorted(p.name for p in (self.dir / "values").iterdir() if p.name != ".lock"), ["k.json"])  # no temp file left behind

    def test_a_pasted_value_loses_its_surrounding_whitespace(self):
        vault.save("k", "  " + VALUE + "\r\n")
        self.assertEqual(vault._load_value("k"), VALUE)
        with self.assertRaises(lg.Invalid):
            vault.save("blank", " \n\t ")

    def test_history_line_names_the_secret_and_how_to_use_it(self):
        line = vault.describe(vault.save("acme/api-key", VALUE))
        self.assertEqual(line, "secret saved: acme/api-key (typed by the human); "
                               "use it with: ftask-vault exec acme/api-key -- COMMAND (variable $ACME_API_KEY)")
        self.assertIn("(generated)", vault.describe(vault.create("gen")))
        self.assertNotIn(VALUE, line)

    def test_a_value_that_exec_could_not_hide_or_use_is_refused_on_save(self):
        for bad in ("a\x01b", "a\x7fb", "x\ud800y", "x" * 9000):
            with self.assertRaises(lg.Invalid, msg=repr(bad)):
                vault.save("k", bad)
        vault.save("tabs", "a\tb\nc-" + VALUE)
        big = "\u20ac" * vault.LIMITS["value"]  # the largest value, every character 3 bytes
        vault.save("big", big)
        self.assertEqual(vault._load_value("big"), big)
        with self.assertRaises(lg.Invalid):
            vault.save("k", VALUE, note="the token is " + VALUE)
        with self.assertRaises(lg.Invalid):
            vault.save(VALUE.lower().replace("/", "").replace("+", "").replace("=", "").replace("&", ""), VALUE.lower().replace("/", "").replace("+", "").replace("=", "").replace("&", ""))
        self.assertFalse(vault.exists("k"))

    @helpers.linux_only
    def test_a_fifo_in_the_folder_does_not_hang_listing_or_replacing(self):
        import threading
        vault.save("ok", VALUE)
        os.mkfifo(self.dir / "values" / "evil.json", 0o600)
        done = []
        t = threading.Thread(target=lambda: done.append((vault.list_meta(), self._replace_fifo())), daemon=True)
        t.start()
        t.join(5)
        self.assertTrue(done, "listing or replacing blocked on a FIFO")
        rows = {m["name"]: m for m in done[0][0]}
        self.assertIn("problem", rows["evil"])
        self.assertEqual(done[0][1], "refused")

    def _replace_fifo(self):
        try:
            vault.save("evil", VALUE, replace=True)
        except lg.Unsafe:
            return "refused"
        return "saved"

    def test_roll_refuses_a_record_whose_header_was_edited_to_say_generated(self):
        vault.save("typed", VALUE)
        p = self.dir / "values" / "typed.json"
        rec = json.loads(p.read_text())
        forged = json.dumps(dict(rec, origin="generated", kind="token"))
        p.write_text(forged)
        with self.assertRaises(vault.VaultError) as cm:
            vault.roll("typed")
        self.assertIn("damaged", str(cm.exception))
        self.assertEqual(p.read_text(), forged)  # nothing was written

    def test_roll_does_not_overwrite_a_value_the_human_saved_while_it_was_rolling(self):
        vault.create("gen")
        real = vault.generate_value

        def human_replaces_first(*a, **k):
            vault.save("gen", VALUE, replace=True)
            return real(*a, **k)
        with mock.patch.object(vault, "generate_value", human_replaces_first):
            with self.assertRaises(lg.Invalid):
                vault.roll("gen")
        self.assertEqual(vault._load_value("gen"), VALUE)

    def test_delete(self):
        vault.save("p/k", VALUE)
        self.assertTrue(vault.delete("p/k"))
        self.assertFalse(vault.delete("p/k"))
        self.assertFalse(vault.exists("p/k"))


class ScrubTest(unittest.TestCase):
    def test_a_value_with_windows_line_ends_stays_hidden_after_a_text_read(self):
        value = "FIRST-DUMMY\r\nSECOND-DUMMY\nTHIRD-DUMMY"
        read = value.replace("\r\n", "\n")
        for text in (value, read, read.replace("\n", "\r\n")):
            s = vault.Scrubber({"k": value})
            self.assertEqual(s.feed(text.encode()) + s.end(), b"[secret k]")

    def test_every_form_is_replaced(self):
        import base64
        import urllib.parse
        s = vault.Scrubber({"n": VALUE})
        raw = VALUE.encode()
        data = b"|".join([raw, base64.b64encode(raw), base64.urlsafe_b64encode(raw).rstrip(b"="),
                          urllib.parse.quote(VALUE, safe="").encode(), raw.hex().encode(), json.dumps(VALUE).encode()])
        out = s.feed(data) + s.end()
        self.assertEqual(out.count(b"[secret n]"), 6)
        self.assertNotIn(b"MARKER", out)
        self.assertNotIn(raw.hex().encode()[:20], out)

    def test_a_value_cut_across_reads_is_still_replaced(self):
        raw = VALUE.encode()
        for cut in range(1, len(raw)):
            s = vault.Scrubber({"n": VALUE})
            out = s.feed(b"before " + raw[:cut]) + s.feed(raw[cut:] + b" after") + s.end()
            self.assertEqual(out, b"before [secret n] after", cut)
        s = vault.Scrubber({"n": VALUE})
        out = b"".join(s.feed(bytes([b])) for b in b"x" + raw * 3 + b"y") + s.end()
        self.assertEqual(out, b"x" + b"[secret n]" * 3 + b"y")

    def test_ordinary_output_is_untouched(self):
        s = vault.Scrubber({"n": VALUE})
        data = os.urandom(5000) + b"\nplain text\n"
        self.assertEqual(s.feed(data[:100]) + s.feed(data[100:]) + s.end(), data)

    def test_a_value_inside_a_larger_base64_text_is_replaced_at_every_alignment(self):
        """Oracle: every base64 character that lies wholly inside the value's bytes is replaced; what is kept is byte-exact."""
        import base64
        for value in (VALUE, "abcdef", "a+b/c?dEFGHIJ"):
            for prefix in (b"", b"u:", b"us:", b"user:"):
                for suffix in (b"", b"x", b"xy", b"\n"):
                    for enc in (base64.b64encode, base64.urlsafe_b64encode):
                        data = enc(prefix + value.encode() + suffix)
                        first = -(-len(prefix) * 8 // 6)
                        last = (len(prefix) + len(value.encode())) * 8 // 6
                        s = vault.Scrubber({"n": value})
                        got = s.feed(data[:7]) + s.feed(data[7:]) + s.end()
                        before, mark, after = got.partition(b"[secret n]")
                        self.assertEqual(mark, b"[secret n]", (value, prefix, suffix, data))
                        self.assertTrue(data.startswith(before) and data.endswith(after) and b"[secret n]" not in after, got)
                        self.assertLessEqual(len(before), first, got)  # every character inside the value is gone
                        self.assertGreaterEqual(len(data) - len(after), last, got)

    def test_overlapping_values_cut_between_reads_do_not_leak_the_longer_one(self):
        a, b = "AAAAAAAA", "xx-AAAAAAAA-BBBBBBBB"
        for cut in range(1, len(b"outer-" + b.encode() + b"-tail")):
            data = b"outer-" + b.encode() + b"-tail"
            s = vault.Scrubber({"a": a, "b": b})
            self.assertEqual(s.feed(data[:cut]) + s.feed(data[cut:]) + s.end(), b"outer-[secret b]-tail", cut)
        s = vault.Scrubber({"a": a, "b": b})
        self.assertEqual(s.feed(b"1 AAAAAAAA 2") + s.end(), b"1 [secret a] 2")  # the short one alone is still replaced

    def test_one_value_cut_between_its_own_forms_leaves_no_fragment(self):
        import base64
        raw = VALUE.encode()
        data = base64.b64encode(raw)
        for cut in range(1, len(data)):
            s = vault.Scrubber({"n": VALUE})
            self.assertEqual(s.feed(data[:cut]) + s.feed(data[cut:]) + s.end(), b"[secret n]", cut)

    def test_output_that_cannot_be_part_of_a_value_is_passed_on_at_once(self):
        s = vault.Scrubber({"n": VALUE})
        self.assertEqual(s.feed(b"Continue? [y/N] "), b"Continue? [y/N] ")
        self.assertEqual(s.end(), b"")
        self.assertEqual(s.feed(b"abc " + VALUE.encode()[:5]), b"abc ")  # only the start of a possible value is held

    def test_json_escapes_of_other_languages_are_replaced(self):
        for enc in (json.dumps(VALUE, ensure_ascii=False)[1:-1], VALUE.replace("&", "\\u0026").replace("/", "\\/"),
                    VALUE.replace("&", "\\u0026"), VALUE.replace("/", "\\/")):
            s = vault.Scrubber({"n": VALUE})
            self.assertEqual(s.feed(('{"token":"%s"}' % enc).encode()) + s.end(), b'{"token":"[secret n]"}', enc)
        s = vault.Scrubber({"n": "a<b>&c/d\u00e9\"q"})
        for enc in ('a\\u003cb\\u003e\\u0026c/d\\u00e9\\"q', 'a<b>&c\\/d\u00e9\\"q'):
            s = vault.Scrubber({"n": "a<b>&c/d\u00e9\"q"})
            self.assertEqual(s.feed(enc.encode()) + s.end(), b"[secret n]", enc)

    def test_a_value_inside_the_marker_text_does_not_loop(self):
        s = vault.Scrubber({"secret": "secret"})
        out = s.feed(b"a secret b") + s.feed(b" c") + s.end()
        self.assertEqual(out, b"a secret b c")


class ExecTest(VaultCase):
    def run_cmd(self, bindings, argv):
        out, err = io.BytesIO(), io.BytesIO()
        code = vault.run(vault.parse_bindings(bindings), argv, stdout=out, stderr=err)
        return code, out.getvalue(), err.getvalue()

    @helpers.linux_only
    def test_the_command_gets_the_value_and_the_output_hides_it(self):
        vault.save("acme/api-key", VALUE)
        code, out, err = self.run_cmd(["acme/api-key"], [sys.executable, "-c", (
            "import os,sys,base64\n"
            "v=os.environ['ACME_API_KEY']\n"
            "print('len', len(v)); print('raw', v); print('b64', base64.b64encode(v.encode()).decode())\n"
            "sys.stderr.write('err ' + v + '\\n'); sys.exit(3)\n")])
        self.assertEqual(code, 3)
        self.assertIn(f"len {len(VALUE)}".encode(), out)
        self.assertIn(b"raw [secret acme/api-key]", out)
        self.assertIn(b"b64 [secret acme/api-key]", out)
        self.assertEqual(err, b"err [secret acme/api-key]\n")
        self.assertNotIn(b"MARKER", out + err)

    @helpers.linux_only
    def test_own_variable_name_and_two_secrets(self):
        vault.save("a", VALUE)
        vault.create("b")
        code, out, _ = self.run_cmd(["a=TOKEN", "b"], [sys.executable, "-c",
                                    "import os; print(os.environ['TOKEN'] == os.environ['B'], os.environ['TOKEN'], os.environ['B'])"])
        self.assertEqual((code, out), (0, b"False [secret a] [secret b]\n"))

    def test_the_value_is_not_left_in_our_own_environment(self):
        vault.save("a", VALUE)
        self.run_cmd(["a"], [sys.executable, "-c", "pass"])
        self.assertNotIn(VALUE, os.environ.values())

    @helpers.linux_only
    def test_a_command_killed_by_a_signal_gives_the_shell_exit_code(self):
        vault.save("a", VALUE)
        code, _, _ = self.run_cmd(["a"], [sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"])
        self.assertEqual(code, 128 + 15)

    def test_a_form_of_the_value_inside_the_marker_text_is_refused(self):
        vault.save("x/7a7a7a7a7a7a", "zzzzzz")  # the hex form of the value is part of the marker "[secret x/7a7a7a7a7a7a]"
        with self.assertRaises(lg.Invalid):
            self.run_cmd(["x/7a7a7a7a7a7a"], [sys.executable, "-c", "pass"])

    def test_a_reader_that_goes_away_stops_the_command_instead_of_hanging_it(self):
        import threading

        class Gone:
            def write(self, data):
                raise BrokenPipeError

            def flush(self):
                pass
        vault.save("a", VALUE)
        result = []
        child = "import sys\nwhile True:\n    sys.stdout.buffer.write(b'x' * 65536)\n    sys.stdout.buffer.flush()"
        t = threading.Thread(target=lambda: result.append(vault.run(vault.parse_bindings(["a"]), [sys.executable, "-c", child],
                                                                    stdout=Gone(), stderr=io.BytesIO())), daemon=True)
        t.start()
        t.join(15)
        self.assertTrue(result, "exec hung after its output reader went away")
        self.assertNotEqual(result[0], 0)

    def test_a_slow_reader_of_the_output_loses_nothing(self):
        import time

        class Slow(io.BytesIO):
            def write(self, data):
                if not self.getvalue():
                    time.sleep(4)  # longer than any wait ftask-vault may put on its own account
                return super().write(data)
        vault.save("a", VALUE)
        out = Slow()
        code = vault.run(vault.parse_bindings(["a"]), [sys.executable, "-c", "import sys; sys.stdout.write('y' * 100000)"],
                         stdout=out, stderr=io.BytesIO())  # more than one pipe buffer, less than two: the command exits while we are still stuck
        self.assertEqual((code, out.getvalue()), (0, b"y" * 100000))

    def test_output_is_not_held_back_by_a_leftover_background_process(self):
        import time
        vault.save("a", VALUE)
        t0 = time.monotonic()
        code, out, err = self.run_cmd(["a"], ["sh", "-c", "sleep 3 & echo hi"])
        self.assertLess(time.monotonic() - t0, 2.5)
        self.assertEqual((code, out), (0, b"hi\n"))

    def test_refusals(self):
        vault.save("a", VALUE)
        vault.save("tiny", "abc")
        for specs in (["a=PATH"], ["a=LD_PRELOAD"], ["a=PYTHONPATH"], ["a=1BAD"], ["a=X", "tiny=X"], [], ["Bad Name"]):
            with self.assertRaises(lg.Invalid, msg=specs):
                vault.parse_bindings(specs)
        with self.assertRaises(lg.Invalid):
            self.run_cmd(["tiny"], [sys.executable, "-c", "pass"])
        with self.assertRaises(lg.NotFound):
            self.run_cmd(["missing"], [sys.executable, "-c", "pass"])
        with self.assertRaises(lg.Invalid):
            self.run_cmd(["a"], ["/nonexistent/command-xyz"])
        with self.assertRaises(lg.Invalid):
            self.run_cmd(["a"], [])


class ExecSubprocessTest(VaultCase):
    """`ftask-vault exec` as an agent runs it: a separate process, real pipes, a command that is not Python. The child
    process gets the in-memory test key (it has no chip) and patches the same three calls as these tests do."""

    CHILD = (
        "import os, sys\n"
        "from unittest import mock\n"
        "from ftask_vault import logins as lg\n"
        "lg._key_cache[os.environ['TEST_DIR']] = bytes.fromhex(os.environ['TEST_KEY'])\n"
        "sys.exit(lg.main(sys.argv[1:]))\n")

    def ftask_vault(self, *argv, extra_path=None):
        env = dict(os.environ, FTASK_VAULT_DIR=str(self.dir), TEST_DIR=str(self.dir),
                   TEST_KEY=lg._key_cache[str(self.dir)].hex(), PYTHONPATH=os.environ["PYTHONPATH"])
        if extra_path:
            env["PATH"] = str(extra_path) + os.pathsep + env["PATH"]
        import subprocess
        return subprocess.run([sys.executable, "-c", self.CHILD, *argv], capture_output=True, env=env, timeout=60,
                              stdin=subprocess.DEVNULL)

    def fake_flyctl(self):
        import textwrap
        bin_dir = Path(self.tmp.name) / "bin"
        bin_dir.mkdir()
        script = bin_dir / "flyctl"
        script.write_text(textwrap.dedent("""\
            #!/bin/sh
            # a stand-in for flyctl: uses the token the way it does and, like a verbose HTTP client, echoes it
            printf 'Authorization: Bearer %s\\n' "$FLY_API_TOKEN"
            printf 'basic %s\\n' "$(printf 'deploy:%s' "$FLY_API_TOKEN" | base64 | tr -d '\\n')"
            printf 'app list for token ' ; printf '%.10s' "$FLY_API_TOKEN"; sleep 0.3; printf '%s\\n' "${FLY_API_TOKEN#??????????}"
            printf 'error: bad token %s\\n' "$FLY_API_TOKEN" >&2
            test "$1" = status
            """))
        script.chmod(0o755)
        return bin_dir

    @helpers.linux_only
    def test_an_agent_runs_flyctl_with_the_token_and_never_sees_it(self):
        token = "fo1_ZQ-MARKER-fly-token-7741"
        vault.save("acme/fly-root-token", token, note="flyctl")
        bin_dir = self.fake_flyctl()
        ok = self.ftask_vault("exec", "acme/fly-root-token=FLY_API_TOKEN", "--", "flyctl", "status", extra_path=bin_dir)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        mark = b"[secret acme/fly-root-token]"
        self.assertEqual(ok.stdout.count(mark), 3, ok.stdout)  # bearer header, the Basic auth blob, the value cut across two writes
        self.assertIn(b"Authorization: Bearer " + mark, ok.stdout)
        self.assertEqual(ok.stderr, b"error: bad token " + mark + b"\n")
        self.assertNotIn(b"MARKER", ok.stdout + ok.stderr)
        bad = self.ftask_vault("exec", "acme/fly-root-token=FLY_API_TOKEN", "--", "flyctl", "other", extra_path=bin_dir)
        self.assertEqual(bad.returncode, 1)  # the command's own exit code comes back

    @helpers.linux_only
    def test_terminating_ftask_vault_stops_the_command(self):
        import signal
        import subprocess
        import time
        vault.save("a", VALUE)
        pidfile = Path(self.tmp.name) / "child.pid"
        env = dict(os.environ, FTASK_VAULT_DIR=str(self.dir), TEST_DIR=str(self.dir), TEST_KEY=lg._key_cache[str(self.dir)].hex(),
                   PYTHONPATH=os.environ["PYTHONPATH"])
        p = subprocess.Popen([sys.executable, "-c", self.CHILD, "exec", "a", "--", "sh", "-c", f"echo $$ > {pidfile}; exec sleep 60"],
                             env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for _ in range(100):
                if pidfile.exists() and pidfile.read_text().strip():
                    break
                time.sleep(0.1)
            child = int(pidfile.read_text())
            p.send_signal(signal.SIGTERM)
            code = p.wait(15)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            for f in (p.stdout, p.stderr):
                f.close()
        self.assertEqual(code, 128 + 15)
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)  # the command did not outlive ftask-vault

    def start_exec(self, *command, preexec=None):
        import subprocess
        env = dict(os.environ, FTASK_VAULT_DIR=str(self.dir), TEST_DIR=str(self.dir), TEST_KEY=lg._key_cache[str(self.dir)].hex(),
                   PYTHONPATH=os.environ["PYTHONPATH"])
        return subprocess.Popen([sys.executable, "-c", self.CHILD, "exec", "a", "--", *command], env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=preexec)

    def finish(self, p):
        out, err = p.communicate(timeout=30)
        return p.returncode, out, err

    @helpers.linux_only
    def test_a_hangup_does_not_stop_a_command_started_with_nohup_but_a_second_sigterm_kills_a_stubborn_one(self):
        import signal
        import time
        vault.save("a", VALUE)
        p = self.start_exec("sh", "-c", "sleep 1.5; echo finished", preexec=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        time.sleep(1.0)
        p.send_signal(signal.SIGHUP)
        self.assertEqual(self.finish(p)[:2], (0, b"finished\n"))
        pidfile = Path(self.tmp.name) / "stubborn.pid"
        p = self.start_exec("sh", "-c", f"trap '' TERM; echo $$ > {pidfile}; while true; do sleep 0.2; done")
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.1)
        p.send_signal(signal.SIGTERM)
        time.sleep(1.0)
        self.assertIsNone(p.poll(), "the first SIGTERM was meant to be ignored by the command")
        p.send_signal(signal.SIGTERM)
        self.assertEqual(self.finish(p)[0], 128 + 9)

    @helpers.linux_only
    def test_a_signal_that_comes_while_the_command_starts_stops_the_command_too(self):
        import signal
        import subprocess
        vault.save("a", VALUE)
        real = subprocess.Popen
        before = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            def popen(*a, **k):
                p = real(*a, **k)
                os.kill(os.getpid(), sig)   # the command runs, and run has not got it yet
                return p
            with mock.patch.object(vault.subprocess, "Popen", popen):
                self.assertEqual(vault.run([("a", "A")], ["sleep", "30"]), 128 + 15)
        with self.assertRaises(vault.Invalid):
            vault.run([("a", "A")], ["no-such-command-here"])
        self.assertEqual((signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)), before)

    def test_the_other_commands_never_print_the_value(self):
        token = "fo1_ZQ-MARKER-fly-token-7741"
        vault.save("acme/fly-root-token", token)
        seen = b""
        for argv in (("secret", "list"), ("secret", "show", "acme/fly-root-token"), ("secret", "new", "gen/a"),
                     ("secret", "roll", "gen/a"), ("secret", "set", "x"), ("secret", "rm", "acme/fly-root-token")):
            p = self.ftask_vault(*argv)
            seen += p.stdout + p.stderr
        self.assertNotIn(b"MARKER", seen)
        self.assertNotIn(vault._load_value("gen/a").encode(), seen)
        self.assertFalse(vault.exists("x"))  # `set` refuses without a terminal
        self.assertEqual(vault._load_value("acme/fly-root-token"), token)  # and `rm` refused a typed-in secret


class CliTest(VaultCase):
    def test_new_list_show_roll_rm_never_print_a_value(self):
        code, out, err = self.cli("secret", "new", "acme/tenant-key", "--kind", "base64", "--note", "token key")
        self.assertEqual((code, err), (0, ""))
        value = vault._load_value("acme/tenant-key")
        seen = out
        for argv in (("secret", "list"), ("secret", "show", "acme/tenant-key"), ("secret", "roll", "acme/tenant-key")):
            code, out, err = self.cli(*argv)
            self.assertEqual(code, 0, argv)
            seen += out + err
        self.assertNotIn(value, seen)
        self.assertNotIn(vault._load_value("acme/tenant-key"), seen)
        self.assertIn("ACME_TENANT_KEY", seen)
        self.assertEqual(self.cli("secret", "rm", "acme/tenant-key")[0], 0)
        code, out, err = self.cli("secret", "show", "acme/tenant-key")
        self.assertEqual(code, 1)
        self.assertIn("no stored secret", err)

    def test_an_agent_cannot_remove_a_typed_secret_and_make_its_own_under_the_name(self):
        vault.save("acme/fly-root-token", VALUE)
        code, out, err = self.cli("secret", "rm", "acme/fly-root-token")
        self.assertEqual(code, 1)
        self.assertIn("only they remove it", err)
        code, out, err = self.cli("secret", "new", "acme/fly-root-token")
        self.assertEqual(code, 1)
        self.assertEqual(vault._load_value("acme/fly-root-token"), VALUE)
        vault.create("agent/made")
        self.assertEqual(self.cli("secret", "rm", "agent/made")[0], 0)
        self.assertFalse(vault.exists("agent/made"))
        self.assertEqual(self.cli("secret", "rm", "agent/made"), (0, "nothing to remove\n", ""))

    def test_rm_waits_for_the_write_lock_and_checks_the_seal(self):
        import threading
        import time
        vault.create("agent/made")
        done = []
        with vault._locked(vault.store_dir()):  # a human save is in progress
            t = threading.Thread(target=lambda: done.append(vault.delete_generated("agent/made")), daemon=True)
            t.start()
            time.sleep(0.5)
            self.assertFalse(done, "rm did not wait for the write lock")
        t.join(5)
        self.assertEqual(done, [None])
        vault.save("typed", VALUE)  # its header edited to say generated: the seal no longer matches
        typed = self.dir / "values" / "typed.json"
        typed.write_text(json.dumps(dict(json.loads(typed.read_text()), origin="generated", kind="token")))
        self.assertEqual(self.cli("secret", "rm", "typed")[0], 1)
        self.assertTrue(typed.exists())

    @helpers.linux_only
    def test_set_needs_a_terminal_and_an_explicit_replace(self):
        vault.save("k", VALUE)
        tty = mock.Mock()
        tty.isatty.return_value = True
        with mock.patch.object(sys, "stdin", tty), mock.patch("getpass.getpass", return_value="a-new-typed-value-1"):
            code, out, err = self.cli("secret", "set", "k")
            self.assertEqual(code, 1)
            self.assertIn("--replace", err)
            self.assertEqual(vault._load_value("k"), VALUE)
            code, out, err = self.cli("secret", "set", "k", "--replace")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(vault._load_value("k"), "a-new-typed-value-1")
            self.assertNotIn("a-new-typed-value-1", out)

    def test_set_needs_a_terminal(self):
        with mock.patch.object(sys, "stdin", io.StringIO(VALUE + "\n")):
            code, out, err = self.cli("secret", "set", "x")
        self.assertEqual(code, 1)
        self.assertFalse(vault.exists("x"))
        self.assertNotIn("MARKER", out + err)

    def test_exec_usage_and_the_logins_commands_still_work(self):
        code, out, err = self.cli("exec", "a")
        self.assertEqual(code, 1)
        self.assertIn("usage", err)
        code, out, err = self.cli("list")
        self.assertEqual(code, 0)
        self.assertIn("no stored logins yet", out)


if __name__ == "__main__":
    unittest.main()
