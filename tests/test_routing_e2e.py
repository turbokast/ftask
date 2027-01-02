"""Choosing who does an ask, the defaults page and where the board opens, in a real headless Chrome."""
import base64
import json
import os
import unittest

import helpers  # noqa: F401
from chromecase import CHROME
from test_first_use_e2e import FirstUseTests as _First
from ftask import ask, routing

SHOTS = os.environ.get("FTASK_SHOTS")


@unittest.skipUnless(CHROME, "Chrome is not installed")
class RoutingPages(_First):
    def shot(self, tab, name):
        if SHOTS:
            with open(os.path.join(SHOTS, name + ".png"), "wb") as f:
                f.write(base64.b64decode(tab.call("Page.captureScreenshot", captureBeyondViewport=True)["data"]))

    def page(self, path, **kw):
        self.board()
        tab, _ = self.open("#view=todo", **kw)
        self.go(tab, path)
        return tab

    def go(self, tab, path):
        tab.call("Page.navigate", url=f"http://localhost:{self.srv.server_address[1]}{path}")
        self.until(tab, "document.readyState === 'complete' && location.pathname === %s && !!document.querySelector('[name=_ftoken]') && performance.getEntriesByType('resource').some(r => r.name.includes('/api/form-token') && r.responseStatus === 200)" % json.dumps(path.split("?")[0]))

    def fits(self, tab):
        self.assertTrue(self.ev(tab, "document.documentElement.scrollWidth <= innerWidth"))

    def test_defaults_then_an_ask_by_kind_then_an_override(self):
        tab = self.page("/x/ask/defaults")
        self.fits(tab)
        self.shot(tab, "defaults-phone")
        self.ev(tab, "document.querySelector('[name=agent0]').value = 'Antigravity (AGY)'; document.querySelector('[name=effort0]').value = 'high'; "
                     "document.querySelector('[name=agent1]').value = 'Codex'; document.querySelector('[name=open_on]').value = 'ask'; document.querySelector('button.pri').click(); true")
        self.until(tab, "!!document.querySelector('.ok') && document.querySelector('[name=agent0]').value === 'Antigravity (AGY)'")
        self.assertEqual(routing.defaults(self.store)["kinds"][1]["agent"], "Codex")
        self.go(tab, "/x/ask")
        self.fits(tab)
        self.assertEqual(self.ev(tab, "document.querySelector('[name=who]').value"), "")            # Default is the one picked
        self.shot(tab, "ask-phone")
        self.ev(tab, "document.querySelector('textarea').value = 'Which rail card is cheapest?'; document.querySelector('[name=who]').value = 'kind:Research'; "
                     "document.querySelector('.more').open = true; document.querySelector('[name=effort]').value = 'low'; true")
        self.shot(tab, "ask-open-phone")
        self.ev(tab, "document.querySelector('button.pri').click(); true")
        self.until(tab, "!!document.body && document.body.innerText.includes('You chose: Antigravity (AGY), low effort')")
        self.fits(tab)
        t = self.store.asks(ask.key_prefix())[0]
        self.store.take(t["id"], "comparing three cards", actor="home/agy")
        self.until(tab, "(document.querySelector('#act') || {innerText: ''}).innerText.includes('home/agy is working on it: comparing three cards')")
        self.shot(tab, "thread-phone")
        self.go(tab, "/x/ask")
        self.shot(tab, "ask-list-phone")

    def test_a_refusal_keeps_every_choice(self):
        tab = self.page("/x/ask")
        self.ev(tab, "document.querySelector('textarea').value = 'words'; document.querySelector('[name=who]').value = 'agent:Codex'; document.querySelector('.more').open = true; "
                     "document.querySelector('[name=model]').value = 'two words'; document.querySelector('button.pri').click(); true")
        self.until(tab, "!(document.querySelector('#form-err') || {hidden: true}).hidden")
        self.assertEqual(self.ev(tab, "[document.querySelector('textarea').value, document.querySelector('[name=who]').value, document.querySelector('[name=model]').value, document.querySelector('.more').open]"),
                         ["words", "agent:Codex", "two words", True])

    def test_the_plain_address_opens_where_they_chose_and_a_link_to_a_view_stays(self):
        routing.save(self.store, ["Codex"], [], open_on="ask")
        self.board()
        tab, _ = self.open("#view=todo")
        self.assertEqual(self.ev(tab, "location.pathname"), "/")
        tab.call("Page.navigate", url=f"http://localhost:{self.srv.server_address[1]}/")
        self.until(tab, "location.pathname === '/x/ask' && document.readyState === 'complete' && !!document.querySelector('nav a')")
        self.ev(tab, "[...document.querySelectorAll('nav a')].find(a => a.textContent.includes('To do')).click(); true")
        self.until(tab, "location.pathname === '/' && !!document.querySelector('.row, .card')")

    def test_desktop(self):
        routing.save(self.store, routing.AGENTS, [{"kind": "Research", "agent": "Antigravity (AGY)", "effort": "high"}])
        tab = self.page("/x/ask/defaults", width=1280, height=900)
        self.shot(tab, "defaults-desk")
        self.go(tab, "/x/ask")
        self.shot(tab, "ask-desk")
        self.fits(tab)

    def test_a_card_says_who_is_on_it(self):
        self.board()
        t = self.store.get("t/a")
        self.store.add_message(t["id"], "which garage?")
        self.store.take(t["id"], "looking it up", actor="van/claude")
        tab, _ = self.open("#task=" + t["id"])
        self.until(tab, "!!document.querySelector('.chat .act') && document.querySelector('.chat .act').innerText.includes('van/claude is working on it: looking it up')")
        self.shot(tab, "card-phone")


for _n in [n for n in dir(_First) if n.startswith("test_") and n not in RoutingPages.__dict__]:
    setattr(RoutingPages, _n, None)          # its helpers only
del _First

if __name__ == "__main__":
    unittest.main()
