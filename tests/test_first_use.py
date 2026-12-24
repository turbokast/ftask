"""What a new user meets: just `ftask`, a mistyped command, a port in use, the first passphrase, and an ask with and without the
example hooks."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import unittest
from unittest import mock

from helpers import FTASK, ROOT, TempDbCase, WINDOWS
from ftask import ask, auth, store as st


class CommandLine(TempDbCase):
    def test_no_command_shows_the_help(self):
        p = self.ftask(check=2)
        self.assertIn("ftask add --project", p.stdout)

    def test_a_mistyped_command_gets_a_short_answer(self):
        p = self.ftask("lst", check=2)
        self.assertIn("there is no command 'lst'; did you mean `ftask list`?", p.stderr)
        self.assertNotIn("_ask", p.stderr)
        self.assertIn("`ftask --help` lists them", self.ftask("version", check=2).stderr + self.ftask("xyzzy", check=2).stderr)
        self.assertIn("invalid choice", self.ftask("agent", "nope", check=2).stderr)      # other arguments as before

    def test_a_port_in_use_says_what_to_do(self):
        s = socket.socket()
        self.addCleanup(s.close)
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        p = self.ftask("serve", "--port", str(port), check=1)
        self.assertIn(f"http://localhost:{port}", p.stderr)
        self.assertIn("ftask serve --port ", p.stderr)


class Passphrase(TempDbCase):
    def run_it(self, *typed):
        with mock.patch.object(auth, "PATH_OVERRIDE", self.tmp / "auth.json"), mock.patch("sys.stdin.isatty", return_value=True), \
                mock.patch("sys.stderr.isatty", return_value=True), mock.patch.object(auth.getpass, "getpass", side_effect=typed) as g, \
                mock.patch("builtins.print") as out:
            rc = auth.set_passphrase_interactive()
        return rc, " ".join(str(c.args[0]) for c in out.call_args_list), [c.args[0] for c in g.call_args_list]

    def test_first_and_later(self):
        rc, said, asked = self.run_it("short")
        self.assertEqual((rc, len(asked)), (2, 1))                  # refused before typing it a second time
        self.assertIn("12 characters", asked[0])
        rc, said, _ = self.run_it("correct horse battery", "correct horse battery")
        self.assertEqual(rc, 0)
        self.assertNotIn("signed out", said)                        # nobody was signed in yet
        rc, said, _ = self.run_it("correct horse battery", "another long one", "another long one")
        self.assertEqual(rc, 0)
        self.assertIn("signed out", said)


class Asks(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def where(self, t):
        t = ask.get(self.s, t["id"])
        return ask.state(t, ask.products(self.s)["items"], ask.picking(self.s))["where"]

    def test_without_hooks_the_page_does_not_promise_an_agent(self):
        t = ask.create(self.s, "Why does the form send two copies?", "")
        self.assertEqual(self.where(t), "It is on the board. Your agent reads it the next time it looks.")
        page = ask.home(self.s, "tok", "n")
        self.assertNotIn('name="line"', page)
        self.assertNotIn("that product", page)
        self.assertIn(t["id"], self.ftask("unhandled", check=0).stdout)     # what the agent instructions tell it to run
        self.assertIn("ftask unhandled", (ROOT / "ftask" / "AGENTS-SNIPPET.md").read_text().split("Check what the human did")[1])

    def test_choosing_is_said_only_while_a_hook_can_be_choosing(self):
        self.s.upsert({"project": "Shop", "title": "x", "key": "s/x", "line": "shop"}, actor="shop/agent")
        self.write_hook("on-any", "exit 0\n")
        t = ask.create(self.s, "Why does the form send two copies?", "")
        self.assertEqual(self.where(t), "Choosing the product.")
        self.assertIn("<select", ask.home(self.s, "tok", "n"))
        head = lambda: ask.thread_head(ask.get(self.s, t["id"]), ask.products(self.s)["items"], "tok", True)
        self.assertNotIn("<select", head())
        with mock.patch.object(ask, "_age_s", return_value=ask.PICKING_S + 1):
            self.assertNotIn("Choosing", self.where(t))
            self.assertIn("Choose the product", head())                # nobody chose: they can
        self.assertEqual(ask.move(self.s, t["id"], "shop")["line"], "shop")

    def test_the_page_says_when_an_agent_has_it_and_has_read_it(self):
        self.s.upsert({"project": "Shop", "title": "x", "key": "s/x", "line": "shop"}, actor="shop/agent")
        t = ask.create(self.s, "Why does the form send two copies?", "shop")
        self.s.record_delivery(t["id"], "pushed")
        self.assertEqual(self.where(t), "The Shop agent has it.")
        self.s.mark_seen(t["id"], "shop/agent")
        self.assertEqual(self.where(t), "The Shop agent has read it.")

    def deliver(self, *, line):
        """An ask with the example on-any hook installed as the manual says; waits until it is in the inbox."""
        bindir = self.tmp / "bin"
        bindir.mkdir()
        if WINDOWS:
            (bindir / "ftask.cmd").write_text(f'@"{sys.executable}" "{FTASK}" %*\n')
        else:
            (bindir / "ftask").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FTASK}" "$@"\n')
            (bindir / "ftask").chmod(0o755)
        env = {"PATH": str(bindir) + os.pathsep + (os.environ["PATH"] if WINDOWS else "/usr/bin:/bin"), "FTASK_PUSH_SETTLE": "0", "HOME": str(self.tmp)}
        for k, v in env.items():
            old = os.environ.get(k)
            os.environ[k] = v
            self.addCleanup(lambda k=k, old=old: os.environ.__setitem__(k, old) if old is not None else os.environ.pop(k, None))
        shutil.copy(ROOT / "docs/hooks/on-any.push.example", self.hooks_dir / ("on-any.py" if WINDOWS else "on-any"))
        (self.hooks_dir / ("on-any.py" if WINDOWS else "on-any")).chmod(0o755)
        t = ask.create(self.s, "Why does the form send two copies?", line)
        inbox = self.data_dir / "inbox.jsonl"
        end = time.time() + 40
        while not inbox.exists() and time.time() < end:
            time.sleep(0.1)
        self.assertTrue(inbox.exists(), (self.data_dir / "hooks.log").read_text() if (self.data_dir / "hooks.log").exists() else "no log")
        return t

    def session(self, folder, sid="s-new", event="SessionStart"):
        p = subprocess.run([sys.executable, str(ROOT / "docs/hooks/inbox-hook.example")], capture_output=True, text=True, timeout=30,
                           env=self.env(), input=json.dumps({"cwd": folder, "session_id": sid, "hook_event_name": event}))
        self.assertEqual(p.stderr, "")
        return p.stdout

    def test_an_ask_nobody_owns_is_shown_to_the_next_session_once(self):
        t = self.deliver(line="")
        self.assertEqual(self.session("/anywhere", event="UserPromptSubmit"), "")     # a session busy with something else
        said = self.session("/anywhere")
        self.assertIn(t["id"], said)
        self.assertIn("The human asked: ", said)
        self.assertNotIn("asked-of", said)
        self.assertEqual(self.session("/anywhere"), "")
        self.assertEqual(self.where(t), "An agent has it.")

    def test_the_example_hook_fits_in_the_time_a_hook_gets(self):
        """What a slow `claude` and a push that hangs can take together, with the pause for later events."""
        import re
        from ftask import hooks
        src = (ROOT / "docs/hooks/on-any.push.example").read_text()
        waits = [int(n) for n in re.findall(r"timeout=(\d+)\)", src) if n != "5"]        # 5: another process holding the database, or the last mark
        pause = int(re.search(r'"FTASK_PUSH_SETTLE", "(\d+)"', src)[1])
        self.assertEqual(sorted(waits), [8, 14])
        self.assertLess(sum(waits) + pause, hooks.DEFAULT_TIMEOUT)
        self.assertLess(ask.PICK_TIMEOUT, 14)                          # the product falls back before the hook gives up on it

    def test_an_ask_for_a_product_goes_to_the_agent_that_works_on_it(self):
        self.ftask("add", "--project", "Shop", "--title", "x", "--key", "s/x", "--line", "shop", "--by", "shop/agent", check=0,
                   env={"CLAUDE_CODE_SESSION_ID": "s-shop"})
        t = self.deliver(line="shop")
        self.assertEqual(self.session("/anywhere"), "")             # another folder, another session: not theirs
        self.assertIn(t["id"], self.session("/anywhere", "s-shop"))


if __name__ == "__main__":
    unittest.main()
