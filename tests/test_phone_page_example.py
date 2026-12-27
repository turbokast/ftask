"""examples/phone-page: the page a phone opens and its mailbox, as ftask.dev serves them. It is not run here (it is JavaScript for a
web host); these tests hold it to what the board does: the same alert services, the same codes, the same kinds of device, and the
half hour the reference promises."""
import json
import re
import unittest
from pathlib import Path

import helpers  # noqa: F401
from ftask import alerts, push

PAGE = Path(__file__).resolve().parent.parent / "examples" / "phone-page"
MAILBOX = (PAGE / "functions/api/phone/[token].js").read_text(encoding="utf-8")
SERVE = (PAGE / "functions/phone/[id]/index.js").read_text(encoding="utf-8")
HOSTS = ("fcm.googleapis.com", "updates.push.services.mozilla.com", "push.services.mozilla.com", "web.push.apple.com", "api.push.apple.com",
         "wns2-par02p.notify.windows.com", "db5p.notify.windows.com", "notify.windows.com", "evil.example", "fcm.googleapis.com.evil.example",
         "xfcm.googleapis.com", "push.apple.com.evil.example", "localhost", "127.0.0.1", "FCM.googleapis.com", "fcm.googleapis.com.", "")


class PhonePageExample(unittest.TestCase):
    def test_the_mailbox_takes_addresses_at_the_services_the_board_sends_to_and_no_others(self):
        theirs = re.compile(re.search(r"const SERVICES = /(.+)/;", MAILBOX)[1])
        for host in HOSTS:
            self.assertEqual(bool(theirs.fullmatch(host)), push.service(f"https://{host}/x") is not None, host)

    def test_the_page_is_served_for_the_codes_a_board_makes(self):
        ids = re.compile(re.search(r"const ID = /(.+)/", SERVE)[1])
        code = "t" * 32 + "." + push.public(push.new_key())
        self.assertTrue(ids.fullmatch(code))
        self.assertTrue(re.fullmatch(re.search(r"const TOKEN = /(.+)/;", MAILBOX)[1], "t" * 32))
        for bad in ("t" * 31 + "." + "k" * 87, "t" * 32 + "." + "k" * 86, "t" * 32 + "k" * 88, "../" + code, code + "/x"):
            self.assertFalse(ids.fullmatch(bad), bad)
        page = (PAGE / "public/phone/page.js").read_text(encoding="utf-8")
        self.assertIn(r"/^\/phone\/([A-Za-z0-9_-]{32})\.([A-Za-z0-9_-]{87})\/$/", page)

    def test_the_kinds_of_device_are_the_boards(self):
        self.assertEqual(tuple(json.loads(re.search(r"const KINDS = (\[.+\]);", MAILBOX)[1])), alerts.KINDS)

    def test_an_address_is_gone_within_the_half_hour_the_reference_promises(self):
        keep = int(re.search(r"const KEEP = (\d+);", MAILBOX)[1])
        every = int(re.search(r'crons = \["\*/(\d+) \* \* \* \*"\]', (PAGE / "sweep/wrangler.toml").read_text(encoding="utf-8"))[1])
        self.assertLessEqual(keep + every * 60, 1800)
        self.assertIn("DELETE FROM phone WHERE until <= ?", (PAGE / "sweep/sweep.js").read_text(encoding="utf-8"))
        self.assertGreaterEqual(alerts.PAIR_FOR, keep)             # a code is not good for less long than what it fetches

    def test_what_the_phone_shows_are_fixed_sentences(self):
        worker = (PAGE / "public/phone/sw.js").read_text(encoding="utf-8")
        self.assertIn("'There is something for you on your board.'", worker)
        self.assertNotIn("e.data", worker)                         # nothing a message could carry is shown

    def test_the_phone_leaves_something_new_each_time(self):
        self.assertIn("n: crypto.randomUUID()", MAILBOX)           # Phone.collect knows by it a new try from one it has refused

    def test_no_real_database_is_named(self):
        for name in ("wrangler.toml", "sweep/wrangler.toml"):
            self.assertIn('database_id = "PUT-THE-ID-OF-YOUR-DATABASE-HERE"', (PAGE / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
