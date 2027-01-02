"""Alerts on my phone, in a real headless Chrome: the row in the menu, the code a phone scans to be told with nothing installed on it,
the phones that are connected, the ntfy app as the other way, a test, the choices, and nothing of it in streaming mode."""
import base64
import hashlib
import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from urllib.parse import urlsplit

import helpers  # noqa: F401
from chromecase import CHROME
from test_board_page_e2e import CardCase
from ftask import alerts, push

SHOTS = os.environ.get("FTASK_SHOTS")
OPEN = "document.getElementById('phone').open"
WORDS = "document.getElementById('phone').innerText"
# counts the answers to the page's changes of the alerts as they reach it
COUNT = ("(() => { const f = window.fetch; window.phonePosts = 0; window.fetch = function (u, o) { const p = f.apply(this, arguments); "
         "if (String(u).includes('/api/phone') && o && o.method === 'POST') p.then(() => { window.phonePosts++; }, () => { window.phonePosts++; }); return p; }; })();")
ROW = "(b => b.hidden ? null : b.innerText.replace(/\\s+/g, ' ').trim())(document.getElementById('phone-open'))"


class Took:
    def __init__(self, body=b""):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


class PhoneBox(CardCase):
    """The box of the alerts, with no real server behind it: what would go out is kept."""

    def setUp(self):
        super().setUp()
        self.file = self.tmp / "config" / "alerts.json"
        was = os.environ.get("FTASK_ALERTS")
        os.environ["FTASK_ALERTS"] = str(self.file)
        self.addCleanup(lambda: os.environ.pop("FTASK_ALERTS", None) if was is None else os.environ.__setitem__("FTASK_ALERTS", was))
        self.sent, self.answer = [], None
        self.box, self.asked = {}, []                   # the page's server: what a phone left there by the code's name, and what the board asked it
        self.services = {}                              # what an alert service answers for one address, when not that it took the alert
        real = urllib.request.OpenerDirector.open

        def never_out(opener, req, *a, **kw):           # no test reaches a real server: what would go out is kept here
            if urlsplit(req if isinstance(req, str) else req.full_url).hostname == "127.0.0.1":
                return real(opener, req, *a, **kw)
            if "/api/phone/" in req.full_url:
                self.asked.append(req)
                token = req.full_url.rsplit("/", 1)[1]
                secret = (req.get_header("Authorization") or "")[len("Bearer "):]
                if push.b64(hashlib.sha256(secret.encode()).digest())[:32] != token or (req.get_method() == "GET" and token not in self.box):
                    raise urllib.error.HTTPError(req.full_url, 404, "no", {}, None)
                return Took(b"" if req.get_method() == "DELETE" and (self.box.pop(token, None) or True) else self.box[token])
            self.sent.append(req)
            answer = self.services.get(req.full_url, self.answer)
            if answer:
                raise answer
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

    def ntfy(self):
        """The other way: through the ntfy app."""
        self.click("Use the ntfy app instead")
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path')")
        return self.held()["ntfy_topic"]


