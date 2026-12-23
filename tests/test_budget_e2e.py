"""The weekly-hours strip and the optional budget order in a real headless Chrome on its own debugging port (never the agent
browser on 9222/9223). Skipped when Chrome is not installed."""
import json
import os
import threading
import unittest
from datetime import datetime, timedelta, timezone

import helpers  # noqa: F401
from ftask import server
from ftask import store as st
from chromecase import CHROME, ChromeCase

LINES = {"lines": {"call": {"role": "earn", "group": "Phone products"}, "bet": {"role": "bet-active"}, "launch": {"role": "launch"}}}
BUDGET = {"weekly_hours": 30, "buckets": {
    "earn": {"share": 0.6, "roles": ["earn"], "label": "Paid work", "points": 40},
    "bets": {"share": 0.25, "roles": ["bet-active"], "label": "Bets", "points": 25},
    "launch_own": {"share": 0.15, "roles": ["launch", "own"], "label": "Launches and own projects", "points": 10}}}


@unittest.skipUnless(CHROME, "Chrome is not installed")
class BudgetUiCase(ChromeCase):
    def setUp(self):
        super().setUp()
        saved = {k: os.environ.get(k) for k in ("FTASK_BUDGET", "FTASK_LINES")}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v) for k, v in saved.items()])
        self.lines = self.tmp / "lines.json"
        self.lines.write_text(json.dumps(LINES))
        os.environ["FTASK_LINES"] = str(self.lines)
        self.budget_file = self.tmp / "budget.json"
        self.budget_file.write_text(json.dumps(BUDGET))
        os.environ["FTASK_BUDGET"] = str(self.budget_file)
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.bport = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        # priority order: Charlie, Alpha, Bravo, Delta. Budget order: Bravo, Delta, Alpha, and Charlie "later" (launch hours used up)
        for key, line, pri in (("alpha", None, 50), ("bravo", "call", 60), ("charlie", "launch", 10), ("delta", "bet", 70)):
            d = {"project": "P", "title": key.capitalize(), "key": key, "priority": pri, "minutes": 30, "steps": ["do it"]}
            if line:
                d["line"] = line
            self.store.upsert(d, actor="agent")
        cid = self.store.get("charlie")["id"]
        start = st.week_bounds()[0].astimezone(timezone.utc)
        c = st.connect(self.db)
        for i in range(70):   # 69 gaps of 4 minutes: 276 minutes against the launch bucket's 270
            st._event(c, cid, "founder", "step", {"index": 0}, at=(start + timedelta(hours=8, minutes=4 * i)).isoformat(
                timespec="milliseconds").replace("+00:00", "Z"))
        c.close()
        self.tab = None

    def open_board(self, query="", stored_order=None, ready="document.querySelectorAll('#list article.row').length >= 1"):
        self.tab = self.new_tab("about:blank")
        self.tab.call("Page.enable")
        # reading the board needs the human's sign-in: this tab starts signed in
        self.tab.call("Page.addScriptToEvaluateOnNewDocument",
                      source=f"sessionStorage.setItem('ftask_session', {json.dumps(self.srv.app.sessions.create())});")
        if stored_order:
            self.tab.call("Page.addScriptToEvaluateOnNewDocument", source=f"localStorage.setItem('ftask_order', {json.dumps(stored_order)});")
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/{query}")
        self.until(self.tab, "document.readyState==='complete' && " + ready)

    def js(self, expr):
        return self.ev(self.tab, expr)

    def titles(self, box="list"):
        return self.js(f"[...document.querySelectorAll('#{box} article.row .r-title')].map(h => h.textContent)")


class StripTests(BudgetUiCase):
    def test_strip_shows_a_bar_per_bucket_other_and_the_full_one_in_the_warning_colour(self):
        self.open_board(ready="!!document.getElementById('budget')")
        self.assertEqual(self.js("document.querySelectorAll('#budget .bb:not(.bb-other)').length"), 3)
        text = self.js("document.getElementById('budget').textContent")
        for needle in ("Paid work", "0.0 of 18.0 h", "Bets", "0.0 of 7.5 h", "Launches and own projects", "4.6 of 4.5 h"):
            self.assertIn(needle, text)
        full = self.js("[...document.querySelectorAll('#budget .bb.full .bb-label')].map(e => e.textContent)")
        self.assertEqual(full, ["Launches and own projects"])
        fills = self.js("[...document.querySelectorAll('#budget .bb-fill')].map(e => e.style.width)")
        self.assertEqual(fills[0], "0%")
        self.assertEqual(fills[2], "100%")
        colour = self.js("[getComputedStyle(document.querySelector('.bb:not(.full) .bb-fill')).backgroundColor, "
                         "getComputedStyle(document.querySelector('.bb.full .bb-fill')).backgroundColor]")
        self.assertNotEqual(colour[0], colour[1])
        self.assertEqual(self.js("document.querySelector('#budget .bb-other').textContent"), "Other0.0 h")   # label and hours, a line of its own
        # sits in the sidebar under the views and projects; the phone's menu has a copy without the id
        self.assertTrue(self.js("document.getElementById('budget').parentElement.id === 'budget-slot'"))
        self.assertEqual(self.js("document.querySelectorAll('#budget-menu .budget').length"), 1)

    def test_there_is_no_strip_and_no_toggle_without_a_budget(self):
        self.budget_file.write_text("{broken")
        self.open_board()
        # the order toggle stays for priority / kind; only its budget chip needs a budget
        self.until(self.tab, "!document.getElementById('order').hidden")
        self.assertFalse(self.js("!!document.getElementById('budget')"))
        self.assertTrue(self.js("document.getElementById('order-budget').hidden"))
        self.assertEqual(self.titles(), ["Charlie", "Alpha", "Bravo", "Delta"])

    def test_the_strip_is_not_drawn_on_air(self):
        self.open_board("?stream=1")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.assertFalse(self.js("!!document.getElementById('budget')"))
        self.assertTrue(self.js("document.getElementById('order').hidden"))


