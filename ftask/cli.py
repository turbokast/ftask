"""ftask command line interface."""
from __future__ import annotations

import argparse
import errno
import difflib
import json
import os
import re
import sqlite3
import sys
from datetime import datetime

from . import __version__
from . import auth
from . import budget as bg
from . import files as fs
from . import lines as ln
from . import osdep, routing, settings
from . import store as st
from . import yours

PROG = "ftask"

EPILOG_MAIN = """\
exit codes: 0 ok | 1 error | 2 usage/validation | 3 not found | 4 ambiguous id | 5 database busy | 6 disk full / file store error | 7 wait: the chat moved to an ask | 124 wait timed out

environment:
  FTASK_DB   path to the SQLite file (default: ~/.local/share/ftask/tasks.db on Linux)
  FTASK_BY   default actor label recorded in history (override with --by)

examples:
  ftask add --project Shop --title "Resubmit the store listing" --minutes 10 \\
      --key acme/shop/resubmit-listing --by shop/claude \\
      --why "Review rejected: screenshots too small." \\
      --step "Open the console" --link https://play.google.com/console \\
      --step "Paste this as the release note" --value "Fixes screenshot sizes."
  ftask add --json task.json            # full task as JSON (best for long values); '-' reads stdin
  ftask list                            # open + waiting tasks
  ftask list --project shop --status all --json
  ftask show acme/shop/resubmit-listing
  ftask notes --since 2h                # what the human wrote back / finished recently
  ftask reply KEY "text"                # answer the human's chat message on a task (shown in its thread)
  ftask attach KEY ./cover.pdf          # give the human a file (Download + full path in the UI)
  ftask files KEY --json                # files in both directions, absolute paths (read human uploads here)
  ftask wait KEY --for done             # block until the human acts; run it in the background
  ftask done k3m9xq
"""


class UsageError(st.ValidationError):
    pass


class _StepAction(argparse.Action):
    """Records --step/--value/--link in command-line order."""

    def __call__(self, parser, ns, values, option_string=None):
        ops = getattr(ns, "step_ops", None)
        if ops is None:
            ops = []
            ns.step_ops = ops
        ops.append((self.dest, True if self.dest in ("upload", "multi", "approve") else values))


def _build_steps(ops):
    """-> (steps, task_level) ; --upload/--accept/--label before the first --step apply to the task itself."""
    steps = []
    task_level = {}
    for kind, val in ops or []:
        if kind == "step":
            steps.append({"text": val})
            continue
        if not steps:
            if kind in ("upload", "accept", "label"):
                key = {"label": "upload_label"}.get(kind, kind)
                if key in task_level:
                    raise st.ValidationError(f"--{kind} given twice for the task")
                task_level[key] = val
                continue
            raise st.ValidationError(f"--{kind} must come after a --step")
        if kind == "choice":
            steps[-1].setdefault("choices", []).append(val)
            continue
        if kind in steps[-1]:
            raise st.ValidationError(f"step {len(steps)} already has a --{kind}; start a new --step")
        steps[-1][kind] = val
    return steps, task_level


def derived_actor(env=None, cwd=None):
    """When neither --by nor FTASK_BY is given: inside a Claude Code (or Codex) session, '<folder>/claude' (or /codex)
    plus the first 4 characters of the session id, so each session's work can be told apart; elsewhere 'cli'.
   """
    env = os.environ if env is None else env
    sid = env.get("CLAUDE_CODE_SESSION_ID") or ""
    tool = "claude" if (env.get("CLAUDECODE") or sid) else "codex" if env.get("CODEX_THREAD_ID") else ""
    if not tool:
        return "cli"
    sid = sid or env.get("CODEX_THREAD_ID") or ""
    folder = os.path.basename((cwd or os.getcwd()).rstrip("/")) or "root"
    return f"{folder}/{tool}" + (f"#{sid[:4]}" if sid else "")


_warned_actor = False


def _actor(args):
    global _warned_actor
    actor = getattr(args, "by", None) or os.environ.get("FTASK_BY")
    if not actor:
        actor = derived_actor()
        if actor != "cli" and not _warned_actor:
            _warned_actor = True
            print(f"{PROG}: note: no --by given; recorded as {actor!r} (pass --by <project>/claude or set FTASK_BY)",
                  file=sys.stderr)
    if auth.is_reserved(actor):
        raise UsageError("the actors 'human' and 'founder' are reserved for the web board, where the human signs in; "
                         "use your own label, e.g. --by <project>/claude")
    return actor


