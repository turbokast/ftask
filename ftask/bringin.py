"""`ftask import FILE`: what *Download it all* on a hosted ftask board gives (a zip with tasks.json and the files), put on this board.

It adds, and changes nothing that is here: a task that was imported before is passed over, so the same file can be given twice. All of it comes
in one write, or nothing does. Ids, times, the history and the chat stay as they were; the numbers of events and files are given anew,
because this board has its own, and whatever names one is changed with it.

The file may come from anywhere, so nothing in it is believed: every field is checked as if an agent had sent it, a task's command
(notify_cmd) never comes in, no name in it chooses where a file goes, and it is all read once in a board of its own before it touches this one.
It holds the human's answers and approvals, so only the human brings it in: with the passphrase, in a terminal."""
from __future__ import annotations

import bisect
import contextlib
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

from . import auth
from . import files as fs
from . import osdep
from . import store as st

MAX_JSON = 256 * 1024 ** 2         # unpacked: a board of 8,000 tasks with 80,000 events has less than half of it
MAX_MARKS = 20_000_000             # of [ { and , in it, those in people's texts too: each can take a hundred bytes of memory once read, however small the zip is
MAX_MEMORY = 4 * 1024 ** 3         # for the whole import, where the system can hold a program to it (Linux): what the limits here do not foresee ends there
MAX_CHAT = 50_000_000              # looks at a message to show every chat once, about five seconds of work: each reply and each sign of reading looks at all before it
MAX_ONE = 2 * 1024 ** 2            # characters of one event or one answer, which the board reads again each time: the longest text with room to spare
SEQS = ("upto", "seq", "take", "start", "end")          # in an event's detail or an approval: the number of another event
NEEDS = {"moved": {"ask": str}, "carried": {"task": str, "start": int, "end": int, "upto": int}, "starting": {"upto": int, "agent": str}}      # what the board reads without looking (store.py)
IF_ANY = {**dict.fromkeys(SEQS, int), "text": str, "once": str, "how": str, "file_id": int, "sends_moved": dict, "note": str, "previous": str}
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?(Z|[+-]\d\d:\d\d)")
TOO_BIG = "this download is too big for ftask import"
NO_ROOM = f"this download needs more memory than is free here, or than an import may take ({MAX_MEMORY // 1024 ** 3} GB): nothing was imported"
NOT_OURS = "this is not a download of an ftask board: it should be the zip that *Download it all* gives, as it came"


def _bad(what):
    raise st.ValidationError(f"{NOT_OURS} ({what})")


def _text(v, name, limit=st.LIMITS["step_value"]) -> str:
    if v is None:
        return ""
    if not isinstance(v, str) or len(v) > limit:
        _bad(name)
    return v


def _int(v, name, least=0, most=2 ** 53) -> int:
    if type(v) is not int or not least <= v <= most:
        _bad(name)
    return v


def _time(v, name, empty=False):
    if v in (None, "") and empty:
        return None
    if not isinstance(v, str) or not TIME.fullmatch(v) or st._parse_at(v) is None:
        _bad(name)
    return v


def _list(v, name) -> list:
    if not isinstance(v, list):
        _bad(name)
    return v


def _one(v, name):
    if len(json.dumps(v, ensure_ascii=False)) > MAX_ONE:
        _bad(f"{name} is too big")
    return v


def _kept(how, v, other=None):
    """A field of a task as the board itself would take it, or `other` when it would not: a word too many in one never keeps the rest out."""
    try:
        return how(v)
    except st.ValidationError:
        return other


def _steps(t) -> list:
    """The steps, without whom they are for: this board has one human."""
    out = []
    for s in _list(t.get("steps"), "steps")[:st.LIMITS["steps"]]:
        if not isinstance(s, dict):
            _bad("a step")
        s = {k: v for k, v in s.items() if k not in ("for", "see", "login", "secret", "attach")}
        try:
            out += st.normalize_steps([s])
        except st.ValidationError:          # a rule that came after this step: what it says is still worth having
            plain = {k: _text(s.get(k), "a step") for k in ("text", "value")}
            out.append({"text": plain["text"] or "(no text)", **({"value": plain["value"]} if plain["value"] else {})})
    return out


