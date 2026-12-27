"""Alerts on my phone, in a real headless Chrome: the row in the menu, turning them on, the code and the name, a test, the choices, and
nothing of it in streaming mode."""
import base64
import json
import os
import threading
import unittest
import urllib.request
from unittest import mock
from urllib.parse import urlsplit

import helpers  # noqa: F401
from chromecase import CHROME
from test_board_page_e2e import CardCase
from ftask import alerts

SHOTS = os.environ.get("FTASK_SHOTS")
OPEN = "document.getElementById('phone').open"
WORDS = "document.getElementById('phone').innerText"
# counts the answers to the page's changes of the alerts as they reach it
COUNT = ("(() => { const f = window.fetch; window.phonePosts = 0; window.fetch = function (u, o) { const p = f.apply(this, arguments); "
         "if (String(u).includes('/api/phone') && o && o.method === 'POST') p.then(() => { window.phonePosts++; }, () => { window.phonePosts++; }); return p; }; })();")
ROW = "(b => b.hidden ? null : b.innerText.replace(/\\s+/g, ' ').trim())(document.getElementById('phone-open'))"


class Took:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@unittest.skipUnless(CHROME, "Chrome is not installed")
class PhonePage(CardCase):
    def setUp(self):
        super().setUp()
        self.file = self.tmp / "config" / "alerts.json"
        was = os.environ.get("FTASK_ALERTS")
        os.environ["FTASK_ALERTS"] = str(self.file)
        self.addCleanup(lambda: os.environ.pop("FTASK_ALERTS", None) if was is None else os.environ.__setitem__("FTASK_ALERTS", was))
        self.sent, self.answer = [], None
        real = urllib.request.OpenerDirector.open

        def never_out(opener, req, *a, **kw):           # no test reaches a real server: what would go out is kept here
            if urlsplit(req if isinstance(req, str) else req.full_url).hostname == "127.0.0.1":
                return real(opener, req, *a, **kw)
            self.sent.append(req)
            if self.answer:
                raise self.answer
            return Took()
        m = mock.patch.object(urllib.request.OpenerDirector, "open", never_out)
        m.start()
        self.addCleanup(m.stop)
        self.wait, write = None, alerts._write           # self.wait: an event the board's answer to a change waits for

        def slow_write(*a):
            if self.wait:
                self.wait.wait(60)
            return write(*a)
        m = mock.patch.object(alerts, "_write", slow_write)
        m.start()
        self.addCleanup(m.stop)
        self.addCleanup(lambda: self.wait and self.wait.set())
        self.make()

    def shot(self, name):
        if SHOTS:
            with open(os.path.join(SHOTS, name + ".png"), "wb") as f:
                f.write(base64.b64decode(self.tab.call("Page.captureScreenshot")["data"]))

    def click(self, text, where="document.getElementById('phone')"):
        self.assertTrue(self.until(self.tab, "(()=>{const b=[...%s.querySelectorAll('button')].find(b=>b.textContent.trim()===%s);if(!b||b.disabled)return false;b.click();return true})()"
                                   % (where, json.dumps(text))))

    def held(self):
        return json.loads(self.file.read_text(encoding="utf-8"))

    def start(self, **kw):
        self.open(self.KEY, **kw)
        self.until(self.tab, ROW + " !== null")
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN)

    def test_turn_on_connect_test_choose_and_turn_off(self):
        self.open(self.KEY)
        self.assertEqual(self.until(self.tab, ROW), "Alerts on my phone Off")
        self.assertIn("alerts", self.ev(self.tab, "document.getElementById('menu-btn').getAttribute('aria-label')"))
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN)
        words = self.ev(self.tab, WORDS)
        for w in ("a free app for Android and iPhone", "one fixed sentence", "never sends a title"):
            self.assertIn(w, words)
        self.assertFalse(self.file.exists())                    # looking at it changes nothing
        self.shot("p1-off")
        self.assertEqual(self.ev(self.tab, "[...document.querySelectorAll('#ph-acts button')].map(b => b.textContent + (b.classList.contains('primary') ? '*' : ''))"), ["Turn on*", "Close"])
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        name = self.held()["ntfy_topic"]
        words = self.ev(self.tab, WORDS)
        for w in ("Alerts are on.", "Install the free app ntfy", "scan this code", name, "like a password", "Everything that needs me", "Quiet from 22:00 to 07:00"):
            self.assertIn(w, words)
        self.assertNotIn("open it in ntfy instead", words)      # that link is for the phone itself
        self.assertEqual(self.ev(self.tab, "[...document.querySelectorAll('#phone input')].map(i => i.checked)"), [True, False, True])
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone On")
        self.assertEqual(self.ev(self.tab, "[document.activeElement.className, document.getElementById('phone').scrollTop]"), ["ph-said", 0])     # read from the top
        self.assertEqual(self.ev(self.tab, "document.querySelectorAll('#phone script, #phone [onclick], #phone foreignObject').length"), 0)
        self.shot("p2-on")
        self.assertEqual(self.ev(self.tab, "[...document.querySelectorAll('#ph-acts button')].map(b => b.textContent + (b.classList.contains('primary') ? '*' : ''))"), ["Close*", "Turn off", "Use a new code"])
        self.click("Send a test alert")
        self.until(self.tab, WORDS + ".includes('A test is on its way')")
        self.assertEqual([(r.full_url, r.data.decode()) for r in self.sent], [(f"https://ntfy.sh/{name}", alerts.TEST)])
        self.ev(self.tab, "document.querySelector('#phone input[value=urgent]').click(); true")
        self.until(self.tab, "document.querySelector('#phone .ph-said').textContent === 'Saved.'")
        self.assertEqual(self.held()["what"], "urgent")
        self.assertEqual(self.ev(self.tab, "document.activeElement.value"), "urgent")       # the choice they made keeps the keyboard
        self.assertTrue(self.ev(self.tab, "document.getElementById('ph-quiet').click(); document.getElementById('ph-quiet').disabled"))    # until the board has answered
        self.until(self.tab, "!document.getElementById('ph-quiet').disabled")
        self.assertEqual(self.held().get("quiet"), "")
        self.assertEqual(self.ev(self.tab, "[...document.querySelectorAll('#phone input')].map(i => i.checked)"), [False, True, False])
        self.ev(self.tab, "window.confirm = m => { window.asked = m; return false; }; true")
        self.click("Use a new code")
        self.assertIn("no alerts until it scans the new one", self.ev(self.tab, "window.asked"))
        self.assertEqual(self.held()["ntfy_topic"], name)       # they thought better of it
        self.ev(self.tab, "window.confirm = () => true; true")
        self.click("Use a new code")
        self.until(self.tab, WORDS + ".includes('This is the new code')")
        new = self.held()["ntfy_topic"]
        self.assertNotEqual(new, name)
        self.assertIn(new, self.ev(self.tab, WORDS))
        self.assertNotIn(name, self.ev(self.tab, "document.documentElement.outerHTML"))
        self.click("Turn off")
        self.until(self.tab, "!!document.querySelector('#phone') && " + WORDS + ".includes('Turn on again')")
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone Off")
        self.assertEqual((self.held()["on"], self.held()["ntfy_topic"]), (False, new))
        self.click("Turn on again")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        self.assertIn(new, self.ev(self.tab, WORDS))
        self.click("Close")
        self.until(self.tab, "!" + OPEN)

    def test_a_test_that_does_not_go_says_why_and_stays(self):
        self.start()
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        self.answer = OSError("down")
        self.click("Send a test alert")
        self.until(self.tab, "!document.getElementById('ph-err').hidden")
        self.assertIn("could not reach ntfy.sh", self.ev(self.tab, "document.getElementById('ph-err').textContent"))
        self.assertTrue(self.ev(self.tab, "!!document.querySelector('#phone .ph-qr svg path')"))
        self.assertFalse(self.ev(self.tab, "[...document.querySelectorAll('#phone button')].find(b => b.textContent === 'Send a test alert').disabled"))

    def test_on_a_phone_the_code_fits_and_a_link_opens_the_app(self):
        self.open(self.KEY, size=(390, 844), script="Object.defineProperty(navigator, 'userAgent', { get: () => 'Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/131 Mobile' });")
        self.until(self.tab, ROW + " !== null")
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN)
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        name = self.held()["ntfy_topic"]
        self.assertEqual(self.ev(self.tab, "document.querySelector('#phone ol a').getAttribute('href')"), f"ntfy://ntfy.sh/{name}?display=ftask")
        self.assertTrue(self.ev(self.tab, "document.documentElement.scrollWidth <= innerWidth"))
        box = self.ev(self.tab, "(r => [r.width, r.left, r.right])(document.querySelector('#phone .ph-qr').getBoundingClientRect())")
        self.assertGreaterEqual(box[0], 180)                     # big enough for a camera
        self.assertTrue(box[1] >= 0 and box[2] <= 390)
        sizes = self.ev(self.tab, "[...document.querySelectorAll('#phone button')].filter(b => b.offsetParent).map(b => b.getBoundingClientRect().height)")
        self.assertTrue(all(h >= 44 for h in sizes), sizes)
        self.shot("p3-phone")

    def test_set_up_by_hand_it_says_so_and_a_choice_hands_it_to_the_board(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "my-own-long-topic-name", "server": "https://ntfy.home.example"}))
        self.start()
        words = self.ev(self.tab, WORDS)
        for w in ("set up in the file alerts.json", "my-own-long-topic-name", "Use another server", "https://ntfy.home.example"):
            self.assertIn(w, words)
        self.assertEqual(self.ev(self.tab, "[...document.querySelectorAll('#phone input[type=radio]')].map(i => i.checked)"), [False, False])
        self.ev(self.tab, "document.querySelector('#phone input[value=all]').click(); true")
        self.until(self.tab, "document.querySelector('#phone .ph-said').textContent === 'Saved.'")
        self.assertEqual((self.held()["what"], self.held()["server"]), ("all", "https://ntfy.home.example"))
        self.assertNotIn("set up in the file", self.ev(self.tab, WORDS))

    def test_in_streaming_mode_there_is_no_row_and_the_open_box_closes(self):
        self.start()
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        name = self.held()["ntfy_topic"]
        self.ev(self.tab, "document.getElementById('ph-close').click(); document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.until(self.tab, "!!document.querySelector('.card')")
        self.assertIsNone(self.ev(self.tab, ROW))
        self.assertFalse(self.ev(self.tab, OPEN))
        self.assertNotIn(name, self.ev(self.tab, "document.documentElement.outerHTML"))
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")        # a press that gets through all the same
        self.assertFalse(self.ev(self.tab, OPEN))
        self.ev(self.tab, "window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream')")
        self.assertEqual(self.until(self.tab, ROW), "Alerts on my phone On")

    def test_switched_to_streaming_while_the_box_is_open(self):
        self.start()
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        name = self.held()["ntfy_topic"]
        self.ev(self.tab, "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'S', code: 'KeyS', altKey: true, shiftKey: true, bubbles: true })); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.assertFalse(self.ev(self.tab, OPEN))
        self.assertNotIn(name, self.ev(self.tab, "document.documentElement.outerHTML"))

    def on(self):
        self.start(script=COUNT)
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        return self.held()["ntfy_topic"]

    def press(self, *texts):
        """Press these buttons of the box one straight after the other; says which of them could be pressed."""
        return self.ev(self.tab, "window.confirm = () => true; %s.map(t => { const b = [...document.querySelectorAll('#phone button')].find(b => b.textContent.trim() === t); "
                                 "const can = !!b && !b.disabled; if (b) b.click(); return can; })" % json.dumps(list(texts)))

    def test_two_presses_one_after_the_other_do_one_thing(self):
        name = self.on()
        self.wait = threading.Event()
        self.assertEqual(self.press("Use a new code", "Turn off", "Send a test alert"), [True, False, False])
        self.assertTrue(self.ev(self.tab, "[...document.querySelectorAll('#phone input')].every(i => i.disabled)"))
        self.assertFalse(self.ev(self.tab, "document.getElementById('ph-close').disabled"))
        self.wait.set()
        self.until(self.tab, WORDS + ".includes('This is the new code')")
        held = self.held()
        self.assertEqual((held["on"], held["ntfy_topic"] != name), (True, True))       # the page and the file say the same
        self.assertIn(held["ntfy_topic"], self.ev(self.tab, WORDS))
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone On")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.press("Turn off"), [True])                               # and the next press counts again
        self.until(self.tab, WORDS + ".includes('Turn on again')")

    def test_closed_while_a_change_is_on_its_way(self):
        self.on()
        self.wait = threading.Event()
        self.assertEqual(self.press("Turn off"), [True])
        self.ev(self.tab, "document.getElementById('phone').close(); true")
        self.until(self.tab, "document.getElementById('ph-body').childElementCount === 0")     # the box is emptied when its `close` is told
        self.wait.set()
        self.until(self.tab, ROW + " === 'Alerts on my phone Off'")                    # the menu says what is so
        self.assertEqual(self.held()["on"], False)
        self.assertEqual(self.ev(self.tab, "[%s, document.getElementById('ph-body').childElementCount, document.getElementById('ph-err').hidden, "
                                           "!!document.activeElement.closest('#phone')]" % OPEN), [False, 0, True, False])
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")       # and the box opens again as ever
        self.until(self.tab, OPEN + " && " + WORDS + ".includes('Turn on again')")

    def test_opened_again_while_a_change_is_on_its_way(self):
        self.on()
        self.wait = threading.Event()
        self.assertEqual(self.press("Turn off"), [True])
        self.ev(self.tab, "document.getElementById('phone').close(); true")
        self.until(self.tab, "!" + OPEN)
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")       # the board still says On: the file is not written yet
        self.until(self.tab, OPEN + " && !!document.querySelector('#phone .ph-qr svg path')")
        self.assertTrue(self.ev(self.tab, "[...document.querySelectorAll('#ph-body button, #ph-body input, #ph-acts button:not(#ph-close)')].every(x => x.disabled)"))
        self.assertEqual(self.press("Use a new code", "Turn off"), [False, False])     # nothing to press until the first change has answered
        answered = self.ev(self.tab, "window.phonePosts")
        self.wait.set()
        self.until(self.tab, "window.phonePosts > %d" % answered)
        self.until(self.tab, OPEN + " && " + WORDS + ".includes('Turn on again')")       # the answer counts, not what was read while it was on its way
        self.assertEqual((self.held()["on"], self.ev(self.tab, ROW)), (False, "Alerts on my phone Off"))
        self.assertEqual(self.press("Turn on again"), [True])
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        self.assertEqual(self.held()["on"], True)

    def test_a_file_the_board_cannot_use_says_that_on_makes_a_new_name(self):
        self.file.parent.mkdir()
        self.file.write_text(json.dumps({"ntfy_topic": "a name the old way took too"}))
        self.start()
        self.assertIn("a name or a server this board cannot use", self.ev(self.tab, WORDS))
        self.click("Turn on")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        self.assertRegex(self.held()["ntfy_topic"], "^ftask-")

    def test_streaming_begun_while_a_new_code_is_on_its_way(self):
        name = self.on()
        self.wait = threading.Event()
        self.assertEqual(self.press("Use a new code"), [True])
        self.ev(self.tab, "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'S', code: 'KeyS', altKey: true, shiftKey: true, bubbles: true })); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        answered = self.ev(self.tab, "window.phonePosts")
        self.wait.set()
        self.until(self.tab, "window.phonePosts > %d" % answered)                      # the answer, with the new name in it, has reached the page
        new = self.held()["ntfy_topic"]
        self.assertNotEqual(new, name)
        self.settles(lambda: self.ev(self.tab, "[%s, document.getElementById('ph-body').childElementCount]" % OPEN), [False, 0], timeout=3)   # and shows nothing
        html = self.ev(self.tab, "document.documentElement.outerHTML")
        self.assertTrue(name not in html and new not in html)
        self.assertIsNone(self.ev(self.tab, ROW))
        self.ev(self.tab, "window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream')")
        self.assertEqual(self.until(self.tab, ROW), "Alerts on my phone On")            # off air again, it reads what is so
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN + " && " + WORDS + ".includes(%s)" % json.dumps(new))

    def test_streaming_on_and_off_again_while_a_change_is_on_its_way(self):
        self.on()
        self.ev(self.tab, "(() => { const f = window.fetch; window.phoneGets = 0; window.fetch = function (u, o) { const p = f.apply(this, arguments); "
                          "if (String(u).includes('/api/phone') && !(o && o.method === 'POST')) p.then(() => { window.phoneGets++; }, () => { window.phoneGets++; }); "
                          "return p; }; })(); true")
        self.wait = threading.Event()
        self.assertEqual(self.press("Turn off"), [True])
        self.ev(self.tab, "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'S', code: 'KeyS', altKey: true, shiftKey: true, bubbles: true })); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        asked = self.ev(self.tab, "window.phoneGets")
        self.ev(self.tab, "window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream')")
        self.until(self.tab, "window.phoneGets > %d" % asked)                           # off air it asked about the phone; a change was on its way, so that was not taken
        self.settles(lambda: self.ev(self.tab, ROW), None, timeout=2)
        self.wait.set()
        self.assertEqual(self.until(self.tab, ROW + " === 'Alerts on my phone Off' && " + ROW), "Alerts on my phone Off", "the row is back, and says what is so")
        self.assertEqual(self.held()["on"], False)

    def test_the_name_is_not_shown_once_the_sign_in_has_ended(self):
        name = self.on()
        self.click("Close")
        self.until(self.tab, "!(%s)" % OPEN)
        self.srv.app.sessions.revoke(self.ev(self.tab, "localStorage.getItem('ftask_session')"))
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, "document.getElementById('signin').open || " + OPEN)       # the row asks to sign in, it does not open on what the page still knew
        self.assertEqual(self.ev(self.tab, "[%s, document.getElementById('signin').open]" % OPEN), [False, True])
        self.ev(self.tab, "document.getElementById('signin-cancel').click(); true")
        self.until(self.tab, "!document.getElementById('signin').open")
        self.settles(lambda: self.ev(self.tab, OPEN), False, timeout=2)
        self.assertEqual(self.ev(self.tab, "[document.documentElement.innerHTML.includes(%s), JSON.stringify(phone).includes(%s)]" % ((json.dumps(name),) * 2)), [False, False])

    def test_an_open_box_closes_when_a_press_finds_the_sign_in_has_ended(self):
        name = self.on()
        self.srv.app.sessions.revoke(self.ev(self.tab, "localStorage.getItem('ftask_session')"))
        self.assertEqual(self.press("Send a test alert"), [True])
        self.until(self.tab, "document.getElementById('signin').open")
        self.ev(self.tab, "document.getElementById('signin-cancel').click(); true")
        self.assertTrue(self.until(self.tab, "!(%s) && !document.documentElement.innerHTML.includes(%s)" % (OPEN, json.dumps(name))))
        self.assertEqual(self.sent, [])

    def test_a_board_that_is_not_the_real_one_has_no_row(self):
        del os.environ["FTASK_ALERTS"]
        self.open(self.KEY)
        self.until(self.tab, "!!document.querySelector('.card')")
        self.settles(lambda: self.ev(self.tab, ROW), None, timeout=3)
