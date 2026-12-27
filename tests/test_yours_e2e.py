"""Make it yours in a real headless Chrome: proposal, preview, use, undo, the lists, and what a change can never touch."""
import base64
import json
import os
import re
import time
import unittest

import helpers  # noqa: F401
from chromecase import CHROME
import test_first_use_e2e as first
from ftask import yours

SHOTS = os.environ.get("FTASK_SHOTS")
GREEN = {"look": "dark", "colours": {"dark": {"background": "#0a1f14", "accent": "#7fd1a0"}}, "lists": [{"name": "Quick ones", "max_minutes": 5}], "open_on": "Quick ones"}
PAPER = "getComputedStyle(document.body).backgroundColor"
APPROVE = ("(()=>{const e=document.querySelector('.approve-step'),o=[];for(const x of [e,...e.querySelectorAll('*')]){const s=getComputedStyle(x);"
           "o.push([x.tagName,s.color,s.backgroundColor,s.backgroundImage,s.borderTopColor,s.font,s.display,s.visibility,s.opacity,s.width].join('|'))}return o.join('\\n')})()")


@unittest.skipUnless(CHROME, "Chrome is not installed")
class YoursPages(first.FirstUseTests):
    def shot(self, tab, name):
        if SHOTS:
            with open(os.path.join(SHOTS, name + ".png"), "wb") as f:
                f.write(base64.b64decode(tab.call("Page.captureScreenshot")["data"]))

    def start(self, change=GREEN, frag="#view=todo", **kw):
        self.board()
        for i, (p, m) in enumerate((("Shop", 3), ("Shop", 40), ("Home", 5), ("Home", None))):
            self.store.upsert({"key": f"t/{i}", "project": p, "title": f"Task {i}", "minutes": m}, actor="shop/claude")
        self.card = yours.propose(self.store, change, "You asked for dark green and a list of quick ones.", "shop/claude")["task"] if change else None
        tab, _ = self.open(frag, **kw)
        self.until(tab, "!!document.querySelector('#list .row')")
        return tab

    def click(self, tab, text, where="document"):
        self.assertTrue(self.until(tab, "(()=>{const b=[...%s.querySelectorAll('button')].find(b=>b.offsetParent!==null&&b.textContent.trim()===%s);if(!b||b.disabled)return false;b.click();return true})()"
                                   % (where, json.dumps(text))))

    def rows(self, tab):
        return self.ev(tab, "[...document.querySelectorAll('#list .row')].map(r=>r.innerText.match(/Task \\d|Look at a change/)?.[0]).join()")

    def test_preview_use_and_undo_on_a_phone(self):
        tab = self.start()
        before = self.ev(tab, PAPER)
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % self.card["id"])
        self.until(tab, "!!document.querySelector('.yours-what')")
        words = self.ev(tab, "document.querySelector('.yours-what').innerText")
        for w in ("Always dark", "background #0a1f14", "“Quick ones”: To do, 5 minutes or less", "Your list “Quick ones”"):
            self.assertIn(w, words)
        self.assertFalse(self.ev(tab, "document.querySelector('.card').innerText.includes('Mark done')"))
        self.assertTrue(self.ev(tab, "document.documentElement.scrollWidth <= innerWidth"))
        self.shot(tab, "y1-card")
        self.click(tab, "Preview")
        self.until(tab, PAPER + " === 'rgb(10, 31, 20)'")
        self.assertEqual(self.ev(tab, "document.getElementById('list-h').textContent"), "Quick ones")
        self.assertEqual(self.rows(tab).count("Task"), 2)
        self.shot(tab, "y2-preview")
        self.assertEqual(yours.page(self.store)["css"], "")               # nothing is stored by a preview
        self.assertIsNone(self.ev(tab, "localStorage.getItem('ftask_look')"))
        self.click(tab, "Stop preview")
        self.until(tab, PAPER + " === %s && !!document.querySelector('.yours-what')" % json.dumps(before))
        self.click(tab, "Preview")
        self.until(tab, "!document.getElementById('yours-bar').hidden")
        self.click(tab, "Use it", "document.getElementById('yours-bar')")
        self.until(tab, "document.getElementById('yours-bar').hidden && !!localStorage.getItem('ftask_look')")
        self.assertEqual(self.ev(tab, PAPER), "rgb(10, 31, 20)")
        self.assertEqual(self.store.get(self.card["id"])["status"], "done")
        self.assertEqual(self.ev(tab, "document.querySelector('meta[name=theme-color]').content"), "#0a1f14")
        tab.call("Page.navigate", url=self.ev(tab, "location.origin + '/'"))        # the plain address opens on their list
        self.until(tab, "document.readyState==='complete' && (document.getElementById('list-h')||{}).textContent === 'Quick ones'")
        self.shot(tab, "y3-used")
        tab.call("Page.navigate", url=self.ev(tab, "location.origin + '/x/ask'"))
        self.until(tab, "document.readyState==='complete' && !!document.querySelector('.pf-main')")
        self.assertEqual(self.ev(tab, PAPER), "rgb(10, 31, 20)")
        self.shot(tab, "y4-ask")
        tab.call("Page.navigate", url=self.ev(tab, "location.origin + '/#view=todo'"))
        self.until(tab, "document.readyState==='complete' && !!document.querySelector('#list .row')")
        self.ev(tab, "document.getElementById('yours-open').click(); true")
        self.assertIn("Always dark", self.ev(tab, "document.getElementById('y-now').innerText"))
        self.shot(tab, "y5-window")
        self.click(tab, "Back to the original")
        self.until(tab, PAPER + " === " + json.dumps(before))
        self.click(tab, "Undo the last change")
        self.until(tab, PAPER + " === 'rgb(10, 31, 20)'")
        self.click(tab, "Undo the last change")
        self.until(tab, PAPER + " === " + json.dumps(before))
        self.assertTrue(self.ev(tab, "document.getElementById('y-undo').hidden"))
        self.assertEqual(self.ev(tab, "document.getElementById('y-err').hidden"), True)

    def test_leave_it_tells_the_agent(self):
        tab = self.start(frag="#view=todo", width=1300, height=850)
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % self.card["id"])
        self.shot(tab, "y6-desk-card")
        self.click(tab, "Leave as is")
        self.until(tab, "!document.querySelector('.yours-what')")
        t = self.store.get(self.card["id"])
        self.assertEqual((t["status"], t["answers"][0]), ("done", [yours.LEAVE]))
        self.assertEqual(yours.page(self.store)["css"], "")

    def test_a_newer_proposal_ends_the_preview_of_the_old_one(self):
        tab = self.start(frag="#view=todo", width=1300, height=850)
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % self.card["id"])
        self.click(tab, "Preview")
        self.until(tab, PAPER + " === 'rgb(10, 31, 20)'")
        self.shot(tab, "y7-desk-preview")
        yours.propose(self.store, {"look": "light"}, "Changed my mind.", "shop/claude")
        self.until(tab, "document.getElementById('yours-bar').hidden", timeout=20)
        self.assertEqual(yours.page(self.store)["css"], "")

    def test_a_message_not_sent_is_not_lost(self):
        tab = self.start(frag="#view=todo", width=1300, height=850)
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % self.card["id"])
        self.until(tab, "!!document.querySelector('.yours-what')")
        typing = "(()=>{const q=document.querySelector('.card .chat textarea');q.focus();q.value=%s;q.dispatchEvent(new Event('input',{bubbles:true}));return true})()"
        self.ev(tab, typing % json.dumps("Yes but make it lighter"))
        for b in ("Use it", "Leave as is"):
            self.click(tab, b, "document.querySelector('.card')")
            self.assertTrue(self.until(tab, "[...document.querySelectorAll('.not-closed')].some(p=>!p.hidden&&p.textContent.includes('did not send it'))"), b)
            self.assertEqual(self.store.get(self.card["id"])["status"], "open")
        self.click(tab, "Preview")
        self.until(tab, "!document.getElementById('yours-bar').hidden")
        self.click(tab, "Use it", "document.getElementById('yours-bar')")
        self.assertTrue(self.until(tab, "document.getElementById('yours-bar').hidden && (document.querySelector('.card .chat textarea')||{}).value==='Yes but make it lighter'"))
        self.assertEqual((self.store.get(self.card["id"])["status"], yours.page(self.store)["css"]), ("open", ""))
        self.ev(tab, typing % '""')
        self.click(tab, "Use it", "document.querySelector('.card')")
        self.until(tab, "!!localStorage.getItem('ftask_look')")
        self.assertEqual(self.store.get(self.card["id"])["status"], "done")

    def test_on_air_it_cannot_be_decided(self):
        tab = self.start()
        tab.call("Page.navigate", url=self.ev(tab, "location.origin + '/?stream=1#view=todo&task=%s'" % self.card["id"]))
        self.assertTrue(self.until(tab, "document.readyState==='complete' && (document.querySelector('.card')||{innerText:''}).innerText.includes('Switch streaming mode off')"))
        self.assertEqual(self.ev(tab, "[...document.querySelectorAll('.card .actions button, .card .steps')].filter(b=>b.offsetParent).length"), 0)
        s = json.dumps(self.srv.app.sessions.create())
        for path, body in (("status", {"status": "done"}), ("answer", {"index": 0, "chosen_idx": [0], "seen": {"rev": "x"}}), ("step", {"index": 0, "done": True, "seen": {"rev": "x"}})):
            got = self.ev(tab, "fetch('/api/tasks/%s/%s', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Ftask-Session': %s, 'X-Ftask-Stream': '1', "
                               "'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}, body: %s}).then(r => r.text())" % (self.card["id"], path, s, json.dumps(json.dumps(body))))
            self.assertIn("switch streaming mode off first", got)
        t = self.store.get(self.card["id"])
        self.assertEqual((t["status"], t["answers"], yours.outcome(self.store, t)), ("open", {}, "waiting for the human"))

    def test_the_other_tab_says_what_happened(self):
        tab = self.start(frag="#view=todo", width=1300, height=850)
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % self.card["id"])
        self.click(tab, "Preview")
        self.until(tab, "!document.getElementById('yours-bar').hidden")
        yours.act(self.store, "use", yours.page(self.store)["ask"]["id"])
        self.assertTrue(self.until(tab, "document.getElementById('toast').textContent.includes('you decided this in another tab')", timeout=20))

    def test_the_card_says_what_would_change_from_the_board_as_it_is_now(self):
        tab = self.start(change=None, frag="#view=todo", width=1300, height=850)
        yours.propose(self.store, {"look": "dark"}, "Dark.", "shop/claude")
        yours.act(self.store, "use", yours.page(self.store)["ask"]["id"])
        card = yours.propose(self.store, {"open_on": "waiting"}, "Open on Waiting.", "shop/claude")["task"]
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % card["id"])
        what = "(document.querySelector('.yours-what')||{innerText:''}).innerText"
        self.assertTrue(self.until(tab, what + ".includes('Waiting')", timeout=20))
        self.assertNotIn("Always dark", self.ev(tab, what))
        yours.act(self.store, "original", seen_set=yours.page(self.store)["set"])         # in another tab
        self.assertTrue(self.until(tab, what + ".includes('Always dark')", timeout=20))

    def test_the_list_is_brought_up_to_date_while_they_are_in_the_card(self):
        tab = self.start(change=None, frag="#view=todo", width=1300, height=850)
        yours.propose(self.store, {"look": "dark"}, "Dark.", "shop/claude")
        yours.act(self.store, "use", yours.page(self.store)["ask"]["id"])
        card = yours.propose(self.store, {"open_on": "waiting"}, "Open on Waiting.", "shop/claude")["task"]
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % card["id"])
        what = "(document.querySelector('.yours-what')||{innerText:''}).innerText"
        self.assertTrue(self.until(tab, what + ".includes('Waiting')", timeout=20))
        self.ev(tab, "document.querySelector('.card .chat textarea').focus(); true")
        yours.act(self.store, "original", seen_set=yours.page(self.store)["set"])         # in another tab
        self.assertTrue(self.until(tab, what + ".includes('Always dark')", timeout=20))
        self.assertTrue(self.ev(tab, "document.activeElement.matches('.chat textarea')"))
        time.sleep(1.6)                                         # a press right under a list that has just changed is not taken
        self.click(tab, "Use it", "document.querySelector('.card')")
        self.assertTrue(self.until(tab, "!!localStorage.getItem('ftask_look')", timeout=20))
        self.assertEqual(yours.record(self.store)["now"], {"look": "dark", "open_on": "waiting"})

    def test_a_proposal_that_the_board_already_follows_says_so(self):
        tab = self.start(change=None, frag="#view=todo", width=1300, height=850)
        for change in ({"look": "dark"}, {"look": "light"}):
            yours.propose(self.store, change, "Asked.", "shop/claude")
            yours.act(self.store, "use", yours.page(self.store)["ask"]["id"])
        card = yours.propose(self.store, {"look": "dark"}, "Dark again.", "shop/claude")["task"]
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % card["id"])
        self.assertTrue(self.until(tab, "(document.querySelector('.yours-what')||{innerText:''}).innerText.includes('Always dark')", timeout=20))
        yours.act(self.store, "undo", seen_set=yours.page(self.store)["set"])            # in another tab
        self.assertTrue(self.until(tab, "document.querySelector('.yours-what').innerText.includes('like that already')", timeout=20))
        self.click(tab, "Use it", "document.querySelector('.card')")
        self.assertTrue(self.until(tab, "(document.querySelector('.card .not-closed')||{textContent:''}).textContent.includes('just now')", timeout=20))
        self.assertEqual(self.store.get(card["id"])["status"], "open")
        time.sleep(1.6)
        self.click(tab, "Use it", "document.querySelector('.card')")
        self.assertTrue(self.until(tab, "document.getElementById('toast').textContent.includes('like that already')", timeout=20))

    def test_a_press_on_words_that_are_out_of_date_changes_nothing(self):
        tab = self.start(change=None, frag="#view=todo", width=1300, height=850)
        yours.propose(self.store, {"look": "dark"}, "Dark.", "shop/claude")
        yours.act(self.store, "use", yours.page(self.store)["ask"]["id"])
        card = yours.propose(self.store, {"open_on": "waiting"}, "Open on Waiting.", "shop/claude")["task"]
        self.ev(tab, "location.hash='#view=todo&task=%s'; true" % card["id"])
        what = "(document.querySelector('.yours-what')||{innerText:''}).innerText"
        self.assertTrue(self.until(tab, what + ".includes('Waiting')", timeout=20))
        self.ev(tab, "(()=>{const f=window.fetch;window.held=true;window.fetch=(u,o)=>held&&(!o||!o.method||o.method==='GET')?new Promise(r=>setTimeout(()=>r(f(u,o)),held?1500:0)):f(u,o)})(); true")
        yours.act(self.store, "original", seen_set=yours.page(self.store)["set"])         # this tab has not read it yet
        self.click(tab, "Use it", "document.querySelector('.card')")
        self.assertTrue(self.until(tab, "(document.querySelector('.card .not-closed')||{textContent:''}).textContent.includes('Look again')", timeout=20))
        self.assertEqual((yours.record(self.store)["now"], self.store.get(card["id"])["status"]), ({}, "open"))
        self.assertTrue(self.ev(tab, "(()=>{const b=[...document.querySelectorAll('.card .actions button')].find(x=>x.textContent==='Use it'),r=b.getBoundingClientRect();"
                                     "return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===b})()"))          # nothing lies over it
        self.assertTrue(self.until(tab, what + ".includes('Always dark')", timeout=20))
        self.ev(tab, "window.held=false; true")
        time.sleep(1.6)                                         # a press right under a list that has just changed is not taken
        self.click(tab, "Use it", "document.querySelector('.card')")
        self.assertTrue(self.until(tab, "!!localStorage.getItem('ftask_look')", timeout=20))
        self.assertEqual(yours.record(self.store)["now"], {"look": "dark", "open_on": "waiting"})

    def test_an_approval_looks_the_same_whatever_is_set(self):
        self.board()
        t = self.store.upsert({"key": "t/mail", "project": "Shop", "title": "Mail Ann", "minutes": 2, "kind": "approve", "steps": [
            {"text": "Approve this mail", "approve": True, "to": "ann@example.com", "subject": "Hello", "value": "Dear Ann,\nyes."}]}, actor="shop/claude")["task"]
        tab, _ = self.open("#view=todo&task=" + t["id"], width=1300, height=850)
        for scheme, changes in (("dark", ({}, GREEN, {"look": "device", "colours": {"dark": {"background": "#2a0a0a", "accent": "#ff9c8a"}}})),
                                ("light", ({}, {"look": "device", "colours": {"light": {"background": "#ffe9f1", "accent": "#a8174f"}}}, dict(GREEN, look="light", colours={"light": {"background": "#e3f5e9"}})))):
            tab.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            seen = []
            for i, c in enumerate(changes):
                self.store.set_pref(yours.PREF, {"rev": yours.rev(self.store) + 1, "now": yours.settle({}, c)})
                tab.call("Page.reload")
                self.until(tab, "document.readyState==='complete' && document.querySelectorAll('.approve-step .btn').length === 3")
                if c:
                    self.until(tab, "!!localStorage.getItem('ftask_look')")
                self.until(tab, "[...document.querySelectorAll('.approve-step .btn')].some(b => !b.disabled)")
                self.shot(tab, f"y8-approve-{scheme}-{i}")
                seen.append(re.sub(r"^LI\|.*", lambda m: "|".join(m[0].split("|")[:2]), self.ev(tab, APPROVE)))        # the plate under it is ours to add
            self.assertEqual(seen[0], seen[1], scheme)
            self.assertEqual(seen[0], seen[2], scheme)

    def test_signed_out_and_on_air_nothing_of_theirs_shows(self):
        tab = self.start()
        yours.act(self.store, "use", yours.page(self.store)["ask"]["id"])
        yours.propose(self.store, {"look": "light"}, "Another one.", "shop/claude")
        self.until(tab, "!!localStorage.getItem('ftask_look')", timeout=20)
        self.assertNotIn("Quick ones", self.ev(tab, "fetch('/').then(r => r.text())"))           # served before the sign-in
        self.assertEqual(self.ev(tab, "fetch('/api/yours').then(r => r.status)"), 401)
        tab.call("Page.navigate", url=self.ev(tab, "location.origin + '/?stream=1'"))
        self.until(tab, "document.readyState==='complete' && !!document.querySelector('#list .row')")
        self.assertNotIn("Quick ones", self.ev(tab, "document.documentElement.outerHTML"))
        self.assertEqual(self.ev(tab, "document.querySelectorAll('.yours-what').length"), 0)
        self.assertEqual(self.ev(tab, "getComputedStyle(document.getElementById('yours-open')).display"), "none")
        s = json.dumps(self.srv.app.sessions.create())
        self.assertEqual(self.ev(tab, "fetch('/api/yours', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Ftask-Session': %s, 'X-Ftask-Stream': '1', "
                                      "'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content}, body: '{\"do\": \"undo\"}'}).then(r => r.status)" % s), 403)


for _n in [n for n in dir(first.FirstUseTests) if n.startswith("test")]:       # they run in their own file
    setattr(YoursPages, _n, None)

if __name__ == "__main__":
    unittest.main()
