"""The Logins page on the ftask board (/x/vault): what is stored (names, sites, dates, uses; never a value) and the box for a one-time
code an agent is waiting for. `ftask-vault board on` adds it to the board's plugins.json.

No password, key or passphrase is ever typed here: those go into the human's own terminal (`ftask-vault add`, `secret set`) or, with the
broker, onto its secure page. The page never has the key opened, so the board's process never holds it. The board
checks the sign-in, the origin and the form token before anything here runs (ftask/plugins.py)."""
from __future__ import annotations

import html
import json
import os
from pathlib import Path

from . import boardtasks, brokerclient, codereq
from . import logins as lg
from . import vault

MOUNT = "vault"
TOKEN = '<input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__">'
CSS = """main.v{max-width:760px;margin:0 auto;padding:16px}
.v .box{border:1px solid var(--line);background:var(--card);border-radius:14px;padding:14px 16px;margin:14px 0}
main.v .box h2{margin-top:0} main.v .box ul{padding-left:0}
.v .code{border:2px solid var(--accent)} .v ul{list-style:none;padding:0;margin:0} .v li{padding:10px 0;border-top:1px solid var(--line);overflow-wrap:anywhere}
.v li:first-child{border-top:0} .v small{color:var(--muted)} .v .bad{color:var(--bad);font-weight:600} .v .ok{color:var(--ok);font-weight:600}
.v input[type=text]{font:inherit;font-size:22px;letter-spacing:.15em;width:9em;padding:8px 10px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--fg)}
.v .code form{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.v button{font:inherit;min-height:44px;padding:8px 18px;border-radius:10px;border:0;background:var(--accent);color:var(--on-accent,#fff);cursor:pointer}
.v code{overflow-wrap:anywhere}"""


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def _codes() -> str:
    out = []
    for r in codereq.pending():
        out.append(f'<section class="box code"><h2>Code needed: {esc(r["name"])}</h2>'
                   f'<p>An agent is signing in and the site sent you a one-time code. It waits about {esc(r["expires_in"])} seconds from when this page opened. <small>Asked by {esc(r["who"])}.</small></p>'
                   f'<form method="post" action="/x/{MOUNT}/code">{TOKEN}<input type="hidden" name="name" value="{esc(r["name"])}">'
                   f'<input type="hidden" name="id" value="{esc(r["id"])}">'
                   f'<label for="c-{esc(r["name"])}">Code</label><input id="c-{esc(r["name"])}" type="text" name="code" inputmode="numeric" autocomplete="one-time-code" required{" autofocus" if not out else ""}>'
                   '<button type="submit" class="pri">Send</button></form></section>')
    return "".join(out)


def _logins() -> str:
    rows = []
    for m in lg.list_meta(ask_chip=False):
        if "problem" in m:
            rows.append(f'<li><b>{esc(m["name"])}</b><br><span class="bad">{esc(m["problem"])}</span></li>')
            continue
        flags = "needs saving again" if m.get("needs_saving_again") else "with authenticator key" if m["totp_stored"] else "no authenticator key"
        rows.append(f'<li><b>{esc(m["name"])}</b> <small>{esc(m["host"])}</small><br><small>{esc(m["username"])} · {flags} · saved {esc(m["saved"])}'
                    + (f' · {esc(m["note"])}' if m["note"] else "") + "</small>"
                    + (f'<br><span class="bad">{esc(m["warning"])}</span>' if m.get("warning") else "") + "</li>")
    plain = "" if lg.encrypted_store() or not rows else '<p class="bad">These logins are not encrypted yet. Run: <code>ftask-vault encrypt-store</code></p>'
    return ('<section class="box"><h2>Site logins</h2>' + plain + ("<ul>" + "".join(rows) + "</ul>" if rows else "<p>None yet.</p>")
            + "<p><small>Add or replace one in your own terminal: <code>ftask-vault add NAME</code></small></p></section>")


