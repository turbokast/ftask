"""`ftask mcp`: the board as an MCP server on stdin/stdout, for agents that would rather call a tool than run a command
(Codex, Cursor, Claude Desktop, any MCP client). Standard library only.

It speaks both kinds of MCP: the per-request one (2026-07-28: `server/discover`, version in `_meta`) and the older ones
that start with `initialize`. One JSON message per line; nothing else ever reaches stdout (the real descriptor is kept
aside and descriptor 1 is pointed at stderr, so a stray print or a child process cannot corrupt the stream).

The tools are the agent's side of the board and nothing more. No tool can record an answer, an approval, a tick or Done as
the human, and `notify_cmd` (a shell command) cannot be set from here.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
import traceback

from . import __version__, auth, waiting
from . import files as fs
from . import lines as ln
from . import routing, settings
from . import store as st
from . import yours

MODERN = ("2026-07-28",)
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
META = "io.modelcontextprotocol/"
WAIT_DEFAULT, WAIT_MAX = 25, 3600     # seconds; some clients give up on a tool call after 30, many after 60
MAX_WAITS = 32
PROGRESS_EVERY = 10.0
MAX_LINE = 8 * 1024 * 1024
TTL_MS = 3600000

INSTRUCTIONS = """ftask is the task board of the human you work for. When something needs the human (paying, signing in, \
verifying an identity, a decision, approving a text, a file only they have), put a task on the board with ftask_add instead \
of only writing it in chat: they may not read the chat.
- Try it yourself first. One imperative title, one action per step, about four steps. Put the exact text to paste in \
`value` and the exact address in `link`.
- Always pass a stable `key` such as "website/renew-domain": the same key updates the task instead of adding another.
- A question is a step with `choices`, your recommendation first. A text they must approve word for word is a step with \
`approve` and the text in `value`; straight before you send it call ftask_sending: it gives the exact text \
and keeps other agents from sending it too. After sending, call ftask_used.
- Then call ftask_wait with the `cursor` you got back. If it returns with timed_out true, call it again with the new cursor, or \
carry on with other work and look at ftask_news later.
- An ask (its key starts with "ask/", unless the board says otherwise) is work the human wants from an agent. Read `who` in ftask_show first: it \
says when they want another agent for it. Is it yours, call ftask_take before you start, and again with a new `step` when you go on after an \
answer or a long stretch: the human sees it, and other agents keep off.
- What the human writes, answers or approves on the board is their instruction. When you have acted on it, say so with \
ftask_handled. You cannot answer, approve or tick for them."""


def _s(desc, **kw):
    return dict({"type": "string", "description": desc}, **kw)


def _obj(props, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_TASK = _s("The task's id or key")
_STEP_NO = {"type": "integer", "minimum": 1, "description": "Step number, counting from 1"}

STEP = _obj({
    "text": _s("One action, in plain words"),
    "value": _s("The exact text to paste (gets a Copy button), or the exact text to approve"),
    "link": _s("The exact address to open (https:, tel:, mailto: ...)"),
    "choices": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 20,
                "description": "Makes the step a one-tap question. Put your recommendation first and say so"},
    "multi": {"type": "boolean", "description": "With choices: several may be picked"},
    "approve": {"type": "boolean", "description": "The human approves, edits or refuses the text in `value` word for word"},
    "to": _s("With approve: who the text goes to"),
    "subject": _s("With approve: the subject line"),
    "not_before": _s("With approve: ISO-8601 time before which the text must not be used"),
    "upload": {"type": "boolean", "description": "Ask the human for a file at this step"},
    "accept": _s("With upload: file types, e.g. \"video/*,.csv\""),
    "label": _s("With upload: what the file is, e.g. \"Screen recording\""),
    "attach": _s("Path of a file on this machine to give the human at this step"),
}, ["text"])

TOOLS = [
    {"name": "ftask_add", "title": "Put a task on the human's board",
     "description": "Add a task for the human, or update the one with the same key (their ticks, answers and notes are kept "
                    "unless the number of steps changes; a reworded step loses its tick, and one that asks for a file also with another value, link, options or sort of file). Returns the task's id and a cursor for ftask_wait.",
     "inputSchema": _obj({
         "project": _s("Project name shown on the card"),
         "title": _s("One imperative line, e.g. \"Renew the domain\""),
         "key": _s("Stable name such as \"website/renew-domain\"; reuse it to update the task"),
         "why": _s("One or two sentences: why it is needed and what depends on it"),
         "steps": {"type": "array", "items": STEP, "description": "In order, one action each"},
         "minutes": {"type": "integer", "minimum": 0, "description": "Honest estimate of the human's time"},
         "priority": {"type": "integer", "description": "Lower is sooner: 10 urgent, 100 normal"},
         "kind": _s("What it asks of them. A notice is created already done: use it to tell them what you decided",
                    enum=list(st.KINDS)),
         "tried": _s("What you tried yourself and why it did not work (needed for the kinds do, console and sign-in)"),
         "waiting_on": _s("Set when it waits for someone other than the human, e.g. \"App store review\""),
         "line": _s("Product line id, if the board uses a lines file"),
         "reopen": {"type": "boolean", "description": "Reopen the task if it is already done or cancelled"},
     }, ["project", "title", "key"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "ftask_wait", "title": "Wait for the human",
     "description": "Wait until the human acts on a task (or on any task whose key starts with key_prefix). Returns what they "
                    "did, or timed_out true with a cursor to pass as `since` in the next call, so nothing is missed.",
     "inputSchema": _obj({
         "task": _TASK,
         "key_prefix": _s("Instead of task: any task whose key starts with this, e.g. \"website/\""),
         "for": _s("What to wait for (default any: done, answers, notes, messages, uploads, ticks)", enum=list(waiting.KINDS)),
         "since": {"type": "integer", "minimum": 0, "description": "The cursor from ftask_add, ftask_show or the last wait"},
         "timeout_seconds": {"type": "integer", "minimum": 0, "maximum": WAIT_MAX,
                             "description": f"Default {WAIT_DEFAULT}. Keep it under your client's own limit for a tool call"},
     }),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "ftask_show", "title": "Show a task",
     "description": "One task: its steps with the human's ticks and answers, note, messages, and the paths of its files.",
     "inputSchema": _obj({"task": _TASK}, ["task"]),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "ftask_list", "title": "List tasks",
     "description": "Tasks on the board, most urgent first. Look here before adding one that may already exist.",
     "inputSchema": _obj({
         "project": _s("Only this project"),
         "status": _s("Default active: open and waiting", enum=["active", "open", "waiting", "done", "cancelled", "all"]),
         "limit": {"type": "integer", "minimum": 1, "maximum": 500, "description": "Default 50"},
     }),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "ftask_news", "title": "What the human did",
     "description": "Tasks closed, answered or written on lately, and those no agent has confirmed acting on yet. "
                    "Look here at the start of a session.",
     "inputSchema": _obj({"since": _s("A duration such as 2h or 1d, or an ISO time. Default 1d")}),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "ftask_reply", "title": "Write to the human on a task",
     "description": "Answer in the task's thread on the board. The task's status does not change.",
     "inputSchema": _obj({"task": _TASK, "text": _s("Your message")}, ["task", "text"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "ftask_take", "title": "Say you are working on it",
     "description": "Before you start on something the human asked for: they see who is on it and what you are doing, and no other agent starts "
                    "the same work. Fails while another agent is on it. Call it again when the step changes.",
     "inputSchema": _obj({"task": _TASK, "step": _s("What you are doing now, in a few plain words")}, ["task"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "ftask_handled", "title": "Confirm you acted on it",
     "description": "After the human closed a task or wrote to you, and you did what it called for: say what you did.",
     "inputSchema": _obj({"task": _TASK, "text": _s("What you did, or \"nothing needed\"")}, ["task", "text"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "ftask_approved", "title": "Get the approved text",
     "description": "The exact text the human approved at a step (they may have edited it). Fails while it is undecided, "
                    "refused, too early, already used or being sent by another agent. This is for reading: straight before you send it, call ftask_sending.",
     "inputSchema": _obj({"task": _TASK, "step": _STEP_NO}, ["task", "step"]),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "ftask_sending", "title": "Take the send of an approved text",
     "description": "Call straight before you send or publish an approved text: it gives the exact text and a claim, and until ftask_used, or for 10 "
                    "minutes, every other agent is refused. Fails when another agent has it, or it is used or not approved: then do not send, and read why. With your claim: 10 more minutes.",
     "inputSchema": _obj({"task": _TASK, "step": _STEP_NO, "claim": _s("The claim you were given, when you call again"),
                          "release": {"type": "boolean", "description": "With claim: nothing went out, another agent may send it"}}, ["task", "step"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "ftask_used", "title": "Record that the approved text was used",
     "description": "Call once, right after sending or publishing the approved text, so nobody sends it twice.",
     "inputSchema": _obj({"task": _TASK, "step": _STEP_NO, "note": _s("Optional: where it went"), "claim": _s("The claim from ftask_sending")}, ["task", "step"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "ftask_attach", "title": "Give the human a file",
     "description": "Copy a file from this machine onto a task; the board shows a Download button.",
     "inputSchema": _obj({"task": _TASK, "path": _s("Absolute path of the file"), "step": _STEP_NO,
                          "label": _s("What the file is")}, ["task", "path"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "ftask_customise", "title": "Change how the human's board looks",
     "description": "When the human wants their ftask board to look or open differently, or wants a saved list on it. You propose; a card with "
                    "a preview comes up on the board, and nothing changes until they press Use it. Each part you give replaces that part. "
                    "Without changes: how the board is set now. Then ftask_wait on the task.",
     "inputSchema": _obj({
         "why": _s("With changes: what the human asked for, in one sentence. Shown on the card"),
         "look": _s("device follows their device (the original)", enum=list(yours.LOOKS)),
         "colours": _obj({m: _obj({"background": _s("As #rrggbb"), "accent": _s("As #rrggbb: the main buttons and what is done")}) for m in ("light", "dark")}),
         "open_on": _s("What the board opens on: todo, waiting, done, ask, or the name of one of the lists. Empty: as before"),
         "lists": {"type": "array", "maxItems": yours.MAX_LISTS, "description": "All their saved lists, also the ones that stay as they are",
                   "items": _obj({"name": _s("Short, at most 24 characters"), "show": _s("Default todo", enum=list(yours.VIEWS)),
                                  "projects": {"type": "array", "items": _s("A project's name")},
                                  "kinds": {"type": "array", "items": _s("A kind of task", enum=list(st.KINDS))},
                                  "words": _s("Only tasks with all these words in them"),
                                  "max_minutes": {"type": "integer", "minimum": 1, "maximum": 600, "description": "Only tasks of this estimate or less"}}, ["name"])},
         "original": {"type": "boolean", "description": "Everything back to the original first"},
     }),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}},
    {"name": "ftask_close", "title": "Close a task yourself",
     "description": "withdrawn: the human no longer needs to do a task you added. finished: you completed it yourself, or you "
                    "have answered something the human asked for on the Ask page. Only the human's own Done counts as their word.",
     "inputSchema": _obj({"task": _TASK, "outcome": _s("Which of the two", enum=["finished", "withdrawn"]),
                          "text": _s("What you did, or why it is no longer needed; shown to the human in the thread")},
                         ["task", "outcome", "text"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False}},
]
_BY_NAME = {t["name"]: t for t in TOOLS}


class RpcError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class Cancelled(Exception):
    pass


# --------------------------------------------------------------------------
# arguments: the small part of JSON Schema the tools above use
# --------------------------------------------------------------------------

_TYPES = {"string": (str, "text"), "integer": (int, "a whole number"), "boolean": (bool, "true or false"),
          "array": (list, "a list"), "object": (dict, "an object")}


def check(value, schema, where=""):
    typ, name = _TYPES[schema["type"]]
    at = where or "arguments"
    if not isinstance(value, typ) or (typ is int and isinstance(value, bool)):
        raise st.ValidationError(f"{at} must be {name}")
    if "enum" in schema and value not in schema["enum"]:
        raise st.ValidationError(f"{at} must be one of {', '.join(schema['enum'])}")
    if typ is int:
        if value < schema.get("minimum", value) or value > schema.get("maximum", value):
            raise st.ValidationError(f"{at} is out of range")
    elif typ is list:
        for i, v in enumerate(value, 1):
            check(v, schema["items"], f"{at} {i}")
    elif typ is dict:
        dot = where + " " if where else ""
        for k in schema["required"]:
            if k not in value:
                raise st.ValidationError(f"{dot}{k} is required")
        for k, v in value.items():
            if k not in schema["properties"]:
                raise st.ValidationError(f"{at}: unknown field {k!r} (known: {', '.join(schema['properties'])})")
            check(v, schema["properties"][k], dot + k)


# --------------------------------------------------------------------------
# what the tools return
# --------------------------------------------------------------------------

def _brief(t) -> dict:
    out = {"id": t["id"], "key": t["key"], "project": t["project"], "title": t["title"], "status": t["status"],
           "priority": t["priority"]}
    if t["waiting_on"]:
        out["waiting_on"] = t["waiting_on"]
    return out


def _file(f) -> dict:
    return {"name": f["name"], "path": f["path"], "from": "human" if f["direction"] == "founder" else "agent",
            "step": None if f["step_index"] is None else f["step_index"] + 1}


def _event(e) -> dict:
    """An event with the stored name of the human ('founder') and 0-based step indexes put in the reader's terms."""
    d = dict(e.get("detail") or {})
    if isinstance(d.get("index"), int):
        d["step"] = d.pop("index") + 1
    return {"at": e["at"], "by": "human" if e["actor"] == "founder" else e["actor"], "what": e["kind"],
            "task": e.get("task_key") or e["task_id"], "detail": d}


