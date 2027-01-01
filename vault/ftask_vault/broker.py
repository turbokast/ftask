"""The secrets broker: the part of the secrets store that agents cannot reach.

It runs as its own system account (`ftask-vault`), which owns the store, the sealed key and the audit. Agents (and the board)
run as the human's user and can only talk to it over a unix socket; the kernel tells the broker who is on the other end
(SO_PEERCRED), and a uid that is not in `allowed_uids` is refused.

Two kinds of caller, and they are kept apart by what they can prove, not by who they claim to be:

* **Agents** (the socket): list and show metadata, make / roll / remove a GENERATED secret, and `exec`, which the broker runs
  itself, with the value in the environment of a command the human's policy (`policy.py`) allows. Output is scrubbed here.
  There is no operation that returns a value or writes one the human typed.
* **The human** (the page `securepage.py` serves, from this same account): save or replace a typed secret, delete,
  undo, and unlock the store after a boot. Every one of those needs their passphrase, which only this account can check, so
  code running as the human's user (the board included) cannot forge a record that says "typed by the human".

The master key is sealed in the TPM with an authorisation derived from that passphrase (`tpmauth.py`). The broker starts locked
and is unlocked once per boot from the page; until then it answers `locked`.

Everything the broker does is appended to `audit.jsonl` in its state folder; what the board must hear about (alarms, the
human's own changes) goes to `outbox.jsonl`, which boardtasks.py reads over the socket.
"""
from __future__ import annotations

import base64
import collections
import ctypes
import errno
import hashlib
import hmac
import json
import os
import re
import secrets
import select
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import logins as lg
from . import policy as pol
from . import tpmauth
from . import vault

CONFIG_PATH = "/etc/ftask-vault/config.json"
MAX_REQUEST = 64 * 1024
MAX_SECRETS = 200
PASS_MIN = 12
HUMAN_FAILS = 5
LOCKOUT_SECONDS = 900
DENY_ALARM_COUNT, DENY_ALARM_MINUTES = 10, 10
LOG_MAX = 2 * 1024 * 1024
LOG_KEEP = 8
OUTBOX_KEEP = 500
MAX_CONNECTIONS = 64
READ_DEADLINE = 10.0
SETPRIV = "/usr/bin/setpriv"
SHARED_TMP = ("/tmp", "/var/tmp", "/dev/shm", "/dev/mqueue")  # the only shared places the unit lets a command write
EXEC_RATE_PER_MINUTE = 120


class BrokerError(Exception):
    """A refusal that is safe to show to the caller. `code` is machine-readable."""

    def __init__(self, message: str, code: str = "refused"):
        super().__init__(message)
        self.code = code


class Locked(BrokerError):
    def __init__(self, message: str = "the secrets store is locked: the human unlocks it after each boot at the secure page"):
        super().__init__(message, "locked")


# --------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------

class Config:
    def __init__(self, d: dict | None = None):
        d = d or {}
        self.socket = d.get("socket", "/run/ftask-vault/broker.sock")
        self.state = Path(d.get("state_dir", "/var/lib/ftask-vault"))
        self.store = Path(d.get("store_dir", str(self.state / "store")))
        self.policy = d.get("policy", "/etc/ftask-vault/policy.json")
        self.allowed_uids = {int(u) for u in d.get("allowed_uids", [])}
        self.trusted_uids = {int(u) for u in d.get("trusted_uids", [0])}
        self.policy_uids = {int(u) for u in d.get("policy_uids", self.trusted_uids)}
        self.pinned_root = d.get("pinned_root", pol.PINNED_ROOT)
        page = d.get("page", {})
        self.page_host = page.get("host", "127.0.0.1")
        self.page_port = int(page.get("port", 747))  # below 1024: only root can bind it, so no program of the human's user can serve a look-alike page there
        ex = d.get("exec", {})
        self.exec_max_output = int(ex.get("max_output", 4 * 1024 * 1024))
        self.exec_max_concurrent = int(ex.get("max_concurrent", 4))
        # Commands run as their own unprivileged account when `exec_user` is set: it cannot read the store, the key blobs, the
        # passphrase check or this process, which the account the broker runs as can. Its home folder is its own.
        self.exec_user = d.get("exec_user")
        self.exec_as_broker = bool(d.get("allow_exec_as_broker_account", False))  # tests only: without an exec_user the broker refuses to serve
        base = Path("/var/lib") / str(self.exec_user) if self.exec_user else self.state
        self.home = Path(d.get("home", str(base / "home")))

    @classmethod
    def load(cls, path: str | None = None) -> "Config":
        path = path or os.environ.get("FTASK_VAULT_CONFIG") or CONFIG_PATH
        with open(path, "rb") as f:
            return cls(json.loads(f.read(1 << 20).decode("utf-8")))

    @property
    def page_url(self) -> str:
        return f"http://{self.page_host}:{self.page_port}/"


# --------------------------------------------------------------------------
# the human's passphrase
# --------------------------------------------------------------------------