def _answers(t, steps) -> dict:
    out = {}
    for k, a in (t.get("answers") or {}).items():
        said = [a, a["earlier"]] if isinstance(a, dict) and isinstance(a.get("earlier"), dict) else [a]          # `words`: their own version of a text, which the board shows again
        sound = (a.get("decision") in (*st.DECISIONS, "stale") and isinstance(a.get("earlier"), (dict, type(None))) and
                 all(isinstance(x.get(k), (str, type(None))) for x in said for k in ("text", "words")) if isinstance(a, dict) else
                 isinstance(a, list) and all(isinstance(x, str) for x in a))
        if not re.fullmatch("[0-9]{1,4}", k) or int(k) >= len(steps) or not sound:
            _bad("an answer")
        out[int(k)] = _one(a, "an answer")
    return out


def _shared(t) -> str:
    """What several people gave at a step for everyone, as lines for the note: a board for one human keeps one answer a step."""
    out = []
    for i, a in sorted((t.get("asked") or {}).items()):
        for g in a.get("answers") or [] if isinstance(a, dict) else []:
            who = g.get("person") if isinstance(g, dict) else None
            if not isinstance(who, dict):
                continue
            said = ", ".join(x[:st.LIMITS["other"]] for x in g.get("chosen") or [] if isinstance(x, str)) or g.get("decision") or ("gave a file" if g.get("files") else "done")
            out.append(f"Step {int(i) + 1}, {str(who.get('name'))[:200]}: {said}" if str(i).isdigit() else "")
    return "\n".join(x for x in out if x)


class _Numbers:
    """Old number -> the one it has here. One that is not in the download (a task that was deleted) becomes that of the one before it."""

    def __init__(self):
        self.seqs, self.files, self.order = {}, {}, []

    def seq(self, n):
        if n in self.seqs:
            return self.seqs[n]
        before = bisect.bisect_left(self.order, n)
        return self.seqs[self.order[before - 1]] if before else 0

    def within(self, o):
        """Every number of an event or a file in what an event says, or an approval."""
        if isinstance(o, list):
            return [self.within(x) for x in o]
        if not isinstance(o, dict):
            return o
        out = {}
        for k, v in o.items():
            if k in SEQS and type(v) is int:
                out[k] = self.seq(v)
            elif k == "file_id" and type(v) is int:
                out[k] = self.files.get(v, 0)
            elif k == "files_moved" and isinstance(v, dict):
                out[k] = {str(self.files[int(f)]): to for f, to in v.items() if f.isdigit() and int(f) in self.files}
            elif k != "path":
                out[k] = self.within(v)
        return out


def _clean(o):
    """Without the characters that no text on a board has: they could write over what a terminal shows. Lists and objects are changed where they
    are, so a big download is not in memory twice."""
    if isinstance(o, str):
        piece = 1 << 16                 # what is between two such characters is a piece in memory of its own, so not all at once
        return "".join([st._SURROGATE.sub("", st._CTRL.sub("", o[i:i + piece])) for i in range(0, len(o), piece)])
    if isinstance(o, list):
        for i, x in enumerate(o):
            o[i] = _clean(x)
    elif isinstance(o, dict):
        for k in list(o):
            v = _clean(o.pop(k))
            o[_clean(k)] = v
    return o


def _no_number(x):
    raise ValueError(x)


def _open(z, info):
    """The zip's own two ways only: the others unpack a small piece to any size at once."""
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        _bad(f"{info.filename} is packed in a way ftask does not use")
    return z.open(info)


def _json(z, info):
    """Read piece by piece, because the size that a zip gives can be untrue, and counted before it is parsed."""
    raw, big = bytearray(), st.ValidationError(f"{TOO_BIG}: {info.filename} in it may be {fs.format_size(MAX_JSON)} unpacked, with {MAX_MARKS:,} brackets and commas. "
                                               "Nothing was imported")
    if info.file_size > MAX_JSON:
        raise big
    with _open(z, info) as f:
        for b in iter(lambda: f.read(fs.CHUNK), b""):
            raw += b
            if len(raw) > MAX_JSON:
                raise big
    if sum(raw.count(m) for m in (b"[", b"{", b",")) > MAX_MARKS:
        raise big
    try:
        text = raw.decode("utf-8")
        del raw
        return json.loads(text, parse_constant=_no_number)
    except (ValueError, RecursionError):
        _bad(f"{info.filename} cannot be read")


