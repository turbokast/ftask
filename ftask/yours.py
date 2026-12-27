"""Make it yours: how one board looks and opens, and the lists its human saved. Settings are data, never code.

An agent proposes a change (`ftask_customise`, `ftask yours --json -`); the human sees a preview on the board and presses Use it.
Only a signed-in tab can apply, undo or reset (server.py /api/yours), and it applies exactly the proposal it showed.

    {"look": "device" | "light" | "dark",
     "colours": {"light": {"background": "#rrggbb", "accent": "#rrggbb"}, "dark": {...}},
     "open_on": "todo" | "waiting" | "done" | "ask" | the name of a list,
     "lists": [{"name", "show": "todo" | "waiting" | "done", "projects": [...], "kinds": [...], "words", "max_minutes"}, ...]}

A key that is left out means the original. The agent names two colours; the rest is worked out here and checked for contrast, so every
text stays readable. PROTECTED parts of the page (above all the approve step) keep the original colours whatever is set: no change can
hide or dress up what the human approves.

Kept as one row in `prefs`: {"rev", "set", "now": settings, "past": [settings, ...], "ask": the proposal, "last": how the one before it ended}.
`rev` rises with every change of the record, `set` only when `now` does: Undo asks for that one, so a new proposal never stops it.
"""
from __future__ import annotations

import re
import secrets
import unicodedata

from . import frame
from . import store as st

PREF = "yours"
KEY = st.BOARD_KEY
USE, LEAVE = "Use it", "Leave it as it is"
CARD = {"project": "ftask", "title": "Look at a change to your board", "steps": [{"text": "Use this on your board?", "choices": [USE, LEAVE]}]}
VIEWS = {"todo": "To do", "waiting": "Waiting", "done": "Done"}
PAGES = {**VIEWS, "ask": "Ask"}
LOOKS = {"device": "Follows your device", "light": "Always light", "dark": "Always dark"}
FIELDS = ("look", "colours", "open_on", "lists")
MAX_LISTS, MAX_PAST = 6, 10
# names the board uses itself, or that would read as something the human did (letters and digits only, any case)
RESERVED = re.compile(r"todo|waiting|done|ask|all|allprojects|account|preview|search|start|settings|approve.*|.*approved.*|sign(in|out|up).*|makeityours.*")
_ALIKE = {"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE"}        # alphabets with letters that look the same
_NAME = re.compile(r"[^\W_][\w &+'’().,:/-]{0,23}")
_HEX = re.compile(r"#[0-9a-fA-F]{6}")
# parts of the page that always keep the original colours
PROTECTED = ".approve-step, #signin, #yours, .yours-bar, .yours-what"


def _bad(msg):
    raise st.ValidationError(msg)


# ---- colours ---------------------------------------------------------------

def _rgb(h):
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, share) -> str:
    """`a` with `share` (0 to 1) of `b` in it."""
    return "#" + "".join("%02x" % round(x + (y - x) * share) for x, y in zip(_rgb(a), _rgb(b)))


