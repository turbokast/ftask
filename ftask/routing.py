"""Who should do an ask: the agent, model and effort the human chose for it, and their defaults per kind of work.

The board never chooses an agent and starts none by itself (starter.py can, when somebody sets it up). It keeps what the
human wants and says it to every agent that reads the ask:

  * the choice on one ask is a `wanted` event on it: {"agent", "model", "effort", "kind", "handover"}, each "" when left open;
  * the defaults are one row in the `prefs` table, written only by the signed-in board (Store.set_pref):
    {"agents": ["Codex", ...], "kinds": [{"kind", "agent", "model", "effort"}, ...], "handover": bool, "open_on": "todo"|"ask"}.

It is a wish, not a lock: an agent reads it and follows it. What stops two agents doing the same work is Store.take.
"""
from __future__ import annotations

import re

from . import store as st

PREF = "routing"
AGENTS = ["Claude Code", "Codex", "Antigravity (AGY)", "Cursor", "Copilot", "OpenCode"]
KINDS = ["Research", "Review", "Building", "Writing"]
EFFORTS = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra high", "max": "Maximum"}
MAX_AGENTS, MAX_KINDS = 12, 10
_NAME = re.compile(r"[^\W_][\w .,:()/+&'-]{0,39}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,59}")       # it may become an argument of a program: never a flag, a space or a quote


def _name(what, v) -> str:
    v = " ".join(str(v or "").split())
    if v and not _NAME.fullmatch(v):
        raise st.ValidationError("%s is a short name: letters, digits, spaces and . , : ( ) / + & ' -, at most 40." % what)
    return v


def _model(v) -> str:
    v = str(v or "").strip()
    if v and not _MODEL.fullmatch(v):
        raise st.ValidationError("A model is written as its maker does, without spaces, for example claude-opus-5-6.")
    return v


def _effort(v) -> str:
    v = str(v or "").strip()
    if v and v not in EFFORTS:
        raise st.ValidationError("The effort must be one of: %s." % ", ".join(EFFORTS))
    return v


def defaults(store) -> dict:
    """The human's defaults; never raises on what an older or newer version stored."""
    d = store.get_pref(PREF)
    d = d if isinstance(d, dict) else {}
    kinds = [{k: str(r.get(k) or "") for k in ("kind", "agent", "model", "effort")}
             for r in d.get("kinds") or [] if isinstance(r, dict) and r.get("kind")]
    return {"agents": [str(a) for a in d["agents"]] if isinstance(d.get("agents"), list) and d["agents"] else list(AGENTS),
            "kinds": kinds[:MAX_KINDS], "handover": d.get("handover") is True, "open_on": "ask" if d.get("open_on") == "ask" else "todo"}


def save(store, agents, kinds, handover=False, open_on="todo") -> dict:
    """Check and store the defaults (the signed-in board only). A row without agent, model or effort is dropped."""
    names, rows = [], []
    for a in agents:
        a = _name("An agent", a)
        if a and a.lower() not in [n.lower() for n in names]:
            names.append(a)
    for r in kinds:
        row = {"kind": _name("A kind of work", r.get("kind")), "agent": _name("An agent", r.get("agent")),
               "model": _model(r.get("model")), "effort": _effort(r.get("effort"))}
        if not (row["agent"] or row["model"] or row["effort"]):
            continue
        if not row["kind"]:
            raise st.ValidationError("Give the kind of work a name, or empty the rest of its row.")
        if row["kind"].lower() in [x["kind"].lower() for x in rows]:
            raise st.ValidationError("%s is there twice." % row["kind"])
        if row["agent"] and row["agent"].lower() not in [n.lower() for n in names]:
            names.append(row["agent"])
        rows.append(row)
    if len(names) > MAX_AGENTS or len(rows) > MAX_KINDS:
        raise st.ValidationError("At most %d agents and %d kinds of work." % (MAX_AGENTS, MAX_KINDS))
    return store.set_pref(PREF, {"agents": names, "kinds": rows, "handover": bool(handover), "open_on": "ask" if open_on == "ask" else "todo"})


def choose(store, who="", model="", effort="") -> dict:
    """What the form on the Ask page says, as a `wanted` detail; {} for Default. `who` is "agent:<name>", "kind:<name>" or "". A model or
    effort typed beside it wins over the one of the kind."""
    d, what, name = defaults(store), *(str(who or "").partition(":")[::2])
    out = {"agent": "", "model": "", "effort": "", "kind": ""}
    if what == "kind":
        row = next((r for r in d["kinds"] if r["kind"] == name), None)
        if not row:
            raise st.ValidationError("That kind of work is not in your defaults any more. Pick another.")
        out.update(row)
    elif what == "agent":
        out["agent"] = _name("An agent", name)
    elif what:
        raise st.ValidationError("Pick who does it from the list.")
    out["model"], out["effort"] = _model(model) or out["model"], _effort(effort) or out["effort"]
    return dict(out, handover=d["handover"]) if any(out.values()) else {}


def short(w) -> str:
    """"Codex, gpt-5, high effort": for a person or an agent; "" when nothing was chosen."""
    w = w or {}
    return ", ".join(x for x in (w.get("agent"), w.get("model"), EFFORTS.get(w.get("effort"), "").lower() + " effort" if w.get("effort") in EFFORTS else "") if x)


def _others(agent, handover) -> str:
    """What an agent that is not the wanted one does."""
    if handover:
        return "when you can start %s yourself, hand it over and put its answer on the ask; otherwise leave it alone." % agent
    return "leave it alone: do not take it, answer it or close it."


def advice(store, task) -> str:
    """What an agent reading this ask must know about who should do it; "" for anything but an ask, or when the human set nothing."""
    if not st.is_ask_key(task.get("key")):
        return ""
    w = task.get("wanted")
    if w:
        how = short({"model": w.get("model"), "effort": w.get("effort")})
        if w.get("agent"):
            return "The human wants %s to do this%s. If you are another agent, %s" % (w["agent"], ", with " + how if how else "", _others(w["agent"], w.get("handover")))
        return "The human wants this done with %s. If you cannot change that yourself, do it as you are and say so in your answer." % how
    d = defaults(store)
    if not d["kinds"]:
        return ""
    return ("The human named no agent. Their defaults by kind of work: %s. Judge which kind this is; if it is none of them, it is yours to do. "
            "If a default names another agent than you: %s" % (
                "; ".join("%s: %s" % (r["kind"], short(r)) for r in d["kinds"]),
                _others("that agent", d["handover"])))