def _read(z) -> list:
    try:
        info = z.getinfo("tasks.json")
    except KeyError:
        _bad("no tasks.json in it")
    tasks = _clean(_json(z, info))
    seen = set()
    for t in _list(tasks, "tasks.json"):
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not re.fullmatch(r"[A-Za-z0-9]{1,32}", t["id"]) or t["id"] in seen:
            _bad("a task")
        seen.add(t["id"])
        for k in ("events", "files"):
            if not all(isinstance(x, dict) for x in _list(t.get(k), k)):
                _bad(k)
    return tasks


def _row(t) -> dict:
    """The task's row, checked."""
    L, steps = st.LIMITS, _steps(t)
    if t.get("status") not in st.STATUSES:
        _bad("status")
    note, shared = _text(t.get("note"), "note"), _shared(t)
    if shared:
        note = _text((note + "\n\n" if note else "") + "On the board this came from:\n" + shared, "what was answered", MAX_ONE)
    return {"id": t["id"], "key": _text(t.get("key"), "key", L["key"]) or None, "project": _text(t.get("project"), "project", L["project"]) or "Imported",
            "title": _text(t.get("title"), "title", L["title"]) or "(no title)", "why": _text(t.get("why"), "why", L["why"]),
            "minutes": None if t.get("minutes") is None else _int(t["minutes"], "minutes"), "priority": _int(t.get("priority", st.DEFAULT_PRIORITY), "priority", -2 ** 53),
            "status": t["status"], "waiting_on": _text(t.get("waiting_on"), "waiting_on", L["waiting_on"]), "steps": steps,
            "steps_done": sorted({_int(i, "steps_done") for i in _list(t.get("steps_done"), "steps_done")} & set(range(len(steps)))), "answers": _answers(t, steps),
            "note": note, "note_at": _time(t.get("note_at"), "note_at", empty=True), "created_by": st._actor(_text(t.get("created_by"), "created_by")),
            "created_at": _time(t.get("created_at"), "created_at"), "updated_at": _time(t.get("updated_at"), "updated_at"), "done_at": _time(t.get("done_at"), "done_at", empty=True),
            "upload": int(t.get("upload") is True), "accept": _text(t.get("accept"), "accept", L["accept"]), "upload_label": _text(t.get("upload_label"), "upload_label", L["step_label"]),
            "line": _kept(st.normalize_line, t.get("line")), "kind": _kept(st.normalize_kind, t.get("kind")), "tried": _text(t.get("tried"), "tried", L["tried"]),
            "call_windows": _kept(st.normalize_call_windows, t.get("call_windows"), []), "lane": _kept(st.normalize_lane, t.get("lane")), "size": _kept(st.normalize_size, t.get("size")),
            "defers": _int(t.get("defers", 0), "defers"), "defer_reason": _text(t.get("defer_reason"), "defer_reason", L["defer_reason"])}


def _event_of(e, tid) -> dict:
    d = e.get("detail")
    if not isinstance(d, dict):
        _bad("an event")
    if any(type(d.get(k)) is not t for k, t in NEEDS.get(e.get("kind") if isinstance(e.get("kind"), str) else "", {}).items()) or any(d.get(k) is not None and type(d[k]) is not t for k, t in IF_ANY.items()):
        _bad("what an event says")
    who = e.get("by_name")
    if isinstance(who, str) and e.get("actor") == "founder" and e.get("kind") == "message" and isinstance(d.get("text"), str):
        d = {**d, "text": f"{who}: {d['text']}"}         # on a board of several people: here every message is the one human's
    return {"old": _int(e.get("seq"), "an event's number"), "task_id": tid, "at": _time(e.get("at"), "an event's time"), "actor": st._actor(_text(e.get("actor"), "an event's name")),
            "kind": _text(e.get("kind"), "an event's kind", 40) or _bad("an event's kind"), "detail": _one(d, "what an event says")}


