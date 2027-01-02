"""Wake an agent that has stopped, by typing one line into its tmux pane. Off until somebody names the programs in settings.json in the config folder:

    {"wake_tmux": ["agy"]}       the agents to wake, by the name of their program

Only that file can switch it on: not the board, not a task, not an agent's tool, not an environment variable. Only for the per-user database.

An agent's `ftask` command (or its `ftask mcp`) runs below the agent, so ftask knows the pane (hooks.owner_context): the pane, the tmux server and the
agent's process. When the human acts on a task of that agent and no `ftask wait` is listening, `ftask _wake-tmux` runs until the line is typed,
or not needed any more, or the agent is gone.

Typing into a terminal can do harm: Enter approves an open permission question, one letter can too, and a shell runs what it is given. So:
  * the line is ours, never words from the board; it says which task, and the agent reads the rest with `ftask show`
  * nothing is typed unless that very process is in front of that pane, the screen has stopped changing, shows no question we know, and nobody
    has just typed there
  * first come four dashes, which choose nothing in the menus we know. Only when they are all there is behind the lowest prompt does the rest follow
  * before Enter the screen must be as it was with the dashes, but for our line: a question that opened, or a word somebody typed, stops it, and
    while what turned up is still there nothing is typed. Then tmux looks for our line once more and presses Enter in one step
  * only what is certainly ours is erased
What is left: a question that opens in the instant between that look and the key; a question in words nobody told us, open since before we
came, that lets letters into the input box and still takes Enter for itself; one that has a text field like the input box, which gets our line as the
reply; and a program the agent itself started in its own process group."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from . import hooks, osdep, paths, starter
from . import store as st

KINDS = {"done": "marked task {id} done", "cancelled": "cancelled task {id}", "reopened": "reopened task {id}", "note": "wrote a note on task {id}",
         "upload": "sent a file on task {id}", "message": "wrote to you on task {id}"}      # ticks and single answers come along with these
LINE = "---- ftask {mark}: your human {did}. Run ftask show {id} (or the tool ftask_show) and act on it."      # short: some agents fold a paste of 150 characters away
PROBE = LINE[:4]
SETTLE_S, QUIET_S, TYPED_S, DAYS = 4.0, 1.5, 20, 3
# the board and the bookkeeping of others say nothing about whether the agent knows
NOT_A_SIGN = ("routed", "asked-of", "starting", "start-failed", "released", "delivered")
OPTION = r"(?:\d+[.)]\s|(?:yes|no|allow|deny|accept|approve|reject|decline|cancel)\b)"
CHOICE = re.compile(r"\W*" + OPTION, re.I)
QUESTION = re.compile(r"\besc to (?:cancel|reject|dismiss)\b|\b(?:enter|return) (?:to )?(?:confirm|select|submit|approve|allow)\b|"
                      r"[\[(]y(?:es)?/n(?:o)?[\])]|\ballow (?:once|always)\b", re.I)
LOW = 18                                    # questions are at the bottom; higher up is what was said before
PROMPT = re.compile(r"[\s│┃|▌▎▏█]*[>❯›»](?=\s|$)")
SHELLS = {"sh", "bash", "dash", "zsh", "ksh", "fish", "tcsh", "csh", "nu", "pwsh"}
RUNTIME = re.compile(r"(?:node|bun|deno|[Pp]ython[\d.]*)")


def _run(argv, timeout=5) -> str:
    """Its output, or '' when it fails."""
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""


# ---- the agent's side: which pane is this?

def _name(command) -> str:
    """What a program is called: for `node /usr/bin/copilot` that is copilot, for `python3 -m aider` aider."""
    parts = command.split()
    name = os.path.basename(parts[0]).lstrip("-") if parts else ""
    if RUNTIME.fullmatch(name):
        script = next((x for x in parts[1:6] if not x.startswith("-")), "")
        return re.sub(r"\.(?:[cm]?js|py)$", "", os.path.basename(script)) or name
    return name


def _processes() -> dict:
    """pid -> (parent, process group, group in front of its terminal, terminal, name)."""
    out = {}
    for row in _run(["ps", "-A", "-ww", "-o", "pid=", "-o", "ppid=", "-o", "pgid=", "-o", "tpgid=", "-o", "tty=", "-o", "args="]).splitlines():
        p = row.split(None, 5)
        if len(p) == 6 and all(x.lstrip("-").isdigit() for x in p[:4]):
            out[int(p[0])] = (int(p[1]), int(p[2]), int(p[3]), p[4], _name(p[5]))
    return out


_here: dict = {}


def here(db_path) -> dict:
    """The pane of the agent that runs this command, or {}; {} too while the setting is off. The agent is the nearest program above us that is named in the
    setting and in front of its terminal. Without one (a person at the prompt, a background service, a container) TMUX_PANE may be
    anybody's, and nothing is kept."""
    pane, server = os.environ.get("TMUX_PANE", ""), os.environ.get("TMUX", "")
    if osdep.WINDOWS or not re.fullmatch(r"%\d+", pane) or not re.fullmatch(r"/.+,\d+,\d+", server):
        return {}
    names = programs(db_path)
    key = (pane, server, tuple(sorted(names)))
    if names and key not in _here:
        procs, seen, agent, pid = _processes(), set(), None, os.getpid()
        while pid in procs and pid not in seen and agent is None:
            seen.add(pid)
            parent, group, front, _, name = procs[pid]
            if name in names and group == front and group > 0:
                agent = pid
            pid = parent
        if not procs:
            return {}                                           # ps failed: ask again next time
        _here[key] = {"tmux_pane": pane, "tmux": server, "tmux_agent": str(agent)} if agent else {}
    return dict(_here.get(key, {}))


