"""A board that never had a task, in a real headless Chrome: it says how to connect an agent, with lines that are the README's own."""
import base64
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

import helpers
from ftask import cli, paths
from test_board_page_e2e import CardCase

SHOTS = os.environ.get("FTASK_SHOTS")
README = (Path(helpers.__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")
HERE = "!!document.querySelector('.connect')"
LINE = "document.querySelector('.connect pre').textContent"


class ConnectFirstTests(CardCase):
    def board(self, usual=True, **kw):
        self.srv.app.other_db = not usual
        self.open(ready=HERE, **kw)

    def pick(self, name):
        self.press("[...document.querySelectorAll('.co-agents button')].find(b => b.textContent === %s)" % json.dumps(name))
        self.assertEqual(self.js("[...document.querySelectorAll('.co-agents [aria-pressed=\"true\"]')].map(b => b.textContent)"), [name])
        return self.js(LINE)

    def look_away_and_back(self):
        self.press("document.getElementById('tab-waiting')")
        self.until(self.tab, "/Nothing waiting/.test(document.getElementById('empty').innerText) && !document.querySelector('.connect')")
        self.press("document.getElementById('tab-todo')")
        self.until(self.tab, HERE)

    def shot(self, name):
        if SHOTS:
            (Path(SHOTS) / (name + ".png")).write_bytes(base64.b64decode(self.tab.call("Page.captureScreenshot", format="png")["data"]))

    def test_every_agent_of_the_readme_has_its_line(self):
        self.board()
        rows = re.findall(r"^\| ([^|]+?) \| `([^`]*ftask[^`]*)` \|", README.split("## Set up your agent")[1].split("### Claude Code")[0], re.M)
        self.assertEqual(len(rows), 5, rows)
        for name, line in rows:
            name = {"OpenCode 2": "OpenCode", "Any other that runs commands": "Another agent"}.get(name, name)
            self.assertEqual(self.pick(name), line)
        for line in self.pick("Claude Code").split("\n"):
            self.assertIn(line.replace("claude plugin", "/plugin"), README)
        self.assertEqual(json.loads(self.pick("Cursor")), {"mcpServers": {"ftask": {"command": "ftask", "args": ["mcp"]}}})
        self.assertIn("Ask me something on my ftask board", README)
        self.assertNotIn("All clear", self.js("document.body.innerText"))
        self.assertNotIn("database of its own", self.js("document.body.innerText"))

    def test_copy_takes_the_line_that_is_shown(self):
        self.board(script="Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__c = t; }}});")
        self.pick("Codex")
        self.press("document.querySelector('.connect .copy')")
        self.until(self.tab, "window.__c === 'codex mcp add ftask -- ftask mcp' && document.querySelector('.connect .copy').textContent === 'Copied'")
        self.pick("Cursor")                                                   # its line is not the one they copied
        self.assertEqual(self.js("document.querySelector('.connect .copy').textContent"), "Copy")
        self.press("document.querySelectorAll('.connect .copy')[1]")
        self.until(self.tab, "window.__c === 'Ask me something on my ftask board'")

    def test_it_goes_by_itself_when_the_first_task_comes_and_does_not_come_back(self):
        self.board()
        self.shot("connect-desk")
        self.tab.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "dark"}])
        self.shot("connect-dark")
        self.pick("Codex")
        self.look_away_and_back()
        self.assertEqual(self.js(LINE), "codex mcp add ftask -- ftask mcp")    # what they picked stays
        self.make([{"text": "Pick one", "choices": ["Tea", "Coffee"]}])
        self.until(self.tab, "!!document.querySelector('.row') && !document.querySelector('.connect')", timeout=20)
        self.assertTrue(self.js("document.getElementById('first-steps').checkVisibility()"))      # the guide to the first task takes over
        self.shot("connect-then-first-task")
        self.store.set_status(self.KEY, "done", actor="founder")
        self.until(self.tab, "/All clear/.test(document.getElementById('empty').innerText)", timeout=20)
        self.assertFalse(self.js(HERE))

    def test_the_other_views_say_what_they_said(self):
        self.board()
        self.look_away_and_back()
        self.assertEqual(self.js("document.querySelectorAll('.connect, .co-wait').length"), 2)

    def test_a_filter_and_a_search_say_what_they_said(self):
        self.board()
        self.js("const q = document.getElementById('q'); q.value = 'van'; q.dispatchEvent(new Event('input')); 1")
        self.until(self.tab, "/No matches/.test(document.getElementById('empty').innerText) && !document.querySelector('.connect')")
        self.js("const c = document.getElementById('q'); c.value = ''; c.dispatchEvent(new Event('input')); 1")
        self.until(self.tab, HERE)
        self.js("location.hash = 'view=todo&project=Foo'; 1")
        self.until(self.tab, "/for Foo/.test(document.getElementById('empty').innerText) && !document.querySelector('.connect')")

    def test_an_ask_of_their_own_leaves_it_until_an_agent_writes_back(self):
        self.make(key="ask/me/one", title="Look at the site")
        self.board()
        self.assertFalse(self.js("document.getElementById('first-steps').checkVisibility()"))
        self.store.add_message("ask/me/one", "Is anybody there?")
        self.look_away_and_back()
        self.store.add_reply("ask/me/one", "I am on it", actor="t/agent")
        self.until(self.tab, "!document.querySelector('.connect')", timeout=20)

    def test_the_keyboard_keeps_its_place(self):
        self.board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)      # focus events come only to a window that has the focus
        self.js("[...document.querySelectorAll('.co-agents button')][1].focus(); 1")
        self.tab.call("Emulation.setDeviceMetricsOverride", width=600, height=900, deviceScaleFactor=1, mobile=False)
        self.until(self.tab, "document.getElementById('empty').contains(document.querySelector('.connect'))")
        self.assertEqual(self.js("document.activeElement.textContent"), "Codex")
        self.make()
        self.until(self.tab, "!document.querySelector('.connect')", timeout=20)
        self.assertEqual(self.js("document.activeElement.id"), "list-h")

    def test_on_a_phone_it_is_in_the_list_and_fits(self):
        for width in (390, 320):
            self.board(size=(width, 844))
            self.assertTrue(self.js("document.getElementById('empty').contains(document.querySelector('.connect')) && document.querySelector('.connect').checkVisibility()"))
            self.shot("connect-phone-%d" % width)
            for name in ("Claude Code", "Cursor", "OpenCode"):
                self.pick(name)
                self.assertLessEqual(self.js("document.documentElement.scrollWidth"), width)
        self.js("scrollTo(0, 0)")
        self.tab.call("Emulation.setDeviceMetricsOverride", width=1280, height=900, deviceScaleFactor=1, mobile=False)      # the window gets wide
        self.until(self.tab, "document.getElementById('detail-empty').contains(document.querySelector('.connect')) && /No tasks yet/.test(document.getElementById('empty').innerText)")

    def test_a_board_with_a_database_of_its_own_says_what_to_change(self):
        """The plain line connects an agent to the usual file: its tasks would never show here."""
        self.board(usual=False)
        for name, words in (("Codex", "ftask --db \"/full/path/tasks.db\" mcp"), ("Cursor", '"args": ["--db", "/full/path/tasks.db", "mcp"]'), ("Claude Code", "FTASK_DB set to that file")):
            self.pick(name)
            self.assertIn(words, self.js("document.querySelector('.connect').innerText"))
        self.assertNotIn(str(self.db), self.js("document.documentElement.outerHTML"))      # this page answers to anybody
        self.assertEqual(cli.build_parser().parse_args(["--db", "x", "mcp"]).db, "x")

    def test_the_server_knows_which_file_is_the_usual_one(self):
        from ftask import server
        self.assertTrue(server.App(self.db).other_db)
        with mock.patch.object(paths, "real_db_path", lambda: Path(self.db)):
            self.assertFalse(server.App(self.db).other_db)


if __name__ == "__main__":
    unittest.main()