def _chats(rows, events) -> None:
    """What the board does each time it shows the chats (store._threads): each reply or sign of reading looks at every message before it, and an ask
    that carries on a task's chat has a copy of it. A small file could ask for more of that than any computer has."""
    steps, said, size = {r["id"]: len(str(r["steps"])) for r in rows}, {}, {}
    for e in events:
        if e["kind"] in ("message", "reply"):
            t = e["task_id"]
            said[t] = said.get(t, 0) + 1
            size[t] = size.get(t, 0) + 500 + len(e["detail"].get("text") or "") + len(e["detail"].get("once") or "")       # 500: what a message takes besides
    shown, looks, copied = {}, 0, 0
    for e in events:
        t, kind = e["task_id"], e["kind"]
        if kind == "carried":
            shown[t] = said.get(e["detail"]["task"], 0)
            looks += shown[t]
            copied += size.get(e["detail"]["task"], 0) + steps[t]
        elif kind in ("reply", "handled", "seen", "delivered", "routed"):
            looks += shown.get(t, 0)
        if kind in ("message", "reply"):
            shown[t] = shown.get(t, 0) + 1
    if looks > MAX_CHAT or copied > MAX_JSON // 2:
        raise st.ValidationError(f"{TOO_BIG}: the chats in it are more than a board can show. Nothing was imported")