# ---- the board's side

def programs(db_path) -> set:
    """The names in the setting; empty when it is off or says something else. A shell is no agent."""
    p = None if osdep.WINDOWS else starter._settings(db_path)
    try:
        d = json.loads(osdep.read_text(p)) if p else {}
    except (OSError, ValueError):
        d = {}
    v = d.get("wake_tmux") if isinstance(d, dict) else None
    return {x for x in v if isinstance(x, str) and x} - SHELLS if isinstance(v, list) else set()


def _pane_of(owner) -> bool:
    return bool(owner.get("tmux_pane") and owner.get("tmux") and owner.get("tmux_agent"))


def _counts(kind, close_only) -> bool:
    return kind in (("done", "cancelled", "message") if close_only else KINDS)


def after_commit(conn, rows) -> None:
    """The human just did this. Start a wake-up for each event whose agent sits in a pane and is not waiting for it."""
    db_path = conn.db_path
    rows = [r for r in rows if r["actor"] == hooks.FOUNDER and r["kind"] in KINDS]
    if not rows or not programs(db_path):
        return
    from . import waiting
    close_only = hooks.notify_mode(db_path) == "close"
    for r in rows:
        own = conn.execute("SELECT context FROM owners WHERE task_id=?", (r["task_id"],)).fetchone()
        if not own or not _counts(r["kind"], close_only) or not _pane_of(json.loads(own["context"])):
            continue
        ev = {"kind": r["kind"], "actor": r["actor"], "detail": {}}
        if any(waiting.matches(ev, w["for_kind"], close_only) and st._pid_alive(w["pid"], w["pidstart"])
               for w in conn.execute("SELECT * FROM waiters WHERE task_id=?", (r["task_id"],)).fetchall()):
            continue                                            # it is listening
        root = str(Path(__file__).resolve().parent.parent)
        env = dict(os.environ, PYTHONPATH=root + (os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""))
        p = subprocess.Popen([sys.executable, "-m", "ftask", "--db", str(db_path), "_wake-tmux", r["task_id"], "--seq", str(r["seq"])],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, env=env,
                             cwd=str(Path.home()), **osdep.own_group())
        threading.Thread(target=p.wait, daemon=True).start()