def _out(obj):
    sys.stdout.write(json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def _load_json(spec):
    try:
        text = sys.stdin.read() if spec == "-" else osdep.read_text(spec)
    except OSError as e:
        raise st.ValidationError(f"cannot read {spec}: {e}")
    try:
        return json.loads(text)
    except ValueError as e:
        raise st.ValidationError(f"invalid JSON in {spec if spec != '-' else 'stdin'}: {e}")


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_add(store, args):
    flag_data = {}
    for attr, name in (("project", "project"), ("title", "title"), ("why", "why"), ("minutes", "minutes"),
                       ("priority", "priority"), ("key", "key"), ("waiting_on", "waiting_on"), ("line", "line"), ("kind", "kind"),
                       ("tried", "tried"), ("lane", "lane"), ("size", "size"), ("defer_reason", "defer_reason")):
        v = getattr(args, attr)
        if v is not None:
            flag_data[name] = v
    if getattr(args, "step_ops", None):
        steps, task_level = _build_steps(args.step_ops)
        if steps:
            flag_data["steps"] = steps
        flag_data.update(task_level)
    if args.notify_cmd is not None:
        flag_data["notify_cmd"] = args.notify_cmd
    if getattr(args, "call_window", None) is not None:
        flag_data["call_windows"] = [] if args.call_window == [""] else args.call_window
    payload = _load_json(args.json) if args.json else None
    items = payload if isinstance(payload, list) else [payload]
    said = args.by or os.environ.get("FTASK_BY", "").strip()
    own = [i["by"].strip() if isinstance(i, dict) and isinstance(i.get("by"), str) else "" for i in items]      # "by" in the JSON is --by for that task
    actor = own[0] if own and not said and all(own) else _actor(args)      # the note about a missing --by only when one is missing
    supplied_lines = set()  # line ids this command sets (not those an existing task already had), for the unknown-line warning
    if args.json:
        if isinstance(payload, list) and flag_data:
            raise st.ValidationError("task flags cannot be combined with a JSON array; put fields in the JSON")
        if not items:
            raise st.ValidationError("JSON array is empty")
        ready = []                       # every check that needs no board comes before the first task is saved
        for item in items:
            if not isinstance(item, dict):
                raise st.ValidationError("each task in the JSON must be an object")
            merged = dict(item)
            merged.update(flag_data)
            for field in ("created_by", "by"):
                if auth.is_reserved(merged.get(field)):
                    raise UsageError("the actors 'human' and 'founder' are reserved for the web board; use your own label")
            who = merged.pop("by", None)
            if who is not None and not isinstance(who, str):
                raise st.ValidationError("by must be text")
            if "created_by" not in merged:
                merged["created_by"] = said or (who or "").strip() or actor
            ready.append(merged)
    else:
        missing = [n for n in ("project", "title") if n not in flag_data]
        if missing:
            raise st.ValidationError("missing required: " + ", ".join("--" + n for n in missing)
                                     + " (or use --json)")
        flag_data["created_by"] = actor
        ready = [flag_data]
    results, failed, partly = [], None, None
    for data, who in zip(ready, own):
        try:
            results.append(store.upsert(data, actor=actor if said else who or actor, reopen=args.reopen))
        except (Exception, KeyboardInterrupt) as e:      # what is saved by then is still told, or a retry makes it a second time
            failed, partly = e, getattr(e, "saved", None)
            if not partly:
                break
            results.append(partly)                       # this one is on the board, without (all of) its files
        if isinstance(data.get("line"), str) and data["line"].strip():
            supplied_lines.add(data["line"].strip())
        if failed:
            break
    if all(r["closed"] and r["action"] == "unchanged" for r in results):
        supplied_lines.clear()           # nothing was saved
    if failed:
        try:
            _print_added(store, results, supplied_lines)
            if sys.stdout:               # None when it was closed before the start
                sys.stdout.flush()       # the saved ones first, even when stdout is a pipe
        except OSError:                  # nobody reads the list (a closed pipe): the error below is still told, with its exit code
            sys.stdout = open(os.devnull, "w")
        if len(ready) > 1:
            print(_stopped_at(len(results), len(ready), bool(partly)), file=sys.stderr)
        raise failed
    _print_added(store, results, supplied_lines)
    _print_load_line(store, [r["task"] for r in results])
    _print_estimate_hint(store, [r for r in results if r["action"] == "created"])
    return 0


def _print_added(store, results, lines) -> None:
    """What `add` saved, and a warning for each of `lines` that the lines file does not have."""
    for line in sorted(lines):  # saved anyway: the lines file may simply be behind
        if ln.unknown(line, store.path):
            print(f"{PROG}: warning: unknown line {line!r} (not in the lines file {ln.load(store.path)['path']}); saved anyway",
                  file=sys.stderr)
    for r in results:
        t = r["task"]
        label = f" [{t['key']}]" if t["key"] else ""
        extra = ""
        if r["closed"] and r["action"] == "unchanged":
            extra = f" (task is {t['status']}; left as is, use --reopen to reopen)"
        elif r["reopened"]:
            extra = " (reopened)"
        print(f"{r['action']} {t['id']}{label}{extra}")
        for p in r.get("left_out", []):
            at = f" --step {p['step']}" if p["step"] and p["step"] <= len(t["steps"]) else ""
            print(f"{PROG}: warning: not attached, the task is closed: {p['path']} (`{PROG} attach {t['id']} PATH{at}` adds a file to it all the same)",
                  file=sys.stderr)
        for a in r.get("attached", []):
            f = a["file"]
            print(f"  attached #{f['id']} {f['name']} ({fs.format_size(f['size'])}) -> {f['path']}"
                  + ("  (unchanged)" if a["action"] == "unchanged" else f"  (now at step {f['step_index'] + 1})" if a["action"] == "moved" else ""))


def _stopped_at(done, total, partly) -> str:
    """For a list of tasks that was not saved to its end: which are on the board, and from where to send it again."""
    if partly and done == total:
        return f"{PROG}: all {total} tasks are saved (above), but the last one is not complete. Do not send them again."
    if not done:
        return f"{PROG}: stopped at task 1 of {total}: none of them is saved."
    n = done + 1
    what = (f"stopped after task {done} of {total}, which is saved but not complete" if partly else f"stopped at task {n} of {total}, which is not saved")
    return (f"{PROG}: {what}. Saved: {'task 1' if done == 1 else f'tasks 1 to {done}'} (above). Send the list again from task {n} on: "
            "a saved task without a key would be made twice.")


def _print_estimate_hint(store, results) -> None:
    """After adding a human task: if their measured time on this kind of task runs well off the estimates, say what the estimate likely means, on stderr. Never blocks or changes the add."""
    try:
        tasks = [r["task"] for r in results if not st.is_agent_task(r["task"]) and (r["task"].get("minutes") or 0) >= 4]
        if not tasks:
            return
        cal = store.calibration()
        for t in tasks:
            kind = t.get("kind") or "unassigned"
            ratio = cal.get(kind, cal.get("*"))
            if ratio and not 0.7 <= ratio <= 1.3:
                likely = max(1, round(t["minutes"] * ratio))
                print(f"{PROG}: hint: the human's measured time on {kind if kind in cal else 'all'} tasks runs at {ratio}x "
                      f"the estimates (last {st.CALIBRATION_DAYS} days): {t['minutes']} min is likely about {likely}. "
                      "Keep --minutes honest (re-add with the same --key to fix it).", file=sys.stderr)
    except Exception:
        pass


def _hours(minutes) -> str:
    return f"{(minutes or 0) / 60.0:.1f}"


def load_line(week, hot=()) -> str:
    """One line on the human's load this week: per bucket the hours used of its budget, and for the buckets whose ids
    are in `hot` (those of the task just added) also the open tasks and the hours they ask for; then the unbudgeted
    "other" bucket."""
    parts = []
    for g in week["buckets"]:
        if g["id"] == bg.OTHER:
            continue
        text = f"{g['label']} {_hours(g['measured_minutes'])} of {_hours(g['budget_minutes'])} h"
        if g["id"] in hot:
            text += f" used, {g['open_tasks']} open ({_hours(g['asked_minutes'])} h asked)"
        parts.append(text)
    other = next((g for g in week["buckets"] if g["id"] == bg.OTHER), None)
    if other is not None:
        text = f"other {_hours(other['measured_minutes'])} h"
        if bg.OTHER in hot:
            text += f", {other['open_tasks']} open ({_hours(other['asked_minutes'])} h asked)"
        parts.append(text)
    return "the human's load this week: " + "; ".join(parts)


def _print_load_line(store, tasks) -> None:
    """With a budget file in use, one extra line on stderr after `add`'s normal output (stdout is never touched: some agents
    parse it). Not for the agents' own tasks, never blocks or changes the add, and silent on any failure."""
    try:
        tasks = [t for t in tasks if not st.is_agent_task(t)]
        if not tasks:
            return
        week = store.budget_week()
        if week is None:
            return
        cfg = bg.load(store.path)
        lf = ln.load(store.path)
        hot = {bg.bucket_of(st._role_of(t.get("line"), lf), cfg) for t in tasks}
        sys.stdout.flush()  # the normal output first, even when stdout is a pipe
        print(load_line(week, hot), file=sys.stderr)
    except Exception:
        pass


def _statuses(spec):
    if spec in (None, "", "active"):
        return ("open", "waiting")
    if spec == "all":
        return None
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    for p in parts:
        if p not in st.STATUSES:
            raise st.ValidationError(f"unknown status {p!r}; use open, waiting, done, cancelled, active or all")
    return tuple(parts)


def cmd_list(store, args):
    tasks = store.list(_statuses(args.status), args.project, line=args.line, kind=args.kind)
    if args.json:
        _out(tasks)
        return 0
    if not tasks:
        print("(no tasks)")
        return 0
    rows = [["ID", "STATUS", "PRI", "MIN", "PROJECT", "TITLE"]]
    for t in tasks:
        title = t["title"]
        if t["status"] == "waiting":
            title += f"  (waiting on: {t['waiting_on']})"
        if t["steps"]:
            title += f"  [{len(t['steps_done'])}/{len(t['steps'])} steps]"
        rows.append([t["id"], t["status"], str(t["priority"]), "" if t["minutes"] is None else str(t["minutes"]),
                     t["project"], title])
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    for r in rows:
        print("  ".join(r[i].ljust(widths[i]) for i in range(5)) + "  " + r[5])
    return 0


def _fmt_task(t, events):
    L = []
    L.append(f"{t['id']}  [{t['status']}]  {t['project']}: {t['title']}")
    if t["key"]:
        L.append(f"key:        {t['key']}")
    if t.get("line") or t.get("kind"):
        bits = []
        if t.get("line"):
            extra = [x for x in (t.get("line_group"), t.get("line_role")) if x]
            bits.append(f"line {t['line']}" + (f" ({', '.join(extra)})" if extra else ""))
        if t.get("kind"):
            bits.append(f"kind {t['kind']}")
        L.append("            " + " | ".join(bits))
    meta = [f"priority {t['priority']}"]
    if t["minutes"] is not None:
        meta.append(f"~{t['minutes']} min")
    meta.append(f"created {t['created_at']} by {t['created_by'] or '?'}")
    if t["done_at"]:
        meta.append(f"closed {t['done_at']}")
    L.append("            " + " | ".join(meta))
    if t["why"]:
        L.append(f"why:        {t['why']}")
    if t.get("moved_to"):
        L.append(f"chat moved: the human carries this chat on in the ask {t['moved_to']['ask']} (`ftask show {t['moved_to']['ask']}`); answer them there"
                 + (". Moving it closed the task: they approved and answered nothing by that" if t["moved_to"]["closed"] else ""))
    if t.get("from_task"):
        o = t["from_task"]
        L.append(f"carries on: the chat on the task {o['id']} ({o['title']}); the thread below starts there. Its steps and files: `ftask show {o['id']}`")
    if t.get("who"):
        L.append(f"who does it: {t['who']}")
    if t.get("taken"):
        L.append(f"taken by:   {t['taken']['by']}, last sign of life {int(t['taken']['age'] // 60)} min ago" + (f": {t['taken']['step']}" if t["taken"]["step"] else ""))
    if t.get("tried"):
        L.append(f"tried:      {t['tried']}")
    if t.get("call_windows"):
        L.append(f"call times: {', '.join(t['call_windows'])} ({settings.tz_name()}; shown in To do only then)")
    if t["waiting_on"]:
        L.append(f"waiting on: {t['waiting_on']}")
    if t.get("upload"):
        want = t.get("upload_label") or "a file"
        L.append(f"file wanted: {want}" + (f"  (accept: {t['accept']})" if t.get("accept") else ""))
    if t.get("notify_cmd"):
        L.append(f"notify_cmd: {t['notify_cmd']}")
    if t["steps"]:
        L.append(f"steps ({len(t['steps_done'])}/{len(t['steps'])} done):")
        for i, s in enumerate(t["steps"]):
            mark = "x" if i in t["steps_done"] else " "
            L.append(f"  {i + 1}. [{mark}] {s['text']}")
            if s.get("choices"):
                picked = t.get("answers", {}).get(i, [])
                L.append("       choices" + (" (any number)" if s.get("multi") else "") + ":")
                for ch in s["choices"]:
                    L.append(f"         ({'*' if ch in picked else ' '}) {ch}")
                for own in (x for x in picked if x not in s["choices"]):
                    L.append(f"         (*) own answer: {own}")
            if s.get("approve"):
                a = t.get("answers", {}).get(i)
                dec = a.get("decision") if isinstance(a, dict) else "pending"
                L.append("       approve this exact text" + (f" to {s['to']}" if s.get("to") else "")
                         + (f", subject {s['subject']!r}" if s.get("subject") else "")
                         + (f", not before {s['not_before']}" if s.get("not_before") else "") + ":")
                L.append("       decision: " + {"as_written": "approved as written", "changed": "approved with their changes (see `ftask approved`)",
                                                "refused": "NOT to be sent", "stale": "withdrawn: the text, link or a file changed, or the task was cancelled, after they decided",
                                                "pending": "waiting for them"}.get(dec, str(dec)))
            if s.get("upload"):
                L.append("       file wanted: " + (s.get("label") or "a file")
                         + (f"  (accept: {s['accept']})" if s.get("accept") else ""))
            if s.get("link"):
                L.append(f"       link:  {s['link']}")
            if s.get("value"):
                vlines = s["value"].split("\n")
                L.append(f"       value: {vlines[0]}")
                for extra in vlines[1:]:
                    L.append(f"              {extra}")
    if t.get("thread"):
        L.append("thread (human messages and agent replies):" + (
            f"  [{t['unread_replies']} reply unread by the human]" if t.get("unread_replies") else ""))
        for m in t["thread"]:
            who = "human" if m["kind"] == "message" else f"{m['by']} (agent)"
            lines = m["text"].split("\n")
            L.append(f"  {m['at']}  {who}: {lines[0]}")
            for extra in lines[1:]:
                L.append(f"      {extra}")
    if t["note"]:
        L.append(f"note ({t['note_at']}):")
        for ln in t["note"].split("\n"):
            L.append(f"  {ln}")
    if t.get("files"):
        L.append("files:")
        for f in t["files"]:
            L.extend(_fmt_file(f))
    if events:
        L.append("history:")
        for e in events:
            L.append(f"  {e['at']}  {e['actor']:<18} {e['kind']:<9} {_detail(e)}")
    return "\n".join(L)


def _fmt_file(f):
    where = "" if f["step"] is None else f" step {f['step']}"
    arrow = "human -> agent" if f["direction"] == "founder" else "agent -> human"
    lab = f"  \"{f['label']}\"" if f["label"] else ""
    return [f"  #{f['id']} [{arrow}{where}] {f['name']}  {fs.format_size(f['size'])}  {f['created_at']}  "
            f"by {f['uploaded_by']}{lab}", f"       {f['path']}"]


def _detail(e):
    d = e["detail"]
    k = e["kind"]
    if k == "step":
        return f"step {d.get('step')} {'ticked' if d.get('done') else 'unticked'}: {d.get('text', '')}"
    if k == "note":
        return json.dumps(d.get("note", ""), ensure_ascii=False)
    if k == "note-same":
        return "(the note stays as it is)"
    if k in ("message", "reply", "handled"):
        return json.dumps(d.get("text", ""), ensure_ascii=False)
    if k == "read":
        return "(replies seen)"
    if k == "sending":
        return f"step {d.get('step')}: " + ("not sent, free for another agent" if d.get("released") else f"sending it (until {d.get('until')})")
    if k == "used":
        return f"step {d.get('step')} used (sha256 {str(d.get('sha256'))[:12]})" + (f": {d['note']}" if d.get("note") else "")
    if k == "answer":
        chosen = d.get("chosen") or []
        return f"step {d.get('step')}: " + (", ".join(chosen) if chosen else "(answer cleared)")
    if k == "updated":
        again = d.get("approvals_cleared") or []
        return "fields: " + ", ".join(d.get("fields", [])) + (f" (to be decided again: step {', '.join(map(str, again))})" if again else "") + (
            f" (files moved: {', '.join(f'#{i} ' + (f'to step {n}' if n else 'under Files') for i, n in d['files_moved'].items())})" if d.get("files_moved") else "")
    if k == "created":
        return d.get("title", "")
    if k == "waiting":
        return d.get("waiting_on", "")
    if k in ("done", "cancelled", "reopened"):
        return f"(was {d.get('from')})" + (f" their chat moved to the ask {d['moved_to']}; they approved and answered nothing by this" if d.get("moved_to") else "")
    if k in ("upload", "attached"):
        return f"#{d.get('file_id')} {d.get('name')} ({fs.format_size(d.get('size', 0))})"
    if k in ("detached", "kept"):
        return f"#{d.get('file_id')} {d.get('name')}"
    return json.dumps(d, ensure_ascii=False)


def cmd_show(store, args):
    t = store.get(args.ref)
    try:
        # an agent reading a task with a new message from the human: the board shows Seen under it
        who = getattr(args, "by", None) or os.environ.get("FTASK_BY") or derived_actor()
        if who != "cli" and store.mark_seen(t["id"], who):  # 'cli' = a person at a terminal, not an agent
            t = store.get(t["id"])
    except Exception:
        pass  # reading must never fail because the mark could not be written
    events = store.task_events(t["id"])
    t["who"] = _who(store, t)
    if "taken" not in t:
        t["taken"] = store.taken(t["id"])
    if args.json:
        t["events"] = events
        t["measured_seconds"] = st.time_spent(events)
        _out(t)
    else:
        print(_fmt_task(t, events))
    return 0


def _evidence_check(store, args, actor):
    """Done means checked: an agent build is marked done only with --evidence (what was checked and what it showed);
    the evidence goes into the note."""
    ev = (getattr(args, "evidence", None) or "").strip()
    t = store.get(args.ref)
    if ev:
        store.check_close(t["id"], actor)
        stamp = datetime.now().strftime("%d %b %H:%M")
        line = f"{stamp} evidence ({st.name_in_note(actor)}): {ev}"
        store.add_to_note(t["id"], line, actor=actor)
        return 0
    if st.is_agent_task(t) and (t.get("size") or "chore") == "build" and actor != "founder":
        msg = (f"{t.get('key') or t['id']} is an agent build: mark it done with --evidence \"what you checked and what it "
               "showed\" (tests, the real use, the review)")
        print(f"{PROG}: {msg}", file=sys.stderr)
        return 2
    return 0


def _simple_status(status, past):
    def run(store, args):
        wo = getattr(args, "on", None)
        if status == "done":
            rc = _evidence_check(store, args, _actor(args))
            if rc:
                return rc
        r = store.set_status(args.ref, status, actor=_actor(args), waiting_on=wo)
        t = r["task"]
        print(f"{t['id']} {'is now ' + past if r['changed'] else 'already ' + past}")
        return 0
    return run


def _qline(t):
    extra = []
    if t.get("defers"):
        extra.append(f"put off {t['defers']}x")
    if t.get("claimed_by"):
        extra.append(f"claimed by {t['claimed_by']}")
    if t.get("status") == "waiting" and t.get("waiting_on"):
        extra.append(t["waiting_on"][:60])
    return (f"{t['id']}  {t.get('lane') or 'general':<16} {t.get('size') or 'chore':<9} {t['title'][:90]}"
            + (f"  [{'; '.join(extra)}]" if extra else ""))


def _transcript_tokens(path):
    """(input incl. cache writes, output) summed over a Claude Code transcript, each message counted once. Never raises."""
    tin = tout = 0
    seen = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for ln in fh:
                if '"output_tokens"' not in ln:
                    continue
                try:
                    m = json.loads(ln).get("message") or {}
                except ValueError:
                    continue
                u, mid = m.get("usage") or {}, m.get("id")
                if not u or mid in seen:
                    continue
                seen.add(mid)
                tin += (u.get("input_tokens") or 0) + (u.get("cache_creation_input_tokens") or 0)
                tout += u.get("output_tokens") or 0
    except OSError:
        return None, None
    return tin, tout


def cmd_run(store, args):
    """Agent runs: written by Claude Code hooks and the lane runner."""
    a = args.action
    if a == "start":
        r = store.run_start(args.session, kind=args.kind, seat=args.seat, lane=args.lane, model=args.model,
                            cwd=args.cwd or os.getcwd(), pane=args.pane, actor=args.actor or derived_actor(os.environ, os.getcwd()),
                            source=args.source, prev_session=args.prev)
        _out(r) if args.json else print(f"run {r['session'][:8]} {r['kind']} started")
        return 0
    if a in ("compact", "push"):
        n = store.run_bump(args.session, "compactions" if a == "compact" else "pushes")
        _out({"session": args.session, a: n}) if args.json else print(n)
        return 0
    if a == "end":
        tin, tout = _transcript_tokens(args.transcript) if args.transcript else (None, None)
        # An agent the board started has two ids: its claims carry FTASK_SESSION, its hooks give the tool's own. Not when another session ends this one.
        own = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or args.session
        r = store.run_end(args.session, reason=args.reason or "other", tokens_in=tin, tokens_out=tout, note=args.note,
                          also=os.environ.get("FTASK_SESSION") if own == args.session else None)
        if r is None:
            print(f"no run {args.session}")
            return 1
        _out(r) if args.json else print(f"run {r['session'][:8]} ended ({r['end_reason']})"
                                         + (f"; released {', '.join(r['released'])}" if r["released"] else ""))
        return 0
    if a == "list":
        rows = store.runs(since=st.parse_since(args.since) if args.since else None, open_only=args.open, limit=args.limit)
        if args.json:
            _out(rows)
            return 0
        for r in rows:
            print(f"{r['session'][:8]} {r['kind']:<9} {(r['seat'] or r['lane'] or '-'):<16} {r['started_at'][:16]} "
                  f"{(r['ended_at'] or 'open')[:16]:<16} {(r['end_reason'] or ''):<10} c={r['compactions']} "
                  f"push={r['pushes']} tasks={r['tasks_touched']}/{r['tasks_done']} out={r['tokens_out'] or '-'}")
        return 0
    if a == "stats":
        r = store.run_stats(st.parse_since(args.since or "7d"))
        if args.json:
            _out(r)
            return 0
        for k, v in sorted(r.items()):
            print(f"{k:<10} runs {v['runs']:>4} (open {v['open']}), median {v['median_hours']} h, 2+ compactions "
                  f"{v['over_2_compactions']}, rotated {v['rotated']}, pushes {v['pushes']}, tasks {v['tasks_touched']} "
                  f"touched / {v['tasks_done']} done, output tokens per task done {v['tokens_out_per_task_done']}")
        return 0
    return 2


def cmd_agent(store, args):
    """The agents' own queue."""
    actor = _actor(args) if args.action not in ("queue", "stats") else None
    a = args.action
    if a == "queue":
        q = store.agent_queue(args.lane)
        if args.json:
            _out(q)
            return 0
        print(f"{'LANE':<18}{'OPEN':>5}{'CLAIMED':>8}{'PARKED':>7}{'CHRONIC':>8}{'BUILD':>6}{'WATCH':>6}")
        for ln_, b in sorted(q["lanes"].items()):
            print(f"{ln_:<18}{b['open']:>5}{b['claimed']:>8}{b['waiting']:>7}{b['chronic']:>8}{b['build']:>6}{b['watch']:>6}")
        due = [t for t in q["tasks"] if t["status"] == "open"]
        chronic = [t for t in q["tasks"] if t["defers"] >= st.DEFER_CAP and t["status"] != "open"]
        if due:
            print("\ndue now:")
            for t in due[: args.limit]:
                print("  " + _qline(t))
        if chronic:
            print(f"\nput off {st.DEFER_CAP}+ times (next time due: do it, promote it or drop it):")
            for t in chronic[: args.limit]:
                print("  " + _qline(t))
        return 0
    if a == "stats":
        r = store.agent_stats(st.parse_since(args.since))
        if args.json:
            _out(r)
            return 0
        cols = ("created", "claimed", "done", "cancelled", "defers", "handled", "founder_cancelled")
        print(f"{'ACTOR':<34}" + "".join(f"{c[:10]:>11}" for c in cols))
        rows = sorted(r["actors"].items(), key=lambda kv: -(kv[1]["done"] + kv[1]["handled"] + kv[1]["created"]))
        for name, v in rows:
            print(f"{name[:33]:<34}" + "".join(f"{v[c]:>11}" for c in cols))
        print("\nfounder_cancelled = human tasks this actor made that the human cancelled (asks they did not want).")
        return 0
    if a == "next":
        lane = args.lane or "general"
        t = store.next_agent_task(lane, actor=actor, minutes=args.minutes,
                                  sizes=tuple(args.sizes.split(",")) if args.sizes else ("chore", "recurring"),
                                  force=args.force)
        if t is None:
            print(f"nothing due in lane {lane}")
            return 1
        if args.json:
            _out(t)
        else:
            print(_qline(t))
            print(f"claimed by {t['claimed_by']} until {t['claim_until']}; when finished: ftask done {t['id']}  "
                  f"(or ftask agent defer {t['id']} --until YYYY-MM-DD --reason '...')")
        return 0
    if a == "claim":
        t = store.claim(args.ref, actor=actor, minutes=args.minutes, force=args.force)
        print(f"{t['id']} claimed by {t['claimed_by']} until {t['claim_until']}")
        return 0
    if a == "release":
        t = store.release(args.ref, actor=actor)
        print(f"{t['id']} released")
        return 0
    if a == "defer":
        if not args.until or not args.reason:
            raise st.ValidationError("defer needs --until YYYY-MM-DD and --reason TEXT")
        try:
            datetime.strptime(args.until, "%Y-%m-%d")
        except ValueError:
            raise st.ValidationError("--until must be a date, YYYY-MM-DD") from None
        r = store.set_status(args.ref, "waiting", actor=actor, waiting_on=settings.deferred_waiting_on(args.until),
                             defer_reason=args.reason)
        t = r["task"]
        print(f"{t['id']} parked until {args.until}" + (f" (put off {t['defers']}x)" if t.get("defers") else ""))
        return 0
    if a == "promote":
        t = store.promote(args.ref, actor=actor, size=args.size or "build", lane=args.lane_to)
        print(f"{t['id']} is now size {t['size']}, lane {t['lane'] or 'general'}")
        return 0
    if a == "drop":
        if not args.reason:
            raise st.ValidationError("drop needs --reason TEXT (it goes on the task and in the human's notice)")
        t = store.get(args.ref)
        if not st.is_agent_task(t):
            raise st.ValidationError(f"{args.ref} is a human task; drop is for agent tasks")
        store.check_close(t["id"], actor)
        store.add_to_note(t["id"], f"Dropped by {st.name_in_note(actor)}: {args.reason}", actor=actor)
        store.set_status(t["id"], "cancelled", actor=actor)
        if not args.quiet:
            # a notice the human must see: not in the agent project or under the agent key part (the board hides those)
            owner = settings.key_without_agent_part(t["key"] or "") or "ftask"
            store.upsert({"project": "Agent queue notices", "title": f"Done for you: dropped '{t['title'][:120]}'",
                          "key": f"{owner}/agent-queue/dropped-{t['id']}", "kind": "notice", "minutes": 0,
                          "line": t.get("line") or settings.get()["default_line"] or None,
                          "why": f"{args.reason} (put off {t.get('defers') or 0} times). Undo this and it comes back.",
                          "created_by": actor}, actor=actor)
        print(f"{t['id']} dropped")
        return 0
    raise UsageError(f"unknown agent action {a}")


def cmd_note(store, args):
    text = " ".join(args.text) if args.text != ["-"] else sys.stdin.read()
    r = store.set_note(args.ref, text, actor=_actor(args))
    print(f"{r['task']['id']} note {'saved' if r['changed'] else 'unchanged'}")
    return 0


def cmd_reply(store, args):
    text = " ".join(args.text) if args.text != ["-"] else sys.stdin.read()
    r = store.add_reply(args.ref, text, actor=_actor(args))
    t = r["task"]
    if r.get("moved_from"):
        print(f"reply sent to {t['id']}: the human moved this chat to that ask ({t['key']}). Read it (`ftask show {t['id']}`), and answer them there from now on")
        return 0
    print(f"{t['id']} reply sent (task stays {t['status']})")
    return 0


def cmd_ask_pick(store, args):
    from . import ask
    print(ask.pick(store, args.ref)["line"] or "")
    return 0


def cmd_delivered(store, args):
    store.record_delivery(args.ref, args.how, args.upto)
    return 0


def cmd_ask_route(store, args):
    from . import ask
    seq = args.upto or os.environ.get("FTASK_SEQ") or ""          # a hook knows which message it was run for
    store.ask_route(args.ref, args.how, ask.ACTOR, seat=args.seat, session=args.session, pane=args.pane, upto=int(seq) if str(seq).isdigit() else None)
    return 0


def _who(store, t) -> str:
    """Who the human wants for it, in words. A board elsewhere has said so already."""
    return t["who"] if "who" in t else routing.advice(store, t)


def cmd_take(store, args):
    who = _actor(args)
    if not (args.by or os.environ.get("FTASK_BY") or st.agent_session()):       # "shop/claude" worked out from the folder is every Claude in that folder
        raise UsageError("say who you are, so that no other agent starts the same work: --by <project>/<agent>, or set FTASK_BY")
    r = store.take(args.ref, args.step, actor=who)
    print(f"{r['task']['id']} is yours; the human sees that you are on it" + (f" ({r['from']} had it and went quiet)" if r["from"] else ""))
    who = _who(store, store.get(args.ref))
    if who:
        print(who)
    return 0


def cmd_yours(store, args):
    if args.json is None and not args.original:
        print(json.dumps(yours.for_agents(store), ensure_ascii=False, indent=1))
        return 0
    changes, why = {}, args.why or ""
    if args.json is not None:
        try:
            changes = json.loads(sys.stdin.read() if args.json == "-" else args.json)
        except ValueError as e:
            raise UsageError(f"--json is not valid JSON: {e}") from None
        if not isinstance(changes, dict):
            raise UsageError("--json must be one object")
        why = changes.pop("why", "") or why
    r = yours.propose(store, changes, why, _actor(args), original=args.original)
    for w in r["would_change"]:
        print(f"  {w['what']}: {w['text']}")
    print(f"{r['task']['id']} asks the human, with a preview. Nothing has changed yet: `{PROG} wait {r['task']['id']} --for done`")
    return 0


def cmd_start_agent(store, args):
    from . import starter
    t = store.get(args.ref)
    starter.hooks._log(store.path, f"{st.now()} start-agent task={t['id']} seq={args.seq}: {starter.run(store.path, t['id'], args.seq)}")
    return 0


def cmd_wake_tmux(store, args):
    from . import tmux
    said = tmux.run(store.path, args.ref, args.seq)
    tmux.hooks._log(store.path, f"{st.now()} wake-tmux task={args.ref} seq={args.seq}: {said}")
    return 0


def cmd_handled(store, args):
    text = " ".join(args.text) if args.text != ["-"] else sys.stdin.read()
    r = store.add_handled(args.ref, text, actor=_actor(args))
    t = r["task"]
    print(f"{t['id']} handled (task stays {t['status']})")
    return 0


def cmd_unhandled(store, args):
    since = st.parse_since(args.since) if args.since else None
    older = 0
    if args.older_than:
        m = st._REL.match(args.older_than.strip())
        if not m:
            raise st.ValidationError("--older-than takes a duration like 30m, 2h, 1d")
        older = int(m.group(1)) * st._REL_UNITS[m.group(2)]
    rows = store.unhandled(since, older)
    for r in rows:
        r["who"] = _who(store, r)
    if args.json:
        _out(rows)
        return 0
    if not rows:
        print("(every human close and message has been handled)")
        return 0
    for r in rows:
        what = "message" if r["founder_kind"] == "message" else r["founder_kind"]
        print(f"{r['id']}  [{r['status']}]  {r['project']}: {r['title']}" + (f"  <{r['key']}>" if r["key"] else ""))
        print(f"  human {what} at {r['founder_at']} (seq {r['founder_seq']}); by {r['created_by']}; "
              f"owner cwd {r['owner'].get('cwd', '?')}")
        who = _who(store, r)
        if who:
            print(f"  who does it: {who}")
        if r["taken"] and r["taken"]["age"] < st.TAKEN_S:
            print(f"  taken by {r['taken']['by']} {int(r['taken']['age'] // 60)} min ago: leave it to them")
    return 0


def cmd_notes(store, args):
    since = st.parse_since(args.since) if args.since else None
    rows = store.notes(since)
    if args.json:
        _out(rows)
        return 0
    if not rows:
        print("(nothing new)")
        return 0
    for r in rows:
        head = f"{r['id']}  [{r['status']}]  {r['project']}: {r['title']}"
        if r["key"]:
            head += f"  <{r['key']}>"
        print(head)
        if r["closed_at"]:
            print(f"  {r['status']} at {r['closed_at']}  ({r['steps_done']}/{r['steps_total']} steps ticked)")
        if r.get("moved_to"):
            print("  " + MOVED % (r["id"], r["moved_to"], r["moved_to"]))
        for a in r.get("answers", []):
            print(f"  answered step {a['step']} ({a['question']}): {', '.join(a['chosen'])}")
        if r["note"]:
            print(f"  note ({r['note_at']}, by {'the human' if r['note_by'] == 'founder' else r['note_by']}):")
            for ln in r["note"].split("\n"):
                print(f"    {ln}")
    return 0


def cmd_events(store, args):
    since = st.parse_since(args.since) if args.since else None
    evs = store.events(since=since, after_seq=args.after, limit=args.limit)
    if args.json:
        _out(evs)
        return 0
    if not evs:
        print("(no events)")
        return 0
    for e in evs:
        print(f"{e['seq']:>5}  {e['at']}  {e['actor']:<18} {e['kind']:<9} {e['task_id']} "
              f"{e.get('task_title') or ''} -- {_detail(e)}")
    return 0


def _task_line(t):
    return f"{t['id']}  [{t['status']}]  {t['project']}: {t['title']}" + (f"  <{t['key']}>" if t["key"] else "")


MOVED = ("moved: the human carries the chat of %s on in the ask %s, and the board closed the task. That is not their Done: they answered and "
         "approved nothing by it. Read it with: ftask show %s")
MOVED_OPEN = "moved: the human carries the chat of %s on in the ask %s; the task itself stays open. Read it with: ftask show %s"


def cmd_wait(store, args):
    if args.on is not None:
        if args.for_kind or args.timeout is not None or args.since is not None or args.key_prefix:
            raise st.ValidationError("--on marks a task waiting; it cannot be combined with --for/--timeout/--since/--key-prefix")
        if not args.ref:
            raise st.ValidationError("task id or key required")
        return _simple_status("waiting", "waiting")(store, args)
    from . import waiting
    if args.ref and args.key_prefix:
        raise st.ValidationError("give either ID|KEY or --key-prefix, not both")
    if not args.ref and not args.key_prefix:
        raise st.ValidationError("give a task ID|KEY or --key-prefix (or --on TEXT to mark the task waiting)")
    if args.timeout is not None and not 0 <= args.timeout < 1e9:      # also refuses nan
        raise st.ValidationError("--timeout must be a number of seconds, 0 or more")
    res = waiting.wait(store, ref=args.ref, key_prefix=args.key_prefix, kind=args.for_kind or "any",
                       since=args.since, timeout=args.timeout)
    code = waiting.EXIT_TIMEOUT if res["timeout"] else waiting.EXIT_MOVED if res["reason"].endswith("moved") else 0
    if args.json:
        _out({"timeout": res["timeout"], "reason": res["reason"], "cursor": res["cursor"],
              "events": res["events"], "task": res["task"]})
        return code
    t = res["task"]
    if res["timeout"]:
        what = args.ref or f"key prefix {args.key_prefix}"
        print(f"timeout: nothing happened on {what} (--for {args.for_kind or 'any'})")
    elif res["reason"] == "already-moved":
        print((MOVED if t["status"] in st.CLOSED else MOVED_OPEN) % (t["id"], res["ask"], res["ask"]))
    elif res["reason"].startswith("already-"):
        print(f"already {t['status']}: " + _task_line(t))
        if t["done_at"]:
            print(f"  {t['status']} at {t['done_at']}")
    else:
        for e in res["events"]:
            tt = e.get("task_title") or ""
            print(f"event {e['seq']}  {e['at']}  {e['actor']}  {e['kind']}  {e['task_id']} "
                  f"{('<' + e['task_key'] + '> ') if e.get('task_key') else ''}{tt} -- {_detail(e)}")
            if e["kind"] == "upload" and e["detail"].get("path"):
                print(f"  file: {e['detail']['path']}")
            if waiting.moved_to(e):
                print("  " + (MOVED_OPEN if e["kind"] == "moved" and not e["detail"].get("closed") else MOVED) % (e["task_id"], waiting.moved_to(e), waiting.moved_to(e)))
            if e["kind"] == "message":
                for ln in (e["detail"].get("text") or "").split("\n"):
                    print(f"  | {ln}")
                print(f'  reply with: ftask reply {e.get("task_key") or e["task_id"]} "..."')
            if e["kind"] == "note":
                for ln in (e["detail"].get("note") or "(note cleared)").split("\n"):
                    print(f"  | {ln}")
        print("task: " + _task_line(t))
    if t and not res["timeout"] and not res["reason"].startswith("already-") and t.get("note") and not any(
            e["kind"] == "note" for e in res["events"]):
        print(f"  note: {t['note']}")
    print(f"cursor: {res['cursor']}")
    return code


def cmd_attach(store, args):
    idx = None
    if args.step is not None:
        if args.step < 1:
            raise st.ValidationError("--step is 1-based (as in `ftask show`)")
        idx = args.step - 1
    r = store.attach_path(args.ref, args.path, step_index=idx, label=args.label, by=_actor(args))
    f = r["file"]
    verb = {"created": "attached", "replaced": "attached (replaced the earlier version)",
            "unchanged": "already attached, unchanged", "moved": f"already attached, now at step {(f['step_index'] or 0) + 1}:"}[r["action"]]
    print(f"{verb} #{f['id']} {f['name']} ({fs.format_size(f['size'])}, {f['mime']})")
    print(f"path: {f['path']}")
    if r.get("moved_from"):
        print(f"it is on {f['task_id']}: the human moved this chat to that ask ({f['task_key']}). Read it (`ftask show {f['task_id']}`), and answer them there from now on")
    return 0


def cmd_files(store, args):
    if args.ref and args.all:
        raise st.ValidationError("give a task or --all, not both")
    if not args.ref and not args.all:
        raise st.ValidationError("give a task ID|KEY, or --all for every task")
    files = store.list_files(args.ref, "founder" if args.from_founder else None)
    if args.json:
        _out(files)
        return 0
    if not files:
        print("(no files)")
        return 0
    for f in files:
        for ln in _fmt_file(f):
            print(("[" + f["task_id"] + "] " if args.all and ln.startswith("  #") else "") + ln)
    return 0


def cmd_detach(store, args):
    f = store.remove_file(args.file_id, ref=args.ref, actor=_actor(args), only_direction="agent")
    print(f"removed #{f['id']} {f['name']}")
    return 0


def cmd_hook_run(store, args):
    from . import hooks
    seqs = [int(x) for x in args.seq.split(",") if x.strip().isdigit()]
    return hooks.run_events(store.path, seqs)


def cmd_import(store, args):
    from . import bringin
    return bringin.cmd_import(store, args)


def cmd_backup(store, args):
    if args.rotate:
        r = store.backup_rotate(args.rotate, keep=args.keep)
        print(r["path"])
        for old in r["removed"]:
            print("removed", old)
        return 0
    dest = args.dest or f"{store.path}.{st.now().replace(':', '').replace('.', '')}.bak"
    print(store.backup(dest))
    return 0


def cmd_path(store, args):
    print(store.path)
    return 0


def _fmt_minutes(x):
    return f"{x:.1f}".rstrip("0").rstrip(".") if isinstance(x, float) else str(x)


def cmd_stats(store, args):
    since = st.parse_since(args.since) if args.since else None
    res = store.stats(since, args.by)
    if args.by == "role" and not res["lines_file"]:
        print(f"{PROG}: note: no lines file in use (set FTASK_LINES), so every task is 'unassigned'", file=sys.stderr)
    if args.json:
        _out(res)
        return 0
    rows = [[res["by"].upper(), "TASKS", "EST_MIN", "MEASURED_MIN", "RATIO"]]
    for g in res["groups"] + [res["total"]]:
        rows.append([g["group"], str(g["tasks"]), str(g["estimated_minutes"]), _fmt_minutes(g["measured_minutes"]),
                     "-" if g["ratio"] is None else f"{g['ratio']:.2f}"])
    if len(rows) == 2:
        print(f"(no tasks closed by the human since {res['since']})")
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    for n, r in enumerate(rows):
        if n == len(rows) - 1 and n > 1:
            print("  ".join("-" * w for w in widths))
        print("  ".join(r[0].ljust(widths[0]) if i == 0 else r[i].rjust(widths[i]) for i in range(5)))
    return 0


def cmd_budget(store, args):
    week = store.budget_week()
    if week is None:
        if args.json:
            _out({"active": False})
        else:
            print(f"{PROG}: no budget file in use (set FTASK_BUDGET to a file, see docs/REFERENCE.md, Optional files)", file=sys.stderr)
        return 0
    if args.json:
        _out(week)
        return 0
    rows = [["BUCKET", "BUDGET_H", "USED_H", "LEFT_H", "OPEN", "ASKED_H"]]
    for g in week["buckets"] + [week["total"]]:
        rows.append([g["label"], "-" if g["budget_minutes"] is None else _hours(g["budget_minutes"]), _hours(g["measured_minutes"]),
                     "-" if g["left_minutes"] is None else _hours(g["left_minutes"]), str(g["open_tasks"]), _hours(g["asked_minutes"])])
    widths = [max(len(r[i]) for r in rows) for i in range(6)]
    for n, r in enumerate(rows):
        if n == len(rows) - 1:
            print("  ".join("-" * w for w in widths))
        print("  ".join(r[0].ljust(widths[0]) if i == 0 else r[i].rjust(widths[i]) for i in range(6)))
    print(f"week {week['week_start'][:10]} to {week['week_end'][:10]} (Monday to Monday, {settings.tz_name()}); budget file {week['path']}")
    return 0


def _decision_text(info) -> str:
    return {"as_written": "approved as written", "changed": "approved with their changes", "refused": "NOT to be sent (refused)",
            "pending": "not decided yet", "stale": "withdrawn: the text, link or a file changed, or the task was cancelled, after they decided"}.get(info["decision"], info["decision"])


def _not_ready_reason(info) -> str:
    if info["used"]:
        return f"already used ({info['used_at']} by {info['used_by']})"
    if not info["approved"]:
        return _decision_text(info)
    if not info["intact"]:
        return "the stored approval does not match its hash"
    if info["status"] == "cancelled":
        return "the task was cancelled"
    if not info["not_before_passed"]:
        return f"not before {info['not_before']}"
    if info["sending"]:
        return f"{info['sending']['by']} is sending it (since {info['sending']['at']})"
    return ""


def cmd_approved(store, args):
    if args.step is not None and args.step < 1:
        raise st.ValidationError("step is 1-based (as in `ftask show`)")
    if args.text_only and args.step is None:
        raise st.ValidationError("--text-only needs the step number: ftask approved KEY N --text-only")
    if args.text_only and args.json:
        raise st.ValidationError("--text-only and --json cannot be combined")
    rows = store.approvals(args.ref, None if args.step is None else args.step - 1)
    if args.text_only:
        info = rows[0]
        reason = _not_ready_reason(info) if not (
            info["approved"] and info["intact"] and info["not_before_passed"] and info["status"] != "cancelled") else ""
        if reason:
            print(f"{PROG}: step {info['step']} of {info['key'] or info['task_id']} is not approved for use: {reason}", file=sys.stderr)
            return 1
        sys.stdout.flush()
        sys.stdout.buffer.write(info["text"].encode("utf-8"))   # exactly the approved text: no newline added, nothing else
        sys.stdout.buffer.flush()
        return 0
    if args.json:
        _out(rows)
        return 0
    if not rows:
        print("(this task has no approve steps)")
        return 0
    for n, info in enumerate(rows):
        if n:
            print()
        print(f"{info['key'] or info['task_id']}  step {info['step']}: {info['step_text']}")
        print(f"  decision:   {_decision_text(info)}" + (f"  ({info['decided_at']})" if info["decided_at"] and info["decision"] != "stale" else ""))
        if info["to"]:
            print(f"  to:         {info['to']}")
        if info["subject"]:
            print(f"  subject:    {info['subject']}")
        if info["sha256"]:
            print(f"  sha256:     {info['sha256']}")
        if info["not_before"]:
            print(f"  not before: {info['not_before']}" + ("" if info["not_before_passed"] else "  (not yet)"))
        reason = _not_ready_reason(info)
        print("  ready:      " + ("yes" if info["ready"] else "no, " + reason))
    return 0


def cmd_ready(store, args):
    rows = [r for r in store.approvals() if r["ready"]]
    if args.json:
        _out(rows)
        return 0
    if not rows:
        print("(no approved text is waiting to be used)")
        return 0
    for r in rows:
        print(f"{r['key'] or r['task_id']}  step {r['step']}  to {r['to'] or '-'}  subject {r['subject'] or '-'}  sha256 {r['sha256'][:12]}"
              f"  approved {r['decided_at']} ({r['decision']})")
    return 0


def cmd_sending(store, args):
    if args.step < 1:
        raise st.ValidationError("step is 1-based (as in `ftask show`)")
    if args.text_only and (args.json or args.release):
        raise st.ValidationError("--text-only cannot be combined with --json or --release")
    r = store.take_send(args.ref, args.step - 1, args.claim or "", args.release, args.minutes, actor=_actor(args))
    a = r["approval"]
    if args.json:
        _out(r)
    name = f"step {args.step} of {a['key'] or a['task_id']}"
    if not r["ok"]:
        print(f"{PROG}: {name}: {r['why']}", file=sys.stderr)
        return 1
    if a["unfinished"] and not args.release:
        print(f"{PROG}: {name}: {st.look_first(a)}", file=sys.stderr)
    if r["changed"] and not args.release:
        print(f"{PROG}: {name}: {st.CHANGED}", file=sys.stderr)
    if not args.json:
        print(f"{name}: " + ("released, another agent may send it" if args.release else
                             f"yours to send until {r['until']} (claim {r['claim']}). Sent: {PROG} used {args.ref} {args.step} --claim {r['claim']}. Nothing went out: the same with sending ... --release"),
              file=sys.stderr if args.text_only else sys.stdout)
    if args.text_only:
        sys.stdout.flush()
        sys.stdout.buffer.write(a["text"].encode("utf-8"))      # as in cmd_approved: nothing else
        sys.stdout.buffer.flush()
    return 0


def cmd_used(store, args):
    if args.step < 1:
        raise st.ValidationError("step is 1-based (as in `ftask show`)")
    r = store.mark_used(args.ref, args.step - 1, args.note or "", actor=_actor(args), claim=args.claim or "")
    a = r["approval"]
    print(f"{a['key'] or a['task_id']} step {args.step} " + ("marked used" if r["changed"] else "was already marked used"))
    return 0


def cmd_backfill_lines(store, args):
    mapping = _load_json(args.map)
    res = store.backfill_lines(mapping, dry_run=args.dry_run)
    if res["unknown_lines"]:
        print(f"{PROG}: warning: not in the lines file: {', '.join(res['unknown_lines'])}", file=sys.stderr)
    print(("dry run, nothing changed: " if res["dry_run"] else "") + f"{res['changed']} task(s) "
          + ("would get" if res["dry_run"] else "got") + " a line")
    print(f"  by key prefix:        {res['set_by_key_prefix']}")
    print(f"  by project:           {res['set_by_project']}")
    print(f"  already had a line:   {res['already_had_line']}")
    print(f"  still without a line: {res['left_without_line']}")
    return 0


def cmd_serve(store, args):
    from . import server
    if args.db:
        os.environ["FTASK_DB"] = str(store.path)      # a page of the human's own that runs `ftask` reads this board, not the default one
    return server.serve(store.path, args.host, args.port, allow_hosts=args.allow_host,
                        max_upload=int(args.max_upload_gb * 1024 ** 3) if args.max_upload_gb else None)


# --------------------------------------------------------------------------
# parser
# --------------------------------------------------------------------------

def cmd_snippet(store, args):
    from importlib import resources
    text = resources.files(__package__).joinpath("AGENTS-SNIPPET.md").read_text(encoding="utf-8")
    if not args.append:
        sys.stdout.write(text)
        return 0
    path = os.path.expanduser(args.append)
    try:
        with open(path, "ab+", buffering=0) as f:
            f.seek(0)
            old = f.read()
            if old[:2] in (b"\xff\xfe", b"\xfe\xff"):
                raise st.ValidationError(f"{args.append} is saved as UTF-16: save it as UTF-8 first (agents read it that way)")
            if text.split("\n", 1)[0].encode("utf-8") in old:
                print(f"{args.append} has the ftask instructions already: nothing added (to renew them, take the old ones out first)")
                return 0
            new = (b"" if not old else b"\n" if old.endswith(b"\n") else b"\n\n") + text.encode("utf-8")
            try:
                while new:
                    new = new[f.write(new):]
            except BaseException:
                f.truncate(len(old))                       # a full disk: no half of it stays, which would look like all of it
                raise
    except OSError as e:
        raise st.ValidationError(f"cannot write {args.append}: {e.strerror or e}")
    print(f"added the ftask instructions to {args.append}")
    return 0


def cmd_mcp(store, args):
    from . import mcp
    return mcp.serve(store.path)


def cmd_service(store, args):
    from . import service
    manager = args.manager or service.default_manager()
    if args.action == "install":
        return service.install(manager, args.host, args.port, args.print, start=not args.no_start,
                               allow_hosts=args.allow_host)
    if args.action == "uninstall":
        return service.uninstall(manager)
    return service.status(manager)


def cmd_background(store, args):
    from . import service
    return service.run_background()


def _by_parent():
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--by", metavar="LABEL", help="who is making this change, recorded in history "
                   "(default: $FTASK_BY, else '<folder>/claude#<session>' inside a Claude session, else 'cli'), e.g. 'shop/claude'")
    return p