class HumanAuth:
    """The passphrase check. The stored record is scrypt output and two salts (one for the check, one for the chip's
    authorisation). After HUMAN_FAILS wrong guesses in a row nothing is checked for a while, however many are sent."""

    SCRYPT = dict(n=2 ** 17, r=8, p=1, maxmem=256 * 1024 * 1024, dklen=32)

    def __init__(self, path: Path, clock=time.time, on_fail=None):
        self.path, self.clock, self.on_fail = Path(path), clock, on_fail
        self.fails = 0
        self.locked_until = 0.0
        self.lock = threading.Lock()

    def configured(self) -> bool:
        return self.path.is_file()

    def _record(self) -> dict:
        try:
            with open(self.path, "rb") as f:
                return json.loads(f.read(4096).decode("utf-8"))
        except (OSError, ValueError):
            raise BrokerError("the human's passphrase has not been set up", "no-passphrase") from None

    def set(self, passphrase: str) -> bytes:
        auth = self.prepare(passphrase)
        self.commit()
        return auth

    def commit(self) -> None:
        os.replace(self.path.with_name(self.path.name + ".new"), self.path)

    def prepare(self, passphrase: str) -> bytes:
        """Write the check for a new passphrase to a side file and return the chip authorisation for it; `commit` makes it the real one (after the key is sealed with it)."""
        if not isinstance(passphrase, str) or len(passphrase) < PASS_MIN:
            raise BrokerError(f"the passphrase must be at least {PASS_MIN} characters", "weak-passphrase")
        salt, tpm_salt = secrets.token_bytes(16), secrets.token_bytes(tpmauth.AUTH_SALT_LEN)
        digest = hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, **self.SCRYPT)
        rec = {"v": 1, "salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(digest).decode(),
               "tpm_salt": base64.b64encode(tpm_salt).decode()}
        tmp = self.path.with_name(self.path.name + ".new")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(rec, f)
            f.flush()
            os.fsync(f.fileno())
        return tpmauth.derive_auth(passphrase, tpm_salt)

    def locked_for(self) -> int:
        return max(0, int(self.locked_until - self.clock()))

    def verify(self, passphrase) -> bytes:
        """The chip authorisation when the passphrase is right; BrokerError otherwise (and Locked after too many wrong ones)."""
        with self.lock:
            now = self.clock()
            if now < self.locked_until:
                raise BrokerError("too many wrong passphrases; try again in %d minutes" % max(1, int((self.locked_until - now) // 60) + 1), "guess-lockout")
            rec = self._record()
            ok = False
            if isinstance(passphrase, str) and 0 < len(passphrase) <= 1024:
                want = base64.b64decode(rec["hash"])
                got = hashlib.scrypt(passphrase.encode("utf-8"), salt=base64.b64decode(rec["salt"]), **self.SCRYPT)
                ok = hmac.compare_digest(want, got)
            if not ok:
                self.fails += 1
                if self.fails >= HUMAN_FAILS:
                    self.locked_until = now + LOCKOUT_SECONDS * 2 ** min(self.fails - HUMAN_FAILS, 2)
                if self.on_fail:
                    self.on_fail(self.fails)
                raise BrokerError("wrong passphrase", "bad-passphrase")
            self.fails = 0
            return tpmauth.derive_auth(passphrase, base64.b64decode(rec["tpm_salt"]))


# --------------------------------------------------------------------------
# append-only logs
# --------------------------------------------------------------------------

class Log:
    """One JSON object per line, appended with a single write; at LOG_MAX the file rolls over and LOG_KEEP older generations are kept."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()

    def _gens(self) -> list:
        return [f"{self.path}.{i}" for i in range(LOG_KEEP, 0, -1)] + [str(self.path)]

    def append(self, row: dict) -> None:
        line = json.dumps(row, separators=(",", ":"), ensure_ascii=True).encode("ascii") + b"\n"
        with self.lock:
            try:
                if os.stat(self.path).st_size > LOG_MAX:
                    for i in range(LOG_KEEP - 1, 0, -1):
                        if os.path.exists(f"{self.path}.{i}"):
                            os.replace(f"{self.path}.{i}", f"{self.path}.{i + 1}")
                    os.replace(self.path, f"{self.path}.1")
            except OSError:
                pass
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)

    def rows(self) -> list:
        out = []
        for p in self._gens():
            try:
                with open(p, "rb") as f:
                    raw = f.read(LOG_MAX * 2)
            except OSError:
                continue
            for line in raw.splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    out.append(row)
        return out


# --------------------------------------------------------------------------
# the broker
# --------------------------------------------------------------------------

class Peer:
    def __init__(self, pid: int, uid: int, gid: int):
        self.pid, self.uid, self.gid = pid, uid, gid
        self.chain = vault._proc_chain(pid)

    def brief(self) -> dict:
        return {"pid": self.pid, "uid": self.uid, "chain": self.chain}


class Broker:
    """One per process (it points the store code at its own folder through FTASK_VAULT_DIR)."""

    def __init__(self, cfg: Config, clock=time.time):
        self.cfg, self.clock = cfg, clock
        os.environ[lg.ENV_DIR] = str(cfg.store)
        self.exec_ids = None
        if cfg.exec_user:
            import pwd
            try:
                pw = pwd.getpwnam(cfg.exec_user)
            except KeyError:
                raise BrokerError(f"the account {cfg.exec_user!r} that commands run as does not exist", "config") from None
            if pw.pw_uid in (0, os.getuid()):
                raise BrokerError("commands must run as an account other than root and the broker's own", "config")
            self.exec_ids = (pw.pw_uid, pw.pw_gid)
            cfg.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        else:
            for d in (cfg.state, cfg.home):
                d.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.exec_ids and not os.path.exists(SETPRIV):
            raise BrokerError(f"{SETPRIV} is missing (util-linux): it is what drops every capability before a command starts", "config")
        self.policy = pol.Policy(cfg.policy, cfg.trusted_uids, cfg.policy_uids, cfg.pinned_root)
        self.human = HumanAuth(cfg.state / "human.pass", clock, self._wrong_passphrase)
        self.audit_log = Log(cfg.state / "audit.jsonl")
        self.human_log = Log(cfg.state / "human.jsonl")
        self.outbox = Log(cfg.state / "outbox.jsonl")
        self.outbox_lock = threading.Lock()
        self.exec_slots = threading.BoundedSemaphore(cfg.exec_max_concurrent)
        self.denied = collections.defaultdict(list)
        self.rate = collections.defaultdict(list)
        self.refused = {}
        self.state_lock = threading.Lock()
        self.active = 0
        self.unclean = False
        self.exec_gate = threading.Lock()  # held while a command is counted in, and while the account is emptied: the two never overlap
        self.unlock_lock = threading.Lock()

    def _wrong_passphrase(self, fails: int) -> None:
        self.audit("bad-passphrase", fails=fails)
        if fails >= HUMAN_FAILS:  # every lock-out, not only the first
            self.notify("guess-alarm", count=fails)

    # ---- state ------------------------------------------------------------

    def unlocked(self) -> bool:
        return lg._key_cache.get(str(self.cfg.store)) is not None

    def need_key(self) -> None:
        if not self.unlocked():
            raise Locked()

    def audit(self, kind: str, peer: Peer | None = None, **fields) -> None:
        row = {"ts": round(self.clock(), 3), "kind": kind}
        if peer is not None:
            row.update(uid=peer.uid, pid=peer.pid, chain=peer.chain)
        row.update(fields)
        try:
            self.audit_log.append(row)
        except OSError as e:
            sys.stderr.write(f"ftask-vault: could not write the audit log ({e.strerror})\n")

    def notify(self, kind: str, **fields) -> None:
        """Something the board should tell the human (or record as theirs): an alarm, or a change they made. Numbered so the board can resume."""
        with self.outbox_lock:
            rows = self.outbox.rows()
            seq = (rows[-1]["seq"] if rows else 0) + 1
            if len(rows) > OUTBOX_KEEP * 2:
                for g in self.outbox._gens():
                    Path(g).unlink(missing_ok=True)
                for r in rows[-OUTBOX_KEEP:]:
                    self.outbox.append(r)
            self.outbox.append({"seq": seq, "ts": round(self.clock(), 3), "kind": kind, **fields})

    def limit(self, key: str, per_minute: int) -> None:
        now = self.clock()
        with self.state_lock:
            window = self.rate[key] = [t for t in self.rate[key] if t > now - 60]
            if len(window) >= per_minute:
                raise BrokerError("too many requests; slow down", "rate")
            window.append(now)

    def refuse_uid(self, peer: Peer) -> None:
        """A connection from a uid that may not use the broker: one audit row per uid per minute, with a count, so nobody can flush the log with these."""
        now = self.clock()
        with self.state_lock:
            last, n = self.refused.get(peer.uid, (0.0, 0))
            if now - last < 60:
                self.refused[peer.uid] = (last, n + 1)
                return
            self.refused[peer.uid] = (now, 0)
        self.audit("refused-uid", peer, since_last=n)

    # ---- unlock -----------------------------------------------------------

    def unlock(self, passphrase) -> None:
        with self.unlock_lock:
            auth = self.human.verify(passphrase)
            if self.unlocked():
                return
            d = self.cfg.store
            if not lg.encrypted_store(d):
                raise BrokerError("the store has no sealed key yet; the setup script has not finished", "no-key")
            try:
                key = tpmauth.unseal(d, auth)
            except lg.LoginError as e:
                raise BrokerError(f"the security chip would not open the key: {e}", "chip") from None
            lg._key_cache[str(d)] = key
        self.audit("unlocked")

    # ---- agent operations (the socket) --------------------------------------

    def handle(self, peer: Peer, req: dict, conn=None):
        """The agent socket's operations. Returns a dict (or, for exec, writes frames to `conn` and returns None)."""
        op = req.get("op")
        if op not in AGENT_OPS:
            raise BrokerError("unknown operation", "bad-request")
        self.limit(f"op:{peer.uid}", 600)
        return getattr(self, "op_" + op)(peer, req, conn)

    def op_ping(self, peer, req, conn):
        return {"ok": True, "locked": not self.unlocked()}

    def op_status(self, peer, req, conn):
        self.policy.reload()
        return {"ok": True, "locked": not self.unlocked(), "policy_error": self.policy.error,
                "page": self.cfg.page_url, "passphrase_set": self.human.configured()}

    def _rows(self) -> list:
        rows = vault.list_meta(verify=self.unlocked())
        events = self._human_events()
        for m in rows:
            if "problem" in m:
                continue
            m["allowed"] = self.policy.describe(m["name"])
            m["env_allowed"] = self.policy.env_for(m["name"])
            m["alarm_limit"] = self.policy.alarm_limit(m["name"])
            m["human_ts"] = events.get(m["name"], 0)
        return rows

    def _human_events(self) -> dict:
        out = {}
        for r in self.human_log.rows():
            if r.get("action") in ("saved", "replaced") and isinstance(r.get("name"), str):
                out[r["name"]] = max(out.get(r["name"], 0), r.get("ts", 0))
        return out

    def op_list(self, peer, req, conn):
        return {"ok": True, "locked": not self.unlocked(), "secrets": self._rows(), "page": self.cfg.page_url}

    def op_show(self, peer, req, conn):
        name = vault.validate_name(req.get("name"))
        rows = [m for m in self._rows() if m["name"] == name]
        if not rows:
            raise BrokerError(f"no stored secret called {name!r}", "not-found")
        return {"ok": True, "secret": rows[0]}

    def op_new(self, peer, req, conn):
        self.need_key()
        self.limit(f"new:{peer.uid}", 20)
        name = vault.validate_name(req.get("name"), choosing=True)
        if len([f for f in os.listdir(vault._ensure_dir(True)) if vault.FILE_RE.fullmatch(f)]) >= MAX_SECRETS:
            raise BrokerError(f"the store holds the most secrets it will ({MAX_SECRETS})", "full")
        kind = req.get("kind", "token")
        m = vault.create(name, kind=kind, size=req.get("size"), note=req.get("note") or None)
        self.audit("new", peer, name=name, secret_kind=kind)
        return {"ok": True, "secret": m}

    def op_roll(self, peer, req, conn):
        self.need_key()
        self.limit(f"new:{peer.uid}", 20)
        name = vault.validate_name(req.get("name"))
        m = vault.roll(name, kind=req.get("kind"), size=req.get("size"))
        self.audit("roll", peer, name=name)
        return {"ok": True, "secret": m}

    def op_rm(self, peer, req, conn):
        self.need_key()
        name = vault.validate_name(req.get("name"))
        vault.delete_generated(name)
        self.audit("rm", peer, name=name)
        return {"ok": True}

    def op_alarms(self, peer, req, conn):
        after = req.get("after", 0)
        if isinstance(after, bool) or not isinstance(after, int):
            raise BrokerError("after must be a number", "bad-request")
        with self.outbox_lock:
            every = self.outbox.rows()
        return {"ok": True, "entries": [r for r in every if r.get("seq", 0) > after][:100], "last": every[-1]["seq"] if every else 0}

    # ---- exec ---------------------------------------------------------------

    def wrap(self, argv: list) -> list:
        """The command line that starts `argv` as the exec account with no supplementary groups (so no `tss`, no chip) and NO capabilities.
        Popen(user=...) would not do: it leaves this process's ambient CAP_SETUID/SETGID/KILL on the command."""
        if not self.exec_ids:
            return list(argv)
        return [SETPRIV, f"--reuid={self.exec_ids[0]}", f"--regid={self.exec_ids[1]}", "--clear-groups", "--inh-caps=-all",
                "--ambient-caps=-all", "--no-new-privs", "--", *argv]

    def _deny(self, peer, names, argv, why: str) -> None:
        """Every refused command is audited and counted per caller (not per name: names can be made up). Many raise one alarm per window."""
        now = self.clock()
        self.audit("exec-denied", peer, names=names, argv0=_clean(argv[0] if argv else ""), why=why[:300])
        with self.state_lock:
            window = self.denied[peer.uid] = [t for t in self.denied[peer.uid] if t > now - DENY_ALARM_MINUTES * 60] + [now]
            first = len(window) == DENY_ALARM_COUNT + 1
        if first:
            self.notify("deny-alarm", name=f"uid-{peer.uid}", count=len(window), minutes=DENY_ALARM_MINUTES)

    def _exec_alarm(self, name: str, now: float) -> None:
        rows = vault._read_audit()
        since = now - vault.EXEC_ALARM_MINUTES * 60
        recent = [r for r in rows if r["name"] == name and r["ts"] >= since and not r.get("alarm")]
        if len(recent) <= self.policy.alarm_limit(name) or any(r["name"] == name and r.get("alarm") and r["ts"] >= since for r in rows):
            return
        vault._append_audit({"ts": round(now, 3), "name": name, "alarm": True, "count": len(recent)})
        self.notify("exec-alarm", name=name, count=len(recent), minutes=vault.EXEC_ALARM_MINUTES)

    def _parse_bindings(self, req) -> list:
        raw = req.get("bindings")
        if not isinstance(raw, list) or not raw or len(raw) > 8:
            raise BrokerError("name 1 to 8 secrets", "bad-request")
        out, seen = [], set()
        for b in raw:
            if not (isinstance(b, list) and len(b) == 2 and all(isinstance(x, str) for x in b)):
                raise BrokerError("each binding is [name, variable]", "bad-request")
            name = vault.validate_name(b[0])
            var = vault._check_env(b[1])
            if var in seen or name in [n for n, _ in out]:
                raise BrokerError("a secret or variable is named twice", "bad-request")
            seen.add(var)
            out.append((name, var))
        return out

    def op_exec(self, peer, req, conn):
        self.limit(f"exec:{peer.uid}", EXEC_RATE_PER_MINUTE)
        bindings = self._parse_bindings(req)
        argv = req.get("argv")
        names = [n for n, _ in bindings]
        try:
            plans = [self.policy.check(name, var, argv) for name, var in bindings]
            plan = plans[0]
            if any((p.real, p.args, p.stdin) != (plan.real, plan.args, plan.stdin) for p in plans) or (plan.stdin is not None and len(plans) > 1):
                raise pol.Denied("every secret must allow the command in the same form, and a command that is fed a secret on its input takes one secret only")
            timeout = min(p.timeout for p in plans)
        except pol.Denied as e:
            self._deny(peer, names, argv if isinstance(argv, list) else [], str(e))
            raise BrokerError(str(e), "denied") from None
        self.need_key()
        if not self.exec_slots.acquire(blocking=False):
            raise BrokerError("too many commands are running; try again in a moment", "busy")
        with self.exec_gate:
            if self.unclean and self.active == 0:
                self.reap_exec_account()
            if self.unclean:
                self.exec_slots.release()
                raise BrokerError("an earlier command left something that could not be removed yet, so no command runs now; try again in a moment", "busy")
            self.active += 1
        try:
            return self._run(peer, bindings, plan, timeout, conn)
        finally:
            with self.exec_gate:
                self.active -= 1
                if self.active == 0:
                    self.reap_exec_account()
            self.exec_slots.release()

    def exec_pids(self) -> list | None:
        """The exec account's processes as that account sees them: a /proc mounted with hidepid shows them to nobody else. None when the look did
        not run to its end; it must have seen itself."""
        p = None
        try:
            p = subprocess.Popen(self.wrap(["/usr/bin/find", "/proc", "-maxdepth", "1", "-name", "[0-9]*", "-user", str(self.exec_ids[0]), "-printf", "%f\\n"]),
                                 cwd="/", stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"})
            pids = [int(x) for x in p.communicate(timeout=20)[0].split()]
        except (OSError, ValueError, subprocess.SubprocessError):
            if p is not None:
                p.kill()
                p.communicate()
            return None
        return [x for x in pids if x != p.pid] if p.pid in pids and p.returncode in (0, 1) else None

    def as_exec(self, *argv) -> tuple:
        """Run a clean-up program as the exec account: (exit code, what it printed); (None, b"") when it did not run or did not finish in time."""
        try:
            r = subprocess.run(self.wrap(list(argv)), cwd="/", timeout=20, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                               env={"PATH": "/usr/bin:/bin"})
            return r.returncode, r.stdout
        except (OSError, subprocess.SubprocessError):
            return None, b""

    def stop_exec_account(self) -> bool:
        """Kill, as the exec account, everything that account may signal: this reaches also a process that /proc shows to nobody (hidepid, and it made
        itself undumpable). Did it work? NEVER as this process's own account or as root: there it would stop everything that user runs."""
        if self.exec_ids[0] in (0, os.getuid()):
            return False
        return self.as_exec("/bin/sh", "-c", "kill -s KILL -- -1 && echo ok") == (0, b"ok\n")

    def reap_exec_account(self) -> None:
        """When no command is running: kill whatever the exec account still has (a process that left its session keeps the value in its environment)
        and delete the files it left in its home and the shared temporary folders, so nothing carries over from one command to the next."""
        if not self.exec_ids:
            return
        as_exec, stopped, unclean = self.as_exec, self.stop_exec_account(), True
        for _ in range(100):  # again until none is left: one that forks could have made another meanwhile
            pids = pids_of_uid(self.exec_ids[0]) or self.exec_pids()
            if not pids:
                unclean = pids is None or not stopped
                break
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
            time.sleep(0.02)

        mine = ("-user", str(self.exec_ids[0]))
        as_exec("/usr/bin/chmod", "u+rwx", str(self.cfg.home))
        for folder in map(os.path.realpath, (str(self.cfg.home), *SHARED_TMP)):  # as that account, so it can only delete what is its own; find does not follow a link
            if not os.path.lexists(folder):
                continue
            as_exec("/usr/bin/find", folder, "-xdev", "-mindepth", "1", "-maxdepth", "1", *mine, "-type", "d", "-exec", "/usr/bin/chmod", "-R", "u+rwx", "{}", "+")  # what it closed to itself
            as_exec("/usr/bin/find", folder, "-xdev", "-mindepth", "1", *mine, "-delete")
            # "ok" for the folder itself shows that the look ran at all; it ends with 1 when it met a closed folder of somebody else
            code, seen = as_exec("/usr/bin/find", folder, "-xdev", "-samefile", folder, "-printf", "ok", "-o", *mine, "-print", "-quit")
            if code not in (0, 1) or seen != b"ok":
                unclean = True
        as_exec("/usr/bin/ipcrm", "--all")  # shared memory, queues and semaphores
        left = ipc_of_uid(self.exec_ids[0])
        if left:  # --all passes over what the account may not read; by its number it goes
            as_exec("/usr/bin/ipcrm", *(x for pair in left for x in pair))
            left = ipc_of_uid(self.exec_ids[0])
        unclean = unclean or left != []
        if unclean and not self.unclean:
            self.audit("not-clean")
        self.unclean = unclean  # then no command starts until another try has worked

    def _run(self, peer, bindings, plan, timeout, conn):
        if _closed(conn):  # gave up while an earlier command was being cleaned up
            raise BrokerError("the caller has gone", "client-gone")
        values = {}
        env = {"PATH": ":".join(pol.FIXED_PATH), "HOME": str(self.cfg.home), "LANG": "C.UTF-8", "TERM": "dumb"}
        for name, var in bindings:
            value = vault._load_value(name)
            if len(value) < vault.MIN_SCRUB:
                raise BrokerError(f"{name!r} is too short to be hidden reliably in a command's output, so exec will not use it", "refused")
            values[name] = value
            env[var] = value
        marks = [vault._mark(n) for n in values]
        for name, value in values.items():
            if any(f in m for f in vault._forms(value) for m in marks):
                raise BrokerError(f"{name!r} holds a value that cannot be hidden in output, so exec will not use it", "refused")
        now = self.clock()
        shown = plan.label
        feed = plan.stdin_for(values[bindings[0][0]])
        for name, _ in bindings:
            try:
                vault._append_audit({"ts": round(now, 3), "name": name, "argv0": shown, "chain": peer.chain, "uid": peer.uid})
            except OSError as e:
                raise BrokerError(f"could not record this use of {name!r}, so exec will not run: {e.strerror}", "audit") from None
            self._exec_alarm(name, now)
        out = _Frames(conn, self.cfg.exec_max_output)
        try:
            cmd = self.wrap([plan.real, *plan.args])
            proc = subprocess.Popen(cmd, executable=cmd[0], env=env, cwd="/",
                                    stdin=subprocess.DEVNULL if feed is None else subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, start_new_session=True, close_fds=True)
        except OSError as e:
            raise BrokerError(f"could not start the command: {e.strerror}", "start") from None
        finally:
            env.clear()
        try:
            out.send({"started": True})
        except OSError:
            pass  # the caller is gone: noticed below
        if feed is not None:
            try:
                proc.stdin.write(feed)
                proc.stdin.close()
            except OSError:
                pass  # the command stopped reading: its exit code says so
            feed = None
        stop = threading.Event()
        threads = [threading.Thread(target=vault._pump, args=(proc.stdout, out.writer("o"), vault.Scrubber(values, fixed_hold=True), stop), daemon=True),
                   threading.Thread(target=vault._pump, args=(proc.stderr, out.writer("e"), vault.Scrubber(values, fixed_hold=True), stop), daemon=True)]
        for t in threads:
            t.start()
        deadline = time.monotonic() + timeout
        why = None
        try:
            while proc.poll() is None:
                if time.monotonic() > deadline:
                    why = "timeout"
                    break
                if out.broken or _closed(conn):
                    why = "client-gone" if not out.broken else "output-cap"
                    break
                time.sleep(0.05)
        finally:
            _kill_group(proc)
            proc.wait()
            stop.set()
            for t in threads:
                t.join(vault.AFTER_EXIT_MAX + 5)
            for t, f in zip(threads, (proc.stdout, proc.stderr)):
                if not t.is_alive():  # never close a pipe a pump is still reading: its descriptor number could be reused
                    try:
                        f.close()
                    except OSError:
                        pass
            values.clear()
        code = proc.returncode
        why = why or ("output-cap" if out.broken else None)
        self.audit("exec", peer, names=[n for n, _ in bindings], argv0=shown, exit=code, ended=why)
        try:
            out.send({"exit": code if code >= 0 else 128 - code, "ended": why})
        except OSError:
            pass  # the caller went away: the command has already been stopped and recorded
        return None

    # ---- the human's operations (called by the page after it has the passphrase) ----

    def human_save(self, passphrase, name, value, note, replace: bool, confirm: str | None) -> dict:
        self.human.verify(passphrase)
        self.need_key()
        vault.validate_name(name)
        existing = vault.exists(name)
        if existing and replace and vault.replace_needs_the_name(name) and confirm != name:
            raise BrokerError(f"this replaces a secret you stored yourself: type its name ({name}) to confirm", "confirm-name")
        m = vault.save(name, value, note=note, replace=replace)
        action = "replaced" if existing else "saved"
        self.audit("human", action=action, name=name)
        self.human_log.append({"ts": round(self.clock(), 3), "action": action, "name": name})
        self.notify("event", text=f"secret {action}", name=name, actor="human")
        return m

    def human_delete(self, passphrase, name) -> bool:
        self.human.verify(passphrase)
        vault.validate_name(name)
        gone = vault.delete(name)
        if gone:
            self.audit("human", action="deleted", name=name)
            self.notify("event", text="secret deleted", name=name, actor="human")
        return gone

    def human_restore(self, passphrase, name) -> dict:
        self.human.verify(passphrase)
        self.need_key()
        m = vault.restore_previous(name)
        self.audit("human", action="restored", name=name)
        self.notify("event", text="secret restored to its previous version", name=name, actor="human")
        return m

    def human_view(self) -> list:
        return self._rows()

    def recent_alarms(self, n: int = 20) -> list:
        """The alarms the broker has raised, newest last, for the secure page: the one place an alarm cannot be silenced by the human's user."""
        with self.outbox_lock:
            rows = [r for r in self.outbox.rows() if str(r.get("kind", "")).endswith("-alarm")]
        return rows[-n:]


AGENT_OPS = ("ping", "status", "list", "show", "new", "roll", "rm", "alarms", "exec")


def _clean(s) -> str:
    return re.sub(r"[\x00-\x1f\x7f]", "?", str(s))[:200]


def _closed(conn) -> bool:
    """True when the caller has gone away. Polls first: on a socket with a timeout, a peek with MSG_DONTWAIT would wait out the timeout."""
    if conn is None:
        return False
    try:
        if not select.select([conn], [], [], 0)[0]:
            return False
        return conn.recv(1, socket.MSG_PEEK) == b""
    except OSError:
        return True


def pids_of_uid(uid: int) -> list:
    out = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                if os.stat(f"/proc/{name}").st_uid == uid:
                    out.append(int(name))
            except OSError:
                pass
    return out


def ipc_of_uid(uid: int) -> list | None:
    """This account's shared memory, message queues and semaphores (System V) here, as ipcrm's options: [("-m", "3"), ...]. None when that cannot be read."""
    folder, out = Path("/proc/sysvipc"), []
    if not folder.is_dir():
        return out  # a kernel without them
    try:
        for kind, flag, number in (("shm", "-m", "shmid"), ("msg", "-q", "msqid"), ("sem", "-s", "semid")):
            head, *rows = [line.split() for line in (folder / kind).read_text().splitlines()]
            uid_, cuid, n = head.index("uid"), head.index("cuid"), head.index(number)
            out += [(flag, row[n]) for row in rows if str(uid) in (row[uid_], row[cuid])]
    except (OSError, ValueError, IndexError):
        return None
    return out


def _kill_group(proc) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # the command's own session: also anything it left running
    except (ProcessLookupError, PermissionError):
        pass


class _Frames:
    """Sends the command's scrubbed output to the caller as frames, and cuts it off at a size limit."""

    def __init__(self, conn, limit: int):
        self.conn, self.limit, self.sent, self.broken = conn, limit, 0, False
        self.lock = threading.Lock()

    def send(self, obj: dict) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode("ascii") + b"\n"
        with self.lock:
            self.conn.sendall(data)

    def writer(self, tag: str):
        frames = self

        class W:
            def write(self, data: bytes):
                if frames.sent + len(data) > frames.limit:
                    frames.broken = True
                    raise OSError(errno.EFBIG, "output limit")
                frames.sent += len(data)
                try:
                    frames.send({tag: base64.b64encode(data).decode("ascii")})
                except OSError:
                    frames.broken = True
                    raise

            def flush(self):
                pass
        return W()


# --------------------------------------------------------------------------
# the socket
# --------------------------------------------------------------------------

def peer_of(sock: socket.socket) -> Peer:
    pid, uid, gid = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return Peer(pid, uid, gid)


def read_line(sock, limit: int, deadline: float) -> bytes:
    """One request line, with a deadline for the WHOLE line (a per-read timeout lets one byte every few seconds hold a thread for ever)."""
    end, buf = time.monotonic() + deadline, b""
    while b"\n" not in buf and len(buf) <= limit:
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError("request not finished in time")
        sock.settimeout(left)
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf[:buf.index(b"\n") + 1] if b"\n" in buf else buf


class _Handler(socketserver.StreamRequestHandler):
    def send(self, obj: dict) -> None:
        self.request.sendall(json.dumps(obj, separators=(",", ":")).encode("ascii") + b"\n")

    def handle(self):
        broker: Broker = self.server.broker
        sock = self.request
        try:
            peer = peer_of(sock)
        except (OSError, struct.error):
            return
        if peer.uid not in broker.cfg.allowed_uids:
            broker.refuse_uid(peer)
            return self.send({"ok": False, "error": "this user may not use the secrets broker", "code": "uid"})
        try:
            line = read_line(sock, MAX_REQUEST, READ_DEADLINE)
            if not line or len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                return self.send({"ok": False, "error": "request too large or unfinished", "code": "bad-request"})
            req = json.loads(line.decode("utf-8"))
            if not isinstance(req, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError, OSError):  # includes the read deadline
            return self.send({"ok": False, "error": "bad request", "code": "bad-request"})
        sock.settimeout(120)  # a caller that stops reading output cannot pin a thread for ever
        try:
            res = broker.handle(peer, req, sock)
        except BrokerError as e:
            return self.send({"ok": False, "error": str(e), "code": e.code})
        except lg.LoginError as e:
            return self.send({"ok": False, "error": str(e), "code": type(e).__name__.lower()})
        except Exception as e:  # never show an internal error's text: it could carry anything
            sys.stderr.write(f"ftask-vault: internal error in {req.get('op')!r}: {type(e).__name__}\n")
            return self.send({"ok": False, "error": "internal error", "code": "internal"})
        if res is not None:
            self.send(res)


class SocketServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):  # too many open connections: refuse this one instead of starving the rest
            try:
                request.sendall(b'{"ok":false,"error":"too many connections","code":"busy"}\n')
            except OSError:
                pass
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def __init__(self, broker: Broker, path: str | None = None, sock: socket.socket | None = None):
        self.broker = broker
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        if sock is not None:
            super().__init__(path or "", _Handler, bind_and_activate=False)
            self.socket.close()
            self.socket = sock
        else:
            if os.path.lexists(path):
                os.unlink(path)
            super().__init__(path, _Handler)
            os.chmod(path, 0o660)

    def handle_error(self, request, client_address):
        pass


# --------------------------------------------------------------------------
# starting
# --------------------------------------------------------------------------

def inherited_sockets() -> dict:
    """Sockets systemd passes in (LISTEN_FDS), by their FileDescriptorName."""
    if os.environ.get("LISTEN_PID") != str(os.getpid()):
        return {}
    n = int(os.environ.get("LISTEN_FDS", "0"))
    names = (os.environ.get("LISTEN_FDNAMES") or "").split(":")
    out = {}
    for i in range(n):
        fd = 3 + i
        out[names[i] if i < len(names) and names[i] else str(i)] = socket.socket(fileno=fd)
    return out


def _no_core_dumps() -> None:
    try:
        ctypes.CDLL(None, use_errno=True).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE 0: nobody can read this process's memory through /proc
    except (OSError, AttributeError):
        pass


def serve(cfg: Config) -> int:
    if not cfg.exec_user and not cfg.exec_as_broker:
        print("ftask-vault: refusing to start without \"exec_user\" in the config: commands would run as the account that holds the store", file=sys.stderr)
        return 1
    _no_core_dumps()
    from . import securepage

    def locked_unseal(*a, **k):
        raise lg.NoKey("the store is locked")
    lg._unseal = locked_unseal  # no code path may ask the chip for the key without the human's passphrase
    broker = Broker(cfg)
    broker.reap_exec_account()  # what a command left behind when the broker last stopped
    inherited = inherited_sockets()
    usock = inherited.get("ftask-vault-sock")
    srv = SocketServer(broker, cfg.socket if usock is None else None, usock)
    page = securepage.make_server(broker, inherited.get("ftask-vault-page"))
    threading.Thread(target=page.serve_forever, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    done = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: done.set())
    print(f"ftask-vault broker: socket {cfg.socket}, page {cfg.page_url}, {'unlocked' if broker.unlocked() else 'locked'}", flush=True)
    done.wait()
    srv.shutdown()
    page.shutdown()
    return 0


# --------------------------------------------------------------------------
# setup, run by the root setup script as the ftask-vault user
# --------------------------------------------------------------------------

def _read_passphrase(fd: int) -> str:
    with os.fdopen(fd, "rb", closefd=False) as f:
        return f.read(4096).decode("utf-8").rstrip("\r\n")


def _tpm_selftest(cfg: Config) -> int:
    """Seal a throwaway key with a throwaway authorisation in a scratch folder, open it with the right one, and check the wrong one is refused.
    Proves the chip, the tools and this account's access to them before the setup script changes anything."""
    import shutil
    # The test spends ONE wrong try, and a chip that has seen too many locks for everything, the saved logins included (often a few tries,
    # and minutes to hours to forget one). So it is only made while at least two are left.
    left = tpmauth.tries_left()
    if left is not None and left < 2:
        raise BrokerError("the security chip has seen failed tries lately and one more could lock it for every saved login: wait an hour, then run this again", "chip")
    d = cfg.state / "tpm-selftest"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(mode=0o700)
    try:
        auth = secrets.token_bytes(32)
        key = tpmauth.seal_new_key(d, auth)
        if tpmauth.unseal(d, auth) != key:
            raise BrokerError("the key did not come back unchanged", "chip")
        try:
            tpmauth.unseal(d, secrets.token_bytes(32))
        except lg.LoginError:
            pass
        else:
            raise BrokerError("the chip opened the key with the WRONG authorisation: the PIN is not enforced here", "chip")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("tpm ok: sealed with an authorisation, opened with it, refused without it")
    return 0


def caps_problems(status_text: str) -> list:
    """What is wrong with the capability sets in a /proc/PID/status: every one of the four must be empty."""
    seen = dict(line.split(":\t", 1) for line in status_text.splitlines() if line.startswith("Cap") and ":\t" in line)
    return [f"{k} is {seen.get(k, '?').strip()}" for k in ("CapInh", "CapPrm", "CapEff", "CapAmb") if seen.get(k, "?").strip().strip("0") != ""]


def _exec_selftest(broker: "Broker") -> int:
    """Start programs the way `exec` does and check what the command can and cannot do: it runs as the exec account (not this one, not root), has
    no supplementary groups and NO capabilities, cannot read this account's state folder, and a command that left a process behind can be killed."""
    if not broker.exec_ids:
        print("no exec_user is configured: commands would run as the broker's own account", file=sys.stderr)
        return 1
    uid, gid = broker.exec_ids

    def run(argv):
        return subprocess.Popen(broker.wrap(argv), stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, cwd="/",
                                env={"PATH": "/usr/bin:/bin"})

    p = run(["/usr/bin/id", "-u"])
    out, err = p.communicate(timeout=10)
    if p.returncode != 0 or out.strip() != str(uid).encode():
        raise BrokerError(f"the command did not run as uid {uid} (got {out.strip()!r} {err.strip()[:120]!r}); the unit needs AmbientCapabilities=CAP_SETUID CAP_SETGID CAP_KILL", "config")
    p = run(["/usr/bin/id", "-G"])
    out, _ = p.communicate(timeout=10)
    if out.split() != [str(gid).encode()]:
        raise BrokerError(f"the command has supplementary groups: {out.strip()!r}", "config")
    p = run(["/usr/bin/grep", "^Cap", "/proc/self/status"])
    out, _ = p.communicate(timeout=10)
    bad = caps_problems(out.decode("ascii", "replace"))
    if bad or not out:
        raise BrokerError("the command has capabilities: " + "; ".join(bad or ["could not read them"]), "config")
    for path in (broker.cfg.state / "human.pass", broker.cfg.store):
        p = run(["/usr/bin/test", "-r", str(path)])
        p.communicate(timeout=10)
        if p.returncode == 0:
            raise BrokerError(f"the command can read {path}", "config")
    p = run(["/usr/bin/sleep", "60"])
    time.sleep(0.2)
    os.killpg(p.pid, signal.SIGKILL)
    if p.wait(timeout=10) != -9:
        raise BrokerError("could not kill the command's process group (CAP_KILL missing?)", "config")
    print(f"exec ok: commands run as uid {uid} with no extra groups and no capabilities, cannot read the broker's state, and can be killed")
    return 0


def _serve_selftest(broker: "Broker") -> int:
    """Build and start both servers as `serve` does, on a scratch socket and a free port, and get an answer from each. This account is not one the
    broker serves, so both must answer with a refusal, which also proves that they can tell who is asking."""
    import http.client
    import tempfile
    from . import securepage
    if not securepage.kernel_lookup_works():
        raise BrokerError("the kernel does not say which user opened a connection: is its inet_diag (tcp_diag) module there?", "config")
    broker.cfg.page_port = 0
    with tempfile.TemporaryDirectory(dir=(os.environ.get("RUNTIME_DIRECTORY") or "").split(":")[0] or None) as tmp:
        path = os.path.join(tmp, "s.sock")
        srv, page = SocketServer(broker, path), securepage.make_server(broker)
        for s in (srv, page):
            threading.Thread(target=s.serve_forever, daemon=True).start()
        try:
            with socket.socket(socket.AF_UNIX) as c:
                c.settimeout(10)
                c.connect(path)
                if b'"code":"uid"' not in c.makefile("rb").readline():
                    raise BrokerError("the socket did not refuse this account", "config")
            h = http.client.HTTPConnection("127.0.0.1", page.server_address[1], timeout=10)
            h.request("GET", "/")
            if h.getresponse().status != 403:
                raise BrokerError("the secure page did not refuse this account", "config")
            h.close()
            broker.human_view()
        except (OSError, http.client.HTTPException) as e:
            raise BrokerError(f"the broker does not answer ({type(e).__name__})", "config") from None
        finally:
            srv.shutdown()
            page.shutdown()
            srv.server_close()
            page.server_close()
    print("serve ok: the socket and the secure page start, answer, and refuse an account they do not serve")
    return 0


def admin_main(argv: list) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="ftask-vault-broker")
    ap.add_argument("--config", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("init", "verify"):
        sub.add_parser(n).add_argument("--pass-fd", type=int, required=True, help="read the human's passphrase from this descriptor")
    sub.add_parser("policy-check")
    sub.add_parser("status")
    sub.add_parser("tpm-selftest")
    sub.add_parser("exec-selftest")
    pin = sub.add_parser("pin-script", help="copy a Python script (file or folder) to the root-owned pinned folder and put its fingerprint in the policy")
    pin.add_argument("src")
    pin.add_argument("name", help="the pin name agents use: pinned:NAME")
    pin.add_argument("--secret", help="the secret whose rule gets (or updates) the pinned command")
    pin.add_argument("--module", help="the module to run (default: the file's name)")
    pin.add_argument("--positional", type=int)
    pin.add_argument("--flag", action="append", default=None, help="FLAG=0 (no value) or FLAG=1 (takes a value); repeat")
    pin.add_argument("--sub", action="append", default=None, help="a leading word that must be given; repeat")
    pin.add_argument("--timeout", type=int, help="seconds a command of this secret may run (the secret's whole rule; 1..600)")
    pin.add_argument("--alarm-execs", type=int, help="execs of this secret in 10 minutes before the unusual-use alarm (the secret's whole rule)")
    pin.add_argument("--env", action="append", default=None, help="a variable name the secret may go in (the secret's whole rule); repeat")
    pin.add_argument("--expect", help="the reviewed fingerprint (from pin-fingerprint): refuse to pin a copy with any other")
    fp = sub.add_parser("pin-fingerprint", help="print the fingerprint pin-script would give SRC (no root needed, changes nothing)")
    fp.add_argument("src")
    fp.add_argument("--module")
    a = ap.parse_args(argv)
    if a.cmd == "pin-fingerprint":
        try:
            res = pol.pin_fingerprint(a.src, a.module)
        except (pol.PolicyError, pol.Denied, OSError, ValueError) as e:
            print(f"ftask-vault-broker: pin-fingerprint: {e}", file=sys.stderr)
            return 1
        for rel, h in res["files"]:
            print(f"  {h}  {rel}")
        print(res["sha256"])
        return 0
    cfg = Config.load(a.config)
    if a.cmd == "pin-script":
        try:
            flags = None if a.flag is None else {f.rsplit("=", 1)[0]: int(f.rsplit("=", 1)[1]) for f in a.flag}
            res = pol.pin_script(a.src, a.name, cfg.pinned_root, cfg.policy if a.secret else None, a.secret,
                                 a.module, a.positional, flags, a.sub, cfg.trusted_uids, a.expect,
                                 a.timeout, a.alarm_execs, a.env)
        except (pol.PolicyError, pol.Denied, OSError, ValueError, IndexError) as e:
            print(f"ftask-vault-broker: pin-script: {e}", file=sys.stderr)
            return 1
        for rel, h in res["files"]:
            print(f"  {h}  {rel}")
        print(f"pinned {res['folder']} (module {res['module']}), fingerprint {res['sha256']}")
        print(f"policy updated for {a.secret}" if a.secret else "policy NOT changed (no --secret)")
        return 0
    try:
        broker = Broker(cfg)
        if a.cmd == "policy-check":
            problems = pol.check_file(cfg.policy, cfg.trusted_uids, cfg.policy_uids, cfg.pinned_root)
            print("\n".join(problems) if problems else "policy ok")
            return 1 if problems else 0
        if a.cmd == "tpm-selftest":
            return _tpm_selftest(cfg)
        if a.cmd == "exec-selftest":
            return _exec_selftest(broker) or _serve_selftest(broker)
        if a.cmd == "status":
            print(json.dumps({"passphrase_set": broker.human.configured(), "sealed_key": lg.encrypted_store(cfg.store),
                              "secrets": len([f for f in os.listdir(vault._ensure_dir(False)) if vault.FILE_RE.fullmatch(f)]) if (cfg.store / vault.FOLDER).is_dir() else 0}))
            return 0
        passphrase = _read_passphrase(a.pass_fd)
        if a.cmd == "init":
            if broker.human.configured():
                raise BrokerError("already set up: remove the state first if you really mean to start again", "exists")
            lg._ensure_dir(True)
            auth = broker.human.prepare(passphrase)  # the check becomes real only after the key is sealed with it: a failed seal can be run again
            lg._key_cache[str(cfg.store)] = tpmauth.seal_new_key(cfg.store, auth)
            broker.human.commit()
            vault._ensure_dir(True)
            print("initialised: passphrase set, key sealed")
            return 0
        broker.unlock(passphrase)
        if a.cmd == "verify":
            rows = vault.list_meta(verify=True)
            bad = [m["name"] for m in rows if "problem" in m or not m.get("verified")]
            for m in rows:
                if "problem" not in m:
                    vault._load_value(m["name"])  # opens every record: wrong key or damage raises here
            print(json.dumps({"secrets": len(rows), "problems": bad, "names": [m["name"] for m in rows]}))
            return 1 if bad else 0
    except (BrokerError, lg.LoginError) as e:
        print(f"ftask-vault-broker: {e}", file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        return serve(Config.load(argv[1] if len(argv) > 1 else None))
    return admin_main(argv)


if __name__ == "__main__":
    sys.exit(main())
