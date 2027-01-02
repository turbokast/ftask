"""Hooks: run user scripts and per-task notify commands when the human acts.

Whichever process records a human event (the web UI server or the CLI) calls `after_commit`, which spawns a
detached runner process (`ftask _hook-run`) so the request / command never waits for a hook. The runner executes,
for each human event, the matching executables in the hooks directory and the task's `notify_cmd`, each with a
time limit, and appends the outcome to hooks.log.

A "human event" is an event whose actor is `founder` (the stored name for the human: only the signed-in web board
records it; the CLI refuses that actor) of kind done, cancelled, reopened, note, step, upload, answer or message.

Hooks directory: $FTASK_HOOKS_DIR, else ~/.config/ftask/hooks -- but only for the real database. A
temporary database (FTASK_DB elsewhere) never triggers the real hooks unless FTASK_HOOKS_DIR is set explicitly.
"""
from __future__ import annotations

import json
import sqlite3
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from . import osdep, paths, settings

FOUNDER = "founder"
FOUNDER_KINDS = ("done", "cancelled", "reopened", "note", "step", "upload", "answer", "message")
HOOK_FOR_KIND = {"done": "on-done", "note": "on-note", "upload": "on-upload", "answer": "on-answer",
                 "message": "on-message"}
DEFAULT_TIMEOUT = 30.0
WIN_HOOK_TYPES = (".exe", ".cmd", ".bat", ".ps1", ".py")     # Windows has no "executable" mark: the ending says it
LOG_MAX = 1_000_000
OUTPUT_KEEP = 2000


def real_default_db() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return paths.real_db_path()


def hooks_dir(db_path):
    env = os.environ.get("FTASK_HOOKS_DIR")
    if env:
        return Path(env).expanduser()
    try:
        same = Path(db_path).resolve() == real_default_db().resolve()
    except OSError:
        same = False
    if not same:
        return None
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return paths.config_dir() / "hooks"


def notify_mode(db_path=None) -> str:
    """'close' = agents are only woken when the human marks a task done or cancelled (notes, answers, ticks and
    uploads are still recorded and are delivered together with the close); 'all' = every human action wakes them.
    Either way a chat `message` (the human typing to the agent on the task) is delivered at once.
    $FTASK_NOTIFY_ON wins; else ~/.config/ftask/notify-on (first word), read only for the real database."""
    env = os.environ.get("FTASK_NOTIFY_ON")
    if env:
        return "close" if env.strip().lower() == "close" else "all"
    if db_path is not None:
        try:
            if Path(db_path).resolve() != real_default_db().resolve():
                return "all"
        except OSError:
            return "all"
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    f = paths.config_dir() / "notify-on"
    try:
        words = osdep.read_text(f).split()
    except (OSError, ValueError):
        return "all"
    return "close" if words and words[0].lower() == "close" else "all"


def log_path(db_path) -> Path:
    return Path(db_path).parent / "hooks.log"


def hook_timeout() -> float:
    try:
        return max(1.0, float(os.environ.get("FTASK_HOOK_TIMEOUT", DEFAULT_TIMEOUT)))
    except ValueError:
        return DEFAULT_TIMEOUT


def hook_files(db_path, kind) -> list:
    """Executable hook files that apply to an event of this kind: on-<kind> first, then on-any."""
    d = hooks_dir(db_path)
    if d is None:
        return []
    names = []
    if kind in HOOK_FOR_KIND:
        names.append(HOOK_FOR_KIND[kind])
    if kind in FOUNDER_KINDS:
        names.append("on-any")
    out = []
    for p in ([d / (n + ext) for n in names for ext in WIN_HOOK_TYPES] if osdep.WINDOWS else [d / n for n in names]):
        try:
            if p.is_file() and os.access(p, os.X_OK):
                out.append(p)
        except OSError:
            pass
    return out


def is_founder_event(ev) -> bool:
    return ev["actor"] == FOUNDER and ev["kind"] in FOUNDER_KINDS


# --------------------------------------------------------------------------
# recording side: decide whether anything needs to run, then spawn the runner
# --------------------------------------------------------------------------

OWNER_ENV = {  # environment variables the agent tools set themselves, which identify the agent that ran an ftask command
    "claude_session": "CLAUDE_CODE_SESSION_ID", "codex_thread": "CODEX_THREAD_ID", "ai_agent": "AI_AGENT",
}
OWNER_PREFIX = "FTASK_OWNER_"   # your own: FTASK_OWNER_PANE=... is passed to your hooks as owner["pane"]