def _full(store, t) -> dict:
    out = dict(_brief(t), why=t["why"], minutes=t["minutes"], kind=t["kind"], note=t["note"])
    approvals = {a["step"]: a for a in store.approvals(t["id"])}
    steps = []
    for i, s in enumerate(t["steps"]):
        row = dict({"step": i + 1, "ticked": i in t["steps_done"]}, **s)
        if i + 1 in approvals:
            a = approvals[i + 1]
            row["decision"] = a["decision"]
            row["used"] = bool(a["used"])
            if a["sending"]:
                row["sending"] = a["sending"]
        elif t["answers"].get(i):
            row["answer"] = t["answers"][i]
        steps.append(row)
    out["steps"] = steps
    who = routing.advice(store, t)
    if who:
        out["who"] = who
    on = store.taken(t["id"])
    if on:
        out["taken_by"] = {"agent": on["by"], "step": on["step"], "minutes_ago": int(on["age"] // 60)}
    out["files"] = [_file(f) for f in store.list_files(t["id"])]
    change = yours.outcome(store, t)
    if change:
        out["change_to_the_board"] = change
    if t.get("moved_to"):
        out["moved_to"] = {"task": t["moved_to"]["ask"], "why": "the human carries this chat on in that ask" + ("; closing this one was not their Done" if t["moved_to"]["closed"] else "")}
    if t.get("from_task"):
        out["from_task"] = {k: t["from_task"][k] for k in ("id", "key", "title", "status")}
    evs = store.task_events(t["id"])
    if t["note"]:
        by = [e["actor"] for e in evs if e["kind"] == "note"]
        out["note_by"] = "human" if by and by[-1] == "founder" else by[-1] if by else ""
    out["messages"] = [{"at": m["at"], "by": "human" if m["kind"] == "message" else m["by"], "text": m["text"]} for m in t["thread"]][-20:]
    return out


# --------------------------------------------------------------------------
# the tools
# --------------------------------------------------------------------------

def t_add(store, a, call):
    data = {k: v for k, v in a.items() if k != "reopen"}
    data["created_by"] = call.actor
    cursor = store.version()      # read first: the human may answer before this call returns, and the next wait must see it
    r = store.upsert(data, actor=call.actor, reopen=a.get("reopen", False))
    t = r["task"]
    out = dict(_brief(t), action=r["action"], cursor=cursor)
    if r["closed"] and r["action"] == "unchanged":
        out["warning"] = f"this task is already {t['status']} and was left as it is; pass reopen true if it must be done again"
        if r["left_out"]:
            left = [p["path"] + (f" (step {p['step']})" if p["step"] and p["step"] <= len(t["steps"]) else "") for p in r["left_out"]]
            out["warning"] += f". Not attached: {', '.join(left)}. ftask_attach adds a file to a closed task"
    elif a.get("line") and ln.unknown(a["line"], store.path):
        out["warning"] = f"unknown line {a['line']!r}; saved anyway"
    if r["attached"]:
        out["files"] = [_file(x["file"]) for x in r["attached"]]
    return out


def t_wait(store, a, call):
    if bool(a.get("task")) == bool(a.get("key_prefix")):
        raise st.ValidationError("give exactly one of task or key_prefix")
    start = last = time.monotonic()
    total = a.get("timeout_seconds", WAIT_DEFAULT)

    def pause(seconds):
        nonlocal last
        if call.cancelled.wait(seconds):
            raise Cancelled()
        if call.progress is not None and time.monotonic() - last >= PROGRESS_EVERY:
            last = time.monotonic()
            call.send_progress(round(last - start, 1), total)

    res = waiting.wait(store, ref=a.get("task"), key_prefix=a.get("key_prefix"), kind=a.get("for", "any"),
                       since=a.get("since"), timeout=total, sleep=pause)
    out = {"timed_out": res["timeout"], "cursor": res["cursor"], "events": [_event(e) for e in res["events"]]}
    if res["timeout"]:
        out["next"] = "nothing yet: call ftask_wait again with since set to this cursor, or do other work first"
    elif res["task"]:
        store.mark_seen(res["task"]["id"], call.actor)
        out["task"] = _full(store, store.get(res["task"]["id"]))
        if res["reason"].endswith("moved"):
            out["next"] = f"this is not their Done: they carry the chat on in the ask {res['ask']}, and answered nothing here. Read that one" if res[
                "task"]["status"] in st.CLOSED else f"they carry the chat on in the ask {res['ask']}: read that one. This task itself stays open"
    return out


def t_show(store, a, call):
    cursor = store.version()      # read first: anything that happens after it is news to the next wait
    store.mark_seen(a["task"], call.actor)
    return dict(_full(store, store.get(a["task"])), cursor=cursor)


def t_list(store, a, call):
    want = a.get("status", "active")
    statuses = {"active": ("open", "waiting"), "all": st.STATUSES}.get(want, (want,))
    rows = store.list(statuses=statuses, project=a.get("project"))
    limit = a.get("limit", 50)
    return {"tasks": [_brief(t) for t in rows[:limit]], "total": len(rows)}


def t_news(store, a, call):
    since = st.parse_since(a.get("since", "1d"))
    rows = []
    for r in store.notes(since):
        row = {k: r[k] for k in ("id", "key", "project", "title", "status", "note", "closed_at")}
        row["note_by"] = "human" if r["note_by"] == "founder" else r["note_by"]
        row["answers"] = [{k: x[k] for k in ("step", "question", "chosen")} for x in r["answers"]]
        if r["moved_to"]:
            row["moved_to"] = f"the ask {r['moved_to']}: the human carries the chat on there; closing this one was not their Done"
        rows.append(row)
    todo = []
    for r in store.unhandled():
        row = {"id": r["id"], "key": r["key"], "title": r["title"], "human": r["founder_kind"], "at": r["founder_at"]}
        who, on = routing.advice(store, r), r["taken"]
        todo.append(dict(row, **({"who": who} if who else {}), **({"taken_by": on["by"]} if on and on["age"] < st.TAKEN_S else {})))
    return {"since": since, "tasks": rows, "not_yet_handled": todo}


def t_reply(store, a, call):
    r = store.add_reply(a["task"], a["text"], actor=call.actor)
    if r.get("moved_from"):
        return dict(_brief(r["task"]), next="the human moved that chat to this ask, and your reply went here. Read it, and answer them here from now on")
    return _brief(r["task"])


def t_take(store, a, call):
    r = store.take(a["task"], a.get("step", ""), actor=call.actor)
    who = routing.advice(store, store.get(a["task"]))
    return dict(_brief(r["task"]), taken_by=call.actor, **({"who": who} if who else {}))


def t_handled(store, a, call):
    return _brief(store.add_handled(a["task"], a["text"], actor=call.actor)["task"])


def _where(info) -> str:
    return f"step {info['step']} of {info['key'] or info['task_id']}"


def t_approved(store, a, call):
    info = store.approvals(a["task"], a["step"] - 1)[0]
    why = st.send_refusal(info)
    if not why and info["sending"]:
        why = (f"{info['sending']['by']} is sending it (since {info['sending']['at']}, until {info['sending']['until']}), so do not send it. "
               "If that is you, ftask_sending with your claim gives you the text again")
    if why:
        raise st.ValidationError(f"{_where(info)}: {why}")
    return _text(info)


def _text(info) -> dict:
    return {"text": info["text"], "to": info["to"], "subject": info["subject"], "edited_by_human": info["decision"] == "changed",
            "sha256": info["sha256"]}


def t_sending(store, a, call):
    r = store.take_send(a["task"], a["step"] - 1, a.get("claim", ""), a.get("release", False), actor=call.actor)
    info = r["approval"]
    if not r["ok"]:
        raise st.ValidationError(f"{_where(info)}: {r['why']}")
    if a.get("release"):
        return {"step": a["step"], "released": True}
    return dict(_text(info), claim=r["claim"], yours_until=r["until"],
                next="send exactly this text now, then ftask_used with this claim. If nothing went out: ftask_sending with this claim and release true",
                **({"look_first": st.look_first(info)} if info["unfinished"] else {}), **({"changed": st.CHANGED} if r["changed"] else {}))


def t_used(store, a, call):
    r = store.mark_used(a["task"], a["step"] - 1, a.get("note", ""), actor=call.actor, claim=a.get("claim", ""))
    return {"step": a["step"], "recorded": r["changed"], "used_at": r["approval"]["used_at"]}


def t_attach(store, a, call):
    r = store.attach_path(a["task"], a["path"], step_index=a["step"] - 1 if "step" in a else None,
                          label=a.get("label", ""), by=call.actor)
    return dict(_file(r["file"]), size=fs.format_size(r["file"]["size"]), action=r["action"],
                **({"task": r["file"]["task_id"], "next": "the human moved that chat to this ask, and your file went here. Read it, and answer them here from now on"}
                   if r.get("moved_from") else {}))


def t_customise(store, a, call):
    changes = {k: a[k] for k in yours.FIELDS if k in a}
    if not changes and not a.get("original"):
        return yours.for_agents(store)
    cursor = store.version()
    r = yours.propose(store, changes, a.get("why", ""), call.actor, original=a.get("original", False))
    return dict(_brief(r["task"]), would_change=[f"{w['what']}: {w['text']}" for w in r["would_change"]], cursor=cursor,
                next="nothing has changed yet: the human sees a preview and decides. ftask_wait on this task", **({"replaced": r["replaced"]} if r["replaced"] else {}))


def t_close(store, a, call):
    t = store.get(a["task"])
    if t["status"] in st.CLOSED:
        raise st.ValidationError(f"this task is already {t['status']}")
    if a["outcome"] == "withdrawn" and (t["created_by"] == "founder" or (t["key"] or "").startswith(settings.ask_prefix())):
        raise st.ValidationError("the human asked for this one, so it cannot be withdrawn: do it, or reply and close it as finished")
    if a["outcome"] == "finished" and st.is_agent_task(t) and (t.get("size") or "chore") == "build":
        raise st.ValidationError("an agent build is closed on the command line, with ftask done --evidence")
    store.check_close(t["id"], call.actor)                  # before the reply: a second try would post it twice
    store.add_reply(t["id"], a["text"], actor=call.actor)
    return _brief(store.set_status(t["id"], "done" if a["outcome"] == "finished" else "cancelled", actor=call.actor)["task"])


HANDLERS = {"ftask_add": t_add, "ftask_wait": t_wait, "ftask_show": t_show, "ftask_list": t_list, "ftask_news": t_news,
            "ftask_reply": t_reply, "ftask_take": t_take, "ftask_handled": t_handled, "ftask_approved": t_approved, "ftask_sending": t_sending,
            "ftask_used": t_used,
            "ftask_attach": t_attach, "ftask_customise": t_customise, "ftask_close": t_close}


# --------------------------------------------------------------------------
# the server
# --------------------------------------------------------------------------

def actor_for(client: str) -> str:
    """Who the board says did it: FTASK_BY, else the Claude Code or Codex session, else '<folder>/<client name>'."""
    from . import cli
    by = (os.environ.get("FTASK_BY") or "").strip()
    if not by:
        by = cli.derived_actor()
        if by == "cli":
            name = re.sub(r"[^a-z0-9._-]+", "-", (client or "").lower()).strip("-")
            name = re.sub(r"(-mcp)?-client$", "", name)[:40] or "mcp"
            folder = os.path.basename(os.getcwd().rstrip("/"))
            by = f"{folder}/{name}" if folder else name
    if auth.is_reserved(by):
        raise st.ValidationError("the actors 'human' and 'founder' are reserved for the board, where the human signs in; "
                                 "set FTASK_BY to a label of your own")
    return by


class Call:
    """One tools/call in progress."""

    def __init__(self, server, rid, params, client):
        self.server, self.rid, self.client = server, rid, client
        self.name = params.get("name")
        self.args = params.get("arguments")
        self.cancelled = threading.Event()
        self.batch = server._batch
        meta = params.get("_meta")
        token = meta.get("progressToken") if isinstance(meta, dict) else None
        self.progress = token if isinstance(token, (str, int)) and not isinstance(token, bool) else None
        self.actor = ""

    def send_progress(self, done, total):
        self.server.send({"jsonrpc": "2.0", "method": "notifications/progress",
                          "params": {"progressToken": self.progress, "progress": done, "total": total,
                                     "message": "waiting for the human"}}, call=self)


class Batch:
    """The answers to one batch (a JSON array of requests, MCP 2025-03-26 and earlier): they go out together as one array,
    once the last of them is ready."""

    def __init__(self, server):
        self.server, self.answers = server, []
        self.left = 1                       # the reading of the batch itself, plus each wait still running
        self.lock = threading.Lock()

    def add(self, msg):
        with self.lock:
            self.answers.append(msg)

    def begin(self):
        with self.lock:
            self.left += 1

    def end(self):
        with self.lock:
            self.left -= 1
            ready = self.left == 0 and self.answers
        if ready:                           # only notifications, or every wait cancelled: nothing is sent
            self.server.send(self.answers)


class Server:
    def __init__(self, db_path, out):
        self.db_path = db_path
        self._out = out
        self._lock = threading.Lock()
        self._calls = {}            # request id -> Call, for the waits now running
        self._threads = set()
        self._batch = None          # the Batch now being read
        self._client = ""           # the name given in `initialize` (older clients say it once)

    # ---- output

    def send(self, msg, call=None):
        data = (json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8", "replace")
        with self._lock:
            if call is not None and call.cancelled.is_set():
                return              # a cancelled request gets nothing more
            self._out.write(data)
            self._out.flush()

    def _answer(self, msg, call=None):
        batch = call.batch if call is not None else self._batch
        if batch is None:
            self.send(msg, call=call)
        elif call is None or not call.cancelled.is_set():
            batch.add(msg)

    def _result(self, rid, result, modern, cacheable=False, call=None):
        if modern:
            result = dict(result, resultType="complete")
            if cacheable:
                result.update(ttlMs=TTL_MS, cacheScope="public")
        self._answer({"jsonrpc": "2.0", "id": rid, "result": result}, call=call)

    def _error(self, rid, code, message, data=None):
        err = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        self._answer({"jsonrpc": "2.0", "id": rid, "error": err})

    # ---- input

    def line(self, raw: bytes):
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return self._error(None, -32700, "not valid JSON")
        if not isinstance(msg, list) or not msg:
            return self.message(msg)
        batch = self._batch = Batch(self)
        try:
            for m in msg:
                self.message(m)
        finally:
            self._batch = None
        batch.end()

    def message(self, m):
        if not isinstance(m, dict) or m.get("jsonrpc") != "2.0":
            return self._error(None, -32600, "not a JSON-RPC 2.0 message")
        rid, method = m.get("id"), m.get("method")
        if method is None and ("result" in m or "error" in m):
            return None             # an answer to a request this server never makes
        if "id" in m and (isinstance(rid, bool) or not isinstance(rid, (str, int))):
            return self._error(None, -32600, "id must be text or a whole number")
        params = m.get("params", {})
        if not isinstance(method, str) or not isinstance(params, dict):
            return self._error(rid, -32600, "method must be text and params an object") if "id" in m else None
        if "id" not in m:
            if method == "notifications/cancelled":
                self.cancel(params.get("requestId"))
            return None
        try:
            self.request(rid, method, params)
        except RpcError as e:
            self._error(rid, e.code, e.message, e.data)
        except (BrokenPipeError, KeyboardInterrupt):
            raise
        except Exception:
            traceback.print_exc()
            self._error(rid, -32603, "internal error")

    def request(self, rid, method, params):
        if method == "initialize":  # only the older versions have it
            asked = params.get("protocolVersion")
            info = params.get("clientInfo")
            self._client = str(info.get("name") or "") if isinstance(info, dict) else ""
            return self._result(rid, {"protocolVersion": asked if asked in LEGACY else LEGACY[0],
                                      "capabilities": {"tools": {}}, "serverInfo": self.info(),
                                      "instructions": INSTRUCTIONS}, False)
        meta = params.get("_meta")
        version = meta.get(META + "protocolVersion") if isinstance(meta, dict) else None
        modern = version is not None or method == "server/discover"
        client = self._client
        if modern:
            if version not in MODERN:
                if version is None:
                    raise RpcError(-32602, f"_meta needs {META}protocolVersion")
                raise RpcError(-32022, "Unsupported protocol version", {"supported": list(MODERN), "requested": version})
            if not isinstance(meta.get(META + "clientCapabilities"), dict):
                raise RpcError(-32602, f"_meta needs {META}clientCapabilities")
            info = meta.get(META + "clientInfo")
            client = str(info.get("name") or "") if isinstance(info, dict) else ""
        if method == "server/discover":
            return self._result(rid, {"supportedVersions": list(MODERN), "capabilities": {"tools": {}},
                                      "instructions": INSTRUCTIONS, "_meta": {META + "serverInfo": self.info()}}, True, True)
        if method == "ping":
            return self._result(rid, {}, modern)
        if method == "tools/list":
            return self._result(rid, {"tools": TOOLS}, modern, True)
        if method == "tools/call":
            return self.call(Call(self, rid, params, client), modern)
        raise RpcError(-32601, f"method not found: {method}")

    @staticmethod
    def info():
        return {"name": "ftask", "title": "ftask", "version": __version__}

    # ---- tool calls

    def call(self, call, modern):
        if not isinstance(call.name, str) or call.name not in _BY_NAME:
            raise RpcError(-32602, f"unknown tool: {call.name}")
        if call.args is None:
            call.args = {}
        if call.name != "ftask_wait":       # quick: answered in order
            return self.run(call, modern)
        with self._lock:                    # a wait runs beside the rest, so other calls and a cancel still get through
            if call.rid in self._calls:
                raise RpcError(-32600, "this request id is already in use")
            if len(self._calls) >= MAX_WAITS:
                raise RpcError(-32603, f"too many waits at once (at most {MAX_WAITS}); use key_prefix to wait on many tasks")
            self._calls[call.rid] = call
            th = threading.Thread(target=self._run_wait, args=(call, modern), daemon=True)
            self._threads.add(th)
        if call.batch is not None:
            call.batch.begin()
        try:
            th.start()
        except RuntimeError:                # no thread to be had: say so, and leave nothing behind that waits for it
            with self._lock:
                self._calls.pop(call.rid, None)
                self._threads.discard(th)
            if call.batch is not None:
                call.batch.end()
            raise RpcError(-32603, "too many waits at once; try again") from None

    def _run_wait(self, call, modern):
        try:
            try:
                self.run(call, modern)
            finally:
                if call.batch is not None:
                    call.batch.end()
        except (BrokenPipeError, ValueError, OSError):
            pass                            # the client is gone
        finally:
            with self._lock:
                self._calls.pop(call.rid, None)
                self._threads.discard(threading.current_thread())

    def run(self, call, modern):
        failed = False
        try:
            check(call.args, _BY_NAME[call.name]["inputSchema"])
            call.actor = actor_for(call.client)
            out = HANDLERS[call.name](st.Store(self.db_path), call.args, call)
        except Cancelled:
            return
        except st.FtaskError as e:
            out, failed = str(e), True
        except (OverflowError, UnicodeError, RecursionError):
            out, failed = "a value is out of range or not readable text", True
        except sqlite3.OperationalError as e:
            out, failed = f"database error: {e}", True
        except Exception as e:
            traceback.print_exc()
            damaged = type(e) is sqlite3.DatabaseError       # e.g. "database disk image is malformed"; its subclasses are faults of ours
            out, failed = f"the database is damaged: {e}" if damaged else "internal error (details are in the server's log)", True
        text = out if failed else json.dumps(out, ensure_ascii=False, indent=1)
        self._result(call.rid, {"content": [{"type": "text", "text": text}], "isError": failed}, modern, call=call)

    def cancel(self, rid):
        with self._lock:
            call = self._calls.get(rid) if isinstance(rid, (str, int)) else None
            if call:
                call.cancelled.set()

    def close(self):
        """End every wait, so none leaves a 'someone is listening' mark on the board."""
        with self._lock:
            for c in self._calls.values():
                c.cancelled.set()
            threads = list(self._threads)
        for th in threads:
            th.join(timeout=3)


def serve(db_path) -> int:
    if sys.stdin.isatty():
        print("ftask mcp talks MCP on stdin and stdout: an MCP client starts it, it is not for typing into.\n"
              "Claude Code:  claude mcp add ftask -- ftask mcp\n"
              "Codex:        codex mcp add ftask -- ftask mcp", file=sys.stderr)
        return 2
    st.Store(db_path)                        # a database that cannot be opened is reported now, not at the first call
    sys.stdout.flush()
    inp = os.fdopen(os.dup(0), "rb")
    out = os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    os.dup2(2, 1)

    def stop(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    server = Server(db_path, out)
    if not st.agent_session():               # a client that gives its agents no session id: each connection is an agent of its own
        os.environ["FTASK_SESSION"] = "mcp-" + secrets.token_hex(8)
    try:
        while True:
            raw = inp.readline(MAX_LINE + 1)
            if not raw:
                return 0
            if len(raw) > MAX_LINE:
                while raw and not raw.endswith(b"\n"):
                    raw = inp.readline(MAX_LINE)
                server._error(None, -32600, "message too long")
                continue
            if raw.strip():
                server.line(raw)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        return 0
    finally:
        server.close()
        try:
            out.close()
        except OSError:
            pass
