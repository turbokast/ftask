"""The agents' (and the board's) side of the secrets broker: one request on a unix socket per call.

Nothing here can read a value or write one the human typed: the broker has no such operation on this socket. When the broker is
installed, `ftask-vault secret ...` and `ftask-vault exec ...` come here instead of opening the store (the agents' user cannot).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import sys

SOCKET_ENV = "FTASK_VAULT_SOCKET"
DEFAULT_SOCKET = "/run/ftask-vault/broker.sock"
CONFIG_PATH = "/etc/ftask-vault/config.json"
MAX_LINE = 8 * 1024 * 1024


class BrokerUnavailable(Exception):
    pass


class BrokerRefused(Exception):
    def __init__(self, message: str, code: str = "refused"):
        super().__init__(message)
        self.code = code


def socket_path() -> str:
    return os.environ.get(SOCKET_ENV) or DEFAULT_SOCKET


def enabled() -> bool:
    """True when this machine runs the broker. FTASK_VAULT_SOCKET=off (the test suite) or an empty value turns it off, a path points elsewhere."""
    env = os.environ.get(SOCKET_ENV)
    if env is not None:
        return env not in ("", "off")
    return os.path.exists(DEFAULT_SOCKET) or os.path.exists(CONFIG_PATH)


def _connect(timeout: float | None) -> socket.socket:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(socket_path())
    except OSError as e:
        s.close()
        raise BrokerUnavailable("the secrets broker is not running or not reachable by this user (systemctl status ftask-vault.service): "
                                + (e.strerror or "")) from None
    return s


def _send(s: socket.socket, req: dict) -> None:
    try:
        s.sendall(json.dumps(req, separators=(",", ":")).encode("utf-8") + b"\n")
    except (BrokenPipeError, ConnectionResetError):
        pass  # the broker answered and closed without reading (a refused uid, too many connections): its reply is still to be read


def _line(f) -> dict:
    raw = f.readline(MAX_LINE)
    if not raw:
        raise BrokerUnavailable("the secrets broker closed the connection")
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError:
        raise BrokerUnavailable("the secrets broker sent something unreadable") from None


def call(op: str, timeout: float | None = 30, **fields) -> dict:
    s = _connect(timeout)
    try:
        _send(s, {"op": op, **fields})
        with s.makefile("rb") as f:
            res = _line(f)
    except OSError as e:  # a time-out or a dropped connection
        raise BrokerUnavailable(f"the secrets broker did not answer ({type(e).__name__})") from None
    finally:
        s.close()
    if not res.get("ok"):
        raise BrokerRefused(res.get("error", "refused"), res.get("code", "refused"))
    return res


START_WAIT = 180.0  # the broker may first have to clean up after an earlier command


def run_exec(bindings: list, argv: list, stdout=None, stderr=None) -> int:
    """Ask the broker to run `argv` with the secrets in the named variables. Returns the command's exit code; its scrubbed output is written as it comes."""
    stdout = stdout if stdout is not None else sys.stdout.buffer
    stderr = stderr if stderr is not None else sys.stderr.buffer
    call("ping", timeout=20)  # systemd holds the socket open even when the broker cannot start: say so instead of waiting for ever
    s = _connect(START_WAIT)  # until the command has started; after that it may take as long as the policy allows
    try:
        _send(s, {"op": "exec", "bindings": [list(b) for b in bindings], "argv": argv})
        with s.makefile("rb") as f:
            while True:
                fr = _line(f)
                if fr.get("started"):
                    s.settimeout(None)
                elif "o" in fr or "e" in fr:
                    dst = stdout if "o" in fr else stderr
                    dst.write(base64.b64decode(fr.get("o") or fr["e"]))
                    dst.flush()
                elif "exit" in fr:
                    if fr.get("ended"):
                        stderr.write(f"\n[ftask-vault: the command was stopped ({fr['ended']})]\n".encode())
                        stderr.flush()
                    return int(fr["exit"])
                else:
                    raise BrokerRefused(fr.get("error", "refused"), fr.get("code", "refused"))
    except TimeoutError:
        raise BrokerUnavailable("the secrets broker did not start the command in time") from None
    except KeyboardInterrupt:
        return 130
    finally:
        s.close()


# --------------------------------------------------------------------------
# the ftask-vault secret / exec commands, in broker mode
# --------------------------------------------------------------------------

HELP = """\
ftask-vault secret / exec (through the secrets broker): secrets that agents use without reading them.

The store, its key and the audit belong to a separate system account; this user cannot read them. What may run with a secret is
an allowlist the human keeps (/etc/ftask-vault/policy.json, owned by root): a program by its full path, its sub-command and its flags. Anything else is refused.

  ftask-vault secret list                     names, notes, dates, what each may run (never values)
  ftask-vault secret show NAME
  ftask-vault secret new NAME [--kind token|hex|base64|password] [--bytes N | --length N] [--note ..]
                                              makes a random value, stores it, never shows it
  ftask-vault secret roll NAME                a new random value for a GENERATED secret
  ftask-vault secret rm NAME                  removes a GENERATED secret
  ftask-vault exec NAME[=VAR] [NAME2[=VAR2] ..] -- COMMAND [ARGS..]
                                              runs COMMAND (a real program on the allowlist: no shell, no interpreter) with the value in VAR,
                                              in a clean environment; the value is replaced by [secret NAME] in its output.
                                              No stdin, no working directory of yours: the broker's account runs it.

A value the human types is saved only on their secure page (see `ftask-vault secret show NAME` or the board's Logins page for its address); it needs
their passphrase.
Every exec is recorded, every refused one too; unusual use raises an alarm on the board.
"""


