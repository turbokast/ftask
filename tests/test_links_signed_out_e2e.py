"""A link opened while signed out asks for the sign-in and then opens, in a real headless Chrome (founder's quality bar, first audit).
Also the frame's sizes there: one top bar on a tablet, the height for the task on a phone held sideways. Skipped without Chrome."""
import json
import unittest
import urllib.error
import urllib.request

import helpers  # noqa: F401
from ftask import server
from chromecase import CHROME
import test_form_token_e2e as ft

PASSPHRASE = ft.PASSPHRASE


class SignInPageTests(unittest.TestCase):
    def test_the_link_is_kept_and_cannot_break_out(self):
        page = server.sign_in_page('/x/shop/list?a=1&b="><script>x</script>').decode()
        self.assertIn('content="0;url=/?next=%2Fx%2Fshop%2Flist%3Fa%3D1%26b%3D%22%3E%3Cscript%3E', page)
        self.assertNotIn("<script>", page)
        self.assertIn('url=/"', server.sign_in_page("/x/" + "a" * 3000).decode())


@unittest.skipUnless(CHROME, "Chrome is not installed")
class SignedOutLinkTests(ft.FormTokenUiTests):
    # the base class's own tests run in its own file
    locals().update({n: None for n in dir(ft.FormTokenUiTests) if n.startswith("test_")})

    def open(self, path):
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        tab.call("Page.navigate", url=self.base + path)
        self.until(tab, "document.getElementById('signin') && document.getElementById('signin').open")
        return tab

    def test_still_401_for_a_program(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.base + "/x/shop/list")
        self.assertEqual(e.exception.code, 401)
        self.assertNotIn("secret customer", e.exception.read().decode())

    def test_signs_in_and_carries_on(self):
        for path in ("/x/ask", "/x/shop/list?a=1&b=two%20words"):
            with self.subTest(path):
                tab = self.open(path)
                self.sign_in_here_now(tab)
                self.until(tab, "document.readyState === 'complete' && location.pathname + location.search === %s" % json.dumps(path))
                self.assertFalse(self.ev(tab, "!!sessionStorage.getItem('ftask_next')"))
                self.ev(tab, "localStorage.removeItem('ftask_session'); 1")
                tab.call("Network.clearBrowserCookies")

    def sign_in_here_now(self, tab):
        self.ev(tab, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true" % json.dumps(PASSPHRASE))

    def test_cancel_forgets_the_link(self):
        tab = self.open("/x/ask")
        self.ev(tab, "document.getElementById('signin-cancel').click(); 1")
        self.until(tab, "!sessionStorage.getItem('ftask_next') && location.pathname === '/'")

    def test_only_the_boards_own_links(self):
        for bad in ("https://evil.example/x/", "//evil.example/x/", "/\\evil.example", "javascript:alert(1)", "/account", "/x/a\\b", "/api/logout"):
            with self.subTest(bad):
                tab = self.open("/?next=" + urllib.request.quote(bad, safe=""))
                self.sign_in_here_now(tab)
                self.until(tab, "document.querySelector('#empty b') && !document.getElementById('signin').open")
                self.assertEqual(self.ev(tab, "location.origin + location.pathname"), self.base + "/")
                self.ev(tab, "localStorage.removeItem('ftask_session'); 1")

    def test_no_circle_when_cookies_are_blocked(self):
        tab = self.open("/x/ask")
        self.ev(tab, "sessionStorage.setItem('ftask_went', JSON.stringify(['/x/ask', Date.now()])); 1")
        tab.call("Page.navigate", url=self.base + "/?next=%2Fx%2Fask")
        self.until(tab, "document.getElementById('signin') && document.getElementById('signin').open")
        self.sign_in_here_now(tab)
        self.until(tab, "document.getElementById('toast').textContent.includes('blocking cookies')")
        self.assertEqual(self.ev(tab, "location.pathname"), "/")

    def test_tablet_bar_and_sideways_phone(self):
        self.store.upsert({"project": "P", "title": "T", "key": "k", "why": "w " * 300, "steps": [{"text": "one"}]}, "t")
        tab = self.new_tab("about:blank")
        tab.call("Emulation.setDeviceMetricsOverride", width=768, height=1024, deviceScaleFactor=1, mobile=True)
        self.sign_in(tab)
        self.until(tab, "document.querySelectorAll('#list .row').length === 1")
        self.assertLess(self.ev(tab, "document.getElementById('side').offsetHeight"), 70)
        self.assertTrue(self.ev(tab, "document.getElementById('menu-btn').click(), document.getElementById('sign-out').getBoundingClientRect().height >= 44"))
        tab.call("Emulation.setDeviceMetricsOverride", width=844, height=390, deviceScaleFactor=1, mobile=True)
        self.ev(tab, "document.querySelector('#list .row a').click(); 1")
        self.until(tab, "!!document.querySelector('.card .actions')")
        self.assertEqual(self.ev(tab, "getComputedStyle(document.querySelector('.card .actions')).position"), "static")
        self.until(tab, "document.getElementById('side').offsetHeight === 0")      # Chrome on Windows needs a moment after the turn
        # a low but wide window keeps its sidebar, and Previous, 1 of 1 and Next stay on one line on a laptop
        tab.call("Emulation.setDeviceMetricsOverride", width=1280, height=480, deviceScaleFactor=1, mobile=False)
        self.assertGreater(self.ev(tab, "document.getElementById('tab-todo').getBoundingClientRect().height"), 40)
        for w in (1180, 1280, 1330):
            tab.call("Emulation.setDeviceMetricsOverride", width=w, height=800, deviceScaleFactor=1, mobile=False)
            self.assertEqual(self.ev(tab, "document.getElementById('pg-next').offsetTop - document.getElementById('pg-prev').offsetTop"), 0, w)

    def test_the_menu_opens_under_its_button_and_escape_closes_only_it(self):
        self.store.upsert({"project": "P", "title": "T", "key": "k"}, "t")
        tab = self.new_tab("about:blank")
        tab.call("Emulation.setDeviceMetricsOverride", width=768, height=1024, deviceScaleFactor=1, mobile=False)
        self.sign_in(tab)
        self.until(tab, "document.querySelectorAll('#list .row').length === 1")
        self.ev(tab, "document.querySelector('#list .row a').click(); 1")
        self.until(tab, "!!document.querySelector('.card')")
        under = "document.getElementById('tools').matches(':popover-open') && document.getElementById('tools').getBoundingClientRect().top >= document.getElementById('menu-btn').getBoundingClientRect().bottom"
        self.ev(tab, "document.getElementById('menu-btn').click(); document.getElementById('sign-out').focus(); 1")
        self.assertTrue(self.ev(tab, under + " && document.getElementById('menu-btn').getBoundingClientRect().top < 40"))
        self.ev(tab, "document.documentElement.style.fontSize = '32px'; 1")         # the bar gets a second line while the menu is open
        self.until(tab, under + " && document.getElementById('menu-btn').getBoundingClientRect().top > 40")
        for kind in ("keyDown", "keyUp"):
            tab.call("Input.dispatchKeyEvent", type=kind, key="Escape", code="Escape", windowsVirtualKeyCode=27)
        self.until(tab, "!document.getElementById('tools').matches(':popover-open')")
        self.assertIn("task=", self.ev(tab, "location.hash"))

    def test_the_same_link_twice(self):
        tab = self.open("/x/ask")
        self.sign_in_here_now(tab)
        self.until(tab, "location.pathname === '/x/ask' && document.readyState === 'complete' && !sessionStorage.getItem('ftask_went')")
        tab.call("Page.navigate", url=self.base + "/?next=%2Fx%2Fask")
        self.until(tab, "location.pathname === '/x/ask' && document.readyState === 'complete'")


if __name__ == "__main__":
    unittest.main()
