"""Example ftask page: what got done this week, and a box to add what you did away from the board.

A page is a Python file with `board_page` (what to show) and, if it has a form, `board_post` (what to do when you press the button).
Set-up: docs/EXTEND.md, "Your own page". Change anything; the board picks up a changed file the next time you open the page.
"""
import html
import json
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import ftask          # the page runs inside the board, so ftask is there

MINE = Path(__file__).with_name("my-week.json")       # what you add yourself, beside this file
LOCK = threading.Lock()                               # the board answers several requests at once


def tasks_done():
    """Everything closed as done, from the command every agent uses. Its --json output stays the same when ftask is updated; the code inside may not."""
    r = subprocess.run([sys.executable, "-m", "ftask", "list", "--status", "done", "--json"], capture_output=True, text=True, encoding="utf-8",
                       timeout=20, check=True, cwd=Path(ftask.__file__).parent.parent, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return [{"at": t["done_at"], "group": t["project"], "text": t["title"]} for t in json.loads(r.stdout)]


def mine():
    return json.loads(MINE.read_text(encoding="utf-8")) if MINE.exists() else []


def board_page(sub, query):
    since = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    groups = {}
    for x in sorted(tasks_done() + mine(), key=lambda x: x["at"], reverse=True):
        if x["at"] >= since:
            groups.setdefault(x["group"], []).append(x["text"])
    total = sum(len(v) for v in groups.values())
    # everything that did not come from this file goes through html.escape: a task's title is somebody else's text
    lists = "".join(f"<h2>{html.escape(g)}</h2><ul>" + "".join(f"<li>{html.escape(t)}</li>" for t in v) + "</ul>" for g, v in groups.items())
    return 200, f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><title>My week</title></head><body>
<h1>My week</h1>
<p>{total} {"thing" if total == 1 else "things"} done in the last 7 days.</p>
<form method="post" action="/x/week/add">
  <input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__">
  <p><label for="what">Did something away from the board?</label></p>
  <p><input type="text" id="what" name="what" maxlength="200" required> <button>Add it</button></p>
</form>
{lists}
</body></html>"""


def board_post(sub, form):
    what = form.get("what", [""])[0].strip()[:200]
    if sub == "/add" and what:
        entry = {"at": datetime.now(timezone.utc).isoformat(), "group": "Away from the board", "text": what}
        with LOCK:
            new = MINE.with_suffix(".new")            # write beside it, then swap: a full disk cannot leave half a file
            new.write_text(json.dumps(mine() + [entry], ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(new, MINE)
    return 303, "/x/week"                             # back to the page, so a reload does not add it twice