class OrderTests(BudgetUiCase):
    def test_default_is_priority_order_and_nothing_extra_shows(self):
        self.open_board(ready="!document.getElementById('order').hidden")
        self.assertEqual(self.titles(), ["Charlie", "Alpha", "Bravo", "Delta"])
        self.assertTrue(self.js("document.getElementById('later').hidden"))
        self.assertEqual(self.js("document.querySelectorAll('.qchip.rank:not([hidden])').length"), 0)
        self.assertEqual(self.js("document.getElementById('order-priority').getAttribute('aria-pressed')"), "true")

    def test_budget_order_uses_the_servers_rank_and_collapses_the_used_up_bucket(self):
        self.open_board(ready="!document.getElementById('order').hidden")
        self.js("document.getElementById('order-budget').click(); true")
        self.assertEqual(self.titles(), ["Bravo", "Delta", "Alpha"])
        self.assertEqual(self.titles("later-list"), ["Charlie"])
        self.assertFalse(self.js("document.getElementById('later').hidden"))
        self.assertFalse(self.js("document.getElementById('later').open"))   # collapsed
        self.assertIn("Later this week (budget used)", self.js("document.getElementById('later-sum').textContent"))
        why = self.js("[...document.querySelectorAll('#list .qchip.rank:not([hidden])')].map(e => e.textContent)")
        self.assertEqual(why[0], "rank 40: earn +40")
        self.assertEqual(self.js("localStorage.getItem('ftask_order')"), "budget")
        # the counts are untouched: nothing is hidden from To do's count
        self.assertEqual(self.js("document.getElementById('cnt-todo').textContent"), "4")
        # back to priority: exactly as before
        self.js("document.getElementById('order-priority').click(); true")
        self.assertEqual(self.titles(), ["Charlie", "Alpha", "Bravo", "Delta"])
        self.assertEqual(self.js("document.getElementById('later-list').children.length"), 0)
        self.assertEqual(self.js("localStorage.getItem('ftask_order')"), "priority")

    def test_kind_order_groups_like_asks_and_is_remembered(self):
        # approvals first, then decisions ... 'do' last; no kind after all kinds; priority inside a kind
        for key, kind in (("alpha", "do"), ("bravo", "approve"), ("charlie", None), ("delta", "approve")):
            self.store.upsert({"project": "P", "title": key.capitalize(), "key": key, "kind": kind, "tried": "x"}, actor="agent")
        self.open_board(ready="!document.getElementById('order').hidden")
        self.js("document.getElementById('order-kind').click(); true")
        self.assertEqual(self.titles(), ["Bravo", "Delta", "Alpha", "Charlie"])
        self.assertEqual(self.js("localStorage.getItem('ftask_order')"), "kind")
        self.assertEqual(self.js("document.getElementById('order-kind').getAttribute('aria-pressed')"), "true")

    def test_the_choice_is_remembered_in_local_storage(self):
        self.open_board(stored_order="budget", ready="!document.getElementById('order').hidden && !document.getElementById('later').hidden")
        self.assertEqual(self.titles(), ["Bravo", "Delta", "Alpha"])
        self.assertEqual(self.js("document.getElementById('order-budget').getAttribute('aria-pressed')"), "true")

    def test_search_still_finds_a_task_in_the_later_section(self):
        self.open_board(stored_order="budget", ready="!document.getElementById('later').hidden")
        self.js("(() => { const q = document.getElementById('q'); q.value = 'charlie'; q.dispatchEvent(new Event('input')); return true; })()")
        self.until(self.tab, "document.getElementById('later').open && document.querySelectorAll('#later-list article.row').length === 1")
        self.assertEqual(self.titles(), [])

    def test_the_open_task_stays_open_when_its_row_moves_to_later(self):
        # the list holds short rows and the open task has its own pane, so a task they are working in
        # cannot jump away under their hands: switching the order only moves its row, and the row shows it is the open one
        self.open_board("#task=charlie", stored_order="priority", ready="!!document.querySelector('#detail-body article.card')")
        self.js("document.querySelector('#detail-body input[type=checkbox]').focus(); true")
        self.js("document.getElementById('order-budget').click(); true")
        self.until(self.tab, "document.querySelectorAll('#later-list article.row').length === 1")
        self.assertEqual(self.js("document.querySelector('#detail-body h3').textContent"), "Charlie")
        self.assertTrue(self.js("document.getElementById('later').open"))       # the open task's row is shown, not folded away
        self.assertEqual(self.js("document.querySelector('#later-list article.row').getAttribute('aria-current')"), "true")
        self.assertTrue(self.js("document.querySelector('#detail-body').contains(document.activeElement)"))

if __name__ == "__main__":
    unittest.main()