def owner_context(db_path=None) -> dict:
    """Where the current (agent-side) ftask command runs from; {} when nothing identifies an agent. Besides the agent
    tools' own variables, every FTASK_OWNER_<NAME> variable is kept as <name>, so a push hook can find its way back to the
    agent (a terminal pane, a socket, a chat thread) without ftask knowing what it is."""
    ctx = {k: os.environ[v] for k, v in OWNER_ENV.items() if os.environ.get(v)}
    ctx.update({v[len(OWNER_PREFIX):].lower(): os.environ[v] for v in sorted(os.environ)
                if v.startswith(OWNER_PREFIX) and len(v) > len(OWNER_PREFIX) and os.environ[v]})
    from . import tmux
    ctx.update(tmux.here(db_path) if db_path else {})      # the pane, when an agent in one runs this
    if not ctx:
        return {}
    try:
        ctx["cwd"] = os.getcwd()
    except OSError:
        pass
    return ctx


def unattended() -> tuple:
    """Actor prefixes of runs nobody is sitting at (the board itself, board/ask, plus settings' unattended_actors, e.g.
    "cron/,watch/"): they never become a task's owner, so a reply keeps going to the session that last worked the task."""
    extra = [x.strip() for x in settings.get().get("unattended_actors", "").split(",") if x.strip()]
    return tuple(["board/"] + extra)


def record_owners(conn, rows) -> None:
    """Remember the agent context of the last agent-side event on each task (best effort)."""
    from .store import now
    # "backfill" (ftask backfill-lines) labels thousands of old tasks in one go: it must not make whoever ran it their owner
    # a `used` event (an agent says it sent the text the human approved) is bookkeeping: the agent that sends is not thereby the task's owner
    # a `seen` event (`ftask show` by an agent after their message) is reading, not working: it never makes the reader the owner
    # unattended runs (settings' unattended_actors) end when their run ends: never the owner,
    # so a human reply keeps going to the interactive session that last worked the task (or the responder when none)
    tids = sorted({r["task_id"] for r in rows if r["actor"] not in (FOUNDER, "backfill")
                   and not str(r["actor"] or "").startswith(unattended()) and r["kind"] not in ("used", "sending", "released", "seen")})
    ctx = owner_context(conn.db_path) if tids else {}
    if not ctx:
        return
    blob = json.dumps(ctx, ensure_ascii=False)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for t in tids:
            conn.execute("INSERT INTO owners(task_id, context, at) VALUES(?,?,?) "
                         "ON CONFLICT(task_id) DO UPDATE SET context=excluded.context, at=excluded.at", (t, blob, now()))
        conn.execute("COMMIT")
    except sqlite3.Error:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


def after_commit(conn, seqs) -> None:
    if os.environ.get("FTASK_IN_HOOK"):  # events recorded by a hook never trigger hooks (no loops)
        return
    db_path = conn.db_path
    marks = ",".join("?" * len(seqs))
    rows = conn.execute(
        f"SELECT e.seq, e.task_id, e.kind, e.actor, t.notify_cmd FROM events e LEFT JOIN tasks t ON t.id=e.task_id "
        f"WHERE e.seq IN ({marks}) ORDER BY e.seq", list(seqs)).fetchall()
    record_owners(conn, rows)
    todo = []
    from . import starter
    for r in rows:
        ev = {"actor": r["actor"], "kind": r["kind"]}
        if not is_founder_event(ev):
            continue
        if (r["notify_cmd"] or "") or hook_files(db_path, r["kind"]) or (r["kind"] == "message" and starter.on(db_path)):
            todo.append(r["seq"])
    if todo:
        spawn_runner(db_path, todo)
    from . import tmux
    tmux.after_commit(conn, rows)