def _moot(conn, task_id, seq, close_only) -> str:
    """Why the agent need not be told any more, or ''."""
    if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
        return "the task is gone"
    ev = conn.execute("SELECT detail FROM events WHERE seq=?", (seq,)).fetchone()
    if ev is None or json.loads(ev["detail"] or "{}").get("moved_to"):
        return "the chat moved to an ask"
    # whose pane it is: the last that worked on it (as in hooks.record_owners), by its session, since two agents can go by one name
    last = next((r for r in conn.execute("SELECT actor, session FROM events WHERE task_id=? AND seq<? AND actor NOT IN (?,'backfill') "
                                         "AND kind NOT IN ('seen','delivered','used','sending','released') ORDER BY seq DESC", (task_id, seq, hooks.FOUNDER))
                 if not str(r["actor"] or "").startswith(hooks.unattended())), None)
    for e in conn.execute("SELECT kind, actor, session, detail FROM events WHERE task_id=? AND seq>? ORDER BY seq", (task_id, seq)):
        d = json.loads(e["detail"] or "{}")
        if e["actor"] == hooks.FOUNDER:
            if _counts(e["kind"], close_only):
                return "a later event carries it"
        elif e["kind"] == "delivered" and d.get("how") in st.FINAL_HOWS and (d.get("upto") or 0) >= seq:
            return "it was delivered another way"
        elif e["kind"] == "seen" and (last is None or not st._same_agent(e["session"] or "", e["actor"], last["session"] or "", last["actor"])):
            continue                                            # somebody else had a look
        elif e["kind"] not in NOT_A_SIGN and not str(e["actor"] or "").startswith(hooks.unattended()):
            return "an agent is on it"
    return ""


