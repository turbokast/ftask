"""A new person's first ten minutes, in a real headless Chrome: what to do with the first task, and no button that
does nothing without a word."""
import base64
import json
import os
import unittest
from pathlib import Path

import helpers
from test_board_page_e2e import CardCase

SHOTS = os.environ.get("FTASK_SHOTS")
Q = [{"text": "Pick one", "choices": ["Fix the two broken links (recommended)", "Write a README"]}]
STEP = "(e => e && e.textContent)(document.querySelector('#first-steps:not([hidden]) [aria-current]'))"


def shot(tab, name):
    if SHOTS:
        (Path(SHOTS) / (name + ".png")).write_bytes(base64.b64decode(tab.call("Page.captureScreenshot", format="png")["data"]))


class FirstTaskTests(CardCase):
    def test_the_guide_follows_the_first_task_to_its_end(self):
        self.make(Q)
        self.open(ready="!!document.querySelector('.row')")
        self.until(self.tab, STEP + ".startsWith('Open the task')")
        shot(self.tab, "guide-1")
        self.assertEqual(self.js("document.getElementById('first-tip').hidden"), True)
        self.press("document.getElementById('focus-start')")
        self.until(self.tab, STEP + ".startsWith('Answer it')")
        self.assertFalse(self.js("document.getElementById('focus-start').checkVisibility()"))      # it would do nothing now
        shot(self.tab, "guide-2")
        self.press(self.button("Write a README"))
        self.until(self.tab, STEP + ".startsWith('Press Mark done')")
        shot(self.tab, "guide-3")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.until(self.tab, "document.getElementById('first-steps').hidden && !document.getElementById('first-tip').hidden")
        self.press("document.getElementById('whatsnew-ok')")
        self.assertFalse(self.js("document.getElementById('whatsnew').checkVisibility()"))

    def test_the_guide_on_a_phone(self):
        self.make(Q)
        self.open(ready="!!document.querySelector('.row')", size=(390, 844))
        self.until(self.tab, STEP + ".startsWith('Open the task')")
        self.assertLessEqual(self.js("document.documentElement.scrollWidth"), 390)
        shot(self.tab, "guide-phone")

    def test_somebody_who_has_closed_tasks_gets_no_guide(self):
        self.make(key="t/old")
        self.store.set_status("t/old", "done", actor="founder")
        self.make(Q)
        self.open(ready="!!document.querySelector('.row')")
        self.assertTrue(self.js("document.getElementById('first-steps').hidden && !document.getElementById('first-tip').hidden"))

    def test_done_without_an_answer_is_never_silent(self):
        self.make(Q)
        self.open(self.KEY, script="window.confirm = () => false;")          # they say no, or the browser shows no such box
        self.press(self.button("Mark done"))
        self.until(self.tab, self.SAID + " === 'Not done yet: step 1 has no answer. Answer above, then press Mark done.'")
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        shot(self.tab, "not-done")
        self.press(self.button("Write a README"))
        self.until(self.tab, "!!document.querySelector('.card [aria-pressed=true], .card [aria-checked=true], .card input:checked')")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

    def test_files_picked_twice_are_all_kept_and_one_can_be_taken_away(self):
        self.open(ready="true")
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/x/ask")
        self.until(self.tab, "document.readyState === 'complete' && !!document.querySelector('.ask input[type=file]')")
        for n in ("picture.png", "voice.ogg", "extra.txt"):
            (self.tmp / n).write_bytes(b"x")
        root = self.tab.call("DOM.getDocument")["root"]["nodeId"]
        for n in ("picture.png", "voice.ogg", "extra.txt", "voice.ogg"):
            node = self.tab.call("DOM.querySelector", nodeId=root, selector=".ask input[type=file]")["nodeId"]
            self.tab.call("DOM.setFileInputFiles", nodeId=node, files=[str(self.tmp / n)])
        names = "[...document.querySelector('.ask input[type=file]').files].map(f => f.name).join()"
        self.until(self.tab, names + " === 'picture.png,voice.ogg,extra.txt'")
        self.press("document.querySelector('.ask .chosen button[aria-label=\"Remove extra.txt\"]')")
        self.until(self.tab, names + " === 'picture.png,voice.ogg'")
        self.type_in(".ask textarea", "see both")
        shot(self.tab, "ask-files")
        self.press("document.querySelector('.ask button.pri')")
        self.until(self.tab, "location.pathname.startsWith('/x/ask/') && document.querySelectorAll('.ask .files a').length === 2")


if __name__ == "__main__":
    unittest.main()