def spawn_runner(db_path, seqs) -> None:
    root = str(Path(__file__).resolve().parent.parent)
    env = dict(os.environ)
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.Popen(
        [sys.executable, "-m", "ftask", "--db", str(db_path), "_hook-run", "--seq",
         ",".join(str(s) for s in seqs)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=True, env=env, cwd=str(Path.home()), **osdep.own_group())
    # reap the child if this process lives on (the web server); a CLI process just exits and init adopts it
    threading.Thread(target=proc.wait, daemon=True).start()


# --------------------------------------------------------------------------
# runner side
# --------------------------------------------------------------------------

def _log(db_path, line: str) -> None:
    p = log_path(db_path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            if p.stat().st_size > LOG_MAX:
                os.replace(p, str(p) + ".1")
        except OSError:
            pass
        fd = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT | osdep.O_BINARY, 0o600)
        try:
            os.write(fd, (line.rstrip("\n") + "\n").encode("utf-8", "replace"))
        finally:
            os.close(fd)
    except OSError:
        pass


def _shell() -> str:
    import pwd
    cands = [os.environ.get("SHELL")]
    try:
        cands.append(pwd.getpwuid(os.getuid()).pw_shell)
    except KeyError:
        pass
    for c in cands:
        if c and os.path.basename(c) in ("sh", "bash", "zsh", "dash", "ksh") and os.access(c, os.X_OK):
            return c
    return "/bin/sh"


def hook_argv(hook: Path) -> list:
    """How to start a hook file."""
    if osdep.WINDOWS and hook.suffix.lower() == ".py":
        return [sys.executable, str(hook)]
    if osdep.WINDOWS and hook.suffix.lower() == ".ps1":
        shell = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        return [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(hook)]
    osdep.check_batch_args([hook])
    return [str(hook)]


def command_argv(cmd: str):
    """How to run a task's notify command: the person's shell, or cmd.exe on Windows (as one string: it does its own reading of quotes)."""
    if osdep.WINDOWS:
        return f'"{os.environ.get("COMSPEC") or "cmd.exe"}" /d /s /c "{cmd}"'
    return [_shell(), "-c", cmd]


def _child_env(db_path, ev) -> dict:
    env = dict(os.environ)
    env.update({
        "FTASK_ID": ev["task_id"],
        "FTASK_KEY": ev.get("task_key") or "",
        "FTASK_EVENT": ev["kind"],
        "FTASK_PROJECT": ev.get("task_project") or "",
        "FTASK_TITLE": ev.get("task_title") or "",
        "FTASK_SEQ": str(ev["seq"]),
        "FTASK_ACTOR": ev["actor"],
        "FTASK_DB": str(db_path),
        "FTASK_IN_HOOK": "1",
    })
    env.pop("FTASK_BY", None)
    local_bin = str(Path.home() / ".local" / "bin")
    if local_bin not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = local_bin + os.pathsep + env.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    if osdep.WINDOWS:
        return env
    # a systemd user service has no desktop session variables; notify-send needs the session bus
    runtime = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if "XDG_RUNTIME_DIR" not in env and os.path.isdir(runtime):
        env["XDG_RUNTIME_DIR"] = runtime
    bus = os.path.join(runtime, "bus")
    if "DBUS_SESSION_BUS_ADDRESS" not in env and os.path.exists(bus):
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"
    return env


def _run_one(db_path, label, what, payload: bytes, env, timeout) -> dict:
    t0 = time.monotonic()
    out = tempfile.TemporaryFile()
    status = None
    try:
        argv = hook_argv(what) if isinstance(what, Path) else command_argv(what)
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT, env=env,
                                cwd=str(Path.home()), close_fds=True, **osdep.own_group())
        try:
            proc.communicate(payload, timeout=timeout)
            status = f"rc={proc.returncode}"
        except subprocess.TimeoutExpired:
            osdep.end_group(proc)
            status = f"TIMEOUT after {timeout:g}s (killed)"
        except BrokenPipeError:
            proc.wait()
            status = f"rc={proc.returncode} (did not read stdin)"
        out.seek(0)
        text = out.read(OUTPUT_KEEP + 1).decode("utf-8", "replace")
    except OSError as e:
        status, text = f"FAILED to start: {e}", ""
    finally:
        out.close()
    ms = int((time.monotonic() - t0) * 1000)
    if len(text) > OUTPUT_KEEP:
        text = text[:OUTPUT_KEEP] + "..."
    from .store import now
    ev = env
    _log(db_path, f"{now()} {label} seq={ev['FTASK_SEQ']} task={ev['FTASK_ID']} event={ev['FTASK_EVENT']} "
                  f"{status} {ms}ms" + (f" output={json.dumps(text, ensure_ascii=False)}" if text.strip() else ""))
    return {"label": label, "status": status}


def run_events(db_path, seqs) -> int:
    """Runner entry point: execute hooks and notify commands for the given human events."""
    from . import store as st
    conn = st.connect(db_path)
    try:
        notify = {}
        events = []
        for seq in seqs:
            evs = st.Store._events_after(conn, seq - 1, limit=1)
            if not evs or evs[0]["seq"] != seq:
                continue
            ev = evs[0]
            if not is_founder_event(ev):
                continue
            row = conn.execute("SELECT notify_cmd FROM tasks WHERE id=?", (ev["task_id"],)).fetchone()
            notify[seq] = (row["notify_cmd"] if row else "") or ""
            own = conn.execute("SELECT context FROM owners WHERE task_id=?", (ev["task_id"],)).fetchone()
            ev["_owner"] = own["context"] if own else ""
            events.append(ev)
    finally:
        conn.close()
    try:
        from . import starter
        if starter.on(db_path):
            for ev in events:
                if ev["kind"] == "message" and st.is_ask_key(ev.get("task_key")):
                    starter.spawn(db_path, ev["task_id"], ev["seq"])
    except Exception as e:                       # whatever is wrong with it, the hooks below still run
        _log(db_path, f"{st.now()} start-agent: {type(e).__name__}: {e}")
    timeout = hook_timeout()
    for ev in events:
        owner = ev.pop("_owner", "")
        payload = json.dumps(ev, ensure_ascii=False).encode("utf-8")
        env = _child_env(db_path, ev)
        env["FTASK_OWNER"] = owner or "{}"
        for hook in hook_files(db_path, ev["kind"]):
            _run_one(db_path, hook.name, hook, payload, env, timeout)
        cmd = notify.get(ev["seq"])
        if cmd:
            _run_one(db_path, "notify_cmd", cmd, payload, env, timeout)
    return 0
