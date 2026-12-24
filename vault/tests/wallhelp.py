"""A broker in a temporary folder for the tests: the security chip is replaced by a key held in memory, the human's passphrase check
is made cheap, the socket lives in the temp folder, and the allowed uid is this process's own. Never the real store, socket or board."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from ftask_vault import broker as bk
from ftask_vault import brokerclient as bc
from ftask_vault import logins as lg
from ftask_vault import tpmauth
from ftask_vault import vault

PASSPHRASE = "correct horse battery staple 77"
USR_BIN = "/usr/bin"


def no_chip(*a, **k):
    raise AssertionError("the real security chip must never be called from a test")


def allow(name, *commands, env=None, timeout=None):
    rule = {"commands": list(commands)}
    if env:
        rule["env"] = env
    if timeout:
        rule["timeout"] = timeout
    return {name: rule}


class WallCase(unittest.TestCase):
    policy_doc = {"version": 1, "secrets": {}}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="wall-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        for d in ("state", "etc"):
            (self.tmp / d).mkdir(mode=0o700)
        self.sock = str(self.tmp / "b.sock")
        self.policy_path = self.tmp / "etc" / "policy.json"
        self.write_policy(self.policy_doc)
        cfg = bk.Config({"socket": self.sock, "state_dir": str(self.tmp / "state"), "policy": str(self.policy_path),
                         "allowed_uids": [os.getuid()], "trusted_uids": [0], "policy_uids": [os.getuid()], "allow_exec_as_broker_account": True,
                         "page": {"host": "127.0.0.1", "port": 0}})
        for p in (mock.patch.dict(os.environ, {lg.ENV_DIR: str(cfg.store), bc.SOCKET_ENV: self.sock}),
                  mock.patch.object(lg, "_seal_new_key", no_chip), mock.patch.object(lg, "_unseal", no_chip),
                  mock.patch.object(lg, "_tpm", no_chip), mock.patch.object(bk.HumanAuth, "SCRYPT", dict(n=2 ** 4, r=8, p=1, maxmem=0, dklen=32)),
                  mock.patch.object(tpmauth, "SCRYPT", dict(n=2 ** 4, r=8, p=1, maxmem=0, dklen=32))):
            p.start()
            self.addCleanup(p.stop)
        lg._key_cache.clear()
        self.addCleanup(lg._key_cache.clear)
        self.cfg = cfg
        self.broker = bk.Broker(cfg)
        os.makedirs(cfg.store, 0o700, exist_ok=True)
        for n in (lg.KEY_PUB, lg.KEY_PRIV):
            (cfg.store / n).write_bytes(b"blob")
            os.chmod(cfg.store / n, 0o600)
        lg._key_cache[str(cfg.store)] = os.urandom(32)
        self.auth_value = self.broker.human.set(PASSPHRASE)
        self.srv = bk.SocketServer(self.broker, self.sock)
        t = threading.Thread(target=self.srv.serve_forever, daemon=True)
        t.start()

        def stop():
            self.srv.shutdown()
            self.srv.server_close()
        self.addCleanup(stop)

    def write_policy(self, doc):
        self.policy_path.write_text(json.dumps(doc))
        os.chmod(self.policy_path, 0o644)

    def human_saves(self, name, value, note="a test secret", **kw):
        return self.broker.human_save(PASSPHRASE, name, value, note, kw.pop("replace", False), kw.pop("confirm", None))

    def exec_(self, bindings, argv):
        out, err = _Sink(), _Sink()
        code = bc.run_exec(bindings, argv, out, err)
        return code, bytes(out.data).decode(), bytes(err.data).decode()


class _Sink:
    def __init__(self):
        self.data = bytearray()

    def write(self, b):
        self.data += b

    def flush(self):
        pass