def _print_rows(rows):
    for m in rows:
        if "problem" in m:
            print(f"{m['name']}\tPROBLEM: {m['problem']}")
        else:
            allowed = "; ".join(m.get("allowed") or []) or "nothing allowed yet"
            print(f"{m['name']}\t{m['origin']}{'' if m.get('verified') else ' (not verified)'}\t{m['saved']}\t${m['env']}\t"
                  f"{m.get('exec_count', 0)} execs\t{m['note']}\tallowed: {allowed}")


def main(argv: list) -> int:
    """`secret ...` and `exec ...`, then whatever the broker has raised meanwhile goes on the board."""
    from . import boardtasks
    try:
        return _main(argv)
    finally:
        boardtasks.relay()


def _refused(e: BrokerRefused) -> None:
    print(f"ftask-vault: {e}", file=sys.stderr)
    if e.code == "locked":
        from . import boardtasks
        try:
            boardtasks.locked(call("status", timeout=5)["page"])
        except (BrokerRefused, BrokerUnavailable, KeyError):
            pass


def _main(argv: list) -> int:
    from . import vault
    try:
        if argv and argv[0] == "exec":
            rest = argv[1:]
            if rest and rest[0] in ("-h", "--help"):
                print(HELP)
                return 0
            if "--" not in rest:
                raise vault.Invalid("usage: ftask-vault exec NAME[=VAR] [..] -- COMMAND [ARGS..]")
            i = rest.index("--")
            return run_exec(vault.parse_bindings(rest[:i]), rest[i + 1:])
        if argv[1:2] == ["to-aws"]:
            raise vault.VaultError("to-aws is not available with the broker")
        ap = argparse.ArgumentParser(prog="ftask-vault secret", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
        sub = ap.add_subparsers(dest="cmd", required=True)
        sub.add_parser("list")
        for n in ("show", "rm", "roll"):
            p = sub.add_parser(n)
            p.add_argument("name")
            if n == "roll":
                p.add_argument("--kind", choices=vault.KINDS)
                p.add_argument("--bytes", type=int, default=None)
                p.add_argument("--length", type=int, default=None)
        s = sub.add_parser("set")
        s.add_argument("name")
        s.add_argument("--note", default="")
        s.add_argument("--replace", action="store_true")
        n = sub.add_parser("new")
        n.add_argument("name")
        n.add_argument("--kind", choices=vault.KINDS, default="token")
        n.add_argument("--bytes", type=int, default=None)
        n.add_argument("--length", type=int, default=None)
        n.add_argument("--note", default="")
        a = ap.parse_args(argv[1:] if argv and argv[0] == "secret" else argv)
        if a.cmd == "list":
            res = call("list")
            if res["locked"]:
                print("(the store is locked: the human unlocks it at " + res["page"] + ")", file=sys.stderr)
            _print_rows(res["secrets"]) if res["secrets"] else print("no stored secrets yet")
        elif a.cmd == "show":
            print(json.dumps(call("show", name=a.name)["secret"], indent=1))
        elif a.cmd == "set":
            page = call("status")["page"]
            raise vault.VaultError("a secret you type is saved on the human's secure page, which asks for their passphrase: " + page
                                   + "?name=" + a.name)
        elif a.cmd == "new":
            m = call("new", name=a.name, kind=a.kind, size=vault._cli_size(a.kind, a.bytes, a.length), note=a.note)["secret"]
            print(f"created {m['name']} ({m['kind']}); the value was generated and stored, not shown. "
                  f"Use it with: ftask-vault exec {m['name']} -- COMMAND (variable ${m['env']}), once the human's policy allows a command for it")
        elif a.cmd == "roll":
            kind = a.kind or call("show", name=a.name)["secret"].get("kind")
            m = call("roll", name=a.name, kind=a.kind, size=vault._cli_size(kind, a.bytes, a.length))["secret"]
            print(f"rolled {m['name']}: a new {m['kind']} value is stored, not shown. Whatever holds the old value must be updated.")
        elif a.cmd == "rm":
            call("rm", name=a.name)
            print(f"removed {a.name}")
    except BrokerRefused as e:
        _refused(e)
        return 1
    except BrokerUnavailable as e:
        print(f"ftask-vault: {e}", file=sys.stderr)
        return 1
    except vault.lg.LoginError as e:
        print(f"ftask-vault: {e}", file=sys.stderr)
        return 1
    return 0