class _Parser(argparse.ArgumentParser):
    """A mistyped command gets a short answer, not the list of every command (with the internal ones in it)."""

    def error(self, message):
        m = re.match(r"argument COMMAND: invalid choice: '?([^' ]*)", message)
        if m:
            near = difflib.get_close_matches(m[1], [c for c in self.commands if not c.startswith("_")], 1)
            message = f"there is no command '{m[1]}'" + (f"; did you mean `{PROG} {near[0]}`?" if near else f"; `{PROG} --help` lists them")
        super().error(message)


def build_parser():
    ap = _Parser(
        prog=PROG,
        description="Task inbox for AI agents: agents hand you exact steps; you work through them in a browser or on your phone.",
        epilog=EPILOG_MAIN,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--db", metavar="PATH", help="SQLite file (default: $FTASK_DB or the platform data folder, see `ftask path`)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = ap.add_subparsers(dest="cmd", metavar="COMMAND")
    ap.commands = sub.choices
    by = _by_parent()
    raw = argparse.RawDescriptionHelpFormatter

    p = sub.add_parser("add", parents=[by], formatter_class=raw, help="add a task (or update the one with the same --key)",
        description="Add a task. With --key, an existing task with that key is updated in place instead of duplicated "
                    "(the human's ticked steps and note are kept unless the number of steps changes; a step whose text changes loses its tick, one that asks for a file also with another value, link, options or sort of file). "
                    "A done/cancelled task is only reopened with --reopen.",
        epilog="""\
examples:
  ftask add --project Shop --title "Approve the Stripe webhook" --minutes 3 --priority 10 \\
      --key shop/stripe/webhook --by shop/claude --why "Needed before launch." \\
      --step "Open the webhook page" --link https://dashboard.stripe.com/webhooks \\
      --step "Paste the endpoint URL" --value "https://api.example.com/hooks/stripe" \\
      --step "Tick 'checkout.session.completed'"
  ftask add --project Books --title "Wait for review" --waiting-on "Amazon review (24-72h)"
  ftask add --json task.json
  echo '{"project":"Shop","title":"x","steps":[{"text":"do it","value":"a\\nb"}]}' | ftask add --json -

--step starts a new step; the --value / --link / --upload / --accept / --label / --choice / --multi that follow
attach to that step.
JSON fields: project, title, why, minutes, priority, key, waiting_on, by (as --by), notify_cmd, line, kind,
upload/accept/upload_label (task-level file request),
steps:[{text, value?, link?, upload?, accept?, label?, attach?, choices?, multi?,
        approve?:true (with value), to?, subject?, not_before?}]. A JSON array adds several tasks.
"attach": "/path/to/file" (or a list) copies the file in for the human to download.

file request:
  ftask add --project Books --title "Send the screen recording" --key books/rec \\
      --step "Record the checkout flow" --step "Attach it here" --upload --accept "video/*" --label "Screen recording"

approve an exact text (an email: the human reads it in an editable box and approves it as written, approves their own changes, or says
not to send it; `value` is the text, `--to` / `--subject` are shown above it, `--not-before` is the time before which it must not be
used; then `ftask sending KEY N --text-only`, send that, and `ftask used KEY N` -- ftask sends nothing itself):
  ftask add --project Studio --title "Approve the reply to Sam" --key studio/sam-reply \\
      --step "Approve this email" --value "Hi Sam, ..." --approve --to sam@example.com --subject "Re: the pilot" \\
      --not-before 2026-12-08T09:00:00Z

multiple-choice question (the human clicks one; --multi lets them pick several; answering ticks the step):
  ftask add --project Stream --title "Pick the stream night" --key stream/night \
      --step "Which night?" --choice "Sunday 19:00" --choice "Saturday 20:00" --choice "No fixed night"
  read the answer: ftask show KEY (answers are pushed to hooks/wait as 'answer' events)
""")
    p.add_argument("--project", help="project label, e.g. Shop, 'Watch faces', Books")
    p.add_argument("--title", help="short imperative title")
    p.add_argument("--why", help="one or two sentences: why the human must do this")
    p.add_argument("--minutes", type=str, help="estimate in minutes")
    p.add_argument("--priority", type=str, help="integer, lower = sooner (default 100)")
    p.add_argument("--key", help="idempotency key, e.g. acme/shop/resubmit-listing")
    p.add_argument("--waiting-on", dest="waiting_on", help="makes the task 'waiting' (not actionable yet)")
    p.add_argument("--step", action=_StepAction, dest="step", metavar="TEXT", help="add a step (repeatable)")
    p.add_argument("--value", action=_StepAction, dest="value", metavar="TEXT",
                   help="exact text to paste for the preceding --step")
    p.add_argument("--link", action=_StepAction, dest="link", metavar="URL", help="URL for the preceding --step")
    p.add_argument("--upload", action=_StepAction, dest="upload", nargs=0,
                   help="the preceding --step asks the human to attach a file (before any --step: the task does)")
    p.add_argument("--accept", action=_StepAction, dest="accept", metavar="TYPES",
                   help="file picker filter for an upload step, e.g. 'video/*,.csv' (advisory)")
    p.add_argument("--label", action=_StepAction, dest="label", metavar="TEXT",
                   help="short name of the file wanted, e.g. 'Screen recording' (upload steps)")
    p.add_argument("--choice", action=_StepAction, dest="choice", metavar="TEXT",
                   help="an option for the preceding --step, making it a multiple-choice question (repeat, 2-20)")
    p.add_argument("--multi", action=_StepAction, dest="multi", nargs=0,
                   help="the preceding question step accepts several choices")
    p.add_argument("--approve", action=_StepAction, dest="approve", nargs=0,
                   help="the preceding --step (which has a --value, the exact text) asks the human to approve that text: "
                        "as written, with their changes, or not to be sent; read the result with `ftask approved`")
    p.add_argument("--to", action=_StepAction, dest="to", metavar="TEXT",
                   help="for an --approve step: who the text goes to, shown above it (e.g. an email address)")
    p.add_argument("--subject", action=_StepAction, dest="subject", metavar="TEXT",
                   help="for an --approve step: the subject line, shown above the text")
    p.add_argument("--not-before", action=_StepAction, dest="not_before", metavar="ISO",
                   help="for an --approve step: the time (ISO-8601, UTC if no offset) before which the approved text must not be used")
    p.add_argument("--notify-cmd", dest="notify_cmd", metavar="CMD",
                   help="shell command run (as the current user) whenever the human acts on this task: marks it "
                        "done/cancelled/reopened, ticks a step, writes a note or uploads a file. Event JSON on stdin; "
                        "env FTASK_ID/KEY/EVENT/PROJECT. Runs arbitrary commands: only set it from an agent on this machine. "
                        "'' clears it.")
    p.add_argument("--line", metavar="ID", help="product line this task belongs to, a short id such as shop "
                   "(left out on a re-add, the task keeps its line; '' clears it)")
    p.add_argument("--kind", metavar="KIND", help="what kind of ask this is: " + ", ".join(st.KINDS) + " (same rule as --line)")
    p.add_argument("--tried", metavar="TEXT",
                   help="what you tried yourself before handing this over, and why it did not work (one or two sentences); "
                        "required for a new " + ", ".join(st.TRY_FIRST_KINDS) + " task for the human (shown to them)")
    p.add_argument("--call-window", metavar="WINDOW", action="append",
                   help="when this task may show in To do, in the board's time zone (setting timezone): 08:00-08:30 (every day) or 2026-12-17 14:00-14:30 "
                        "(that day only); repeat for more. Outside them the board lists it under Waiting with its next time "
                        ". JSON: \"call_windows\". --call-window '' clears them.")
    p.add_argument("--lane", metavar="LANE", help="agent tasks only: which agent run takes it (chores, inbox, builds, "
                   "marketplaces, events-seasonal, repo:<name>, ...). JSON: \"lane\"")
    p.add_argument("--size", metavar="SIZE", help="agent tasks only: " + ", ".join(st.SIZES) + " (default chore). "
                   "A chore put off " + str(st.DEFER_CAP) + " times may not be put off again. JSON: \"size\"")
    p.add_argument("--defer-reason", dest="defer_reason", metavar="TEXT",
                   help="when this add parks an agent task that came due: why it waits (kept on the task and counted)")
    p.add_argument("--json", metavar="FILE|-", help="read the full task (or array of tasks) as JSON")
    p.add_argument("--reopen", action="store_true", help="reopen the task if it is done/cancelled")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("agent", parents=[by], formatter_class=raw,
        help="the agents' own queue: queue, next, claim, release, defer, promote, drop, stats",
        description="Agent tasks (the agent project in settings.json, default 'Agents') as a work queue. Each has a lane (which agent run "
                    "takes it) and a size (chore, build, watch, recurring). `next` claims the most urgent due task in a "
                    "lane so two sessions never start the same one. `defer` parks it with a reason and counts it; a chore "
                    f"put off {st.DEFER_CAP} times may not be put off again: do it, `promote` it, or `drop` it with a reason.",
        epilog="examples:\n  ftask agent queue\n  ftask agent next --lane chores --by sweep/chores\n"
               "  ftask agent defer k3m9xq --until 2026-12-18 --reason 'reply not in yet'\n"
               "  ftask agent promote k3m9xq            # it is a project: lane builds, off the chore list\n"
               "  ftask agent drop k3m9xq --reason 'superseded by the new price plan'\n  ftask agent stats --since 7d\n")
    p.add_argument("action", choices=("queue", "next", "claim", "release", "defer", "promote", "drop", "stats"))
    p.add_argument("ref", nargs="?", metavar="ID|KEY")
    p.add_argument("--lane", help="next: the lane to take from (default general = no lane set); queue: only this lane")
    p.add_argument("--sizes", help="next: sizes to take, comma-separated (default chore,recurring)")
    p.add_argument("--minutes", type=int, default=90, help="next/claim: how long the claim lasts (default 90)")
    p.add_argument("--force", action="store_true", help="claim: take it even while another claim runs; next: take one "
                   "more while you still hold a claim (say why in the task's note)")
    p.add_argument("--until", help="defer: YYYY-MM-DD")
    p.add_argument("--reason", help="defer/drop: why")
    p.add_argument("--size", help="promote: build (default), watch or recurring")
    p.add_argument("--to-lane", dest="lane_to", help="promote: the lane (default builds for a build)")
    p.add_argument("--quiet", action="store_true", help="drop: no notice on the board")
    p.add_argument("--since", default="7d", help="stats: since (default 7d)")
    p.add_argument("--limit", type=int, default=40, help="queue: rows per section (default 40)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_agent)

    p = sub.add_parser("run", formatter_class=raw,
        help="agent runs: start, compact, push, end, list, stats (written by hooks)",
        description="One row per agent session: its kind, the area or queue lane it works, model, start "
                    "and end with a reason, compactions, human pushes received, tokens, and the board tasks it touched "
                    "and closed (from the session id on events). Your agent's session hooks or scheduler write it.\n\n"
                    "kinds: seat = a long-lived session that owns one area (--seat names the area); worker = a run "
                    "started for one job (--lane names its queue lane); responder = a fresh session started to answer "
                    "a message; other = anything else.",
        epilog="examples:\n  ftask run list --since 1d\n  ftask run stats --since 7d\n"
               "  ftask run start --session $ID --kind seat --seat docs --pane %3\n"
               "  ftask run end --session $ID --reason clear --transcript /path/to/session.jsonl\n")
    p.add_argument("action", choices=("start", "compact", "push", "end", "list", "stats"))
    p.add_argument("--session", help="the Claude Code session id")
    p.add_argument("--kind", default="other", choices=st.RUN_KINDS)
    p.add_argument("--seat", help="kind seat: the area this session owns")
    p.add_argument("--lane", help="kind worker: the queue lane it works")
    p.add_argument("--model")
    p.add_argument("--cwd")
    p.add_argument("--pane", help="the terminal pane it runs in (any id your multiplexer uses), for push hooks")
    p.add_argument("--actor", help="the --by name this run uses (default: derived from folder and session)")
    p.add_argument("--source", help="start: startup, resume, clear, fork")
    p.add_argument("--prev", help="start: the session this one replaced (rotation)")
    p.add_argument("--reason", help="end: why (clear, logout, prompt_input_exit, other, rotated, done, timebox, limit)")
    p.add_argument("--transcript", help="end: transcript path, to count tokens")
    p.add_argument("--note")
    p.add_argument("--since", help="list/stats: since (e.g. 1d, 7d)")
    p.add_argument("--open", action="store_true", help="list: only runs still open")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("list", formatter_class=raw, help="list tasks",
        epilog="examples:\n  ftask list\n  ftask list --project Shop --status done\n  ftask list --status all --json\n")
    p.add_argument("--project", help="only this project (case-insensitive)")
    p.add_argument("--line", metavar="ID", help="only this product line")
    p.add_argument("--kind", metavar="KIND", help="only this kind of ask: " + ", ".join(st.KINDS))
    p.add_argument("--status", metavar="S", help="open|waiting|done|cancelled, comma list, 'active' (default: open+waiting) or 'all'")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", formatter_class=raw, help="show one task with steps and history",
        epilog="examples:\n  ftask show k3m9xq\n  ftask show shop/stripe/webhook --json\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("--json", action="store_true")
    p.add_argument("--by", metavar="LABEL", help="which agent reads it, so that a new message counts as read by you (or set FTASK_BY)")
    p.set_defaults(func=cmd_show)

    for name, status, past, hlp in (
        ("done", "done", "done", "mark a task done"),
        ("open", "open", "open", "(re)open a task"),
        ("cancel", "cancelled", "cancelled", "cancel a task"),
    ):
        p = sub.add_parser(name, parents=[by], formatter_class=raw, help=hlp,
                           epilog=f"example:\n  ftask {name} k3m9xq\n")
        p.add_argument("ref", metavar="ID|KEY")
        if name == "done":
            p.add_argument("--evidence", help="what you checked and what it showed (added to the note); required for "
                                              "an agent build")
        p.set_defaults(func=_simple_status(status, past))

    p = sub.add_parser("reply", parents=[by], formatter_class=raw,
        help="answer the human's chat message on a task (shown in the task's thread on the board)",
        description="The human can type a message to you on any open task in the board; it reaches the agent that "
                    "owns the task straight away as an '[ftask] Message from the human ...' prompt. Answer it with "
                    "this command: the reply appears in the same thread and the task shows an unread-reply badge. A "
                    "reply never changes the task's status, note or ticks.",
        epilog="examples:\n  ftask reply acme/shop/resubmit-listing \"Done, the screenshots are 1080px now.\"\n"
               "  echo \"long reply\" | ftask reply k3m9xq -\n\n"
               "The actors 'human' and 'founder' are refused here: a message is only written by the human on the web board.\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("text", nargs="+", metavar="TEXT", help="reply text ('-' reads stdin)")
    p.set_defaults(func=cmd_reply)

    p = sub.add_parser("take", parents=[by], formatter_class=raw,
        help="say you are working on something the human asked for, and on what",
        description="Before you start on an ask: the human sees on the board who is on it and what you are doing, and no other agent starts the "
                    "same work. Refused while another agent is on it and has shown a sign of life in the last 15 minutes. Run it again when the "
                    "step changes, and after an interim reply. `ftask done` or `ftask handled` ends it.",
        epilog="examples:\n  ftask take ask/3f2a --step \"reading the three quotes\"\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("--step", default="", metavar="TEXT", help="what you are doing now, in a few plain words")
    p.set_defaults(func=cmd_take)

    p = sub.add_parser("yours", parents=[by], formatter_class=raw,
        help="change how the human's board looks and opens, and its saved lists (they get a preview and decide)",
        description="Without options: how the board is set now. With --json: propose a change. A card with a preview comes up on the board, and "
                    "nothing changes until the human presses Use it. Each part you give replaces that part:\n"
                    "  look      device, light or dark\n"
                    "  colours   {\"light\": {\"background\": \"#rrggbb\", \"accent\": \"#rrggbb\"}, \"dark\": {...}}\n"
                    "  open_on   todo, waiting, done, ask or the name of a list\n"
                    "  lists     all their lists: [{\"name\", \"show\": \"todo\", \"projects\": [], \"kinds\": [], \"words\", \"max_minutes\"}]",
        epilog="examples:\n  ftask yours\n"
               "  ftask yours --why \"You asked for dark green\" --json '{\"look\": \"dark\", \"colours\": {\"dark\": {\"background\": \"#0a1f14\"}}}'\n"
               "  ftask yours --why \"You asked for the original back\" --original\n")
    p.add_argument("--json", metavar="JSON|-", help="the change, or - to read it from stdin")
    p.add_argument("--why", metavar="TEXT", help="what the human asked for, in one sentence; shown on the card")
    p.add_argument("--original", action="store_true", help="everything back to the original first")
    p.set_defaults(func=cmd_yours)

    p = sub.add_parser("_start-agent", help=argparse.SUPPRESS)  # internal (starter.py): start an agent for an ask nobody took
    p.add_argument("ref")
    p.add_argument("--seq", type=int, required=True)
    p.set_defaults(func=cmd_start_agent)

    p = sub.add_parser("_wake-tmux", help=argparse.SUPPRESS)  # internal (tmux.py): type a line into the pane of an agent that has stopped
    p.add_argument("ref")
    p.add_argument("--seq", type=int, required=True)
    p.set_defaults(func=cmd_wake_tmux)

    p = sub.add_parser("handled", parents=[by], formatter_class=raw,
        help="confirm you acted on the human's close (done/cancelled) or message on a task, and say what you did",
        description="When the human closes a task or messages you on it, act on it and then record what you did with "
                    "this command. Until you do, the task is listed by `ftask unhandled`, re-pushed to you, and after "
                    "that given to a follow-up worker. "
                    "If nothing was needed, say so ('FYI only, nothing to do'). Never changes the task.",
        epilog="examples:\n  ftask handled acme/books/upload \"Uploaded both covers; listing live 14:10.\"\n"
               "  ftask handled k3m9xq \"Cancelled: removed the dated follow-up and the draft.\"\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("text", nargs="+", metavar="TEXT", help="what you did ('-' reads stdin)")
    p.set_defaults(func=cmd_handled)

    p = sub.add_parser("unhandled", formatter_class=raw,
        help="human closes and messages that no agent has confirmed with `ftask handled`",
        epilog="examples:\n  ftask unhandled\n  ftask unhandled --older-than 30m --json\n  ftask unhandled --since 2d\n")
    p.add_argument("--since", help="only human actions after this time (ISO or 2h, 7d)")
    p.add_argument("--older-than", help="only human actions at least this old (30m, 2h)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_unhandled)

    p = sub.add_parser("wait", parents=[by], formatter_class=raw,
        help="two uses: --on TEXT marks a task waiting; otherwise blocks until the human acts",
        description="Without --on: block until the human acts on the task (or any task whose key starts with "
                    "--key-prefix), then print what happened and exit 0. Exit 124 on --timeout. Meant to be run "
                    "with a coding agent's background-command facility so the agent is notified when it exits.\n\n"
                    "--for done   the task is done or cancelled (answers at once if it already is)\n"
                    "--for note   the human wrote a note\n"
                    "--for upload the human uploaded a file\n"
                    "--for answer the human answered a multiple-choice step\n"
                    "--for message the human sent a chat message (always counts, even when notify-on is close)\n"
                    "--for any    any of the above, or the human ticked a step / reopened it (default)\n\n"
                    "Every result prints 'cursor: N'. Pass it back as --since N so nothing is missed between calls "
                    "(with --since, only events after N count). With --on TEXT this command instead marks the task "
                    "as waiting on a third party (the older meaning).",
        epilog="examples:\n  ftask wait acme/x/y --for done          # run in the background; exits when done\n"
               "  ftask wait k3m9xq --for any --timeout 3600 --json\n"
               "  ftask wait --key-prefix acme/ --for any --since 120\n"
               '  ftask wait k3m9xq --on "Apple review (2-3 days)"   # mark the task as waiting on a third party\n'
               "\nexit codes: 0 event happened | 7 they moved the chat to an ask (not a Done) | 124 timeout | 3 task not found | 130 interrupted\n"
               "Human events are those recorded by the web board after the human signs in (stored actor 'founder', which the CLI refuses, as it refuses 'human').\n")
    p.add_argument("ref", nargs="?", metavar="ID|KEY")
    p.add_argument("--on", metavar="TEXT", help="mark the task waiting on this (instead of blocking)")
    p.add_argument("--for", dest="for_kind", choices=("done", "note", "upload", "answer", "message", "any"), default=None)
    p.add_argument("--timeout", type=float, metavar="SECONDS", help="give up after this long (exit 124)")
    p.add_argument("--since", type=int, metavar="CURSOR", help="only events after this cursor (as printed by a previous wait)")
    p.add_argument("--key-prefix", dest="key_prefix", metavar="PREFIX", help="wait on any task whose key starts with this")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser("attach", parents=[by], formatter_class=raw, help="attach a file for the human to download",
        description="Copy a local file into the task's file store. The UI shows a Download link and the full local path "
                    "with a Copy button (for web forms that need the file picked from disk). Attaching the same name "
                    "again replaces the earlier version; identical content is a no-op. Another version under the same name ends "
                    "an approval on the task that was not used yet, and is refused when that task is closed: give a signed or "
                    "sent copy another name.",
        epilog="examples:\n  ftask attach acme/shop/listing ./build/cover.pdf --label 'Cover PDF'\n"
               "  ftask attach k3m9xq ./icon.png --step 2\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("path", metavar="PATH")
    p.add_argument("--step", type=int, metavar="N", help="show it under step N (1-based, as in `ftask show`)")
    p.add_argument("--label", default="", metavar="TEXT", help="short description shown next to the file")
    p.set_defaults(func=cmd_attach)

    p = sub.add_parser("files", formatter_class=raw, help="list files on a task (both directions) with absolute paths",
        description="Lists every file attached to the task: 'agent -> human' (ftask attach) and "
                    "'human -> agent' (uploaded in the UI). The path is absolute: read human uploads from there.",
        epilog="examples:\n  ftask files acme/books/recording\n  ftask files k3m9xq --json\n  ftask files --all\n")
    p.add_argument("ref", nargs="?", metavar="ID|KEY")
    p.add_argument("--all", action="store_true", help="files of every task")
    p.add_argument("--from-human", "--from-founder", dest="from_founder", action="store_true", help="only files the human uploaded")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_files)

    p = sub.add_parser("detach", parents=[by], formatter_class=raw, help="remove an attached file from a task",
                       epilog="example:\n  ftask detach k3m9xq 12      # file ids are listed by `ftask files`\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("file_id", metavar="FILE_ID")
    p.set_defaults(func=cmd_detach)

    p = sub.add_parser("_ask-pick", help=argparse.SUPPRESS)  # internal (push hook): choose the product of an ask that has none
    p.add_argument("ref")
    p.set_defaults(func=cmd_ask_pick)
    p = sub.add_parser("_ask-route", help=argparse.SUPPRESS)  # internal (push hook): record where an ask went
    p.add_argument("ref")
    p.add_argument("how", choices=("pushed", "held", "opening", "opened", "busy", "responder"))
    p.add_argument("--seat", default="")
    p.add_argument("--session", default="")
    p.add_argument("--pane", default="")
    p.add_argument("--upto", type=int, default=None)
    p.set_defaults(func=cmd_ask_route)
    p = sub.add_parser("_delivered", help=argparse.SUPPRESS)  # internal (push hook): where the human's chat messages went
    p.add_argument("ref")
    p.add_argument("how", choices=st.DELIVERED_HOWS)
    p.add_argument("--upto", type=int, default=None)
    p.set_defaults(func=cmd_delivered)
    p = sub.add_parser("_hook-run", help=argparse.SUPPRESS)  # internal: runs hooks for events; spawned by the recording process
    p.add_argument("--seq", required=True)
    p.set_defaults(func=cmd_hook_run)

    p = sub.add_parser("note", parents=[by], formatter_class=raw, help="set the note on a task (replaces the previous note)",
                       epilog='examples:\n  ftask note k3m9xq "Used the other account; link is wrong"\n  echo "long text" | ftask note k3m9xq -\n')
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("text", nargs="+", metavar="TEXT", help="note text ('-' reads stdin; empty string clears)")
    p.set_defaults(func=cmd_note)

    p = sub.add_parser("notes", formatter_class=raw, help="tasks with a human note, or completed recently (for agents to poll)",
        description="Tasks that carry a human note and/or were closed (done/cancelled) recently. "
                    "With --since: notes written after that time and tasks closed after it. "
                    "Without: every task with a note plus tasks closed in the last 7 days.",
        epilog="examples:\n  ftask notes --since 2h\n  ftask notes --since 2026-10-22T09:00:00Z --json\n")
    p.add_argument("--since", metavar="ISO|REL", help="ISO-8601 (UTC if no offset) or relative: 30m, 2h, 7d")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_notes)

    p = sub.add_parser("events", formatter_class=raw, help="append-only history: who changed what, when",
        epilog="examples:\n  ftask events --since 1d\n  ftask events --after 120 --json\n")
    p.add_argument("--since", metavar="ISO|REL")
    p.add_argument("--after", type=int, metavar="SEQ", help="only events with seq greater than this")
    p.add_argument("--limit", type=int)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_events)

    p = sub.add_parser("stats", formatter_class=raw, help="estimated versus measured minutes for tasks the human closed",
        description="For the tasks the human closed (done or cancelled) in the window: per group, the number of tasks, "
                    "the agents' estimate (sum of --minutes), the human's measured time (see docs/REFERENCE.md, Optional files) "
                    "and measured / estimated. Agents' own tasks (see `ftask agent --help`) are left out. --by role needs a lines file.",
        epilog="examples:\n  ftask stats\n  ftask stats --since 30d --by kind\n  ftask stats --since 2026-11-01 --by project --json\n")
    p.add_argument("--since", metavar="ISO|REL", help="closed since this time (ISO-8601, or 7d, 12h; default 7d)")
    p.add_argument("--by", choices=st.STATS_BY, default="line", help="group by (default: line)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("approved", formatter_class=raw,
        help="what the human approved on an approve step: decision, to, subject, sha256, not_before, ready",
        description="For the approve steps of one task (step N, 1-based as `ftask show` numbers them, or all of them): their decision "
                    "(as_written, changed, refused, pending, or stale when the text was changed after they decided), to, subject, the "
                    "SHA-256 of the approved text, not_before and whether the step is ready (approved, not_before absent or passed, "
                    "text intact, not yet marked used). --text-only N prints exactly the approved text (their edit if they changed it) to "
                    "stdout, with no newline added and nothing else, and exits 0; if the step is refused, not decided, stale, "
                    "or not_before has not passed it prints nothing on stdout, says why on stderr and exits 1. It keeps nobody else from sending: "
                    "straight before you send, use `ftask sending`. ftask sends nothing.",
        epilog="examples:\n  ftask approved studio/sam-reply\n  ftask approved studio/sam-reply 2 --json\n"
               "  ftask approved studio/sam-reply 2 --text-only > /tmp/body.txt\n\n"
               "exit codes: 0 ok (--text-only: approved, text printed) | 1 --text-only and the text is not approved for use | 2 usage/validation\n"
               "(not an approve step, --text-only without N) | 3 task not found | 4 ambiguous id\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("step", nargs="?", type=int, metavar="N", help="step number (1-based); omitted: every approve step")
    p.add_argument("--json", action="store_true")
    p.add_argument("--text-only", action="store_true", help="print exactly the approved text of step N (exit 1 if not approved for use)")
    p.set_defaults(func=cmd_approved)

    p = sub.add_parser("ready", formatter_class=raw, help="approved texts across ALL tasks that are ready to use and not yet marked used",
        description="Every approve step of every task (any status) that the human approved, whose not_before is absent or has passed, "
                    "and that no agent has marked used (`ftask used`). Read-only. ftask sends nothing: you send, then mark it used.",
        epilog="examples:\n  ftask ready\n  ftask ready --json\n")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ready)

    p = sub.add_parser("sending", parents=[by], formatter_class=raw, help="take the send of the approved text of step N, so that no other agent sends it too",
        description="Run it straight before you send. The first caller gets the send (exit 0) and a claim code; until `ftask used`, or until the "
                    "claim lapses, everybody else is refused and told who has it, also another agent under your name. Any other exit code: do not send, "
                    "the message says why (another agent has it, it was sent, it is not approved, the board did not answer). --text-only prints exactly "
                    "the approved text to stdout and the rest to stderr. With --claim CODE it "
                    "stays yours for longer, and you are told if the human changed the text meanwhile. Nothing went out: --claim CODE --release. If an agent took the send and never said how it ended, that is "
                    "said on stderr: look whether it went out before you send.",
        epilog="example:\n  ftask sending studio/sam-reply 2 --text-only > body.txt   # exit 0: send it, then:\n"
               "  ftask used studio/sam-reply 2 --claim CODE\n\nexit codes: 0 the send is yours (--release: it is free again) | 1 do not send, stderr says why | 2 usage/validation | 3 task not found\n")
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("step", type=int, metavar="N", help="step number (1-based)")
    p.add_argument("--text-only", action="store_true", help="print exactly the approved text on stdout, once the send is yours")
    p.add_argument("--claim", metavar="CODE", help="the code you got when you took it")
    p.add_argument("--release", action="store_true", help="nothing went out: another agent may send it (needs --claim)")
    p.add_argument("--minutes", type=int, default=st.SEND_MIN, help=f"how long it stays yours if you go quiet (default {st.SEND_MIN}, at most 120)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sending)

    p = sub.add_parser("used", parents=[by], formatter_class=raw, help="record that you used the approved text of step N (so `ready` stops listing it)",
        description="Writes a `used` event (by --by / FTASK_BY, never the human; no hook or push). Refused when the step is not approved "
                    "or its not_before has not passed. Marking it twice is harmless. If the human approves again later (a new decision) "
                    "the step is ready again.",
        epilog='example:\n  ftask used studio/sam-reply 2 --note "sent from the shop inbox at 09:02" --by studio/claude\n')
    p.add_argument("ref", metavar="ID|KEY")
    p.add_argument("step", type=int, metavar="N", help="step number (1-based)")
    p.add_argument("--note", metavar="TEXT", help="what you did (shown in the history)")
    p.add_argument("--claim", metavar="CODE", help="the code of `ftask sending`: refused when the human has approved something else since you took it")
    p.set_defaults(func=cmd_used)

    p = sub.add_parser("budget", formatter_class=raw, help="this week's hours budget against the human's measured time",
        description="Needs a budget file (FTASK_BUDGET, or the path in ~/.config/ftask/budget-file for the real database; "
                    "see docs/REFERENCE.md, Optional files). For the current ISO week (Monday 00:00 to Sunday 24:00, in the board's time zone), per "
                    "bucket and in total: the budget, the human's measured time (from their own events, grouped by the role of the "
                    "task's line), what is left, and the open tasks with the hours they ask for. Without a budget file it says so "
                    "(--json: {\"active\": false}) and exits 0.",
        epilog="examples:\n  ftask budget\n  ftask budget --json\n")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_budget)

    p = sub.add_parser("backfill-lines", formatter_class=raw,
        help="set the line on tasks that have none, from a JSON map (never run automatically)",
        description="Sets `line` only on tasks whose line is empty: a key prefix first (the longest that matches), then the "
                    "exact project. Records one event per changed task with the actor 'backfill'.",
        epilog='map file:\n  {"by_key_prefix": {"acme/shop/": "shop"}, "by_project": {"Shop": "shop"}}\n'
               "examples:\n  ftask backfill-lines --map map.json --dry-run\n  ftask backfill-lines --map map.json\n")
    p.add_argument("--map", required=True, metavar="FILE", help="JSON file ('-' reads stdin)")
    p.add_argument("--dry-run", action="store_true", help="count what would change, change nothing")
    p.set_defaults(func=cmd_backfill_lines)

    p = sub.add_parser("backup", formatter_class=raw, help="write a consistent copy of the database",
                       epilog="examples:\n  ftask backup ~/backups/tasks-2026-10-22.db\n"
                              "  ftask backup --rotate ~/.local/share/ftask/backups --keep 14   # the nightly timer\n")
    p.add_argument("dest", nargs="?", help="destination file (default: next to the db, timestamped)")
    p.add_argument("--rotate", metavar="DIR", help="write tasks-<UTC time>.db in DIR, check it opens cleanly, and keep only "
                                                   "the newest --keep copies there")
    p.add_argument("--keep", type=int, default=14, help="copies kept with --rotate (default 14, at least 1)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("import", formatter_class=raw, help="put the download of an ftask Cloud board on this board",
                       description="FILE is the zip that *Download it all* gives on the account page of an ftask Cloud board. Its tasks, messages, history\n"
                                   "and files are added to this board; what is here already is not changed. The same file twice adds nothing twice.\n"
                                   "It holds the human's answers, so it asks for the passphrase (`ftask passphrase`), in a terminal.",
                       epilog="example:\n  ftask import ~/Downloads/ftask-export.zip\n")
    p.add_argument("file", help="the zip, as it was downloaded")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("passphrase", help="set or change the human's board passphrase (the human, in their own terminal)",
        epilog="The board records your answers, ticks and Done as yours only after you sign in with this passphrase.\n"
               "It asks for the current one when changing. Needs a terminal. Only a hash is stored.\n")
    p.set_defaults(func=lambda store, args: auth.set_passphrase_interactive())

    p = sub.add_parser("path", help="print the database path")
    p.set_defaults(func=cmd_path)

    p = sub.add_parser("serve", formatter_class=raw, help="run the web UI (default http://127.0.0.1:4747)",
        epilog="examples:\n  ftask serve\n  ftask serve --port 4747\n\n"
               "Only this computer can reach it by default (it holds both addresses of localhost). The human signs in (passphrase from `ftask passphrase`) to see tasks and to\n"
               "record answers, ticks, notes, uploads and Done. Reach it from a phone over a private network, never the internet.\n")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=4747)
    p.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                   help="extra Host header name to accept (e.g. behind a reverse proxy); repeatable")
    p.add_argument("--max-upload-gb", type=float, metavar="GB",
                   help="largest file the human can upload in the UI (default 10; env FTASK_MAX_UPLOAD_BYTES)")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("snippet", help="print the CLAUDE.md / AGENTS.md instructions that teach an agent to use ftask",
        epilog="example:\n  ftask snippet --append AGENTS.md\n  ftask snippet --append CLAUDE.md\n  ftask snippet > instructions.md\n")
    p.add_argument("--append", metavar="FILE", help="add them to the end of FILE (made if missing) instead of printing them; works the same in every shell")
    p.set_defaults(func=cmd_snippet, no_store=True)

    p = sub.add_parser("mcp", formatter_class=raw, help="run as an MCP server on stdin/stdout (Codex, Cursor and other MCP clients)",
        epilog="examples (the client starts it; you do not run it by hand):\n  claude mcp add ftask -- ftask mcp\n"
               "  codex mcp add ftask -- ftask mcp\n\n"
               "The tools are the agent's side of the board: add, wait, show, list, news, reply, handled, approved, used,\n"
               "attach, close. Set FTASK_BY in the client's settings to choose the name the board shows.\n")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("service", formatter_class=raw, help="optional: keep `ftask serve` running (systemd user unit / launchd agent / Windows sign-in)",
        description="Install, remove or inspect a background service that runs `ftask serve` at login. "
                    "Linux: a systemd user unit. macOS: a launchd agent. Windows: an entry in your own start-up apps. Not needed to use ftask.",
        epilog="examples:\n  ftask service install --print     # show what would be written, change nothing\n"
               "  ftask service install\n"
               "  ftask service install --allow-host mybox.tailnet-name.ts.net   # phone over Tailscale\n"
               "  ftask service status\n  ftask service uninstall\n")
    p.add_argument("action", choices=["install", "uninstall", "status"])
    p.add_argument("--manager", choices=["systemd", "launchd", "windows"], help="default: the one of this system")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=4747)
    p.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                   help="install: extra Host name the service accepts, passed to `ftask serve --allow-host` (repeatable), "
                        "e.g. the Tailscale name your phone uses")
    p.add_argument("--print", action="store_true", help="install: print what would be written (unit, plist or start-up entry) and change nothing")
    p.add_argument("--no-start", action="store_true", help="install: set it up but do not start the board now")
    p.set_defaults(func=cmd_service, no_store=True)
    p = sub.add_parser("_background", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_background, no_store=True)
    # internal commands stay callable but out of `ftask --help` (argparse would list them as ==SUPPRESS==)
    sub._choices_actions = [a for a in sub._choices_actions if a.help != argparse.SUPPRESS]
    return ap


def _output_closed() -> bool:
    """Whether what is still to be printed cannot be, because nobody reads it any more."""
    try:
        sys.stdout.flush()
        return False
    except (OSError, ValueError):
        return True


def main(argv=None):
    osdep.utf8_streams()
    ap = build_parser()
    args = ap.parse_args(argv)
    if not args.cmd:                               # just `ftask`: somebody having a first look
        ap.print_help()
        return 2
    try:
        store = None if getattr(args, "no_store", False) else st.Store(args.db)
        return args.func(store, args) or 0
    except st.FtaskError as e:
        print(f"{PROG}: error: {e}", file=sys.stderr)
        return e.code
    except (OverflowError, UnicodeError, RecursionError, sqlite3.DataError) as e:
        print(f"{PROG}: error: a value is out of range or not readable text ({type(e).__name__})", file=sys.stderr)
        return 2
    except sqlite3.OperationalError as e:
        print(f"{PROG}: database error: {e}", file=sys.stderr)
        return 5
    except sqlite3.DatabaseError as e:         # e.g. "database disk image is malformed"
        if type(e) is not sqlite3.DatabaseError:        # a broken rule or a wrong call is a fault of ours, not damage
            raise
        print(f"{PROG}: the database is damaged: {e}", file=sys.stderr)
        return 1
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except Exception:
            pass
        return 0
    except OSError as e:
        if osdep.WINDOWS and e.errno == errno.EINVAL and _output_closed():      # what a closed pipe looks like there
            return 0
        raise
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