def contrast(a, b) -> float:
    """WCAG 2 contrast ratio."""
    def lum(h):
        return sum(w * (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
                   for w, c in zip((0.2126, 0.7152, 0.0722), (x / 255 for x in _rgb(h))))
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _reads(c, grounds, ratio) -> bool:
    return all(contrast(c, g) >= ratio for g in grounds)


def _toward(c, end, ok):
    """The first colour on the way from `c` to `end` that is ok, or None."""
    return next((x for x in (mix(c, end, i / 50) for i in range(51)) if ok(x)), None)


def _theme() -> dict:
    """{"light": {token: value}, "dark": {...}}: the colour tokens of theme.css (those that differ between light and dark)."""
    css = re.sub(r"/\*.*?\*/", "", frame.THEME_PATH.read_text(encoding="utf-8"), flags=re.S)
    css = re.sub(r"#([0-9a-f])([0-9a-f])([0-9a-f])(?=[;,\s)])", r"#\1\1\2\2\3\3", css)       # #000 is #000000 here
    light, dark = (dict(re.findall(r"(--[\w-]+):\s*([^;]+);", b)) for b in re.findall(r":root\s*\{(.*?)\n\s*\}", css, re.S)[:2])
    return {"light": {k: v for k, v in light.items() if k in dark}, "dark": {**{k: v for k, v in light.items() if k in dark}, **dark}}


THEME = _theme()


def _grounds(mode, bg):
    surface = mix(bg, "#ffffff", .72 if mode == "light" else .07)
    return bg, surface, mix(bg, "#000000", .05 if mode == "light" else .35)


def _soft(t, surface, c, most) -> str:
    """A tint of `c` on `surface`, as strong as `most` or as text on it allows."""
    def ok(x):
        return _reads(t["--ink"], (x,), 7) and _reads(t["--link"], (x,), 4.5) and _reads(t["--hot"], (x,), 4.5)
    return next((x for x in (mix(surface, c, most * i / 20) for i in range(20, 0, -1)) if ok(x)), surface)


def _new(t, surface) -> str:
    """The colour of what is new: a badge has the surface's colour written on it."""
    return _toward(t["--new"], t["--ink"], lambda c: _reads(c, (surface,), 4.5))


def _bg_ok(mode, bg) -> bool:
    t, g = THEME[mode], _grounds(mode, bg)
    return (_reads(t["--ink"], g, 7) and all(_reads(t[k], g, 4.5) for k in ("--hot", "--link", "--ask-text")) and _reads(t["--focus"], g, 3)
            and _reads(t["--link"], (mix(g[1], _new(t, g[1]), .14),), 4.5))         # the "new" tag


def tokens(mode, colours) -> dict:
    """The theme's tokens that change with these colours. Raises ValidationError, naming one that works, when they cannot be read."""
    if not colours:
        return {}
    t = THEME[mode]
    ink, out = t["--ink"], {}
    bg = colours.get("background")
    if bg:
        if not _bg_ok(mode, bg):
            near = _toward(bg, "#ffffff" if mode == "light" else "#000000", lambda c: _bg_ok(mode, c))
            _bad("the background %s is too %s for the %s look: text on it would be hard to read. The nearest that works is %s."
                 % (bg, "dark" if mode == "light" else "light", mode, near))
        paper, surface, sunken = _grounds(mode, bg)
        out.update({"--paper": paper, "--surface": surface, "--sunken": sunken, "--lacquer": surface,
                    "--code-bg": mix(surface, ink, .07) if mode == "light" else sunken,
                    "--rule": mix(surface, ink, .15), "--rule-2": mix(surface, ink, .27)})
        ground = (paper, surface, sunken, out["--code-bg"])
        out["--ink-2"] = _toward(mix(ink, surface, .22), ink, lambda c: _reads(c, ground, 7) or c == ink)
        out["--ink-3"] = _toward(mix(ink, surface, .4), ink, lambda c: _reads(c, ground, 4.6))
        out["--ctl"] = _toward(mix(ink, surface, .5), ink, lambda c: _reads(c, ground, 3.2))
        out["--go-soft"] = _soft(t, surface, ink, .13)
        out["--new"] = _new(t, surface)
    else:
        ground = (t["--paper"], t["--surface"], t["--sunken"])
        surface = t["--surface"]
    accent = colours.get("accent")
    if accent:
        if not _reads(accent, ground, 3):
            near = _toward(accent, ink, lambda c: _reads(c, ground, 3))
            _bad("the accent %s is too close to the background in the %s look: buttons would not stand out. The nearest that works is %s." % (accent, mode, near))
        soft = _soft(t, surface, accent, .14)
        out.update({"--go": accent, "--go-ink": max("#ffffff", "#000000", key=lambda c: contrast(c, accent)), "--go-soft": soft,
                    "--metal": "linear-gradient(%s, %s)" % (accent, accent),
                    "--go-text": _toward(accent, ink, lambda c: _reads(c, (*ground, soft), 4.5))})
    out["--ink-3"] = _toward(out.get("--ink-3", t["--ink-3"]), ink, lambda c: _reads(c, (*ground, out["--go-soft"]), 4.6))
    return out


def css(s) -> str:
    """The style sheet for these settings, '' for the original look. Every value in it is made here: nothing an agent wrote is copied in."""
    colours, look = s.get("colours") or {}, s.get("look", "device")
    if not colours and look == "device":
        return ""
    own = {m: tokens(m, colours.get(m)) for m in ("light", "dark")}

    def rule(sel, t, extra=""):
        return "%s{%s%s}" % (sel, "".join("%s:%s;" % kv for kv in t.items()), extra) if t or extra else ""
    # the protected parts stand on their own ground (box-shadow: no text moves); a dialog has one already
    plate = ".approve-step{background:var(--surface);color:var(--ink);border-radius:var(--r2);box-shadow:0 0 0 10px var(--surface);}"
    if look != "device":
        return (rule(":root", {**THEME[look], **own[look]}, "color-scheme:%s;" % look) + rule(PROTECTED, THEME[look]) + plate)
    return (rule(":root", own["light"]) + rule(PROTECTED, THEME["light"]) + "@media (prefers-color-scheme: dark){"
            + rule(":root", {**({k: THEME["dark"][k] for k in own["light"]}), **own["dark"]}) + rule(PROTECTED, THEME["dark"]) + "}" + plate)


# ---- checking what an agent sends ------------------------------------------

def _name(what, v, limit=60) -> str:
    v = " ".join(v.split()) if isinstance(v, str) else _bad(what + " must be text")
    if len(v) > limit or not v.isprintable():
        _bad("%s is at most %d ordinary characters" % (what, limit))
    return v


def _known(what, d, keys):
    if not isinstance(d, dict):
        _bad(what + " must be an object")
    for k in d:
        if k not in keys:
            _bad("%s: unknown field %r (known: %s)" % (what, k, ", ".join(keys)))


def _colours(v) -> dict:
    _known("colours", v, ("light", "dark"))
    out = {}
    for mode, c in v.items():
        _known("colours " + mode, c, ("background", "accent"))
        for k, x in c.items():
            if not (isinstance(x, str) and _HEX.fullmatch(x)):
                _bad('colours %s %s must be written as #rrggbb, for example "#0f2a1d"' % (mode, k))
        if c:
            out[mode] = {k: c[k].lower() for k in ("background", "accent") if k in c}
            tokens(mode, out[mode])         # refuses what cannot be read
    return out


def _list(v) -> dict:
    _known("a list", v, ("name", "show", "projects", "kinds", "words", "max_minutes"))
    name = v.get("name", "")
    name = _name("the name of a list", unicodedata.normalize("NFKC", name) if isinstance(name, str) else name, 24)
    if not _NAME.fullmatch(name):
        _bad("a list needs a name of at most 24 letters, digits, spaces and & + ' ( ) . , : / -")
    if RESERVED.fullmatch(re.sub(r"[\W_]", "", name.casefold())):
        _bad("a list cannot be called %r: the board uses that name itself" % name)
    if len(_ALIKE & {unicodedata.name(c, "").split(" ")[0] for c in name if c.isalpha()}) > 1:
        _bad("the name %r mixes alphabets whose letters look alike: write it in one" % name)
    show = v.get("show", "todo")
    if show not in VIEWS:
        _bad("%s: show must be todo, waiting or done" % name)
    out = {"name": name, "show": show}
    for k, most in (("projects", 8), ("kinds", len(st.KINDS))):
        x = v.get(k) or []
        if not isinstance(x, list) or len(x) > most:
            _bad("%s: %s must be a list of at most %d" % (name, k, most))
        x = [_name(k, i) for i in x]
        if k == "kinds" and any(i not in st.KINDS for i in x):
            _bad("%s: the kinds are %s" % (name, ", ".join(st.KINDS)))
        if any(x):
            out[k] = list(dict.fromkeys(i for i in x if i))
    if v.get("words"):
        out["words"] = _name("words", v["words"])
    m = v.get("max_minutes")
    if m is not None:
        if isinstance(m, bool) or not isinstance(m, int) or not 1 <= m <= 600:
            _bad("%s: max_minutes is a whole number from 1 to 600" % name)
        out["max_minutes"] = m
    if len(out) == 2:
        _bad("%s: say what belongs in it: projects, kinds, words or max_minutes" % name)
    return out


def settle(now, changes) -> dict:
    """The full settings after `changes` (each key given replaces that part). Raises ValidationError."""
    _known("the change", changes, FIELDS)
    s = dict(now)
    if "look" in changes:
        if changes["look"] not in LOOKS:
            _bad("look must be device, light or dark")
        s["look"] = changes["look"]
    if "colours" in changes:
        s["colours"] = _colours(changes["colours"])
    if "lists" in changes:
        if not isinstance(changes["lists"], list) or len(changes["lists"]) > MAX_LISTS:
            _bad("lists must be a list of at most %d" % MAX_LISTS)
        s["lists"] = [_list(x) for x in changes["lists"]]
        names = [x["name"].casefold() for x in s["lists"]]
        if len(set(names)) < len(names):
            _bad("two lists have the same name")
    if "open_on" in changes:
        s["open_on"] = _name("open_on", changes["open_on"])
        s["open_on"] = {v.casefold(): k for k, v in PAGES.items()}.get(s["open_on"].casefold(), s["open_on"])      # "To do" is todo
    if s.get("open_on") and s["open_on"] not in PAGES:
        hit = next((x["name"] for x in s.get("lists") or [] if x["name"].casefold() == s["open_on"].casefold()), None)
        if not hit:
            _bad("open_on must be todo, waiting, done, ask or the name of one of the lists; %r is none of them" % s["open_on"])
        s["open_on"] = hit
    if s.get("look") == "device":
        del s["look"]
    return {k: s[k] for k in FIELDS if s.get(k)}


# ---- in plain words, written by the board (never by the agent) --------------

def _q(x) -> str:
    """A word an agent chose, in quotes it cannot close."""
    return "“%s”" % re.sub("[“”„‟]", "'", x)


def _list_words(x) -> str:
    parts = [VIEWS[x["show"]]]
    if x.get("projects"):
        parts.append(" or ".join(map(_q, x["projects"])))
    if x.get("kinds"):
        parts.append("kind " + " or ".join(x["kinds"]))
    if x.get("words"):
        parts.append("with the words " + _q(x["words"]))
    if x.get("max_minutes"):
        parts.append("%d minute%s or less" % (x["max_minutes"], "" if x["max_minutes"] == 1 else "s"))
    return ", ".join(parts)


def _page(v) -> str:
    return PAGES.get(v) or "your list " + _q(v)


def words(s, old=None) -> list:
    """[{"what", "text", "swatches"}]: what these settings are, or with `old`, what they would change."""
    o, out = old or {}, []
    every = old is None

    def row(what, text, swatches=()):
        out.append({"what": what, "text": text, "swatches": list(swatches)})
    if s.get("look") != o.get("look"):
        row("Light or dark", LOOKS[s.get("look", "device")])
    for mode in ("light", "dark"):
        new, was = ((x.get("colours") or {}).get(mode) or {} for x in (s, o))
        if new != was:
            what = "Colours in the %s look" % mode
            row(what, ", ".join("%s %s" % (k, v) for k, v in new.items()) or "The original ones", new.values())
    if s.get("open_on") != o.get("open_on"):
        row("Opens on", _page(s["open_on"])[0].upper() + _page(s["open_on"])[1:] if s.get("open_on") else "The page it opened on before")
    was = {x["name"]: x for x in o.get("lists") or []}
    for x in s.get("lists") or []:
        if was.get(x["name"]) != x:
            row("List" if every else "Changed list" if x["name"] in was else "New list", "%s: %s" % (_q(x["name"]), _list_words(x)))
    gone = [n for n in was if n not in [x["name"] for x in s.get("lists") or []]]
    if gone:
        row("Removed", ", ".join(map(_q, gone)))
    names = [x["name"] for x in s.get("lists") or []]
    if not every and [n for n in names if n in was] != [n for n in was if n in names]:
        row("Your lists", "In another order: " + ", ".join(_q(x["name"]) for x in s["lists"]))
    return out


# ---- the board's record -----------------------------------------------------

def _read(v) -> dict:
    """The stored record; what an older or newer version wrote, or somebody by hand, never breaks the board."""
    v = v if isinstance(v, dict) else {}

    def good(s):
        for keys in (FIELDS, ("look", "open_on", "lists")):       # colours a newer theme cannot show do not take the lists with them
            try:
                return settle({}, {k: x for k, x in s.items() if k in keys})
            except (st.FtaskError, AttributeError, TypeError):
                pass
        return {}
    ask = v.get("ask")
    if not (isinstance(ask, dict) and ask.get("id") and ask.get("task") and good(ask.get("settings")) == ask.get("settings")):
        ask = None
    return {**{k: v[k] if isinstance(v.get(k), int) else 0 for k in ("rev", "set")}, "now": good(v.get("now")),
            "past": [good(x) for x in v.get("past") or []] if isinstance(v.get("past"), list) else [],
            "ask": ask,
            "last": v.get("last") if isinstance(v.get("last"), dict) else None}


def _edit(store, change) -> dict:
    """Read, change and store the record in one transaction; `change` gets it and may raise."""
    def step(v):
        r = _read(v)
        was = r["now"]
        change(r)
        r["rev"] += 1
        r["set"] += r["now"] != was
        return r
    return store.edit_pref(PREF, step)


def _waits(t) -> bool:
    """Open, and still the question the board wrote: the page shows the change in place of the card's steps, so nothing else may be in them."""
    return (t["status"] not in st.CLOSED and (t["project"], t["title"]) == (CARD["project"], CARD["title"])
            and [(x["text"], x.get("choices"), bool(x.get("approve"))) for x in t["steps"]] == [(x["text"], x["choices"], False) for x in CARD["steps"]])


def record(store) -> dict:
    """The record, without a proposal whose card is closed, gone or no longer what the board wrote."""
    r = _read(store.get_pref(PREF))
    if r["ask"]:
        try:
            if not _waits(store.get(r["ask"]["task"])):
                r["ask"] = None
        except st.NotFound:
            r["ask"] = None
    return r


def rev(store) -> int:
    v = store.get_pref(PREF)
    return v["rev"] if isinstance(v, dict) and isinstance(v.get("rev"), int) else 0


def _shown(s) -> dict:
    return {"css": css(s), "open_on": s.get("open_on", ""), "lists": s.get("lists", [])}


def page(store, stream=False) -> dict:
    """What the signed-in page needs. On air: the colours only."""
    r = record(store)
    if stream:
        return {"rev": r["rev"], "set": r["set"], **_shown({k: v for k, v in r["now"].items() if k in ("look", "colours")}), "ask": None, "words": [], "undo": False, "changed": False, "last": None}
    a = r["ask"]
    return {"rev": r["rev"], "set": r["set"], "last": r["last"], **_shown(r["now"]), "words": words(r["now"]), "undo": bool(r["past"]), "changed": bool(r["now"]),
            "ask": a and {"id": a["id"], "task": a["task"], **_shown(a["settings"]), "words": words(a["settings"], r["now"])}}


def propose(store, changes, why, actor, original=False) -> dict:
    """An agent's proposal: a card on the board. An earlier one that is still open is withdrawn. `original`: from the original look, not from now."""
    if not changes and not original:
        _bad("say what to change: %s" % ", ".join(FIELDS))
    if not (isinstance(why, str) and why.strip()):
        _bad("why is required: what the human asked for, in one sentence")
    r = record(store)
    s = settle({} if original else r["now"], changes)
    if s == r["now"]:
        _bad("the board is like that already")
    before = r["ask"] and store.get(r["ask"]["task"])
    if before and before["status"] not in st.CLOSED:
        store.check_close(before["id"], actor)              # before anything is written: the new proposal withdraws that one
    pid = secrets.token_hex(8)
    t = store.upsert({**CARD, "key": KEY + pid, "why": why, "kind": "decide", "minutes": 1, "priority": 20, "created_by": actor}, actor=actor, board=True)["task"]
    old = []

    def change(rec):
        old.append(rec["ask"])
        rec["ask"] = {"id": pid, "task": t["id"], "settings": s}
    _edit(store, change)
    replaced = old[0] and store.get(old[0]["task"])
    if replaced and replaced["status"] not in st.CLOSED:
        store.add_reply(replaced["id"], "A newer proposal takes the place of this one.", actor=actor)
        store.set_status(replaced["id"], "cancelled", actor=actor)
    return {"task": t, "would_change": words(s, r["now"]), "replaced": replaced["id"] if replaced and replaced["status"] not in st.CLOSED else ""}


def act(store, do, pid="", seen_set=None, actor="founder") -> dict:
    """The human's own press, from a signed-in tab only: use | leave (the proposal `pid`) | undo | original.
    `seen_set`: the settings that were on the screen. What a proposal would change is told against those."""
    if actor != "founder":
        _bad("only the human changes the board, on the board")
    done = {}

    def change(r):
        if do in ("use", "leave"):
            a = r["ask"]
            if not a or a["id"] != pid or not _waits(store.get(a["task"])):
                raise st.StepChanged("Your agent changed or withdrew this proposal. Look at it again, then decide.")
            if do == "use" and seen_set is not None and seen_set != r["set"]:      # None: a page opened before an update
                raise st.StepChanged("Your board changed in another tab meanwhile. Look again, then decide.")
            if do == "use" and a["settings"] != r["now"]:      # else Undo would have a step that changes nothing
                r["past"], r["now"] = [*r["past"], r["now"]][-MAX_PAST:], a["settings"]
            r["ask"], r["last"] = None, {"task": a["task"], "used": do == "use"}
            done["task"] = a["task"]
        elif do in ("undo", "original"):
            if seen_set != r["set"]:
                raise st.StepChanged("Your board changed in another tab meanwhile. Look again, then decide.")
            if do == "undo":
                if not r["past"]:
                    _bad("there is nothing to undo")
                r["now"] = r["past"].pop()
            elif r["now"]:
                r["past"], r["now"] = [*r["past"], r["now"]][-MAX_PAST:], {}
        else:
            _bad("do must be use, leave, undo or original")
    _edit(store, change)
    if done:
        store.set_answer(done["task"], 0, [USE if do == "use" else LEAVE], actor=actor)
        store.set_status(done["task"], "done", actor=actor)
    return page(store)


def set_open_on(store, where) -> None:
    """The human chose the first page in Your defaults: that takes the place of the one set here."""
    if record(store)["now"].get("open_on"):
        def change(r):
            r["past"] = [*r["past"], r["now"]][-MAX_PAST:]
            r["now"] = {k: v for k, v in r["now"].items() if k != "open_on"}
        _edit(store, change)


def for_agents(store) -> dict:
    """What an agent may know before it proposes: the settings now, and a proposal that still waits."""
    r = record(store)
    out = {"now": r["now"] or "the original", "can_change": list(FIELDS)}
    if r["ask"]:
        out["waiting_for_the_human"] = {"task": r["ask"]["task"], "proposed": r["ask"]["settings"]}
    return out


def outcome(store, t) -> str:
    """For an agent that reads the card: what became of the proposal; '' for any other task."""
    if not (t.get("key") or "").startswith(KEY):
        return ""
    r = record(store)
    if r["ask"] and r["ask"]["task"] == t["id"]:
        return "waiting for the human"
    if r["last"] and r["last"]["task"] == t["id"]:
        return "in use" if r["last"]["used"] else "not used: the human left the board as it was"
    return "used earlier" if t["answers"].get(0) == [USE] else "not used"
