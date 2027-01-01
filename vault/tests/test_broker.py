"""The broker over its unix socket: who may talk to it, what the agents' operations can and cannot do, exec under the allowlist
(clean environment, scrubbed output, limits, audit, alarms), the human-only operations, and the locked state."""
import json
import os
import shutil
import socket
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from ftask_vault import broker as bk
from ftask_vault import brokerclient as bc
from ftask_vault import logins as lg
from ftask_vault import vault
from wallhelp import PASSPHRASE, WallCase, allow

NAME = "acme/fly-root-token"
VAR = "ACME_FLY_ROOT_TOKEN"
VALUE = "fo1_MARKER-3f9c0a7e55d2-VALUE"
PRINTENV = {"exe": "/usr/bin/printenv", "sub": [], "flags": {}, "positional": 1}
SLEEP = {"exe": "/usr/bin/sleep", "sub": [], "flags": {}, "positional": 1}
ECHO = {"exe": "/usr/bin/echo", "sub": [], "flags": {}, "positional": 3}


class BrokerCase(WallCase):
    policy_doc = {"version": 1, "secrets": {**allow(NAME, PRINTENV, SLEEP, ECHO), **allow("generated/*", PRINTENV, ECHO, env=["GEN_KEY"])}}

    def setUp(self):
        super().setUp()
        self.human_saves(NAME, VALUE, "flyctl deploy token")

    def raw(self, op, **kw):
        return bc.call(op, **kw)

    def refused(self, op, code=None, **kw):
        with self.assertRaises(bc.BrokerRefused) as cm:
            bc.call(op, **kw)
        if code:
            self.assertEqual(cm.exception.code, code, str(cm.exception))
        return str(cm.exception)

    def files(self):
        return sorted(p.name for p in (self.cfg.store / "values").iterdir() if not p.name.startswith("."))


class AccessTest(BrokerCase):
    def test_a_uid_not_in_the_allowlist_is_refused_and_audited(self):
        self.broker.cfg.allowed_uids = {os.getuid() + 1}
        self.assertEqual(self.refused("list", "uid"), "this user may not use the secrets broker")
        self.assertTrue(any(r["kind"] == "refused-uid" and r["uid"] == os.getuid() for r in self.broker.audit_log.rows()))

    def test_there_is_no_operation_that_returns_or_writes_a_value(self):
        for op in ("get", "value", "save", "set", "replace", "delete", "restore", "unlock", "read", "import", "dump"):
            self.refused(op, "bad-request")
        self.assertEqual(set(bk.AGENT_OPS), {"ping", "status", "list", "show", "new", "roll", "rm", "alarms", "exec"})

    def test_list_and_show_carry_metadata_only(self):
        res = self.raw("list")
        text = json.dumps(res)
        self.assertNotIn(VALUE, text)
        row = res["secrets"][0]
        self.assertEqual((row["name"], row["origin"], row["verified"], row["env"]), (NAME, "human", True, VAR))
        self.assertTrue(row["allowed"][0].startswith("/usr/bin/printenv"))
        self.assertNotIn(VALUE, json.dumps(self.raw("show", name=NAME)))

    def test_malformed_requests(self):
        for payload in (b"not json\n", b"[1]\n", b"x" * (bk.MAX_REQUEST + 10) + b"\n", b'{"op":"list"}'):
            s = socket.socket(socket.AF_UNIX)
            s.connect(self.sock)
            s.sendall(payload)
            s.shutdown(socket.SHUT_WR)
            reply = s.makefile("rb").readline()
            s.close()
            self.assertFalse(json.loads(reply)["ok"], payload[:20])

    def test_an_internal_error_never_shows_its_text(self):
        with mock.patch.object(bk.Broker, "op_list", side_effect=RuntimeError("path /secret/thing " + VALUE)):
            msg = self.refused("list", "internal")
        self.assertEqual(msg, "internal error")


class GeneratedSecretTest(BrokerCase):
    def test_new_roll_rm_a_generated_secret_without_ever_returning_it(self):
        m = self.raw("new", name="generated/key", kind="token", size=32, note="made by a test")["secret"]
        self.assertEqual((m["origin"], m["kind"]), ("generated", "token"))
        before = vault._load_value("generated/key")
        self.assertNotIn(before, json.dumps(m))
        self.raw("roll", name="generated/key")
        self.assertNotEqual(vault._load_value("generated/key"), before)
        self.raw("rm", name="generated/key")
        self.assertNotIn("generated@key.json", self.files())

    def test_an_agent_cannot_replace_roll_or_remove_a_value_the_human_typed(self):
        self.refused("new", "exists", name=NAME)
        self.assertIn("typed in", self.refused("roll", name=NAME))
        self.assertIn("typed in", self.refused("rm", name=NAME))
        self.assertEqual(vault._load_value(NAME), VALUE)

    def test_the_number_of_secrets_is_capped(self):
        with mock.patch.object(bk, "MAX_SECRETS", len(self.files())):
            self.assertIn("most secrets", self.refused("new", "full", name="generated/one"))

    def test_creating_is_rate_limited(self):
        for i in range(20):
            self.raw("new", name=f"generated/k{i}")
        self.refused("new", "rate", name="generated/k99")

    def test_a_credential_shaped_name_is_refused(self):
        self.refused("new", name="k3x9q2m7v8w1z4t6y5u0p2r8s7d3f1")


