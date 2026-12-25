#!/usr/bin/env python3
"""Example ftask queue runner: takes the next job from your agents' own queue and starts an agent on it. Run it from a timer.

    run_next.py [--lane LANE] [--minutes 60] -- claude -p "{prompt}" --allowedTools "Bash(ftask *)"

After the -- comes the command that starts your agent; {prompt} becomes the instruction below and {id} the job's id.
Set-up: docs/EXTEND.md, "A queue for your agents".

One run does one job, and one lane never has two at once. A job with a date waits for its day, one with a question for your answer. A job the agent did not
finish is tried again tomorrow. When it has been put off three times already, the runner gives it to you: it goes on your own list.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

PROMPT = ("Job {id} on the ftask board is yours. Read it with `ftask show {id}` and do it. When it is finished and checked, run "
          "{finish}. If it has to wait for a day, run `ftask agent defer {id} --until YYYY-MM-DD --reason \"...\"`. If you need the human, put a "
          "separate task on their board with `ftask add --key KEY ...` (without /agents/ in the KEY and not in the "
          "project Agents: they do not see those), then run `ftask wait {id} --on \"answer KEY\"` and stop: you get this job "
          "again when they have closed that task.")
FINISH = "`ftask done {id}`, with --evidence and what you checked"
AGAIN = "`ftask agent defer {id} --until YYYY-MM-DD --reason \"...\"` with the next day it is due (this job comes back, so never mark it done)"


def ftask(*args, ok=(0,)):
    r = subprocess.run([shutil.which("ftask") or "ftask", *args], capture_output=True, text=True, encoding="utf-8", stdin=subprocess.DEVNULL)
    if r.returncode not in ok:
        sys.exit(f"ftask {' '.join(args[:3])}: {r.stderr.strip() or r.stdout.strip()}")
    return r


def queue(lane):
    return json.loads(ftask("agent", "queue", "--lane", lane, "--json").stdout)["tasks"]


def open_what_is_due(lane):
    """ftask keeps what a job waits for, but opening it again is up to you. This does it on its date, or when the human closed the task it asks about."""
    for t in queue(lane):
        if t["status"] != "waiting":
            continue
        day = re.match(r"date (\d{4}-\d\d-\d\d)\b", t["waiting_on"] or "")
        question = re.match(r"answer ([^\s-]\S*)$", t["waiting_on"] or "")
        if day and day[1] <= date.today().isoformat():
            ftask("open", t["id"])
        elif question:
            r = ftask("show", question[1], "--json", ok=(0, 3, 4))
            if r.returncode or json.loads(r.stdout)["status"] in ("done", "cancelled"):      # no such task: the agent has to look again
                ftask("open", t["id"])


def only_one(lane):
    """Hold this lane until the program ends, however it ends. Returns None when another run has it."""
    f = open(Path(ftask("path").stdout.strip()).parent / f"queue-{re.sub('[^a-z0-9._-]', '_', lane)}.lock", "w")
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def run(command, minutes):
    """Start the agent, wait for it, and end it with everything it started when the time is up. Returns what went wrong, or ''."""
    windows = os.name == "nt"
    p = subprocess.Popen(command, stdin=subprocess.DEVNULL, **({} if windows else {"start_new_session": True}))
    try:
        code = p.wait(minutes * 60)
        return f"it ended with exit code {code}" if code else ""
    except subprocess.TimeoutExpired:
        return f"it was stopped after {minutes} minutes"
    finally:
        if not windows:                                           # also what an agent that has ended left running
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):         # nothing left
                pass
        elif p.poll() is None:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.wait()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lane", default="general", help="which jobs to take (default: the ones without a lane)")
    ap.add_argument("--minutes", type=int, default=60, help="how long the agent may work on one job")
    ap.add_argument("command", nargs="+", help="after --, the command that starts your agent")
    a = ap.parse_args()
    os.environ["PATH"] += os.pathsep + str(Path.home() / ".local" / "bin")       # a timer has a short PATH
    a.lane = a.lane.strip().lower()
    program = shutil.which(a.command[0])
    for name, found in (("ftask", shutil.which("ftask")), (a.command[0], program)):       # before a job is taken, or it would be put off for this
        if not found:
            sys.exit(f"{name} was not found. A timer looks in fewer places than your terminal: write the full path (command -v {name})")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit("stopped"))                 # so that the agent is ended too
    os.environ["FTASK_BY"] = f"queue/{a.lane}"                               # the agent works under the same name, so the job is its own
    lock = only_one(a.lane)
    if not lock:
        print(f"the last run of lane {a.lane} is still going")
        return 0
    open_what_is_due(a.lane)
    # exit code 1: nothing to do; 2: refused, as when a run that was cut off still holds a job. That hold ends by itself.
    r = ftask("agent", "next", "--lane", a.lane, "--minutes", str(a.minutes + 5), "--json", ok=(0, 1, 2))
    if r.returncode:
        print((r.stdout + r.stderr).strip())
        return 0 if r.returncode == 1 or "still hold" in r.stderr else 1
    job = json.loads(r.stdout)
    prompt = PROMPT.replace("{finish}", AGAIN if job["size"] == "recurring" else FINISH).replace("{id}", job["id"])
    fill = {"{prompt}": prompt, "{id}": job["id"]}
    wrong = run([program] + [re.sub(r"\{prompt\}|\{id\}", lambda m: fill[m[0]], part) for part in a.command[1:]], a.minutes)
    left = next((t for t in queue(a.lane) if t["id"] == job["id"] and t["status"] == "open"), None)
    if not left:                                                                  # done, or put off by the agent itself
        print(f"{job['id']}: finished or put off by the agent")
        return 0
    why = wrong or "the agent stopped without finishing it or putting it off"
    if left["defers"] < 3 or left["size"] == "recurring":
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        ftask("agent", "defer", job["id"], "--until", tomorrow, "--reason", why)
        print(f"{job['id']}: {why}; again tomorrow")
    else:
        ftask("agent", "promote", job["id"], "--to-lane", "stuck")                # out of this queue, or it would run (and cost you) every time
        ftask("add", "--project", "Queue", "--key", f"queue/stuck-{job['id']}", "--reopen", "--kind", "read",
              "--title", f"An agent could not finish: {job['title'][:120]}", "--why", f"It was put off {left['defers']} times. The last time, {why}. Nobody works on it now.",
              "--step", "See what happened, then do it yourself or tell an agent", "--value", f"ftask show {job['id']}")
        print(f"{job['id']}: {why}; given to you")
    return 1


if __name__ == "__main__":
    sys.exit(main())