class Pane:
    """The agent's pane."""

    def __init__(self, owner, names, state=None):
        self.id, self.agent = owner["tmux_pane"], int(owner["tmux_agent"])
        state = state if isinstance(state, dict) else {}
        self.names = names
        self.suspect = set(state.get("suspect") or ())          # rows that turned up under our hands in an earlier try (their marks, not their words)
        self.owed = int(state.get("owed") or 0)                 # how often our dashes did not show
        self.socket, self.server, _ = owner["tmux"].rsplit(",", 2)
        path = os.pathsep.join([os.environ.get("PATH") or os.defpath, "/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"])      # a service has a short PATH
        self.exe = shutil.which("tmux", path=path) or "tmux"

    def tmux(self, *args) -> str:
        return _run([self.exe, "-S", self.socket, *args])

    def state(self) -> dict:
        return {"suspect": sorted(self.suspect)[:200], "owed": self.owed}

    def gone(self) -> bool:
        try:
            os.kill(self.agent, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        return self.tmux("display-message", "-p", "-t", self.id, "#{pid} #{pane_id}").split() != [self.server, self.id]

    def ready(self) -> bool:
        """The agent itself is in front, the pane takes keys, and nobody is typing there."""
        got = self.tmux("display-message", "-p", "-t", self.id, "#{pid} #{pane_id} #{pane_in_mode}#{pane_synchronized}#{pane_input_off} #{pane_tty}").split()
        if len(got) != 4 or got[:3] != [self.server, self.id, "000"]:
            return False
        for c in self.tmux("list-clients", "-F", "#{client_activity} #{pane_id}").splitlines():
            at, pane = (c.split() + ["", ""])[:2]
            if pane == self.id and at.isdigit() and time.time() - int(at) < TYPED_S:
                return False
        tty = got[3].removeprefix("/dev/")
        _, group, front, on, name = _processes().get(self.agent, (0, 0, -1, "", ""))
        return on == tty and group == front and name in self.names

    def screen(self) -> str:
        return self.tmux("capture-pane", "-p", "-t", self.id)

    def quiet(self) -> str:
        """The screen when it has stopped changing (a clock may tick), else ''."""
        a = self.screen()
        time.sleep(QUIET_S)
        b = self.screen()
        return b if b.strip() and re.sub(r"\d+", "0", a) == re.sub(r"\d+", "0", b) else ""

    def paste(self, text) -> None:
        name = "ftask-" + secrets.token_hex(4)
        self.tmux("set-buffer", "-b", name, "--", text)
        self.tmux("paste-buffer", "-d", "-p", "-b", name, "-t", self.id)

    def _until(self, test, seconds=3.0) -> str:
        """The screen once it passes, or ''."""
        end = time.monotonic() + seconds
        while not test(shown := self.screen()):
            if time.monotonic() > end:
                return ""
            time.sleep(0.1)
        return shown

    def erase(self, n) -> None:
        self.tmux("send-keys", "-t", self.id, "-N", str(n), "BSpace")

    def type(self, line, mark) -> str:
        """Type the line and press Enter; '' or why not."""
        before = self.quiet()
        if not before:
            return "busy"
        if not self.ready():
            return "not in front"
        if _is_ours(_box(before)):                              # of an earlier try, when something opened over it
            self.erase(len(LINE) + 60)
            self._until(lambda s: not _is_ours(_box(s)), 1.0)
            before = self.quiet()
            if not before:
                return "busy"
        if _question(before):
            return "a question is open"
        if self.suspect & _marks(_plain(before)):
            return "what turned up during an earlier try is still on the screen"
        if self.owed and (_box(before) or "").endswith(PROBE * self.owed):      # dashes it took no notice of then, behind a draft
            self.erase(len(PROBE) * self.owed)
            self.owed = 0
            return "there is a draft, or no prompt we know"
        self.paste(PROBE)
        dashes = self._until(lambda s: s.count(PROBE) > before.count(PROBE))
        if not dashes:
            self.owed += 1
            return "it takes no text"
        self.owed = 0
        if _box(dashes) != PROBE:
            if _box(before) in _without(_box(dashes) or "") or any(_flat(r).endswith(PROBE) for r in _rows(dashes)):      # in or behind a draft: we typed them last
                self.erase(len(PROBE))
            return "there is a draft, or no prompt we know"
        self.paste(line[len(PROBE):])
        got = self._until(lambda s: _box(s) == _flat(line))
        time.sleep(0.6)                                         # Codex takes an Enter close to a paste for part of it
        now = self.screen()
        new = Counter(_plain(now)) - Counter(_plain(dashes))
        if not got or _box(now) != _flat(line) or _question(now) or new or not self.ready():
            self.suspect |= _marks(new)
            if _is_ours(_box(now)):
                self.erase(len(line))
            return "the screen changed"
        sent = self.tmux("if-shell", "-F", "-t", self.id, "#{&&:#{==:#{pane_in_mode},0},#{C/r:%s ftask %s:}}" % (PROBE, mark),
                         "send-keys -t '%s' Enter ; display-message -p sent" % self.id, "display-message -p no")
        return "" if sent.strip() == "sent" else "something opened over it"


# ---- reading a screen

def _rows(screen) -> list:
    return [r.rstrip() for r in screen.splitlines()]


def _flat(text) -> str:
    """Without spaces and frames, so that it does not matter where a line was broken."""
    return re.sub(r"[\s│┃|▌▎▏█]+", "", text)


def _find_box(rows):
    """(first row, row after the last) of what stands behind the lowest prompt, or None."""
    at = next((i for i in range(len(rows) - 1, -1, -1) if PROMPT.match(rows[i])), None)
    if at is None:
        return None
    end = at + 1
    while end < len(rows) and re.search(r"\w", rows[end]):
        end += 1
    edge = next((i for i in range(end, len(rows)) if re.search(r"[─━═╌_-]{10}|[╰└]", rows[i])), None)      # a box with an edge: all of it, blank lines too
    return at, edge if edge is not None and edge - at < 40 else end


def _box(screen) -> str:
    """What is in the input box, without spaces; None without a prompt."""
    rows = _rows(screen)
    b = _find_box(rows)
    return None if b is None else _flat(PROMPT.sub("", rows[b[0]], count=1) + "".join(rows[b[0] + 1:b[1]]))


def _question(screen) -> bool:
    rows = [r for r in _rows(screen) if r.strip()]
    if QUESTION.search("\n".join(rows[-LOW:])):
        return True
    rows = _rows(screen)                                        # a pointer at one of several choices; higher up it is something that was said
    b = _find_box(rows)
    if b is None or not CHOICE.match(PROMPT.sub("", rows[b[0]], count=1)):
        return False
    return any(CHOICE.match(r) for r in rows[max(0, b[0] - 1):b[0]] + rows[b[0] + 1:b[0] + 2])


def _is_ours(text) -> bool:
    """Is this a line of ours, or the start of one (or dashes of several tries), and nothing else?"""
    if not text:
        return False
    if set(text) == {"-"}:
        return len(text) % len(PROBE) == 0
    text = PROBE + text.lstrip("-") if text.startswith(PROBE) else text
    for did in KINDS.values():
        whole = re.split(r"(\{\w+\})", _flat(LINE.replace("{did}", did)))
        at = 0
        for part in whole:                                      # as far as the text goes, each part must be there
            left = text[at:]
            if not left:
                return True
            if part in ("{mark}", "{id}"):
                n = 4 if part == "{mark}" else 6
                if not re.fullmatch(r"[0-9a-z]+", left[:n]):
                    break
                at += n
            elif left.startswith(part):
                at += len(part)
            elif part.startswith(left):
                return True
            else:
                break
        else:
            return at >= len(text)
    return False


def _without(text) -> set:
    """The text with one of our four dashes taken out, wherever they may be."""
    return {text[:i] + text[i + len(PROBE):] for i in range(len(text)) if text.startswith(PROBE, i)}


def _marks(rows) -> set:
    return {hashlib.sha256(r.encode()).hexdigest()[:16] for r in rows}


def _plain(screen) -> list:
    """The rows outside the input box that say something; a clock may tick."""
    rows = _rows(screen)
    b = _find_box(rows)
    if b:
        rows = rows[:b[0]] + rows[b[1]:]
    return [re.sub(r"\d+", "0", _flat(r)) for r in rows if re.search(r"\w", r)]


def _load(f):
    try:
        f.seek(0)
        return json.loads(f.read() or b"{}")
    except ValueError:
        return {}


def run(db_path, ref, seq, settle=None) -> str:
    """What `ftask _wake-tmux` does; returns what became of it, for the log."""
    time.sleep(SETTLE_S if settle is None else settle)
    conn = st.connect(db_path)
    try:
        return _wake(conn, db_path, ref, seq)
    finally:
        conn.close()


def _wake(conn, db_path, ref, seq) -> str:
    began, why, told, typed = time.monotonic(), "", "", 0
    folder = Path(db_path).parent / "agents"
    folder.mkdir(mode=0o700, exist_ok=True)
    while time.monotonic() - began < DAYS * 86400:
        names, close_only = programs(db_path), hooks.notify_mode(db_path) == "close"
        if not names:
            return "off"
        said = _moot(conn, ref, seq, close_only)
        if said:
            return "not needed: " + said
        own = conn.execute("SELECT context FROM owners WHERE task_id=?", (ref,)).fetchone()
        owner = json.loads(own["context"]) if own else {}
        if not _pane_of(owner):
            return "its agent has no pane"
        pane = Pane(owner, names)
        if pane.gone():
            return "the agent has gone" + (" (last: %s)" % why if why else "")
        kind = conn.execute("SELECT kind FROM events WHERE seq=?", (seq,)).fetchone()["kind"]
        with starter._locked(folder / ("pane-%s-%s.lock" % (pane.server, pane.id[1:])), time.monotonic() + 30) as mine:
            if mine is None:
                continue                                        # another answer is being typed there
            why = "not in front"
            if pane.ready():
                pane = Pane(owner, names, _load(mine))          # what earlier tries on this pane learned, for whichever answer
                mark = secrets.token_hex(2)
                try:
                    why = pane.type(LINE.format(mark=mark, id=ref, did=KINDS[kind].format(id=ref)), mark)
                finally:
                    mine.seek(0)
                    mine.truncate()
                    mine.write(json.dumps(pane.state()).encode())
                    mine.flush()
                if not why:
                    st.Store(db_path).record_delivery(ref, "pushed", seq)
                    return "typed into pane %s" % pane.id
        if why != told and time.monotonic() - began > 60:       # so that somebody who wonders finds out why
            hooks._log(db_path, "%s wake-tmux task=%s seq=%s: still waiting: %s" % (st.now(), ref, seq, why))
            told = why
        typed += why in ("it takes no text", "the screen changed", "there is a draft, or no prompt we know")
        time.sleep(300 if typed > 3 else 60 if typed > 1 else 10 if typed else 3 if time.monotonic() - began < 1800 else 15)
    return "gave up after %d days: %s" % (DAYS, why)