@unittest.skipUnless(CHROME, "Chrome is not installed")
class PhonePage(PhoneBox):
    """Through the ntfy app."""

    def test_through_the_ntfy_app_turn_on_connect_test_choose_and_turn_off(self):
        self.open(self.KEY)
        self.assertEqual(self.until(self.tab, ROW), "Alerts on my phone Off")
        self.assertIn("alerts", self.ev(self.tab, "document.getElementById('menu-btn').getAttribute('aria-label')"))
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN)
        words = self.ev(self.tab, WORDS)
        for w in ("when an agent needs you", "There is nothing to install", "There is something for you on your board.", "Never a title"):
            self.assertIn(w, words)
        self.assertFalse(self.file.exists())                    # looking at it changes nothing
        self.shot("p1-off")
        self.assertEqual(self.ev(self.tab, "[...document.querySelectorAll('#ph-acts button')].map(b => b.textContent + (b.classList.contains('primary') ? '*' : ''))"),
                         ["Turn on*", "Use the ntfy app instead", "Close"])
        name = self.ntfy()
        self.assertNotIn("via", self.held())
        words = self.ev(self.tab, WORDS)
        for w in ("Alerts are on, through the ntfy app.", "Install the free app ntfy", "scan this code", name, "like a password", "Everything that needs me", "Quiet from 22:00 to 07:00",
                  "only a fixed sentence", "never sends a title", "Alerts no longer need an app on the phone."):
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
        self.ntfy()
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
        name = self.ntfy()
        self.assertEqual(self.ev(self.tab, "document.querySelector('#phone ol a').getAttribute('href')"), f"ntfy://ntfy.sh/{name}?display=ftask")
        self.assertTrue(self.ev(self.tab, "document.documentElement.scrollWidth <= innerWidth"))
        box = self.ev(self.tab, "(r => [r.width, r.left, r.right])(document.querySelector('#phone .ph-qr').getBoundingClientRect())")
        self.assertGreaterEqual(box[0], 180)                     # big enough for a camera
        self.assertTrue(box[1] >= 0 and box[2] <= 390)
        sizes = self.ev(self.tab, "[...document.querySelectorAll('#phone button')].filter(b => b.offsetParent).map(b => b.getBoundingClientRect().height)")
        self.assertTrue(all(h > 43.9 for h in sizes), sizes)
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
        name = self.ntfy()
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
        name = self.ntfy()
        self.ev(self.tab, "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'S', code: 'KeyS', altKey: true, shiftKey: true, bubbles: true })); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.assertFalse(self.ev(self.tab, OPEN))
        self.assertNotIn(name, self.ev(self.tab, "document.documentElement.outerHTML"))

    def on(self):
        self.start(script=COUNT)
        return self.ntfy()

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
        self.assertIn("a name or a server for the ntfy app that this board cannot use", self.ev(self.tab, WORDS))
        self.ntfy()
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


FCM = "https://fcm.googleapis.com/fcm/send/"
APPLE = "https://web.push.apple.com/"
LINK = "(e => e && e.textContent)(document.querySelector('#phone details.ph-link code'))"
ACTS = "[...document.querySelectorAll('#ph-acts button')].map(b => b.textContent + (b.classList.contains('primary') ? '*' : ''))"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class PushPage(PhoneBox):
    """With nothing installed on the phone: the code, the phone that comes, the phones that are connected."""

    def code(self, press="Turn on"):
        """Press for a code; the name the phone will leave its address under at the page's server."""
        self.click(press)
        self.until(self.tab, "!!document.querySelector('#phone .ph-qr svg path') && !!(%s)" % LINK)
        link = self.ev(self.tab, LINK)
        self.assertRegex(link, r"^https://ftask\.dev/phone/[-_A-Za-z0-9]{32}\.[-_A-Za-z0-9]{87}/$")
        return link.split("/phone/")[1].split(".")[0]

    def comes(self, token, endpoint=FCM + "one", kind="android", found="connected"):
        """The phone opened the page and allowed alerts; the board looks and finds it."""
        self.box[token] = json.dumps({"endpoint": endpoint, "kind": kind}).encode()
        self.assertEqual(self.srv.app.phone.collect(), found)

    def test_turn_on_scan_connected_test_another_phone_forget_and_off(self):
        self.start()
        token = self.code()
        words = self.ev(self.tab, WORDS)
        for w in ("Connect your phone", "Scan this code with your phone\u2019s camera", "Turn on alerts", "Waiting for your phone", "Nothing is installed on the phone",
                  "The page is on ftask.dev", "good for half an hour"):
            self.assertIn(w, words)
        self.assertIsNone(self.ev(self.tab, "document.querySelector('#phone ol a')"))    # the link to press is for a board open on the phone itself
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone Off")              # not on until a phone has come
        self.assertEqual(self.ev(self.tab, ACTS), ["Close*", "Cancel"])
        held = self.held()
        self.assertEqual((set(held), held["push"]["phones"]), ({"push"}, []))
        self.assertNotIn(held["push"]["key"], self.ev(self.tab, "document.documentElement.outerHTML"))     # the signing key never leaves the board
        self.assertEqual(self.ev(self.tab, "document.querySelectorAll('#phone script, #phone [onclick], #phone foreignObject').length"), 0)
        self.assertEqual(self.ev(self.tab, "[document.activeElement.className, document.getElementById('phone').scrollTop]"), ["ph-said", 0])
        self.shot("q1-code")
        self.comes(token)
        self.until(self.tab, WORDS + ".includes('Your phone is connected. A first alert is on its way to it.')")      # the open box finds out by itself
        self.assertEqual([(r.get_method(), r.full_url, r.data) for r in self.sent], [("POST", FCM + "one", b"")])     # the first alert: nothing in it
        self.assertEqual(self.box, {})                                                   # the page's server was told to forget the address
        words = self.ev(self.tab, WORDS)
        for w in ("Connected phone", "Android phone, since ", "Send a test alert", "Connect another phone", "Everything that needs me"):
            self.assertIn(w, words)
        self.assertNotIn("ftask.dev/phone/", self.ev(self.tab, "document.documentElement.outerHTML"))       # the used code is gone from the page
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone On")
        self.assertEqual(self.ev(self.tab, ACTS), ["Close*", "Turn off"])
        self.assertEqual(self.ev(self.tab, "document.activeElement.className"), "ph-said")
        held = self.held()
        self.assertEqual((held["via"], held["on"], held["what"], [x["endpoint"] for x in held["push"]["phones"]]), ("push", True, "all", [FCM + "one"]))
        self.shot("q2-connected")
        self.click("Send a test alert")
        self.until(self.tab, WORDS + ".includes('A test is on its way')")
        self.assertEqual([r.full_url for r in self.sent], [FCM + "one"] * 2)
        self.ev(self.tab, "document.querySelector('#phone input[value=urgent]').click(); true")
        self.until(self.tab, "document.querySelector('#phone .ph-said').textContent === 'Saved.'")
        self.assertEqual(self.held()["what"], "urgent")
        token2 = self.code("Connect another phone")
        self.assertNotEqual(token2, token)
        words = self.ev(self.tab, WORDS)
        self.assertIn("Connect another phone", words)
        self.assertEqual(self.ev(self.tab, ACTS), ["Close*", "Turn off", "Take the code back"])
        self.comes(token2, APPLE + "two", "iphone")
        self.until(self.tab, WORDS + ".includes('Connected phones')")
        self.assertIn("iPhone, since ", self.ev(self.tab, WORDS))
        self.assertEqual(self.held()["what"], "urgent")                                  # a second phone changes nothing else
        self.shot("q3-two")
        first = self.held()["push"]["phones"][0]["id"]
        self.ev(self.tab, "window.confirm = m => { window.asked = m; return true; }; true")
        self.assertTrue(self.ev(self.tab, "(b => { b.click(); return true; })(document.querySelector('#phone [data-k=\"forget-%s\"]'))" % first))
        self.until(self.tab, WORDS + ".includes('That phone gets no more alerts from this board.')")
        self.assertIn("Forget this phone?", self.ev(self.tab, "window.asked"))
        self.assertEqual([x["endpoint"] for x in self.held()["push"]["phones"]], [APPLE + "two"])
        self.assertNotIn("Android phone", self.ev(self.tab, WORDS))
        self.click("Turn off")
        self.until(self.tab, WORDS + ".includes('Turn on again')")
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone Off")
        self.assertEqual(self.ev(self.tab, ACTS), ["Turn on again*", "Connect another phone", "Use the ntfy app instead", "Close"])
        self.assertEqual((self.held()["on"], len(self.held()["push"]["phones"])), (False, 1))
        self.click("Turn on again")
        self.until(self.tab, WORDS + ".includes('Connected phone')")
        self.assertEqual((self.held()["on"], self.ev(self.tab, ROW)), (True, "Alerts on my phone On"))

    def test_cancel_takes_the_code_back(self):
        self.start()
        token = self.code()
        self.click("Cancel")
        self.until(self.tab, WORDS + ".includes('No code is out now.')")
        self.assertEqual(self.ev(self.tab, ACTS), ["Turn on*", "Use the ntfy app instead", "Close"])
        self.assertIsNone(self.ev(self.tab, LINK))
        self.box[token] = json.dumps({"endpoint": FCM + "late", "kind": "android"}).encode()
        self.assertEqual(self.srv.app.phone.collect(), "none")                           # a phone that comes with it now is not looked for
        self.assertEqual((self.sent, self.ev(self.tab, ROW)), ([], "Alerts on my phone Off"))

    def test_a_code_whose_time_is_up_says_so(self):
        self.start()
        self.code()
        clock = self.srv.app.phone.clock
        self.srv.app.phone.clock = lambda: clock() + alerts.PAIR_FOR + 1
        self.until(self.tab, WORDS + ".includes('That code is no longer good. Make a new one to connect a phone.')")
        self.assertEqual(self.ev(self.tab, ACTS), ["Turn on*", "Use the ntfy app instead", "Close"])
        self.assertIsNone(self.ev(self.tab, LINK))

    def test_a_phone_the_board_does_not_send_to_is_told_in_the_box(self):
        self.start()
        token = self.code()
        self.comes(token, "https://alerts.example/one", found="refused")
        self.until(self.tab, "!!document.querySelector('#ph-body p.err')")
        self.assertIn("an alert service this board does not send to", self.ev(self.tab, "document.querySelector('#ph-body p.err').textContent"))
        self.assertEqual((self.sent, self.box), ([], {}))                                # nothing went to that address, and the page's server forgot it
        self.assertTrue(self.ev(self.tab, "!!document.querySelector('#phone .ph-qr svg path')"))       # the code is still good for a second try
        self.comes(token, FCM + "ok")
        self.until(self.tab, WORDS + ".includes('Your phone is connected.')")

    def test_from_the_ntfy_app_to_no_app(self):
        self.start()
        name = self.ntfy()
        token = self.code("Connect my phone without ntfy")
        self.assertIn("Until your phone is connected, alerts keep going to the ntfy app.", self.ev(self.tab, WORDS))
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone On")
        self.comes(token)
        self.until(self.tab, WORDS + ".includes('Your phone is connected.')")
        held = self.held()
        self.assertEqual((held["via"], held["on"], held["ntfy_topic"]), ("push", True, name))     # the name is kept, for the way back
        words = self.ev(self.tab, WORDS)
        self.assertNotIn(name, words)
        self.assertNotIn("ntfy", words)

    def test_on_a_phone_the_code_and_its_address_fit(self):
        self.open(self.KEY, size=(390, 844), script="Object.defineProperty(navigator, 'userAgent', { get: () => 'Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/131 Mobile' });")
        self.until(self.tab, ROW + " !== null")
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN)
        self.code()
        self.assertEqual(self.ev(self.tab, "(a => [a.href, a.target, a.rel, a.textContent])(document.querySelector('#phone ol a'))"),      # the board is open on the phone itself
                         [self.ev(self.tab, LINK), "_blank", "noopener noreferrer", "Open the page here"])
        self.ev(self.tab, "document.querySelector('#phone details.ph-link').open = true; true")
        self.assertTrue(self.ev(self.tab, "document.documentElement.scrollWidth <= innerWidth"))
        self.assertTrue(self.ev(self.tab, "(d => d.scrollWidth <= d.clientWidth)(document.getElementById('phone'))"))
        box = self.ev(self.tab, "(r => [r.width, r.left, r.right])(document.querySelector('#phone .ph-qr').getBoundingClientRect())")
        self.assertGreaterEqual(box[0], 180)                     # big enough for a camera
        self.assertTrue(box[1] >= 0 and box[2] <= 390)
        sizes = self.ev(self.tab, "[...document.querySelectorAll('#phone button')].filter(b => b.offsetParent).map(b => b.getBoundingClientRect().height)")
        self.assertTrue(all(h > 43.9 for h in sizes), sizes)
        self.shot("q4-phone")

    def test_in_streaming_mode_the_code_is_not_shown(self):
        self.start()
        self.code()
        link = self.ev(self.tab, LINK)
        self.ev(self.tab, "document.dispatchEvent(new KeyboardEvent('keydown', { key: 'S', code: 'KeyS', altKey: true, shiftKey: true, bubbles: true })); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.assertFalse(self.ev(self.tab, OPEN))
        self.settles(lambda: self.ev(self.tab, "document.documentElement.outerHTML.includes(%s)" % json.dumps(link.split("/phone/")[1][:32])), False, timeout=5)
        self.assertNotIn("pairing", self.srv.app.phone.page(True))                       # what the board answers on air has no code in it

    def test_the_box_opened_again_with_a_code_out_still_finds_the_phone(self):
        self.start()
        token = self.code()
        self.click("Close")
        self.until(self.tab, "!" + OPEN)
        self.ev(self.tab, "document.getElementById('phone-open').click(); true")
        self.until(self.tab, OPEN + " && !!document.querySelector('#phone .ph-qr svg path')")
        self.assertEqual(self.ev(self.tab, LINK).split("/phone/")[1].split(".")[0], token)      # the same code, still good
        self.comes(token)
        self.until(self.tab, WORDS + ".includes('Your phone is connected.')")
        self.assertIn("If none arrives, press Forget and connect it again.", self.ev(self.tab, WORDS))

    def test_the_box_says_when_the_phone_has_come_and_the_first_alert_is_tried(self):
        self.start()
        token = self.code()
        self.ev(self.tab, "[...document.querySelectorAll('#ph-acts button')].find(b => b.textContent === 'Cancel').focus(); true")
        self.services[FCM + "one"] = urllib.error.HTTPError(FCM + "one", 410, "no", {}, None)       # an address just made is not always known there yet
        self.comes(token, found="failed")
        self.until(self.tab, WORDS + ".includes('Your phone has answered. Sending it a first alert')")
        self.assertEqual(self.ev(self.tab, "document.activeElement.textContent"), "Cancel")       # drawn again, the keyboard is where it was
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone Off")
        del self.services[FCM + "one"]
        clock = self.srv.app.phone.clock
        self.srv.app.phone.clock = lambda: clock() + alerts.PAIR_AGAIN[0]
        self.assertEqual(self.srv.app.phone.collect(), "connected")
        self.until(self.tab, WORDS + ".includes('Your phone is connected.')")

    def two(self):
        self.start()
        self.comes(self.code())
        self.until(self.tab, WORDS + ".includes('Your phone is connected.')")
        self.comes(self.code("Connect another phone"), APPLE + "two", "iphone")
        self.until(self.tab, WORDS + ".includes('Connected phones')")
        del self.sent[:]

    def test_a_test_that_reaches_one_phone_of_two_says_so(self):
        self.two()
        self.services[APPLE + "two"] = urllib.error.HTTPError(APPLE + "two", 503, "no", {}, None)
        self.click("Send a test alert")
        self.until(self.tab, WORDS + ".includes('A test is on its way to 1 of 2 phones.')")
        self.assertIn("One could not be reached: web.push.apple.com answered with error 503.", self.ev(self.tab, WORDS))
        self.assertEqual(len(self.held()["push"]["phones"]), 2)

    def settled(self):
        """The phones were connected a while ago: "gone" is believed now (alerts.NEW_FOR)."""
        raw = self.held()
        for x in raw["push"]["phones"]:
            x["at"] -= alerts.NEW_FOR
        alerts.config_path().write_text(json.dumps(raw), encoding="utf-8")

    def test_a_test_that_finds_a_phone_gone_takes_it_off_the_list_and_says_so(self):
        self.two()
        self.settled()
        self.services[APPLE + "two"] = urllib.error.HTTPError(APPLE + "two", 410, "no", {}, None)
        self.click("Send a test alert")
        self.until(self.tab, WORDS + ".includes('A test is on its way to 1 of 2 phones.')")
        words = self.ev(self.tab, WORDS)
        self.assertIn("A phone was taken off the list: it no longer takes alerts from this board", words)
        self.assertNotIn("iPhone, since", words)
        self.assertIn("Android phone, since", words)
        self.assertEqual([x["endpoint"] for x in self.held()["push"]["phones"]], [FCM + "one"])

    def test_a_test_that_finds_the_only_phone_gone_says_to_connect_it_again(self):
        self.start()
        self.comes(self.code())
        self.until(self.tab, WORDS + ".includes('Your phone is connected.')")
        self.settled()
        self.services[FCM + "one"] = urllib.error.HTTPError(FCM + "one", 410, "no", {}, None)
        self.click("Send a test alert")
        self.until(self.tab, "!document.getElementById('ph-err').hidden")
        self.assertIn("no longer takes alerts from this board", self.ev(self.tab, "document.getElementById('ph-err').textContent"))
        self.assertEqual(self.ev(self.tab, ACTS), ["Turn on*", "Use the ntfy app instead", "Close"])     # the list is as the board has it now
        self.assertEqual(self.ev(self.tab, ROW), "Alerts on my phone Off")