class ExecTest(BrokerCase):
    def test_runs_an_allowed_program_with_the_value_and_scrubs_the_output(self):
        code, out, err = self.exec_([(NAME, VAR)], ["printenv", VAR])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "[secret acme/fly-root-token]")
        self.assertNotIn(VALUE, out + err)

    def test_the_command_gets_a_clean_environment_not_the_callers(self):
        with mock.patch.dict(os.environ, {"AGENT_ONLY_MARKER": "agent-marker-1", "LD_PRELOAD": "/tmp/evil.so", "PATH": "/tmp/evil:/usr/bin"}):
            code, out, _ = self.exec_([(NAME, VAR)], ["printenv"])
        self.assertEqual(code, 0)
        self.assertNotIn("agent-marker-1", out)
        self.assertNotIn("evil", out)
        names = {line.split("=", 1)[0] for line in out.splitlines()}
        self.assertEqual(names, {"PATH", "HOME", "LANG", "TERM", VAR})
        self.assertIn("HOME=" + str(self.cfg.home), out)

    def test_a_shell_cannot_be_run_even_by_path(self):
        for argv in (["sh", "-c", "echo $" + VAR], ["/bin/bash", "-c", "x"], ["python3", "-c", "1"], ["env"]):
            msg = self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=argv)
            self.assertIn("never run with a secret", msg)
            self.assertNotIn(VALUE, msg)

    def test_only_allowlisted_programs_run(self):
        self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["/usr/bin/true"])
        self.refused("exec", "denied", bindings=[["generated/none", "GEN_NONE"]], argv=["printenv"])
        self.refused("exec", "denied", bindings=[[NAME, "OTHER_VAR"]], argv=["printenv"])

    def test_a_secret_with_no_rule_runs_nothing(self):
        self.human_saves("acme/api-key", "qbo-value-1234567")
        msg = self.refused("exec", "denied", bindings=[["acme/api-key", "ACME_API_KEY"]], argv=["printenv"])
        self.assertIn("has not given it a rule", msg)

    def test_every_secret_must_allow_the_command(self):
        self.human_saves("acme/api-key", "qbo-value-1234567")
        self.refused("exec", "denied", bindings=[[NAME, VAR], ["acme/api-key", "ACME_API_KEY"]], argv=["printenv"])

    def test_the_value_does_not_appear_in_the_audit_or_the_outbox(self):
        self.exec_([(NAME, VAR)], ["printenv", VAR])
        self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["sh", "-c", VALUE])
        blob = "".join(p.read_text(errors="replace") for p in self.cfg.state.rglob("*") if p.is_file() and p.name != "human.pass")
        blob += "".join(p.read_text(errors="replace") for p in (self.cfg.store / "values").iterdir() if p.is_file())
        self.assertNotIn(VALUE, blob)

    def test_exec_is_audited_with_peer_and_the_command_without_its_arguments(self):
        self.exec_([(NAME, VAR)], ["printenv", VAR])
        rows = [r for r in vault._read_audit() if r["name"] == NAME]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["argv0"], "/usr/bin/printenv")
        self.assertEqual(rows[0]["uid"], os.getuid())
        self.assertTrue(rows[0]["chain"])
        done = [r for r in self.broker.audit_log.rows() if r["kind"] == "exec"]
        self.assertEqual(done[0]["exit"], 0)
        self.assertNotIn(VAR, json.dumps(done))

    def test_denied_attempts_are_audited_and_many_raise_an_alarm(self):
        for _ in range(bk.DENY_ALARM_COUNT + 3):
            self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["sh"])
        denied = [r for r in self.broker.audit_log.rows() if r["kind"] == "exec-denied"]
        self.assertEqual(len(denied), bk.DENY_ALARM_COUNT + 3)
        alarms = [e for e in self.raw("alarms")["entries"] if e["kind"] == "deny-alarm"]
        self.assertEqual(len(alarms), 1)
        self.assertEqual(alarms[0]["name"], f"uid-{os.getuid()}")

    def test_refusals_for_invented_names_count_against_the_caller_not_the_name(self):
        for i in range(bk.DENY_ALARM_COUNT + 1):
            self.refused("exec", "denied", bindings=[[f"made/up-{i}", "X_" + str(i)]], argv=["sh"])
        self.assertEqual(len([e for e in self.raw("alarms")["entries"] if e["kind"] == "deny-alarm"]), 1)
        self.assertEqual(len(self.broker.denied), 1)

    def test_exec_requests_are_rate_limited_per_caller(self):
        with mock.patch.object(bk, "EXEC_RATE_PER_MINUTE", 3):
            for _ in range(3):
                self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["sh"])
            self.refused("exec", "rate", bindings=[[NAME, VAR]], argv=["sh"])

    def test_more_than_twenty_execs_in_ten_minutes_raise_the_alarm_once(self):
        for _ in range(vault.EXEC_ALARM_EXECS + 3):
            self.exec_([(NAME, VAR)], ["echo", "hi"])
        alarms = [e for e in self.raw("alarms")["entries"] if e["kind"] == "exec-alarm"]
        self.assertEqual(len(alarms), 1)
        self.assertEqual((alarms[0]["name"], alarms[0]["count"]), (NAME, vault.EXEC_ALARM_EXECS + 1))
        self.assertTrue(self.raw("list")["secrets"][0]["alarm"])

    def test_a_secret_a_poller_uses_on_purpose_has_its_own_alarm_limit(self):
        self.write_policy({"version": 1, "secrets": {NAME: {"alarm_execs": 30, "commands": [ECHO]}}})
        for _ in range(25):
            self.exec_([(NAME, VAR)], ["echo", "hi"])
        self.assertEqual([e for e in self.raw("alarms")["entries"] if e["kind"] == "exec-alarm"], [])
        self.assertEqual(self.raw("list")["secrets"][0]["alarm_limit"], 30)

    def test_the_exit_code_is_passed_on(self):
        self.write_policy({"version": 1, "secrets": allow(NAME, {"exe": "/usr/bin/printenv", "sub": [], "flags": {}, "positional": 2})})
        code, out, _ = self.exec_([(NAME, VAR)], ["printenv", "NO_SUCH_VARIABLE_XYZ"])
        self.assertEqual(code, 1)

    def test_a_long_running_command_is_stopped_at_the_timeout(self):
        self.write_policy({"version": 1, "secrets": allow(NAME, SLEEP, timeout=1)})
        t0 = time.time()
        code, _, err = self.exec_([(NAME, VAR)], ["sleep", "30"])
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(code, 128 + 9)
        self.assertIn("timeout", err)

    def test_the_command_is_killed_when_the_caller_goes_away(self):
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.sock)
        s.sendall(json.dumps({"op": "exec", "bindings": [[NAME, VAR]], "argv": ["sleep", "29"]}).encode() + b"\n")

        def running():
            return subprocess.run(["pgrep", "-f", "-x", "/usr/bin/sleep 29"], capture_output=True).returncode == 0
        end = time.time() + 5
        while not running() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(running())
        s.close()
        end = time.time() + 5
        while running() and time.time() < end:
            time.sleep(0.05)
        self.assertFalse(running())

    def test_output_is_cut_off_at_the_limit(self):
        self.broker.cfg.exec_max_output = 1000
        self.write_policy({"version": 1, "secrets": allow(NAME, {"exe": "/usr/bin/yes", "sub": [], "flags": {}, "positional": 1})})
        code, out, err = self.exec_([(NAME, VAR)], ["yes", "x" * 100])
        self.assertLessEqual(len(out), 1100)
        self.assertIn("output-cap", err)

    def test_exec_will_not_run_when_the_audit_cannot_be_written(self):
        with mock.patch.object(vault, "_append_audit", side_effect=OSError(28, "No space left")):
            self.assertIn("will not run", self.refused("exec", "audit", bindings=[[NAME, VAR]], argv=["printenv", VAR]))

    def test_a_too_short_value_is_refused(self):
        self.human_saves("generated/short", "abc")
        self.refused("exec", "refused", bindings=[["generated/short", "GEN_KEY"]], argv=["printenv"])

    def test_a_template_feeds_the_value_on_standard_input_never_on_the_command_line(self):
        import hashlib
        value = 'tok"en\\with-quote-0123456'
        self.human_saves("acme/api-key", value)
        self.write_policy({"version": 1, "secrets": allow("acme/api-key", {
            "exe": "/usr/bin/sha256sum", "sub": [], "prefix_args": ["-"], "stdin": 'header = "Authorization: Bearer {value}"\n',
            "stdin_escape": "curl", "flags": {}}, env=["QBO_TOKEN"])})
        code, out, err = self.exec_([("acme/api-key", "QBO_TOKEN")], ["sha256sum"])
        self.assertEqual(code, 0, err)
        sent = 'header = "Authorization: Bearer tok\\"en\\\\with-quote-0123456"\n'.encode()
        self.assertEqual(out.split()[0], hashlib.sha256(sent).hexdigest())
        self.refused("exec", "denied", bindings=[["acme/api-key", "QBO_TOKEN"]], argv=["sha256sum", "/etc/passwd"])

    def test_a_stdin_template_takes_one_secret_only(self):
        self.human_saves("acme/api-key", "qbo-value-1234567")
        rule = {"exe": "/usr/bin/sha256sum", "sub": [], "stdin": "{value}\n", "flags": {}}
        self.write_policy({"version": 1, "secrets": {**allow("acme/api-key", rule, env=["QBO_TOKEN"]), **allow(NAME, rule)}})
        self.refused("exec", "denied", bindings=[["acme/api-key", "QBO_TOKEN"], [NAME, VAR]], argv=["sha256sum"])

    def test_the_policy_can_change_while_the_broker_runs(self):
        self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["true"])
        self.write_policy({"version": 1, "secrets": allow(NAME, {"exe": "/usr/bin/true", "sub": [], "flags": {}})})
        self.assertEqual(self.exec_([(NAME, VAR)], ["true"])[0], 0)

    def test_concurrent_commands_are_limited(self):
        self.write_policy({"version": 1, "secrets": allow(NAME, SLEEP, timeout=5)})
        self.broker.exec_slots = threading.BoundedSemaphore(1)
        t = threading.Thread(target=lambda: self.exec_([(NAME, VAR)], ["sleep", "2"]))
        t.start()
        time.sleep(0.5)
        self.refused("exec", "busy", bindings=[[NAME, VAR]], argv=["sleep", "1"])
        t.join()


