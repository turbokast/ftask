"""What the broker may run with a secret: the human's allowlist, default-deny.

A rule names an executable by its resolved absolute path, the sub-command that may be run and the flags that sub-command may
take. Nothing else runs. The policy file is owned by root (the human edits it with sudo) and is read again whenever it changes.

    {
      "version": 1,
      "secrets": {
        "acme/fly-root-token": {
          "env": ["FLY_API_TOKEN"],
          "timeout": 120,
          "commands": [
            {"exe": "/usr/local/bin/flyctl", "sub": ["status"], "flags": {"-a": 1, "--app": 1, "--json": 0}},
            {"exe": "/usr/local/bin/flyctl", "sub": ["machine", "list"], "flags": {"-a": 1, "--app": 1}}
          ]
        }
      }
    }

* Secret names may be patterns (`fnmatch`): an exact name wins, then the first pattern that matches, in file order.
* `alarm_execs`: how many execs of this secret in 10 minutes raise the board's "unusual use" alarm (default 20). A secret a poller uses on purpose
  needs a higher number; the alarm exists to catch a loop that guesses a value one character at a time.
* `env`: the environment variables the value may be put in (default: only the name in capitals).
* `sub`: leading arguments that must match exactly (may be empty for a tool with no sub-commands).
* `flags`: flag -> 0 (no value) or 1 (takes a value, as `--app X` or `--app=X`). A flag that is not listed is refused, and so
  are bundled short flags (`-ya`). Flags are looked at after the `sub` words only.
* `positional`: how many other words are allowed after the flags (default 0); `positional_re` every one must fully match.
* `prefix_args`: words the broker puts in front of the agent's own, fixed by the human (for example `["-sS", "-K", "-"]`).
* `stdin`: text the broker sends to the command's standard input, with `{value}` replaced by the secret (only with exactly one secret).
  This is how a program that wants the token in a header or a config file gets it without a shell: the value is never in the command
  line (which every user can read in /proc). `stdin_escape` is `"none"` (default) or `"curl"` (for a quoted curl config value).
* Executables are matched after symlinks are resolved. The file and every folder above it must be owned by a trusted user
  (root) and writable by nobody else, otherwise a program the agents can replace would run with the secret. Shells and
  interpreters never run, nor does any script (a file starting `#!`), whatever the policy says.

Pinned scripts are the one way a Python script runs with a secret. The human copies the script, once, with
sudo into a root-owned folder (the broker's `pin-script SRC NAME`, which also writes its fingerprint into the policy). A command entry then names
it instead of a program:

    {"pinned": "alerts-poller", "module": "poll_alerts", "sha256": "<64 hex>", "sub": [], "flags": {"--max": 1}, "positional": 0}

and the agent asks for `pinned:alerts-poller --max 50`. Before every run the broker checks the whole folder PINNED_ROOT/NAME again: every
file and folder owned by a trusted user and writable by nobody else, no links, no compiled caches, and the fingerprint of all of it equal to
`sha256`. Then it runs /usr/bin/python3 -I -S -B (no environment variables, no user or site packages, no caches written) with only that
folder after the standard library, so the exact copy they pinned is the only code that runs. Changing the script needs their sudo again.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import stat
from pathlib import Path

from . import vault

FIXED_PATH = ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin")
MAX_ARGS = 64
MAX_ARG_LEN = 4096
DEFAULT_TIMEOUT, MAX_TIMEOUT = 120, 600

PINNED_ROOT = "/opt/ftask-vault/pinned"
PINNED_PYTHON = "/usr/bin/python3"
PINNED_PREFIX = "pinned:"
PINNED_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
PINNED_MAX_FILES, PINNED_MAX_BYTES = 500, 20 << 20
# Started as `python3 -I -S -B -c LAUNCHER FOLDER MODULE ARGS...`: the folder goes AFTER the standard library (a pinned json.py cannot
# replace the real one) and the module runs as __main__.
LAUNCHER = ("import sys,runpy;d=sys.argv.pop(1);m=sys.argv.pop(1);sys.path.append(d);sys.argv[0]=m;"
            "runpy.run_module(m,run_name='__main__',alter_sys=True)")

# Shells, interpreters, and programs whose job is to run another program, read or send arbitrary files, or debug another process.
FORBIDDEN = re.compile(
    r"^(?:sh|bash|dash|zsh|fish|ksh\d*|csh|tcsh|ash|busybox|rbash|rsh|env|xargs|nohup|setsid|timeout|nice|ionice|stdbuf|chroot|su|sudo|doas|"
    r"python[\d.]*|pypy[\d.]*|perl[\d.]*|ruby[\d.]*|node(?:js)?|deno|bun|php[\d.]*|lua[\d.]*|tclsh[\d.]*|wish|java|"
    r"awk|gawk|mawk|nawk|sed|find|tar|cpio|zip|unzip|rsync|scp|sftp|ssh|nc|ncat|netcat|socat|telnet|ftp|"
    r"gdb|strace|ltrace|ld\.so|ld-linux.*|xxd|od|hexdump|base64|openssl|vim?|view|vi|nano|emacs|ed|less|more|man|"
    r"script|expect|watch|flock|unshare|nsenter|systemd-run|docker|podman|nerdctl|kubectl|mount|"
    r"setpriv|taskset|prlimit|chrt|runuser|newgrp|sg|time|numactl|pkexec|nsjail|bwrap|firejail|capsh|parallel|run-parts|start-stop-daemon|"
    r"tmux|screen|busctl|machinectl|loginctl|systemctl|ssh-agent|vim\.[a-z]+|nvim|pico|rvim|rview|git-[a-z-]+|"
    r"cat|tee|dd|cp|mv|ln|install|tail|head|bash-static|git)$")


class Plan:
    """What `Policy.check` decided: the program, its full argument list, the time it may take and what to feed its standard input."""

    def __init__(self, real, args, timeout, sub, stdin=None, escape="none", label=None):
        self.real, self.args, self.timeout, self.sub, self.stdin, self.escape = real, args, timeout, sub, stdin, escape
        self.label = label or " ".join([real, *sub])  # what the audit log shows

    def stdin_for(self, value: str) -> bytes | None:
        if self.stdin is None:
            return None
        v = value
        if self.escape == "curl":
            v = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
        return self.stdin.replace("{value}", v).encode("utf-8")


class Denied(Exception):
    """The request is not allowed by the policy. The message is safe to show to the agent that asked."""


class PolicyError(Exception):
    """The policy file itself is unusable."""


def _trusted_chain(path: str, trusted_uids, levels: int | None = None) -> str | None:
    """None when `path` and every folder above it (or only the nearest `levels` of them) is owned by a trusted user and not writable by
    group or others; else why not."""
    p = Path(path)
    for q in [p, *p.parents][:None if levels is None else levels + 1]:
        try:
            st = os.lstat(q)
        except OSError as e:
            return f"{q}: {e.strerror}"
        if st.st_uid not in trusted_uids:
            return f"{q} is not owned by a trusted user"
        if st.st_mode & 0o022:
            return f"{q} can be written by someone other than its owner"
    return None


def resolve_exe(arg0: str, trusted_uids=(0,)) -> str:
    """The real path of the program the agent named, or Denied. A bare name is looked up in a fixed list of system folders, never
    in the caller's PATH; a path must be absolute."""
    if not isinstance(arg0, str) or not arg0 or "\x00" in arg0:
        raise Denied("name the program to run")
    if "/" in arg0:
        if not arg0.startswith("/"):
            raise Denied("give the program's full path (/usr/bin/NAME) or just its name, not a relative path")
        found = arg0
    else:
        found = next((os.path.join(d, arg0) for d in FIXED_PATH if os.path.isfile(os.path.join(d, arg0)) and os.access(os.path.join(d, arg0), os.X_OK)), None)
        if found is None:
            raise Denied(f"{arg0!r} is not an installed program in the system folders ({', '.join(FIXED_PATH)})")
    real = os.path.realpath(found)
    try:
        st = os.stat(real)
    except OSError:
        raise Denied(f"{arg0!r} cannot be found") from None
    if not stat.S_ISREG(st.st_mode) or not st.st_mode & 0o111:
        raise Denied(f"{real} is not a program")
    return real


