"""`ftask wait`: block until the human acts on a task, so an agent can be woken by a background command.

Cursor semantics: the cursor is an events.seq. Every result prints the cursor to pass as `--since` next time, so
nothing is missed between calls. Polling is one indexed `MAX(seq)` read on a long-lived connection with
exponential backoff (0.1 s .. 1 s): negligible CPU, wake-up latency at most about a second.
"""
from __future__ import annotations

import json
import signal
import time

from . import hooks
from . import store as st

KINDS = ("done", "note", "upload", "answer", "message", "any")
EXIT_TIMEOUT = 124
EXIT_MOVED = 7                  # closed because its chat moved to an ask (Store.move_chat): not their Done
CLOSED_KINDS = ("done", "cancelled")


def matches(ev, kind, close_only=False) -> bool:
    k = ev["kind"]
    msg = k == "message" and ev["actor"] == hooks.FOUNDER
    if k == "moved":                # their next message comes in the ask, never here. One that closed the task has a `done` event of its own for the others
        return kind == "message" or (kind == "any" and not ev["detail"].get("closed"))
    if kind == "message":
        return msg
    if kind == "any" and msg:
        return True  # a chat message always counts, even under notify-on = close
    if kind == "done" or close_only:
        return k in CLOSED_KINDS
    if kind == "note":
        return k == "note" and ev["actor"] == hooks.FOUNDER
    if kind == "upload":
        return k == "upload"
    if kind == "answer":
        return k == "answer" and ev["actor"] == hooks.FOUNDER
    return k in CLOSED_KINDS or hooks.is_founder_event(ev)


def moved_to(ev):
    """The ask, when this event says that the chat of the task moved to one."""
    return ev["detail"].get("ask" if ev["kind"] == "moved" else "moved_to")


def wait(store: st.Store, *, ref=None, key_prefix=None, kind="any", since=None, timeout=None, sleep=time.sleep):
    """Return {"timeout": bool, "cursor": int, "events": [...], "task": dict|None, "reason": str, "ask": id or None}. The reason `moved` (or
    `already-moved`): the board closed the task because they carry its chat on in the ask `ask`; they answered and approved nothing by
    that. When one of the events is a close of their own or an agent's, the reason is `event`; each event says for itself what it was. A task of the agents' own stays open when its chat moves."""
    if kind not in KINDS:
        raise st.ValidationError(f"--for must be one of {', '.join(KINDS)}")
    if bool(ref) == bool(key_prefix):
        raise st.ValidationError("give exactly one of ID|KEY or --key-prefix")
    conn = st.connect(store.path)
    wid = None
    old = {}
    try:
        def on_term(signum, frame):
            raise KeyboardInterrupt
        for sig in [getattr(signal, n) for n in ("SIGTERM", "SIGHUP", "SIGBREAK") if hasattr(signal, n)]:
            try:
                old[sig] = signal.signal(sig, on_term)
            except ValueError:  # not the main thread (tests): leave the default handlers
                break
        # the cursor first, then the task: what happens in between is in the task or after the cursor (or both), never missed
        cur_max = conn.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        task = store.get(ref) if ref else None
        task_id = task["id"] if task else None
        cursor = cur_max if since is None else int(since)
        # State-based answers: a task that is already finished satisfies `--for done` at once; `--for any`
        # does too unless the caller passed a cursor (then only events after the cursor count).
        close_only = hooks.notify_mode(store.path) == "close"
        if task is not None and task["status"] in st.CLOSED and (
                kind == "done" or (since is None and (kind == "any" or close_only))):
            last = conn.execute("SELECT detail FROM events WHERE task_id=? AND kind IN ('done','cancelled') ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
            to = json.loads(last["detail"] or "{}").get("moved_to") if last else None
            return {"timeout": False, "cursor": max(cursor, cur_max), "events": [], "task": task,
                    "reason": "already-" + ("moved" if to else task["status"]), "ask": to}
        if task is not None and kind == "message" and task["moved_to"] and (since is None or not conn.execute(
                "SELECT 1 FROM events WHERE task_id=? AND seq>? AND kind IN ('message','moved')", (task_id, cursor)).fetchone()):
            return {"timeout": False, "cursor": max(cursor, cur_max), "events": [], "task": task, "reason": "already-moved", "ask": task["moved_to"]["ask"]}
        wid = store.register_waiter(task_id, key_prefix, kind)
        deadline = None if timeout is None else time.monotonic() + timeout
        delay = 0.1
        while True:
            cur_max = conn.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
            if cur_max > cursor:
                delay = 0.1
                batch = st.Store._events_after(conn, cursor, task_id=task_id, key_prefix=key_prefix, limit=1000)
                # advance past everything examined (also events of other tasks)
                top = batch[-1]["seq"] if batch else 0
                scanned_to = top if len(batch) >= 1000 else max(cur_max, top)
                hits = [e for e in batch if matches(e, kind, close_only)]
                live = []
                if kind == "message":       # a move counts while it holds; and a message they wrote where they still are is the news, not a move beside it
                    hits = [e for e in hits if e["kind"] != "moved" or (store.get(e["task_id"])["moved_to"] or {}).get("ask") == moved_to(e)]
                    live = [e for e in hits if e["kind"] == "message" and not any(
                        m["kind"] == "moved" and m["task_id"] == e["task_id"] and m["seq"] > e["seq"] for m in hits)]
                if live:
                    return {"timeout": False, "cursor": scanned_to, "events": hits, "task": store.get(live[0]["task_id"]), "reason": "event", "ask": None}
                if hits:
                    closes = [e for e in hits if e["kind"] in (*CLOSED_KINDS, "moved")]
                    moved = closes and all(moved_to(e) for e in closes)
                    said = closes[-1] if moved else hits[0]
                    return {"timeout": False, "cursor": scanned_to, "events": hits, "task": store.get(said["task_id"]),
                            "reason": "moved" if moved else "event", "ask": moved_to(said) if moved else None}
                cursor = scanned_to
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    return {"timeout": True, "cursor": cursor, "events": [], "task": task, "reason": "timeout", "ask": None}
                sleep(min(delay, left))
            else:
                sleep(delay)
            delay = min(delay * 1.5, 1.0)
    finally:
        for sig, h in old.items():
            signal.signal(sig, h)
        if wid is not None:
            store.unregister_waiter(wid)
        conn.close()
