"""A dated file name (2026-12-31-weekly-sales-report-summary.md) or its full path in a message, note or answer is no password,
and everything that is one is refused as before, also right beside such a name. On the server, and in the page in a real Chrome."""
import json
import threading
import unittest

import helpers  # noqa: F401
from helpers import TempDbCase
from ftask import redact, server
from ftask import store as st
from chromecase import CHROME, ChromeCase

# assembled from pieces so no secret scanner flags this file
TOKENS = {
    "uuid": "3f6c2a1e-9b7d-4c2e-8f1a-5d6b7e8c9a0b",
    "hex32": "0123456789abcdef" * 2,
    "twitch": "k3x9q2m7v8w1z4t" + "6y5u0p2r8s7d3f1",
    "fly": "fo1_" + "ZZPROBE9b1cDe7FgHiJkLmNoPqRsTuVwXyZ0123",
    "github": "gh" + "p_" + "a1" * 18,
    "stripe": "sk_" + "live_" + "x" * 24,
    "jwt": "ey" + "J" + "hbGciOi.eyJzdWIiOiIx.c2ln",
    "bearer": "Bearer " + "abcdefghijklmnopqrstuvwxyz0123456789",
    "pem": "-----BEGIN " + "RSA PRIVATE KEY-----",
}
AWS = "wJalrXUtnFEMI/K7MDENG/bPxRfiCY" + "zzEXAMPLEKEY"

DATED = ("2026-12-31-weekly-sales-report-summary", "2026-12-22-1238-webshop-checkout-tests", "notes-from-the-webshop-tests-2026-12-31",
         "tests-from-2026-12-01-to-2026-12-31-web-shop",
         "2026-12-22-internationally-sales")                     # 15 letters
LONGEST = "2026-12-22-responsibilities-sales"                    # 16 letters, the longest word let through
NOT_DATED = ("2026-12-31-weekly-sales-report-summary-k3x9q2m7",  # one word that is no word
             "2026-12-31-weekly-sales-Report-summary",           # a capital
             "2026-12-31-weekly_sales-report-summary",           # an underscore
             "2026-13-31-weekly-sales-report-summary",           # no such month
             "2026-12-32-weekly-sales-report-summary",           # no such day
             "2026-12-31-2460-weekly-sales-report", "2026-12-31-1275-weekly-sales-report",     # no such time
             "2026-12-31-1238-1239-weekly-sales-report",         # two times
             "1826-12-31-weekly-sales-report-summary",           # no year of this age
             "1238-2026-12-31-weekly-sales-report",              # digits that are not a date's time
             "2026-12-31--weekly-sales-report-summary",          # an empty part
             "-2026-12-31-weekly-sales-report-summary",
             "2026-12-31-weekly-sales-report-summary-",
             "2026-12-31-abcdefghijklmnopq-sales-report",        # 17 letters
             "2026-12-31-weekly-sales-report-" + TOKENS["uuid"],
             "2026-12-31-weekly-sales-report-" + TOKENS["twitch"],
             "2026-12-31-weekly-sales-report-" + TOKENS["github"],
             TOKENS["fly"] + "-2026-12-31-sales-report")
DEEP = "/home/sam/projects/webshop/docs/reports/weekly/"
PATHS = tuple(t for name in DATED[:2] for t in (DEEP + name + ".md", "see ~" + DEEP[9:] + name + ".md, thanks", DEEP + "2026-12-31/" + name + ".md")) \
    + (DEEP + "2026-12-31", DEEP + "2026-12-31.md", "/Users" + DEEP[5:] + DATED[0] + ".md",                 # a Mac
       "/home/sam/responsibilities/webshop/reports/weekly/" + DATED[0], "docs/projects/webshop/reports/weekly/archive/" + DATED[0])
NOT_PATHS = (DEEP + "2026", DEEP + "2026-13-31", DEEP + "2026-12-31a", DEEP + "2026-12-31+a",
             DEEP + "abcdefghijklmnopq/2026-12-31", DEEP + "1826-12-31",
             *(DEEP + "2026-12-31/" + tok for tok in TOKENS.values()), DEEP + "2026-12-31/" + "aB3/" * 12,
             "/USERS" + DEEP[5:] + "2026-12-31", "/home/Users" + DEEP[5:] + "2026-12-31", "/Users/Sam" + DEEP[9:] + "2026-12-31",
             DEEP + "k3/2026-12-31", DEEP + "Ab/2026-12-31", DEEP + "a+b/2026-12-31",
             DEEP + TOKENS["twitch"] + "/2026-12-31-report", DEEP + "2026-12-31-" + TOKENS["fly"], AWS, AWS + "-2026-12-31")