class PolicyGoneTest(BrokerCase):
    def test_deleting_the_policy_revokes_everything_at_once(self):
        self.assertEqual(self.exec_([(NAME, VAR)], ["printenv", VAR])[0], 0)
        os.unlink(self.broker.cfg.policy)
        self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["printenv", VAR])


def answers(code=0, out=b"ok", kill=(0, b"ok\n")):
    """Stands in for subprocess.run in the clean-up: what the kill said, and one answer for all the rest."""
    def run(argv, **k):
        rc, said = kill if "kill -s KILL" in argv[-1] else (code, out)
        return mock.Mock(stdout=said, returncode=rc)
    return run


class ExecAccountTest(BrokerCase):
    def test_commands_start_through_setpriv_as_the_exec_account_with_no_groups_and_no_capabilities(self):
        self.broker.exec_ids = (65534, 65533)
        with mock.patch.object(bk.subprocess, "Popen", side_effect=PermissionError(1, "Operation not permitted")) as popen:
            msg = self.refused("exec", "start", bindings=[[NAME, VAR]], argv=["printenv", VAR])
        cmd = popen.call_args_list[0].args[0]
        self.assertEqual(cmd[:cmd.index("--") + 1], [bk.SETPRIV, "--reuid=65534", "--regid=65533", "--clear-groups", "--inh-caps=-all", "--ambient-caps=-all",
                                                     "--no-new-privs", "--"])
        self.assertEqual(cmd[cmd.index("--") + 1:], [os.path.realpath("/usr/bin/printenv"), VAR])
        self.assertNotIn("user", popen.call_args_list[0].kwargs)  # Popen(user=...) would leave the broker's ambient capabilities on the command
        self.assertEqual(popen.call_args_list[0].kwargs["cwd"], "/")
        self.assertNotIn(VALUE, msg)

    def test_the_setpriv_options_exist_on_this_machine(self):
        p = subprocess.run([bk.SETPRIV, "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--", "/usr/bin/grep", "^Cap", "/proc/self/status"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(bk.caps_problems(p.stdout), [])

    def test_no_exec_account_means_the_brokers_own(self):
        self.assertEqual(self.broker.wrap(["/usr/bin/true"]), ["/usr/bin/true"])

    def test_capability_sets_must_all_be_empty(self):
        clean = "CapInh:\t0000000000000000\nCapPrm:\t0000000000000000\nCapEff:\t0000000000000000\nCapBnd:\t000001ffffffffff\nCapAmb:\t0000000000000000\n"
        self.assertEqual(bk.caps_problems(clean), [])
        for key in ("CapInh", "CapPrm", "CapEff", "CapAmb"):
            dirty = clean.replace(f"{key}:\t0000000000000000", f"{key}:\t0000000000000026")
            self.assertEqual(bk.caps_problems(dirty), [f"{key} is 0000000000000026"])
        self.assertEqual(len(bk.caps_problems("")), 4)

    def test_the_exec_account_may_not_be_root_or_the_broker_itself(self):
        import pwd
        for user in ("root", pwd.getpwuid(os.getuid()).pw_name):
            with self.assertRaises(bk.BrokerError, msg=user):
                bk.Broker(bk.Config({"state_dir": str(self.tmp / "s2"), "exec_user": user, "policy": str(self.policy_path)}))
        with self.assertRaises(bk.BrokerError):
            bk.Broker(bk.Config({"state_dir": str(self.tmp / "s3"), "exec_user": "no-such-account-xyz"}))

    def test_the_broker_refuses_to_serve_without_an_exec_account(self):
        cfg = bk.Config({"state_dir": str(self.tmp / "s4"), "policy": str(self.policy_path)})
        self.assertEqual(bk.serve(cfg), 1)

    def test_the_exec_selftest_refuses_a_broker_without_an_exec_account(self):
        self.assertEqual(bk._exec_selftest(self.broker), 1)

    def test_the_exec_selftest_notices_a_command_that_runs_as_the_wrong_user(self):
        self.broker.exec_ids = (os.getuid() + 1, os.getgid())
        with self.assertRaises(bk.BrokerError) as cm:
            bk._exec_selftest(self.broker)
        self.assertIn("did not run as uid", str(cm.exception))

    def quiet(self, ipc=(), pids=()):
        """No process and no shared memory left, as far as the broker's own looks say."""
        for p in (mock.patch.object(self.broker, "exec_pids", return_value=None if pids is None else list(pids)), mock.patch.object(bk, "ipc_of_uid", return_value=None if ipc is None else list(ipc))):
            p.start()
            self.addCleanup(p.stop)

    def test_shared_memory_or_a_hidden_process_that_is_left_is_not_clean(self):
        self.broker.exec_ids = (os.getuid() + 1, os.getgid())
        for ipc, pids, want in (((), (), False), ([("-m", "3")], (), True), (None, (), True), ((), (111,), True), ((), None, True)):
            self.quiet(ipc, pids)
            with mock.patch.object(bk, "pids_of_uid", return_value=[]), mock.patch.object(bk.os, "kill") as kill, mock.patch.object(bk.time, "sleep"), \
                    mock.patch.object(bk.subprocess, "run", side_effect=answers()):
                self.broker.reap_exec_account()
            self.assertEqual((self.broker.unclean, kill.called), (want, bool(pids)), (ipc, pids))

    def test_everything_of_the_account_is_stopped_before_the_look_and_never_this_users_own(self):
        kill = ["/bin/sh", "-c", "kill -s KILL -- -1 && echo ok"]
        self.quiet()
        for uid, sent, want in ((os.getuid() + 1, True, False), (os.getuid(), False, True), (0, False, True)):
            self.broker.exec_ids = (uid, os.getgid())
            with mock.patch.object(bk, "pids_of_uid", return_value=[]), mock.patch.object(bk.subprocess, "run", side_effect=answers()) as run:
                self.broker.reap_exec_account()
            calls = [c.args[0] for c in run.call_args_list]
            self.assertEqual(([c for c in calls if c[-3:] == kill], self.broker.unclean), ([self.broker.wrap(kill)] if sent else [], want), uid)
        self.broker.exec_ids = (os.getuid() + 1, os.getgid())
        for kill in ((0, b""), (1, b""), (1, b"ok\n"), (-9, b"")):   # it did not run, or was refused
            self.broker.unclean = False
            with mock.patch.object(bk, "pids_of_uid", return_value=[]), mock.patch.object(bk.subprocess, "run", side_effect=answers(kill=kill)):
                self.broker.reap_exec_account()
            self.assertTrue(self.broker.unclean, kill)

    def test_shared_memory_that_ipcrm_passes_over_is_removed_by_its_number(self):
        self.broker.exec_ids = (os.getuid() + 1, os.getgid())
        self.quiet()
        with mock.patch.object(bk, "ipc_of_uid", side_effect=[[("-m", "3"), ("-s", "4")], []]), mock.patch.object(bk, "pids_of_uid", return_value=[]), \
                mock.patch.object(bk.subprocess, "run", side_effect=answers()) as run:
            self.broker.reap_exec_account()
        self.assertEqual((run.call_args.args[0][-5:], self.broker.unclean), (["/usr/bin/ipcrm", "-m", "3", "-s", "4"], False))

    def test_the_accounts_own_look_sees_itself_and_the_others(self):
        self.broker.exec_ids = (os.getuid(), os.getgid())
        with mock.patch.object(self.broker, "wrap", side_effect=lambda a: a):
            self.assertIn(os.getpid(), self.broker.exec_pids())
        for broken in (["/bin/false"], ["/bin/true"], ["/no/such"], ["/bin/echo", "1"], ["/bin/echo", "junk"], ["/bin/sh", "-c", "echo $$; kill -9 $$"]):
            with mock.patch.object(self.broker, "wrap", side_effect=lambda a: broken):
                self.assertIsNone(self.broker.exec_pids(), broken)
        with mock.patch.object(self.broker, "wrap", side_effect=lambda a: ["/bin/sh", "-c", "echo $$"]):
            self.assertEqual(self.broker.exec_pids(), [])

    def test_shared_memory_is_seen_by_owner_and_by_maker(self):
        t = self.tmp / "sysvipc"
        t.mkdir()
        for k in ("shm", "msg", "sem"):
            (t / k).write_text(f"  key  {k if k != 'msg' else 'msq'}id perms uid gid cuid cgid\n")
        with mock.patch.object(bk, "Path", side_effect=lambda p: t if p == "/proc/sysvipc" else Path(p)):
            self.assertEqual(bk.ipc_of_uid(4242), [])
            for k, flag, row in (("shm", "-m", "0 31 600 4242 1 7 1"), ("msg", "-q", "0 31 600 4242 1 7 1"), ("sem", "-s", "0 31 600 7 1 4242 1")):
                before = (t / k).read_text()
                (t / k).write_text(before + row + "\n")
                self.assertEqual((bk.ipc_of_uid(4242), bk.ipc_of_uid(600)), ([(flag, "31")], []))
                (t / k).write_text(before)
            (t / "msg").unlink()
            self.assertIsNone(bk.ipc_of_uid(4242))   # cannot be read
        with mock.patch.object(bk, "Path", side_effect=lambda p: self.tmp / "none"):
            self.assertEqual(bk.ipc_of_uid(4242), [])   # a kernel without it

    def test_the_account_is_swept_when_the_last_command_ends(self):
        self.broker.exec_ids = (os.getuid() + 1, os.getgid())
        self.quiet()
        killed = []
        with mock.patch.object(bk, "pids_of_uid", side_effect=[[111, 222], [222], []]) as pids, mock.patch.object(bk.os, "kill", side_effect=lambda p, s: killed.append(p)), \
                mock.patch.object(bk.os.path, "lexists", return_value=True), mock.patch.object(bk.subprocess, "run") as run:
            self.broker.reap_exec_account()
        self.assertEqual((pids.call_args.args, killed), ((os.getuid() + 1,), [111, 222, 222]))   # again until none is left
        calls = [c.args[0] for c in run.call_args_list]
        self.assertEqual(calls.pop()[-2:], ["/usr/bin/ipcrm", "--all"])
        self.assertEqual(calls.pop(0)[-1], "kill -s KILL -- -1 && echo ok")
        self.assertEqual(calls.pop(0)[-3:], ["/usr/bin/chmod", "u+rwx", str(self.broker.cfg.home)])
        opened, looked, calls = calls[::3], calls[2::3], calls[1::3]   # a folder the command closed to itself is opened before its folder is emptied
        self.assertTrue(all("/usr/bin/chmod" in c for c in opened) and all("-quit" in c for c in looked))
        self.assertEqual([c[c.index("/usr/bin/find") + 1] for c in calls], [str(self.broker.cfg.home), "/tmp", "/var/tmp", "/dev/shm", "/dev/mqueue"])
        for c in calls:   # as that account, and only its own files
            self.assertIn(f"--reuid={os.getuid() + 1}", c)
            self.assertEqual(c[c.index("-user"):], ["-user", str(os.getuid() + 1), "-delete"])

    def test_no_command_starts_while_files_of_an_earlier_one_are_left(self):
        self.broker.unclean = True
        with mock.patch.object(self.broker, "reap_exec_account") as reap:
            self.refused("exec", "busy", bindings=[[NAME, VAR]], argv=["printenv"])
            reap.assert_called_once()
        self.assertEqual(self.broker.active, 0)

        def clean():
            self.broker.unclean = False
        with mock.patch.object(self.broker, "reap_exec_account", side_effect=clean):
            for _ in range(6):   # and the refusals gave their places back
                self.assertEqual(self.exec_([(NAME, VAR)], ["printenv", VAR])[0], 0)

    def test_an_account_that_cannot_be_emptied_in_time_is_not_clean(self):
        self.broker.exec_ids = (os.getuid() + 1, os.getgid())
        self.quiet()
        for code, out, want in ((0, b"ok", False), (1, b"ok", False), (0, b"ok/tmp/left", True), (0, b"", True), (1, b"", True), (-9, b"ok", True), (127, b"", True)):
            with mock.patch.object(bk, "pids_of_uid", return_value=[]), mock.patch.object(bk.subprocess, "run", side_effect=answers(code, out)):
                self.broker.reap_exec_account()
            self.assertEqual(self.broker.unclean, want, (code, out))
        with mock.patch.object(bk, "pids_of_uid", return_value=[]), mock.patch.object(bk.subprocess, "run", side_effect=bk.subprocess.TimeoutExpired("find", 20)):
            self.broker.reap_exec_account()
        self.assertTrue(self.broker.unclean)
        with mock.patch.object(bk, "pids_of_uid", return_value=[111]), mock.patch.object(bk.os, "kill"), mock.patch.object(bk.time, "sleep"), \
                mock.patch.object(bk.subprocess, "run", side_effect=answers()):
            self.broker.reap_exec_account()   # a process that will not go
        self.assertTrue(self.broker.unclean)

    def test_the_look_for_leftovers_sees_them(self):
        """The real commands, as this user, on scratch folders. One of them is a link, as /var/tmp can be."""
        self.quiet()
        self.broker.exec_ids = (os.getuid(), os.getgid())
        bad, home = self.tmp / "exec-tmp", self.tmp / "exec-home"
        (bad / "shut").mkdir(parents=True)
        (bad / "shut" / "left").write_text("x")
        (bad / "shut").chmod(0)
        home.mkdir()
        self.broker.cfg.home = home
        (self.tmp / "link").symlink_to(bad)

        def wrap(argv):   # never this user's own shared memory
            return ["/bin/true"] if "ipcrm" in argv[0] else argv
        with mock.patch.object(self.broker, "stop_exec_account", return_value=True), \
                mock.patch.object(bk, "SHARED_TMP", (str(self.tmp / "link"), str(self.tmp / "none"))), mock.patch.object(bk, "pids_of_uid", return_value=[]):
            with mock.patch.object(self.broker, "wrap", side_effect=lambda a: ["/bin/true"] if "-delete" in a else wrap(a)):
                self.broker.reap_exec_account()
            self.assertTrue(self.broker.unclean)
            for broken in ("/bin/false", "/no/such/program"):
                self.broker.unclean = False
                with mock.patch.object(self.broker, "wrap", side_effect=lambda a: [broken]):
                    self.broker.reap_exec_account()
                self.assertTrue(self.broker.unclean, broken)
            with mock.patch.object(self.broker, "wrap", side_effect=wrap):
                self.broker.reap_exec_account()
        self.assertEqual((self.broker.unclean, list(bad.iterdir())), (False, []))

    def test_pids_of_uid_lists_this_process_for_its_own_uid(self):
        self.assertIn(os.getpid(), bk.pids_of_uid(os.getuid()))


class LockedTest(BrokerCase):
    def lock(self):
        lg._key_cache.clear()

    def test_locked_store_lists_unverified_and_runs_nothing(self):
        self.lock()
        res = self.raw("list")
        self.assertTrue(res["locked"])
        self.assertFalse(res["secrets"][0]["verified"])
        self.refused("exec", "locked", bindings=[[NAME, VAR]], argv=["printenv"])
        self.refused("new", "locked", name="generated/x")

    def test_a_denied_command_is_still_denied_while_locked(self):
        self.lock()
        self.refused("exec", "denied", bindings=[[NAME, VAR]], argv=["sh"])

    def test_unlock_needs_the_passphrase_and_the_chip(self):
        self.lock()
        with self.assertRaises(bk.BrokerError) as cm:
            self.broker.unlock("wrong passphrase 123")
        self.assertEqual(cm.exception.code, "bad-passphrase")
        self.assertTrue(self.raw("status")["locked"])
        with mock.patch.object(bk.tpmauth, "unseal", return_value=b"k" * 32) as unseal:
            self.broker.unlock(PASSPHRASE)
        self.assertEqual(unseal.call_args[0][1], self.auth_value)
        self.assertFalse(self.raw("status")["locked"])


class HumanOperationsTest(BrokerCase):
    def test_every_human_operation_needs_the_passphrase(self):
        b = self.broker
        for call in (lambda p: b.human_save(p, "acme/x-key", "v-12345678", None, False, None),
                     lambda p: b.human_delete(p, NAME), lambda p: b.human_restore(p, NAME)):
            for bad in ("", "wrong passphrase 123", None, PASSPHRASE[:-1]):
                b.human.fails = 0
                with self.assertRaises(bk.BrokerError) as cm:
                    call(bad)
                self.assertEqual(cm.exception.code, "bad-passphrase")
        self.assertEqual(self.files(), ["acme@fly-root-token.json"])
        self.assertEqual(vault._load_value(NAME), VALUE)

    def test_saved_by_the_human_is_labelled_human_and_the_seal_proves_it(self):
        m = self.human_saves("acme/other-key", "other-value-12345")
        self.assertEqual(m["origin"], "human")
        row = [r for r in self.raw("list")["secrets"] if r["name"] == "acme/other-key"][0]
        self.assertEqual((row["origin"], row["verified"]), ("human", True))
        self.assertGreater(row["human_ts"], 0)

    def test_replacing_a_typed_secret_needs_its_name_typed(self):
        with self.assertRaises(bk.BrokerError) as cm:
            self.human_saves(NAME, "replacement-value-1", replace=True)
        self.assertEqual(cm.exception.code, "confirm-name")
        self.assertEqual(vault._load_value(NAME), VALUE)
        self.human_saves(NAME, "replacement-value-1", replace=True, confirm=NAME)
        self.assertEqual(vault._load_value(NAME), "replacement-value-1")

    def test_undo_delete_and_the_outbox(self):
        self.human_saves(NAME, "replacement-value-1", replace=True, confirm=NAME)
        self.broker.human_restore(PASSPHRASE, NAME)
        self.assertEqual(vault._load_value(NAME), VALUE)
        self.assertTrue(self.broker.human_delete(PASSPHRASE, NAME))
        texts = [(e["text"], e["name"]) for e in self.raw("alarms")["entries"] if e["kind"] == "event"]
        self.assertEqual(texts, [("secret saved", NAME), ("secret replaced", NAME), ("secret restored to its previous version", NAME), ("secret deleted", NAME)])
        self.assertTrue(all(e["actor"] == "human" for e in self.raw("alarms")["entries"]))

    def test_five_wrong_guesses_lock_the_passphrase_out_even_for_the_right_one(self):
        for _ in range(bk.HUMAN_FAILS):
            with self.assertRaises(bk.BrokerError):
                self.broker.human_delete("nope nope nope nope", NAME)
        with self.assertRaises(bk.BrokerError) as cm:
            self.broker.human_delete(PASSPHRASE, NAME)
        self.assertEqual(cm.exception.code, "guess-lockout")
        self.assertEqual(vault._load_value(NAME), VALUE)

    def test_passphrase_guessing_raises_an_alarm_for_the_board(self):
        for _ in range(bk.HUMAN_FAILS):
            with self.assertRaises(bk.BrokerError):
                self.broker.human_delete("nope nope nope nope", NAME)
        self.assertIn("guess-alarm", [e["kind"] for e in self.raw("alarms")["entries"]])


    def test_every_lockout_raises_an_alarm_not_only_the_first(self):
        clock = [1000.0]
        self.broker.human.clock = lambda: clock[0]
        for _ in range(bk.HUMAN_FAILS):
            with self.assertRaises(bk.BrokerError):
                self.broker.human_delete("nope nope nope nope", NAME)
        clock[0] += bk.LOCKOUT_SECONDS + 1
        with self.assertRaises(bk.BrokerError) as cm:
            self.broker.human_delete("nope nope nope nope", NAME)
        self.assertEqual(cm.exception.code, "bad-passphrase")
        self.assertEqual(len([e for e in self.raw("alarms")["entries"] if e["kind"] == "guess-alarm"]), 2)

    def test_a_new_passphrase_check_is_real_only_after_commit(self):
        fresh = bk.HumanAuth(self.tmp / "state" / "other.pass", on_fail=None)
        fresh.prepare("another long passphrase 99")
        self.assertFalse(fresh.configured())
        fresh.commit()
        self.assertTrue(fresh.configured())
        fresh.verify("another long passphrase 99")

    def test_the_humans_saves_survive_a_flooded_audit_log(self):
        self.human_saves("acme/other-key", "other-value-12345")
        for p in [self.cfg.state / "audit.jsonl"]:
            p.write_text("")
        self.assertGreater([r for r in self.raw("list")["secrets"] if r["name"] == "acme/other-key"][0]["human_ts"], 0)


class ConnectionLimitTest(BrokerCase):
    def test_a_uid_that_may_not_connect_costs_one_audit_row_a_minute(self):
        self.broker.cfg.allowed_uids = {os.getuid() + 1}
        for _ in range(30):
            self.refused("list", "uid")
        rows = [r for r in self.broker.audit_log.rows() if r["kind"] == "refused-uid"]
        self.assertEqual(len(rows), 1)

    def test_a_request_that_trickles_in_is_dropped_at_the_deadline_not_per_byte(self):
        with mock.patch.object(bk, "READ_DEADLINE", 0.6):
            s = socket.socket(socket.AF_UNIX)
            s.connect(self.sock)
            t0 = time.time()
            for _ in range(10):
                try:
                    s.sendall(b" ")
                except OSError:
                    break
                time.sleep(0.2)
            reply = s.makefile("rb").readline()
            s.close()
        self.assertLess(time.time() - t0, 3)
        self.assertFalse(json.loads(reply)["ok"])

    def test_connections_beyond_the_cap_are_refused_at_once(self):
        self.srv.slots = threading.BoundedSemaphore(2)
        held = []
        for _ in range(2):
            c = socket.socket(socket.AF_UNIX)
            c.connect(self.sock)
            held.append(c)
        time.sleep(0.3)
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.sock)
        reply = json.loads(s.makefile("rb").readline())
        s.close()
        for c in held:
            c.close()
        self.assertEqual(reply["code"], "busy")


class OutboxTest(BrokerCase):
    def test_entries_are_numbered_and_can_be_read_from_a_cursor(self):
        self.broker.notify("event", text="a", name="x", actor="human")
        self.broker.notify("event", text="b", name="y", actor="human")
        rows = self.raw("alarms")["entries"]
        seqs = [r["seq"] for r in rows]
        self.assertEqual(seqs, sorted(set(seqs)))
        self.assertEqual([r["text"] for r in self.raw("alarms", after=seqs[-2])["entries"]], ["b"])
        self.refused("alarms", "bad-request", after="1")


if __name__ == "__main__":
    unittest.main()
