"""`ftask-vault secret to-aws`: copy a stored secret to AWS Parameter Store with the write-only profile.
The request file goes in a temporary runtime folder that is removed afterwards. The store lives in a temporary folder (FTASK_VAULT_DIR), the chip is replaced by an in-memory key and the aws command by
a fake runner, so nothing here touches the real store, the human's auth file or AWS."""
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from ftask_vault import logins as lg
from ftask_vault import vault
from test_vault import VALUE, VaultCase


class FakeAws:
    def __init__(self, returncode=0, stdout=b'{"Version": 3, "Tier": "Standard"}', stderr=b"", echo=False, exc=None):
        self.calls = []
        self.returncode, self.stdout, self.stderr, self.echo, self.exc = returncode, stdout, stderr, echo, exc

    def __call__(self, argv, stdin=None, capture_output=None, timeout=None, env=None, shell=None):
        path = argv[argv.index("--cli-input-json") + 1].removeprefix("file://")
        st = os.stat(path)
        input = open(path, "rb").read()
        self.calls.append({"argv": argv, "input": input, "env": env, "shell": shell, "path": path, "mode": st.st_mode & 0o777,
                           "dir_mode": os.stat(os.path.dirname(path)).st_mode & 0o777})
        if self.exc:
            raise self.exc
        out = self.stdout
        err = self.stderr + (b"echo: " + json.loads(input)["Value"].encode() if self.echo else b"")
        return subprocess.CompletedProcess(argv, self.returncode, out, err)


class ToSsmTest(VaultCase):
    def setUp(self):
        super().setUp()
        vault.save("acme/tenant-key", VALUE, note="test")
        self.config = Path(self.tmp.name) / "config"
        (self.config / "ftask").mkdir(parents=True)
        self.settings({"aws": {"profile": "acme-secrets-writer", "region": "eu-west-1", "prefix": "/acme/"}})
        p = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.config)})
        p.start()
        self.addCleanup(p.stop)

    def settings(self, doc):
        (self.config / "ftask" / "vault.json").write_text(json.dumps(doc))

    def test_it_is_off_until_the_user_names_a_profile_region_and_prefix(self):
        good = {"profile": "w", "region": "eu-west-1", "prefix": "/acme/"}
        for bad in ({}, {"aws": {**good, "profile": ""}}, {"aws": {**good, "profile": "--debug"}}, {"aws": {**good, "region": "x"}},
                    {"aws": {**good, "prefix": "/"}}, {"aws": {**good, "prefix": "acme/"}}, {"aws": []}):
            self.settings(bad)
            aws = FakeAws()
            with self.assertRaises(lg.Invalid, msg=bad):
                vault.to_ssm("acme/tenant-key", "/acme/x/k1", runner=aws)
            self.assertEqual(aws.calls, [])

    def test_value_goes_on_stdin_never_argv_with_the_writer_profile_and_region(self):
        aws = FakeAws()
        res = vault.to_ssm("acme/tenant-key", "/acme/acme/tenant-secrets-key", runner=aws)
        self.assertEqual(res, {"parameter": "/acme/acme/tenant-secrets-key", "version": 3, "region": "eu-west-1",
                               "name": "acme/tenant-key"})
        call = aws.calls[0]
        self.assertNotIn(VALUE, " ".join(call["argv"]))
        self.assertFalse(call["shell"])
        a = call["argv"]
        self.assertEqual(a[:3], ["aws", "ssm", "put-parameter"])
        self.assertEqual(a[a.index("--profile") + 1], "acme-secrets-writer")
        self.assertEqual(a[a.index("--region") + 1], "eu-west-1")
        self.assertTrue(a[a.index("--cli-input-json") + 1].startswith("file://"))
        self.assertEqual((call["mode"], call["dir_mode"]), (0o600, 0o700))
        self.assertFalse(os.path.exists(call["path"]), "the request file is removed when the command ends")
        self.assertFalse(os.path.exists(os.path.dirname(call["path"])))
        body = json.loads(call["input"])
        self.assertEqual((body["Name"], body["Value"], body["Type"], body["Overwrite"]),
                         ("/acme/acme/tenant-secrets-key", VALUE, "SecureString", True))

    def test_inherited_aws_credentials_and_profile_are_dropped(self):
        aws = FakeAws()
        with mock.patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "AKIAHUMAN", "AWS_SECRET_ACCESS_KEY": "x" * 20,
                                          "AWS_PROFILE": "acme", "AWS_REGION": "eu-west-2"}):
            vault.to_ssm("acme/tenant-key", "/acme/acme/k1", runner=aws)
        env = aws.calls[0]["env"]
        for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_PROFILE", "AWS_REGION"):
            self.assertNotIn(k, env)

    def test_paths_outside_acme_are_refused_before_anything_runs(self):
        aws = FakeAws()
        for bad in ("/other/x", "acme/x", "/acme/", "/acme/Upper", "/acme/a b", "/acme/../x",
                    "/acme/a/b/c/d/e", "", None):
            with self.assertRaises(vault.Invalid):
                vault.to_ssm("acme/tenant-key", bad, runner=aws)
        self.assertEqual(aws.calls, [])

    def test_aws_failure_is_reported_with_the_value_scrubbed(self):
        aws = FakeAws(returncode=255, stdout=b"", stderr=b"AccessDenied ", echo=True)
        with self.assertRaises(vault.VaultError) as ctx:
            vault.to_ssm("acme/tenant-key", "/acme/acme/k1", runner=aws)
        msg = str(ctx.exception)
        self.assertFalse(os.path.exists(aws.calls[0]["path"]))
        self.assertIn("AccessDenied", msg)
        self.assertNotIn(VALUE, msg)
        self.assertIn("[secret acme/tenant-key]", msg)

    def test_missing_aws_and_timeout_give_clear_errors(self):
        with self.assertRaises(vault.VaultError) as ctx:
            vault.to_ssm("acme/tenant-key", "/acme/acme/k1", runner=FakeAws(exc=FileNotFoundError()))
        self.assertIn("not installed", str(ctx.exception))
        with self.assertRaises(vault.VaultError) as ctx:
            vault.to_ssm("acme/tenant-key", "/acme/acme/k1",
                         runner=FakeAws(exc=subprocess.TimeoutExpired("aws", 90)))
        self.assertIn("may or may not", str(ctx.exception))

    def test_unknown_secret_is_not_found(self):
        with self.assertRaises(lg.NotFound):
            vault.to_ssm("acme/nope", "/acme/acme/k1", runner=FakeAws())

    def test_use_is_recorded_in_the_exec_audit(self):
        vault.to_ssm("acme/tenant-key", "/acme/acme/k1", runner=FakeAws())
        rows = [r for r in vault._read_audit() if r["name"] == "acme/tenant-key"]
        self.assertEqual(rows[-1]["argv0"], "aws-ssm-put")

    def test_cli_prints_no_value(self):
        aws = FakeAws()
        real = subprocess.run
        with mock.patch.object(vault.subprocess, "run", aws):
            code, out, err = self.cli("secret", "to-aws", "acme/tenant-key", "/acme/acme/k1")
        self.assertEqual(code, 0, err)
        self.assertIn("copied acme/tenant-key to /acme/acme/k1 in eu-west-1 (version 3)", out)
        self.assertNotIn(VALUE, out + err)
        self.assertIs(subprocess.run, real)


if __name__ == "__main__":
    unittest.main()