def _secrets() -> str:
    how = "Save one in your own terminal: <code>ftask-vault secret set NAME</code>"
    head = ""
    if brokerclient.enabled():
        try:
            res = brokerclient.call("list", timeout=5)
        except (brokerclient.BrokerUnavailable, brokerclient.BrokerRefused) as e:
            return f'<section class="box"><h2>Secrets</h2><p class="bad">{esc(e)}</p></section>'
        rows = res["secrets"]
        page = res["page"] if str(res["page"]).startswith("http://127.0.0.1:") else ""
        how = f'Save, replace or delete one on the secure page, on this computer only: <a href="{esc(page)}">{esc(page)}</a>'
        if res["locked"]:
            head = '<p class="bad">Locked: agents cannot use a secret until you unlock the store on the secure page.</p>'
    else:
        rows = vault.list_meta()  # no `verify`: the board's process never asks the chip for the key
    out = []
    for m in rows:
        if "problem" in m:
            out.append(f'<li><b>{esc(m["name"])}</b><br><span class="bad">{esc(m["problem"])}</span></li>')
            continue
        uses = "; ".join(f'{x["at"]} {x["argv0"]}' for x in reversed(m.get("execs") or []))
        out.append(f'<li><b>{esc(m["name"])}</b>{" <span class=bad>unusual use</span>" if m.get("alarm") else ""}<br>'
                   f'<small>{"made by an agent" if m["origin"] == "generated" else "typed by you"} · saved {esc(m["saved"])} · used {esc(m.get("exec_count", 0))} times'
                   + (f' · {esc(m["note"])}' if m["note"] else "") + (f"<br>Latest: {esc(uses)}" if uses else "") + "</small></li>")
    return (f'<section class="box"><h2>Secrets</h2>{head}' + ("<ul>" + "".join(out) + "</ul>" if out else "<p>None yet.</p>")
            + f"<p><small>{how}</small></p></section>")


def _page(flash: str = "", status: int = 200) -> tuple:
    if brokerclient.enabled():
        boardtasks.relay()
    try:
        body = _codes() + _logins() + _secrets()
    except lg.LoginError as e:
        body = f'<p class="bad">{esc(e)}</p>'
    return status, ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                    f"<title>Logins and secrets</title><style>{CSS}</style></head><body><main class=\"v\"><h1>Logins and secrets</h1>"
                    f"<p>Names only: no password or key is ever shown or typed here.</p>{flash}{body}</main></body></html>")


def board_page(sub: str, query: dict) -> tuple:
    if sub not in ("", "/"):
        return 404, "<!doctype html><title>Not found</title><p>No such page.</p>"
    return _page('<p class="ok" role="status">Sent. The agent has the code.</p>' if query.get("sent") else "")


def board_post(sub: str, form: dict) -> tuple:
    if sub != "/code":
        return 404, "<!doctype html><title>Not found</title><p>No such page.</p>"
    one = {k: (form.get(k) or [""])[0] for k in ("name", "id", "code")}
    try:
        codereq.answer(one["name"], one["id"], one["code"])
    except codereq.CodeError as e:  # its text never has the code in it
        sure = "" if isinstance(e, codereq.Late) else "Not sent: "   # Late: it may well have arrived
        return _page(f'<p class="bad" role="alert">{sure}{esc(e)}</p>', 409)
    return 303, f"/x/{MOUNT}/?sent=1"


def switch(on: bool) -> str:
    """Add this page to (or take it out of) the board's plugins.json, leaving every other entry as it is."""
    from ftask import plugins
    f = plugins.config_path()
    try:
        items = json.loads(f.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        items = []
    except (OSError, ValueError):
        raise lg.LoginError(f"{f} is not readable JSON, so nothing was changed") from None
    if not isinstance(items, list):
        raise lg.LoginError(f"{f} is not a list of plugins, so nothing was changed")
    rest = [p for p in items if not (isinstance(p, dict) and p.get("mount") == MOUNT)]
    if on:
        me = {"mount": MOUNT, "label": "Logins", "module": "ftask_vault.boardpage"}
        root = Path(__file__).resolve().parent.parent
        if root.name not in ("site-packages", "dist-packages"):  # run from a checkout: the board needs to be told where it is
            me["path"] = str(root)
        rest.append(me)
    if rest == items:
        return "nothing to change"
    f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = f.with_name(f"{f.name}.{os.getpid()}")
    tmp.write_text(json.dumps(rest, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, f)
    return f"the Logins page is {'on' if on else 'off'}; restart the board (ftask serve, or the ftask service) to see the change"
