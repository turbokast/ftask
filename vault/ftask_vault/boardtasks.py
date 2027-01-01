"""What the add-on puts on the ftask board: alarms, "unlock the store" and "code needed". Names and counts only, never a value.

Nothing here raises: a board that is missing or busy must not stop a command that has already been recorded."""
from __future__ import annotations

import json
import os
import sys

from . import logins as lg

ACTOR = "ftask-vault"
PAGE = "/x/vault"


def _on_logins(text: str) -> dict:
    """A step with the way to the Logins page; an ftask that does not know links to its own pages (up to 0.5.2) gets the words only."""
    try:
        from ftask import store as st
        return {"text": text, "link": st.normalize_link(PAGE)}
    except Exception:  # noqa: BLE001 - see the module's text
        return {"text": text}


def _put(key: str, title: str, why: str, step, priority: int = 10, minutes: int = 5) -> bool:
    try:
        from ftask import paths
        from ftask import store as st
        st.Store(str(paths.default_db_path())).upsert(
            {"project": "Logins and secrets", "key": key, "title": title, "why": why, "priority": priority, "minutes": minutes,
             "steps": [step if isinstance(step, dict) else {"text": step}], "created_by": ACTOR}, actor=ACTOR, reopen=True)
        return True
    except Exception as e:  # noqa: BLE001 - see the module's text
        print(f"ftask-vault: could not put '{title}' on the board ({type(e).__name__})", file=sys.stderr)
        return False


def _finish(key: str) -> None:
    try:
        from ftask import paths
        from ftask import store as st
        s = st.Store(str(paths.default_db_path()))
        if s.get(key)["status"] == "open":
            s.set_status(key, "done", actor=ACTOR)
    except Exception:  # noqa: BLE001
        pass


def exec_alarm(name: str, count: int, minutes: int) -> bool:
    return _put(f"vault/alarm/exec/{name}", f"Check unusual use of the secret {name}",
                f"ftask-vault exec ran with {name} {count} times in {minutes} minutes. A loop that guesses a value one character at a time "
                "looks exactly like this. If you did not expect it, replace the secret and look at what your agents are running.",
                _on_logins(f"Open Logins on the board, read the recent uses of {name}, and replace it if they are not yours"))


def deny_alarm(who: str, count: int, minutes: int) -> bool:
    return _put(f"vault/alarm/denied/{who}", "Check refused commands for your secrets",
                f"The secrets broker refused {count} commands in {minutes} minutes: something is trying programs or flags your allowlist does not permit.",
                "Read the refused attempts (sudo tail /var/lib/ftask-vault/audit.jsonl)")


def guess_alarm(count: int) -> bool:
    return _put("vault/alarm/passphrase", "Someone is guessing your secrets passphrase",
                f"The secrets broker saw {count} wrong passphrases in a row on its secure page and has stopped checking for a while. If that was "
                "not you, something running as your user is trying to change or unlock your secrets.",
                "Look at what is running as your user and what your agents are doing")


def locked(page: str) -> bool:
    return _put("vault/unlock", "Unlock the secrets store",
                "The secrets broker starts locked after every restart; until you unlock it no agent can use a secret.",
                {"text": "On this computer, open the secure page and type your secrets passphrase", "link": page}, priority=30, minutes=1)


def code_needed(name: str, seconds: int) -> bool:
    return _put(f"vault/code/{name}", f"Code needed: {name}",
                f"An agent is signing in to {name} and the site asks for a one-time code. It waits {seconds} seconds.",
                _on_logins("Open Logins on the board, type the code the site sent you, and press Send"), priority=1, minutes=1)


def code_done(name: str) -> None:
    _finish(f"vault/code/{name}")


def unlocked() -> None:
    _finish("vault/unlock")


# ---- the broker's alarms --------------------------------------------------

def relay() -> None:
    """Put the alarms the broker has raised since last time on the board, and close "unlock the store" once it is unlocked. The broker cannot do it itself (it is another account and cannot
    open the board), so each `ftask-vault secret`/`exec` and each view of the Logins page does. The secure page shows them whatever happens here."""
    from . import brokerclient as bc
    from ftask import paths
    seen = paths.data_dir() / "vault-alarms.json"
    try:
        try:
            after = int(json.loads(seen.read_text(encoding="utf-8"))["last"])
        except (OSError, ValueError, KeyError, TypeError):
            after = 0
        res = bc.call("alarms", timeout=5, after=after)
        if res["last"] < after:  # the broker was set up again: its numbers start over
            res = bc.call("alarms", timeout=5, after=0)
        last = after if res["last"] >= after else 0
        for e in res["entries"]:
            kind, ok = e.get("kind"), True
            if kind == "exec-alarm":
                ok = exec_alarm(str(e["name"]), int(e["count"]), int(e["minutes"]))
            elif kind == "deny-alarm":
                ok = deny_alarm(str(e["name"]), int(e["count"]), int(e["minutes"]))
            elif kind == "guess-alarm":
                ok = guess_alarm(int(e["count"]))
            if not ok:
                break  # try this one again next time
            last = e["seq"]
        if not bc.call("ping", timeout=5)["locked"]:
            unlocked()
        if last != after:
            seen.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = seen.with_name(f"{seen.name}.{os.getpid()}")
            tmp.write_text(json.dumps({"last": last}), encoding="utf-8")
            os.replace(tmp, seen)
    except (bc.BrokerUnavailable, bc.BrokerRefused, lg.LoginError, OSError, KeyError, TypeError, ValueError):
        pass