def _put(z, info, folder, root, name) -> tuple:
    """One file out of the zip to its place on this board: (path as the database has it, size, sha256)."""
    tmp, digest, size = folder / f".incoming-{secrets.token_hex(8)}", hashlib.sha256(), 0
    try:
        with _open(z, info) as f, os.fdopen(osdep.open_nofollow(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as out:
            for b in iter(lambda: f.read(fs.CHUNK), b""):
                digest.update(b)
                size += len(b)
                out.write(b)
            out.flush()
            os.fsync(out.fileno())
        to = fs.reserve_name(folder, name, tmp)
    finally:
        tmp.unlink(missing_ok=True)
    return to.relative_to(root).as_posix(), size, digest.hexdigest()


def bring_in(store, source) -> dict:
    """Returns {"tasks", "files": how many came, "here": tasks that were on this board already, "no_key": [titles whose key another task has here],
    "missing": [names of files that are not in the download], "changed": [names of files unlike when they were stored],
    "again": [titles of tasks where an approval ended because one of those was an agent's file there], "notes": project notes left in it}."""
    try:
        z = zipfile.ZipFile(source)
    except OSError as e:
        raise st.ValidationError(f"cannot read {source}: {e.strerror or e}") from None
    except (zipfile.BadZipFile, NotImplementedError, ValueError):          # ValueError: a name in it that is no text
        _bad("not a whole zip")
    except MemoryError:
        raise st.StorageError(NO_ROOM) from None
    with z:
        try:
            return _bring_in(store, z)
        except MemoryError:
            raise st.StorageError(NO_ROOM) from None
        except (AttributeError, TypeError, KeyError, IndexError, RecursionError, OverflowError) as e:      # something in it is not what it should be
            _bad(f"{type(e).__name__} while it was read")
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as e:       # RuntimeError: one with a password
            _bad(f"it is damaged: {e}")
        except OSError as e:
            raise st.StorageError("the disk is full: nothing was imported" if fs.is_enospc(e) else f"nothing was imported: {e.strerror or e}") from None


def _bring_in(store, z) -> dict:
    zipped = {i.filename: i for i in z.infolist()}
    notes = len(_json(z, zipped["project-notes.json"])) if "project-notes.json" in zipped else 0
    tasks = _read(z)
    c = store._conn()
    try:
        have = {r["id"] for r in c.execute("SELECT id FROM tasks")}
    finally:
        c.close()
    new = [t for t in tasks if t["id"] not in have]
    rows, events = [_row(t) for t in new], sorted((_event_of(e, t["id"]) for t in new for e in t["events"]), key=lambda e: e["old"])
    if len({e["old"] for e in events}) != len(events):
        _bad("two events with one number")
    _chats(rows, events)
    files, missing, changed = [], [], []
    for t, row in zip(new, rows):
        for f in t["files"]:
            if f.get("direction") not in ("founder", "agent"):
                _bad("a file")
            step = f.get("step_index")
            files.append({"old": _int(f.get("id"), "a file's number"), "task_id": t["id"], "step_index": step if type(step) is int and 0 <= step < len(row["steps"]) else None,
                          "direction": f["direction"], "label": _text(f.get("label"), "a file's label", st.LIMITS["file_label"]), "name": fs.sanitize_name(f.get("name")),
                          "mime": fs.guess_mime(fs.sanitize_name(f.get("name")), f.get("mime")), "uploaded_by": st._actor(_text(f.get("uploaded_by"), "a file's sender")),
                          "created_at": _time(f.get("created_at"), "a file's time"), "said": f.get("sha256"), "zip": zipped.get(f.get("in_this_zip"))})
    files.sort(key=lambda f: f["old"])
    if len({f["old"] for f in files}) != len(files):
        _bad("two files with one number")
    _rehearse(rows, events)
    root, need = fs.files_root(store.path), sum(f["zip"].file_size for f in files if f["zip"])
    if fs.free_space(root) < need + fs.SPACE_RESERVE:
        raise st.StorageError(f"not enough disk space: the files need {fs.format_size(need)}. Nothing was imported")
    placed = []
    try:
        for f in files:
            if not f["zip"]:
                missing.append(f["name"])
                continue
            f["stored_path"], f["size"], f["sha256"] = _put(z, f["zip"], fs.ensure_task_dir(root, f["task_id"]), root, f["name"])
            placed.append(f["stored_path"])
            if f["sha256"] != f["said"]:
                changed.append(f["name"])
        unlike = {f["task_id"] for f in files if f["direction"] == "agent" and (not f["zip"] or f["sha256"] != f["said"])}
        no_key, again = _write(store, rows, events, [f for f in files if f["zip"]], unlike)
    except BaseException:
        c = store._conn()
        try:
            ours = {r["stored_path"] for r in c.execute("SELECT stored_path FROM files")}       # Ctrl+C just after the write: all of it is in, and stays
        finally:
            c.close()
        for p in {*placed} - ours:
            fs.delete_stored(root, p)
        for t in new:
            try:
                (root / t["id"]).rmdir()
            except OSError:
                pass
        raise
    return {"tasks": len(rows), "files": len(placed), "here": len(tasks) - len(new), "no_key": no_key, "missing": missing, "changed": changed, "again": again, "notes": notes}


def _rehearse(rows, events) -> None:
    """All of it on a board of its own first, and that board read as the page and the agents read it: one event that is not what it says it is
    would else stop this board from showing anything."""
    d = tempfile.mkdtemp(prefix="ftask-import-")
    try:
        s = st.Store(Path(d) / "tasks.db")
        _write(s, rows, events, [])
        try:
            ever = "1970-01-01T00:00:00Z"
            for read in (s.snapshot, lambda: s.list(None), s.unhandled, s.approvals, lambda: s.asks(""), lambda: s.notes(since=ever), s.agent_queue, lambda: s.agent_stats(since=ever),
                         lambda: s.stats(since=ever), s.calibration):
                json.dumps(read(), ensure_ascii=False, allow_nan=False)             # one at a time: together they are the board several times over
            at = 0
            while True:
                some = s.events(after_seq=at, limit=5000)
                if not some:
                    break
                json.dumps(some, ensure_ascii=False, allow_nan=False)
                at = some[-1]["seq"]
            for r in rows:
                s.get(r["id"])
                s.measured_seconds(r["id"])
        except MemoryError:
            raise
        except Exception as e:  # noqa: BLE001
            _bad(f"its history cannot be read: {type(e).__name__}")
    finally:
        shutil.rmtree(d, ignore_errors=True)            # Python 3.9 has no TemporaryDirectory that can leave a file which Windows still holds


def _write(store, rows, events, files, unlike=()) -> tuple:
    """`unlike`: the ids of tasks where an agent's file is missing or another one: what the human approved with it in sight is to be approved again."""
    no_key, again, n = [], [], _Numbers()
    say = lambda v: json.dumps(v, ensure_ascii=False)
    c = store._conn()
    try:
        with st._Tx(c):
            if {r["id"] for r in rows} & {r["id"] for r in c.execute("SELECT id FROM tasks")}:
                raise st.DatabaseBusy("another import of this download is running: nothing was added by this one")
            keys = {r["key"] for r in c.execute("SELECT key FROM tasks WHERE key IS NOT NULL")}
            for f in files:
                n.files[f["old"]] = c.execute("INSERT INTO files(task_id,step_index,direction,label,name,stored_path,size,sha256,mime,uploaded_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                              [f[k] for k in ("task_id", "step_index", "direction", "label", "name", "stored_path", "size", "sha256", "mime", "uploaded_by", "created_at")]).lastrowid
            first = c.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
            last = c.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
            first = max(first, last[0] if last else 0) + 1
            n.order = [e["old"] for e in events]
            n.seqs = {e["old"]: first + i for i, e in enumerate(events)}
            for e in events:
                c.execute("INSERT INTO events(seq, task_id, at, actor, kind, detail) VALUES (?,?,?,?,?,?)",
                          (n.seqs[e["old"]], e["task_id"], e["at"], e["actor"], e["kind"], say(n.within(e["detail"]))))
            for r in rows:
                if r["key"] and r["key"] in keys:
                    no_key.append(r["title"])
                    r = {**r, "key": None}
                keys.add(r["key"])
                r = {**r, "steps": say(r["steps"]), "steps_done": say(r["steps_done"]), "answers": say({str(i): n.within(a) for i, a in r["answers"].items()}), "call_windows": say(r["call_windows"])}
                c.execute(f"INSERT INTO tasks({','.join(r)}) VALUES ({','.join('?' * len(r))})", list(r.values()))
            again = [r["title"] for r in rows if r["id"] in unlike and store._file_changed(c, r["id"], "ftask import", st.now(), closed=True)]
    finally:
        c.close()
    return no_key, again


def _human() -> bool:
    """A terminal is a cost and the passphrase the boundary, as in auth.py: an agent knows the download, and could write one that says you approved something."""
    if not auth.configured():
        print("ftask: choose your passphrase first: run `ftask passphrase`, then this again", file=sys.stderr)
    elif not (sys.stdin.isatty() and sys.stderr.isatty()):
        print("ftask: a download holds your answers and approvals, so only you can bring it in: run this yourself in your own terminal", file=sys.stderr)
    elif auth.verify(getpass.getpass("Your passphrase (nothing shows while you type): ")):
        return True
    else:
        print("ftask: wrong passphrase", file=sys.stderr)
    return False


@contextlib.contextmanager
def _held():
    """This program to MAX_MEMORY: past it the import says so and ends, where the system would else stop whatever is biggest, perhaps the board."""
    try:
        import resource
        was = resource.getrlimit(resource.RLIMIT_AS)
        least = min([MAX_MEMORY] + [x for x in was if x != resource.RLIM_INFINITY])
        resource.setrlimit(resource.RLIMIT_AS, (least, was[1]))
    except (ImportError, AttributeError, ValueError, OSError):       # Windows has none, macOS does not take it
        yield
        return
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_AS, was)


def cmd_import(store, args) -> int:
    if not _human():
        return 2
    with _held():
        r = bring_in(store, args.file)
    many = lambda n, one: f"{n} {one}" + ("" if n == 1 else "s")
    print(f"{many(r['tasks'], 'task')} and {many(r['files'], 'file')} are on your board now: {store.path}" if r["tasks"] else
          "Nothing new in it: every task is on your board already." if r["here"] else "There is no task in this download.")
    if r["tasks"] and r["here"]:
        print(f"{many(r['here'], 'task')} from it {'was' if r['here'] == 1 else 'were'} on your board already and stayed as {'it is' if r['here'] == 1 else 'they are'}.")
    for t in r["no_key"]:
        print(f"Came in without its key, because another task here has it: {t}")
    for f in r["missing"]:
        print("not in the download:", f, file=sys.stderr)
    for f in r["changed"]:
        print("not as it was when it was stored:", f, file=sys.stderr)
    for t in r["again"]:
        print("to be decided again, because an agent's file on it is missing or not as it was (reopen the task first if it is closed):", t, file=sys.stderr)
    if r["notes"]:
        print("Your project notes stay in the download, in project-notes.json: this ftask has no page for them.")
    return 3 if r["missing"] or r["changed"] else 0