def _hard_refusal(real: str, trusted_uids) -> str | None:
    base = os.path.basename(real)
    if FORBIDDEN.match(base):
        return f"{base} is a shell, interpreter or general-purpose tool and is never run with a secret"
    try:
        with open(real, "rb") as f:
            head = f.read(4)
    except OSError:
        return f"{real} cannot be read"
    if head[:2] == b"#!":
        return f"{real} is a script, and scripts are never run with a secret"
    if head != b"\x7fELF":
        return f"{real} is not a compiled program"
    why = _trusted_chain(real, trusted_uids)
    if why:
        return f"{real} is not safe to run with a secret: {why}"
    return None


def pinned_digest(folder: str, trusted_uids) -> str:
    """The fingerprint of a pinned folder: every folder and file in it by relative path, file mode and content. Raises Denied when the folder
    could be changed by an untrusted user or holds something that could run code other than what is fingerprinted (a link, a device, a cache)."""
    h = hashlib.sha256(b"ftask-vault-pinned-1\n")
    files = size = 0
    stack = [""]
    while stack:
        rel = stack.pop()
        here = os.path.join(folder, rel) if rel else folder
        try:
            st = os.lstat(here)
        except OSError as e:
            raise Denied(f"pinned folder {here}: {e.strerror}") from None
        if not stat.S_ISDIR(st.st_mode):
            raise Denied(f"pinned folder {here} is not a folder")
        if st.st_uid not in trusted_uids or st.st_mode & 0o022:
            raise Denied(f"pinned folder {here} is not owned by a trusted user or can be written by someone else")
        h.update(f"D {rel}\n".encode())
        try:
            names = sorted(os.listdir(here))
        except OSError as e:
            raise Denied(f"pinned folder {here}: {e.strerror}") from None
        subdirs = []
        for n in names:
            r = f"{rel}/{n}" if rel else n
            p = os.path.join(folder, r)
            if n == "__pycache__" or n.endswith((".pyc", ".pyo", ".so", ".pth")) or "\n" in n:
                raise Denied(f"pinned folder holds {r}: compiled code, caches and path files are not allowed (pin the source only)")
            st = os.lstat(p)
            if stat.S_ISDIR(st.st_mode):
                subdirs.append(r)
                continue
            if not stat.S_ISREG(st.st_mode):
                raise Denied(f"pinned folder holds {r}, which is a link or a special file")
            if st.st_uid not in trusted_uids or st.st_mode & 0o022 or st.st_nlink != 1:
                raise Denied(f"pinned file {r} is not owned by a trusted user, can be written by someone else, or has another name (hard link)")
            files += 1
            size += st.st_size
            if files > PINNED_MAX_FILES or size > PINNED_MAX_BYTES:
                raise Denied(f"pinned folder is too big (at most {PINNED_MAX_FILES} files, {PINNED_MAX_BYTES >> 20} MB)")
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                fst = os.fstat(fd)
                if (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
                    raise Denied(f"pinned file {r} changed while it was checked")
                fh = hashlib.sha256()
                while chunk := os.read(fd, 1 << 16):
                    fh.update(chunk)
            finally:
                os.close(fd)
            h.update(f"F {r} {stat.S_IMODE(st.st_mode):o} {fh.hexdigest()}\n".encode())
        stack.extend(reversed(subdirs))
    return h.hexdigest()


class Policy:
    def __init__(self, path: str, trusted_uids=(0,), file_uids=None, pinned_root: str = PINNED_ROOT, python: str = PINNED_PYTHON):
        self.path = path
        self.trusted = set(trusted_uids)
        self.file_uids = set(trusted_uids if file_uids is None else file_uids)
        self._sig = None
        self._rules: dict = {}
        self._patterns: list = []
        self.error: str | None = None
        self.pinned_root, self.python = pinned_root, python
        self.pinned_root_levels = None  # how many folders above the pinned root are checked (None: up to /); tests only

    # ---- loading ----------------------------------------------------------

    def _read(self) -> tuple:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError as e:
            raise PolicyError(f"cannot open the policy {self.path}: {e.strerror}") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid not in self.file_uids or st.st_mode & 0o022:
                raise PolicyError(f"the policy {self.path} must be a plain file owned by a trusted user and writable by nobody else")
            why = _trusted_chain(str(Path(self.path).parent), self.file_uids, 0)
            if why:
                raise PolicyError(f"the policy's folder is not safe: {why}")
            raw = os.read(fd, 1 << 20)
            sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        finally:
            os.close(fd)
        try:
            doc = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise PolicyError(f"the policy {self.path} is not valid JSON") from None
        return doc, sig

    def reload(self) -> None:
        """Read the file again if it changed. A broken new file leaves the previous rules in force and sets `error`; a file that is gone,
        and a broken or unsafe first one, mean no rules at all (everything is denied)."""
        try:
            sig = self._sig_now()
        except PolicyError as e:
            self.error = str(e)
            if not os.path.lexists(self.path):
                self._sig = None
            if self._sig is None:
                self._rules, self._patterns = {}, []
            return
        if sig == self._sig:
            return
        try:
            doc, sig = self._read()
            rules = _validate(doc)
        except PolicyError as e:
            self.error = str(e)
            return
        self._sig = sig
        self.error = None
        self._rules = {k: v for k, v in rules.items() if "*" not in k and "?" not in k and "[" not in k}
        self._patterns = [(k, v) for k, v in rules.items() if k not in self._rules]

    def _sig_now(self):
        try:
            st = os.stat(self.path)
        except OSError as e:
            raise PolicyError(f"cannot open the policy {self.path}: {e.strerror}") from None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    # ---- queries ----------------------------------------------------------

    def rule_for(self, name: str) -> dict | None:
        self.reload()
        if name in self._rules:
            return self._rules[name]
        for pat, rule in self._patterns:
            if fnmatch.fnmatchcase(name, pat):
                return rule
        return None

    def alarm_limit(self, name: str) -> int:
        rule = self.rule_for(name)
        return rule["alarm_execs"] if rule else vault.EXEC_ALARM_EXECS

    def env_for(self, name: str) -> list:
        rule = self.rule_for(name)
        return list(rule["env"]) if rule and rule.get("env") else [vault.default_env(name)]

    def describe(self, name: str) -> list:
        """The allowed commands for a secret as readable lines, for `secret show`."""
        rule = self.rule_for(name)
        if not rule:
            return []
        return [" ".join([c["exe"] if "exe" in c else PINNED_PREFIX + c["pinned"], *c["sub"],
                          *(f"[{f}{' X' if n else ''}]" for f, n in sorted(c["flags"].items()))]
                         + (["[ARG ...]"] if c["positional"] else [])) for c in rule["commands"]]

    def check(self, name: str, var: str, argv: list) -> Plan:
        """The Plan for running `argv` with the secret `name` in `var`, or raise Denied."""
        rule = self.rule_for(name)
        if rule is None:
            raise Denied(f"no command is allowed with {name!r}: the human has not given it a rule (policy: {self.path})")
        if var not in (rule.get("env") or [vault.default_env(name)]):
            raise Denied(f"{name!r} may only be put in: {', '.join(rule.get('env') or [vault.default_env(name)])}")
        if not isinstance(argv, list) or not argv or len(argv) > MAX_ARGS or not all(isinstance(a, str) for a in argv):
            raise Denied(f"the command must be 1 to {MAX_ARGS} words")
        if any(len(a) > MAX_ARG_LEN or "\x00" in a for a in argv):
            raise Denied("a word of the command is too long or contains a NUL")
        if argv[0].startswith(PINNED_PREFIX):
            return self._check_pinned(name, rule, argv)
        real = resolve_exe(argv[0], self.trusted)
        why = _hard_refusal(real, self.trusted)
        if why:
            raise Denied(why)
        args = argv[1:]
        last = None
        for cmd in rule["commands"]:
            if "exe" not in cmd or os.path.realpath(cmd["exe"]) != real:
                continue
            sub = cmd["sub"]
            if args[:len(sub)] != sub:
                last = f"{real} may be run with {name!r} only as: " + "; ".join(self.describe(name))
                continue
            problem = _check_flags(cmd, args[len(sub):])
            if problem is None:
                return Plan(real, [*cmd["prefix_args"], *args], int(rule.get("timeout", DEFAULT_TIMEOUT)), list(sub), cmd.get("stdin"), cmd.get("stdin_escape", "none"))
            last = problem
        raise Denied(last or f"{real} is not allowed with {name!r}: " + ("it may be run only as " + "; ".join(self.describe(name)) if self.describe(name) else "no command is allowed"))


    def pinned_python(self) -> str:
        """The interpreter pinned scripts run with: a root-owned compiled program in root-owned folders, or Denied."""
        real = os.path.realpath(self.python)
        try:
            with open(real, "rb") as f:
                elf = f.read(4) == b"\x7fELF"
        except OSError:
            raise Denied(f"{self.python} cannot be read") from None
        why = None if elf else f"{real} is not a compiled program"
        why = why or _trusted_chain(real, self.trusted)
        if why:
            raise Denied(f"the interpreter for pinned scripts is not safe: {why}")
        return real

    def pinned_folder(self, pin: str) -> str:
        folder = os.path.join(self.pinned_root, pin)
        why = _trusted_chain(self.pinned_root, self.trusted, self.pinned_root_levels)
        if why:
            raise Denied(f"the pinned scripts folder is not safe: {why}")
        return folder

    def _check_pinned(self, name: str, rule: dict, argv: list) -> Plan:
        pin = argv[0][len(PINNED_PREFIX):]
        if not PINNED_NAME_RE.fullmatch(pin):
            raise Denied("a pinned script is named pinned:NAME (lower-case letters, digits and dashes)")
        cmds = [c for c in rule["commands"] if c.get("pinned") == pin]
        if not cmds:
            raise Denied(f"the pinned script {pin!r} is not allowed with {name!r}" + (": it may be run only as " + "; ".join(self.describe(name)) if self.describe(name) else ""))
        folder = self.pinned_folder(pin)
        digest = pinned_digest(folder, self.trusted)
        python = self.pinned_python()
        args = argv[1:]
        last = None
        for cmd in cmds:
            if digest != cmd["sha256"]:
                last = (f"the pinned script {pin!r} is not the copy the human approved (its fingerprint changed): "
                        f"they must pin it again with sudo")
                continue
            sub = cmd["sub"]
            if args[:len(sub)] != sub:
                last = f"pinned:{pin} may be run with {name!r} only as: " + "; ".join(self.describe(name))
                continue
            problem = _check_flags(cmd, args[len(sub):])
            if problem is None:
                return Plan(python, ["-I", "-S", "-B", "-c", LAUNCHER, folder, cmd["module"], *cmd["prefix_args"], *args],
                            int(rule.get("timeout", DEFAULT_TIMEOUT)), list(sub), cmd.get("stdin"), cmd.get("stdin_escape", "none"),
                            label=" ".join([PINNED_PREFIX + pin, *sub]))
            last = problem
        raise Denied(last)


def _check_flags(cmd: dict, rest: list) -> str | None:
    flags, positional, rx = cmd["flags"], 0, cmd.get("_rx")
    i = 0
    while i < len(rest):
        tok = rest[i]
        i += 1
        if tok == "--":
            for p in rest[i:]:
                positional += 1
                if rx and not rx.fullmatch(p):
                    return f"an argument does not have the allowed form ({cmd['positional_re']})"
            break
        if tok.startswith("-") and len(tok) > 1:
            flag, eq, val = tok.partition("=")
            want = flags.get(flag)
            if want is None:
                return f"the flag {flag} is not allowed here"
            if eq and not want:
                return f"{flag} takes no value"
            if want:
                if not eq:
                    if i >= len(rest):
                        return f"{flag} needs a value"
                    val = rest[i]
                    i += 1
                if val.startswith(("-", "@")):  # `@file` makes some programs read a file; a leading dash makes the next word a flag to them
                    return f"the value of {flag} may not start with - or @"
            continue
        positional += 1
        if rx and not rx.fullmatch(tok):
            return f"an argument does not have the allowed form ({cmd['positional_re']})"
    if positional > cmd["positional"]:
        return f"too many arguments (at most {cmd['positional']} allowed here)"
    return None


def _validate(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("secrets"), dict):
        raise PolicyError('the policy must be {"version": 1, "secrets": {NAME: {...}}}')
    out = {}
    for name, rule in doc["secrets"].items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9._/*?\[\]-]{1,200}", name):
            raise PolicyError(f"bad secret name or pattern {name!r}")
        if not isinstance(rule, dict) or set(rule) - {"env", "timeout", "commands", "note", "alarm_execs"}:
            raise PolicyError(f"{name}: a rule has only env, timeout, alarm_execs, commands (and a note)")
        alarm = rule.get("alarm_execs", vault.EXEC_ALARM_EXECS)
        if isinstance(alarm, bool) or not isinstance(alarm, int) or not 1 <= alarm <= 100000:
            raise PolicyError(f"{name}: alarm_execs is a number from 1 to 100000")
        env = rule.get("env")
        if env is not None:
            if not isinstance(env, list) or not env:
                raise PolicyError(f"{name}: env must be a list of variable names")
            for v in env:
                try:
                    vault._check_env(v)
                except vault.VaultError as e:
                    raise PolicyError(f"{name}: {e}") from None
        timeout = rule.get("timeout", DEFAULT_TIMEOUT)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= MAX_TIMEOUT:
            raise PolicyError(f"{name}: timeout is 1 to {MAX_TIMEOUT} seconds")
        cmds = rule.get("commands")
        if not isinstance(cmds, list):
            raise PolicyError(f"{name}: commands must be a list")
        clean = []
        for c in cmds:
            common = {"sub", "flags", "positional", "positional_re", "prefix_args", "stdin", "stdin_escape"}
            if not isinstance(c, dict):
                raise PolicyError(f"{name}: each command is an object")
            pinned = "pinned" in c
            if pinned:
                if "exe" in c or set(c) - common - {"pinned", "module", "sha256"}:
                    raise PolicyError(f"{name}: a pinned command has pinned, module, sha256 (no exe), sub, flags, positional, positional_re, prefix_args, stdin, stdin_escape")
                if not isinstance(c["pinned"], str) or not PINNED_NAME_RE.fullmatch(c["pinned"]):
                    raise PolicyError(f"{name}: pinned is a name of lower-case letters, digits and dashes")
                if not isinstance(c.get("module"), str) or not MODULE_RE.fullmatch(c["module"]):
                    raise PolicyError(f"{name}: module is a Python module name (like poll_alerts or tools.fetch)")
                if not isinstance(c.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", c["sha256"]):
                    raise PolicyError(f"{name}: sha256 is the pinned folder's fingerprint (64 hex), as printed by pin-script")
            else:
                if not isinstance(c.get("exe"), str) or set(c) - common - {"exe"}:
                    raise PolicyError(f"{name}: each command has exe, sub, flags, positional, positional_re, prefix_args, stdin, stdin_escape")
                exe = c["exe"]
                if not exe.startswith("/") or "\x00" in exe:
                    raise PolicyError(f"{name}: exe must be an absolute path, got {exe!r}")
                real = os.path.realpath(exe)
                if FORBIDDEN.match(os.path.basename(real)) or FORBIDDEN.match(os.path.basename(exe)):
                    raise PolicyError(f"{name}: {exe} is a shell, interpreter or general-purpose tool and cannot be allowed")
            sub = c.get("sub", [])
            if not isinstance(sub, list) or not all(isinstance(s, str) and s and not s.startswith("-") and "\x00" not in s for s in sub):
                raise PolicyError(f"{name}: sub is a list of plain words")
            flags = c.get("flags", {})
            if not isinstance(flags, dict) or not all(isinstance(f, str) and re.fullmatch(r"--?[A-Za-z0-9][A-Za-z0-9-]*", f) and v in (0, 1) and not isinstance(v, bool)
                                                      for f, v in flags.items()):
                raise PolicyError(f"{name}: flags maps each flag (-x or --long) to 0 or 1")
            pos = c.get("positional", 0)
            if isinstance(pos, bool) or not isinstance(pos, int) or not 0 <= pos <= MAX_ARGS:
                raise PolicyError(f"{name}: positional is a count")
            prefix = c.get("prefix_args", [])
            if not isinstance(prefix, list) or not all(isinstance(a, str) and "\x00" not in a for a in prefix):
                raise PolicyError(f"{name}: prefix_args is a list of words")
            item = {"sub": sub, "flags": flags, "positional": pos, "prefix_args": prefix}
            if pinned:
                item.update(pinned=c["pinned"], module=c["module"], sha256=c["sha256"])
            else:
                item["exe"] = c["exe"]
            if "stdin" in c:
                if not isinstance(c["stdin"], str) or "{value}" not in c["stdin"] or c.get("stdin_escape", "none") not in ("none", "curl"):
                    raise PolicyError(f"{name}: stdin is a text containing {{value}}; stdin_escape is none or curl")
                item["stdin"], item["stdin_escape"] = c["stdin"], c.get("stdin_escape", "none")
            if "positional_re" in c:
                try:
                    item["_rx"] = re.compile(c["positional_re"])
                except (re.error, TypeError):
                    raise PolicyError(f"{name}: positional_re is not a valid pattern") from None
                item["positional_re"] = c["positional_re"]
            clean.append(item)
        out[name] = {"env": env, "timeout": timeout, "commands": clean, "alarm_execs": alarm}
    return out


def check_file(path: str, trusted_uids=(0,), file_uids=None, pinned_root: str = PINNED_ROOT) -> list:
    """Problems with a policy file and with the programs it names, one line each; empty when it is sound. Used by the setup script."""
    pol = Policy(path, trusted_uids, file_uids, pinned_root)
    pol.reload()
    problems = [pol.error] if pol.error else []
    for name, rule in list(pol._rules.items()) + pol._patterns:
        for c in rule["commands"]:
            if "pinned" in c:
                try:
                    pol.pinned_python()
                    got = pinned_digest(pol.pinned_folder(c["pinned"]), pol.trusted)
                    if got != c["sha256"]:
                        problems.append(f"{name}: pinned:{c['pinned']} fingerprint is {got}, the policy says {c['sha256']}")
                except Denied as e:
                    problems.append(f"{name}: pinned:{c['pinned']}: {e}")
                continue
            real = os.path.realpath(c["exe"])
            if not os.path.exists(real):
                problems.append(f"{name}: {c['exe']} does not exist")
                continue
            why = _hard_refusal(real, set(trusted_uids))
            if why:
                problems.append(f"{name}: {why}")
    return problems


def pin_script(src: str, pin: str, root: str = PINNED_ROOT, policy_path: str | None = None, secret: str | None = None,
               module: str | None = None, positional: int | None = None, flags: dict | None = None, sub: list | None = None,
               trusted_uids=(0,), expect: str | None = None, timeout: int | None = None, alarm_execs: int | None = None,
               env: list | None = None) -> dict:
    """Copy SRC (one .py file, or a folder of Python source) to ROOT/PIN as a fresh copy owned by whoever runs this (root, under sudo) and return
    {"sha256", "files", "folder"}. With `secret`, also write the fingerprint into that secret's rule in the policy (adding a command for the pin
    if it has none). Run by the human with sudo, from the installed code only, never from a folder the agents can write."""
    if not PINNED_NAME_RE.fullmatch(pin or ""):
        raise PolicyError("the pin name is lower-case letters, digits and dashes")
    if timeout is not None and not 1 <= timeout <= MAX_TIMEOUT:
        raise PolicyError(f"--timeout is from 1 to {MAX_TIMEOUT} seconds")
    if alarm_execs is not None and not 1 <= alarm_execs <= 100000:
        raise PolicyError("--alarm-execs is from 1 to 100000")
    if (timeout is not None or alarm_execs is not None or env is not None) and secret is None:
        raise PolicyError("--timeout, --alarm-execs and --env change the secret's rule: give --secret too")
    srcp = Path(src)
    if not srcp.is_absolute():
        raise PolicyError(f"give the full path of {src}")
    if srcp.suffix == ".py" and module is None:
        module = srcp.stem
    if module is not None and not MODULE_RE.fullmatch(module):
        raise PolicyError(f"{module!r} is not a Python module name")
    if secret is not None:  # every rule mistake is refused now, before the pinned copy in use is replaced
        if policy_path is None:
            raise PolicyError("give the policy file to update")
        _pin_doc(policy_path, secret, pin, "0" * 64, module, positional, flags, sub, timeout, alarm_execs, env)
    rootp = Path(root)
    rootp.mkdir(mode=0o755, parents=True, exist_ok=True)
    new = rootp / f".{pin}.new-{os.getpid()}"
    old = rootp / f".{pin}.old-{os.getpid()}"
    import shutil
    shutil.rmtree(new, ignore_errors=True)
    os.mkdir(new, 0o700)  # nobody else can read the copy until it is fingerprinted and moved in place
    try:
        copied = _copy_source(src, new)
        if module is not None:
            first = module.split(".")[0]
            if not ((new / f"{first}.py").is_file() or (new / first).is_dir()):
                raise PolicyError(f"module {module!r} is not in what was pinned")
        # fingerprint (folder modes are not part of it) and compare while the copy is still readable only by us
        digest = pinned_digest(str(new), set(trusted_uids))
        if expect is not None and digest != expect.strip().lower():
            raise PolicyError(f"the copy's fingerprint is {digest}, not the reviewed {expect.strip()}: the source changed after the review, so nothing was pinned")
        for dirpath, _, _ in os.walk(new):
            os.chmod(dirpath, 0o755)
        target = rootp / pin
        if target.exists():
            os.rename(target, old)
        os.rename(new, target)
        shutil.rmtree(old, ignore_errors=True)
    except BaseException:
        shutil.rmtree(new, ignore_errors=True)
        raise
    result = {"sha256": digest, "files": copied, "folder": str(rootp / pin), "module": module}
    if secret is not None:
        if policy_path is None:
            raise PolicyError("give the policy file to update")
        _pin_into_policy(policy_path, secret, pin, digest, module, positional, flags, sub, timeout, alarm_execs, env)
    return result


def pin_fingerprint(src: str, module: str | None = None) -> dict:
    """The fingerprint SRC would get from `pin-script`, worked out without root (a throw-away copy owned by whoever runs this): the agent
    puts it on the human's task, and `pin-script --expect` refuses to pin anything else."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix="ftask-vault-fp-") as tmp:
        os.chmod(tmp, 0o755)
        res = pin_script(src, "fingerprint", tmp, module=module, trusted_uids=(0, os.getuid()))
    return {"sha256": res["sha256"], "files": res["files"], "module": res["module"]}


def _copy_source(src: str, dest: Path) -> list:
    """Copy SRC into DEST without ever following a link: every folder on the way down is opened relative to its parent with O_NOFOLLOW, so
    swapping a folder for a link while this runs (as root) cannot make it copy a file from elsewhere. Only plain .py-and-data files are copied."""
    import sys
    flags_dir = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    flags_file = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK  # a FIFO must not hang a sudo run
    copied, total = [], [0]
    parent, base = os.path.split(os.path.normpath(src))
    try:
        pfd = os.open(parent, flags_dir)  # the folders above SRC are the human's choice, given on their command line
    except OSError as e:
        raise PolicyError(f"{parent}: {e.strerror}") from None

    def read_file(dirfd, name, rel):
        try:
            fd = os.open(name, flags_file, dir_fd=dirfd)
        except OSError as e:
            raise PolicyError(f"{rel}: {e.strerror} (links are not pinned)") from None
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise PolicyError(f"{rel} is not a plain file")
            chunks = []
            while chunk := os.read(fd, 1 << 16):
                chunks.append(chunk)
                total[0] += len(chunk)
                if total[0] > PINNED_MAX_BYTES:
                    raise PolicyError(f"too much to pin (over {PINNED_MAX_BYTES >> 20} MB)")
            return b"".join(chunks)
        finally:
            os.close(fd)

    def write(rel, data):
        if len(copied) >= PINNED_MAX_FILES:
            raise PolicyError(f"too many files to pin (over {PINNED_MAX_FILES})")
        out_path = dest / rel
        out_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        out = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        try:
            os.write(out, data)
            os.fchmod(out, 0o644)
        finally:
            os.close(out)
        copied.append((rel, hashlib.sha256(data).hexdigest()))

    def walk(dirfd, rel):
        for name in sorted(os.listdir(dirfd)):
            r = f"{rel}/{name}" if rel else name
            st = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                raise PolicyError(f"{r} is a link: pin real files only")
            if stat.S_ISDIR(st.st_mode):
                if name == "__pycache__" or name.startswith("."):
                    continue
                if not rel and name in sys.stdlib_module_names:
                    raise PolicyError(f"{r} has the name of a standard library module")
                try:
                    sub = os.open(name, flags_dir, dir_fd=dirfd)
                except OSError as e:
                    raise PolicyError(f"{r}: {e.strerror}") from None
                try:
                    walk(sub, r)
                finally:
                    os.close(sub)
                continue
            if name.endswith((".pyc", ".pyo")) or name.startswith("."):
                continue
            if name.endswith((".so", ".pth")):
                raise PolicyError(f"{r}: compiled modules and path files cannot be pinned")
            if not rel and name.endswith(".py") and name[:-3] in sys.stdlib_module_names:
                raise PolicyError(f"{r} has the name of a standard library module")
            write(r, read_file(dirfd, name, r))

    try:
        st = os.stat(base, dir_fd=pfd, follow_symlinks=False)
        if stat.S_ISLNK(st.st_mode):
            raise PolicyError(f"{src} is a link: give the real file or folder")
        if stat.S_ISDIR(st.st_mode):
            top = os.open(base, flags_dir, dir_fd=pfd)
            try:
                walk(top, "")
            finally:
                os.close(top)
        elif base.endswith(".py"):
            if base[:-3] in sys.stdlib_module_names:
                raise PolicyError(f"{base} has the name of a standard library module")
            write(base, read_file(pfd, base, base))
        else:
            raise PolicyError(f"{src} must be a .py file or a folder")
    except FileNotFoundError:
        raise PolicyError(f"{src} does not exist") from None
    finally:
        os.close(pfd)
    if not copied:
        raise PolicyError(f"nothing to pin in {src}")
    return copied


def _pin_into_policy(path: str, secret: str, pin: str, digest: str, module, positional, flags, sub, timeout=None, alarm_execs=None,
                     env=None) -> None:
    doc = _pin_doc(path, secret, pin, digest, module, positional, flags, sub, timeout, alarm_execs, env)
    tmp = f"{path}.pin-{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    try:
        os.write(fd, (json.dumps(doc, indent=2) + "\n").encode("utf-8"))
        os.fchmod(fd, 0o644)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _pin_doc(path: str, secret: str, pin: str, digest: str, module, positional, flags, sub, timeout=None, alarm_execs=None, env=None) -> dict:
    """The policy with the pin's command in SECRET's rule, validated (PolicyError if the broker would refuse it); nothing is written."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    rule = doc.setdefault("secrets", {}).setdefault(secret, {"commands": []})
    if timeout is not None:
        rule["timeout"] = timeout  # the whole rule's limit (every command of this secret), checked by _validate below
    if alarm_execs is not None:
        rule["alarm_execs"] = alarm_execs
    if env is not None:
        rule["env"] = list(env)  # the variable names the value may go in (the pinned script reads exactly one)
    cmds = rule.setdefault("commands", [])
    mine = [c for c in cmds if isinstance(c, dict) and c.get("pinned") == pin]
    if not mine:
        if module is None:
            raise PolicyError(f"{secret!r} has no command for pinned:{pin} yet: give --module")
        mine = [{"pinned": pin, "module": module, "sha256": digest, "sub": list(sub or []), "flags": dict(flags or {}), "positional": positional or 0}]
        cmds.append(mine[0])
    for c in mine:
        c["sha256"] = digest
        if module is not None:
            c["module"] = module
        if positional is not None:
            c["positional"] = positional
        if flags is not None:
            c["flags"] = dict(flags)
    _validate(doc)  # never write a policy the broker would refuse
    return doc