class RuleTests(unittest.TestCase):
    def test_a_dated_file_name_is_not_a_token(self):
        for name in (*DATED, LONGEST):
            self.assertGreaterEqual(len(name), 32, name)          # shorter ones were never judged
            for text in (name, name + ".md", "Report: docs/reports/weekly/" + name + ".md, 7 faults fixed."):
                self.assertFalse(redact.looks_like_credential(text), text)

    def test_anything_else_in_the_run_and_it_is_refused_as_before(self):
        for run in NOT_DATED:
            for text in (run, "see " + run + ".md"):
                self.assertTrue(redact.looks_like_credential(text), text)

    def test_the_full_path_of_a_dated_file_is_not_a_token(self):
        for text in PATHS:
            self.assertFalse(redact.looks_like_credential(text), text)

    def test_a_path_with_anything_else_in_it_is_refused_as_before(self):
        for text in NOT_PATHS:
            self.assertTrue(redact.looks_like_credential(text), text)

    def test_every_token_is_refused_alone_and_beside_a_dated_file_name(self):
        for label, tok in TOKENS.items():
            self.assertTrue(redact.looks_like_credential("here it is " + tok + " thanks"), label)
            for sep in (" ", "\n", "/", ".", ","):
                self.assertTrue(redact.looks_like_credential(DATED[0] + sep + tok), label + repr(sep))
                self.assertTrue(redact.looks_like_credential(tok + sep + DATED[0]), label + repr(sep))

    def test_the_strict_check_and_the_stream_still_cover_a_dated_file_name(self):
        self.assertTrue(redact.looks_like_credential(DATED[0], strict=True))
        self.assertNotIn(DATED[0], redact.redact_text(DATED[0]))


class StoreTests(TempDbCase):
    def test_a_note_and_an_answer_with_the_path_are_kept_and_one_with_a_token_is_not(self):
        s = st.Store(self.db)
        t = s.upsert({"project": "P", "title": "t", "key": "k", "steps": ["x"]}, actor="agent")["task"]
        ask = s.upsert({"project": "P", "title": "q", "key": "q", "steps": [{"text": "Where is it?", "choices": ["Here", "There"]}]}, actor="agent")["task"]
        s.set_answer(ask["id"], 0, [], other=PATHS[0], actor="founder")
        self.assertEqual(s.get(ask["id"])["answers"], {0: [PATHS[0]]})
        with self.assertRaises(st.ValidationError):
            s.set_answer(ask["id"], 0, [], other=DATED[0] + "-" + TOKENS["twitch"], actor="founder")
        s.set_note(t["id"], "The report is " + PATHS[0], actor="agent")
        self.assertIn(PATHS[0], s.get(t["id"])["note"])
        with self.assertRaises(st.ValidationError):
            s.set_note(t["id"], "The report is " + DATED[0] + "-" + TOKENS["twitch"], actor="agent")
        self.assertIn(PATHS[0], s.get(t["id"])["note"])


@unittest.skipUnless(CHROME, "Chrome is not installed")
class PageTests(ChromeCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.store.upsert({"project": "Studio", "title": "Read the report", "key": "t/report", "steps": ["Read it"]}, actor="agent")
        session = self.srv.app.sessions.create()
        self.tab = self.new_tab("about:blank")
        self.tab.call("Page.enable")
        self.tab.call("Page.addScriptToEvaluateOnNewDocument", source=f"localStorage.setItem('ftask_session', {json.dumps(session)});")
        self.tab.call("Page.navigate", url=f"http://localhost:{self.srv.server_address[1]}/#task=t/report")
        self.until(self.tab, "document.readyState === 'complete' && !!document.querySelector('.chat textarea')")

    def send(self, text):
        self.ev(self.tab, "(() => { const t = document.querySelector('.chat textarea'); t.value = %s; t.dispatchEvent(new Event('input', { bubbles: true }));"
                          " document.querySelector('.chat .btn.primary').click(); return true; })()" % json.dumps(text))

    def said(self):
        return [m["text"] for m in self.store.get("t/report")["thread"]]

    def test_a_message_with_the_path_is_sent_and_one_with_a_token_is_not(self):
        text = "The report is " + PATHS[0]
        self.send(text)
        self.until(self.tab, f"document.querySelector('.chat').textContent.includes({json.dumps(text)}) && document.querySelector('.chat textarea').value === ''")
        helpers.eventually(lambda: self.said() == [text])
        self.assertEqual(self.said(), [text])
        self.send("and " + DATED[0] + "-" + TOKENS["twitch"])
        self.until(self.tab, "document.querySelector('.chat').textContent.includes('Not sent.')")
        self.assertEqual(self.said(), [text])

    def test_the_page_judges_every_text_as_the_server_does(self):
        texts = [*DATED, LONGEST, *PATHS, *NOT_DATED, *NOT_PATHS, *TOKENS.values(), *(DATED[0] + sep + tok for sep in " /-_" for tok in TOKENS.values())]
        judge = ("(() => { const d = JSON.parse(document.getElementById('cred').textContent), rx = d.shapes.map(([p, f]) => new RegExp(p, f)), url = new RegExp(d.url, 'g');"
                 f" return {json.dumps(texts)}.map(t => rx.some(r => r.test(t.replace(url, ' ')))); }})()")      # as looksSecret does
        self.assertEqual(self.ev(self.tab, judge), [redact.looks_like_credential(t) for t in texts])
