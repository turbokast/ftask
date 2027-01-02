"""Alerts on the phone with no app on it (alerts.Phone with push.py): the code for the phone, fetching its address from the page's
server, the first alert, several phones, what is told to which, and the routes. No test reaches a real server."""
import hashlib
import json
import os
import re
import stat
import threading
import urllib.error
from unittest import mock

from helpers import WINDOWS
from test_phone import NOON, PhoneCase
from ftask import alerts, push, server
from ftask import store as st

FCM = "https://fcm.googleapis.com/fcm/send/"
APPLE = "https://web.push.apple.com/"
LINK = re.compile(re.escape(alerts.PAGE) + r"/phone/([-_A-Za-z0-9]{32})\.([-_A-Za-z0-9]{87})/")


class Answer:
    def __init__(self, body=b""):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self.body if n < 0 else self.body[:n]


class PushCase(PhoneCase):
    """The page's server (self.box: what phones left there, by the code's name) and the alert services (self.services: what each address
    answers; nothing for an address means it takes the alert)."""

    def setUp(self):
        super().setUp()
        self.box, self.services, self.page_down = {}, {}, None

    def opener(self, req, timeout=None):
        self.sent.append(req)
        url = req.full_url
        if "/api/phone/" in url:
            if self.page_down:
                raise self.page_down
            token = url.rsplit("/", 1)[1]
            secret = req.get_header("Authorization")[len("Bearer "):]
            self.assertEqual(push.b64(hashlib.sha256(secret.encode()).digest())[:32], token)        # only who made the code can ask for it
            if req.get_method() == "DELETE":
                self.box.pop(token, None)
                return Answer()
            if token not in self.box:
                raise urllib.error.HTTPError(url, 404, "no", {}, None)
            return Answer(self.box[token])
        answer = self.services.get(url, self.answer)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "no", {}, None)
        if answer:
            raise answer
        return Answer()

    def code(self):
        page = self.p.act("pair", {})
        token, key = LINK.fullmatch(page["pairing"]["link"]).groups()
        return token, key, page

    def leave(self, token, endpoint, kind="android"):
        self.left = getattr(self, "left", 0) + 1            # the page's server marks each time with something new
        self.box[token] = json.dumps({"endpoint": endpoint, "kind": kind, "n": str(self.left)}).encode()

    def connect(self, endpoint=FCM + "one", kind="android"):
        token = self.code()[0]
        self.leave(token, endpoint, kind)
        self.assertEqual(self.p.collect(), "connected")
        del self.sent[:]
        return self.held()["push"]["phones"][-1]["id"]

    def card(self, key="k", **kw):
        return super().card(re.sub(r"\s", "-", key), **kw)

    def to(self, since=0):
        """Where the requests since then went, without the page's server."""
        return [r.full_url for r in self.sent[since:] if "/api/phone/" not in r.full_url]


class CodeTests(PushCase):
    def test_a_code_is_an_address_with_this_boards_key_and_changes_nothing_yet(self):
        self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False})
        token, shown, page = self.code()
        held = self.held()
        self.assertEqual(set(held), {"push"})                                   # not on, no way chosen: only the board's own key
        self.assertEqual((push.public(held["push"]["key"]), held["push"]["phones"]), (shown, []))
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual({k: page[k] for k in ("can", "on", "kept")}, {"can": True, "on": False, "kept": False})
        code = page["pairing"]
        self.assertEqual((code["host"], code["error"], code["left"]), ("ftask.dev", "", alerts.PAIR_FOR))
        self.assertTrue(code["qr"].startswith("<svg") and "<script" not in code["qr"])
        self.assertNotIn(held["push"]["key"], json.dumps(page))                 # the page never has the signing key
        self.assertEqual(self.sent, [])                                         # and nothing has gone anywhere
        self.assertIsNone(alerts.load(self.db))

    def test_codes_differ_and_the_key_stays(self):
        a, key_a, _ = self.code()
        b, key_b, _ = self.code()
        self.assertNotEqual(a, b)
        self.assertEqual(key_a, key_b)
        self.leave(a, FCM + "one")                                              # the first code is no longer asked for
        self.assertEqual(self.p.collect(), "waiting")
        self.assertTrue(self.sent[-1].full_url.endswith("/api/phone/" + b))

    def test_nothing_there_yet_then_the_code_runs_out(self):
        self.code()
        self.assertEqual(self.p.collect(), "waiting")
        self.assertEqual((self.sent[-1].get_method(), self.sent[-1].full_url[:len(alerts.PAGE) + 11]), ("GET", alerts.PAGE + "/api/phone/"))
        self.t += alerts.PAIR_FOR - 1
        self.assertEqual(self.p.page()["pairing"]["left"], 1)
        self.t += 1
        self.assertNotIn("pairing", self.p.page())
        n = len(self.sent)
        self.assertEqual(self.p.collect(), "over")
        self.assertEqual(self.p.collect(), "none")
        self.assertEqual(len(self.sent), n)                                     # and the page's server is not asked any more

    def test_the_phone_is_connected_gets_a_first_alert_and_is_written_down(self):
        self.card("before")
        token = self.code()[0]
        self.leave(token, FCM + "one", "android")
        self.assertEqual(self.p.collect(), "connected")
        asked, first, gone = self.sent
        self.assertEqual((asked.get_method(), first.get_method(), gone.get_method()), ("GET", "POST", "DELETE"))
        self.assertEqual((first.full_url, first.data), (FCM + "one", b""))      # the first alert: to the phone's address, with nothing in it
        held = self.held()
        self.assertTrue(first.get_header("Authorization").endswith(", k=" + push.public(held["push"]["key"])))
        self.assertEqual(self.box, {})                                          # the page's server has forgotten the address
        self.assertEqual((held["via"], held["on"], held["what"], held["since"]), ("push", True, "all", self.p._upto()))
        (phone,) = held["push"]["phones"]
        self.assertRegex(phone["id"], r"^[0-9a-f]{8}$")
        self.assertEqual({k: phone[k] for k in ("endpoint", "kind", "at")}, {"endpoint": FCM + "one", "kind": "android", "at": int(NOON)})
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        page = self.p.page()
        self.assertEqual(page, {"can": True, "on": True, "via": "push", "what": "all", "by_hand": False, "quiet": "22:00-07:00",
                                "phones": [{"id": phone["id"], "kind": "android", "at": int(NOON)}], "trouble": ""})
        self.assertNotIn("fcm.googleapis.com", json.dumps(page))                # the address is for the board alone
        self.assertEqual(self.p.collect(), "none")
        self.assertEqual(self.told(), 0)                                        # what was there before the phone is not news

    def test_what_comes_after_is_told_with_nothing_in_it(self):
        self.connect()
        self.card("after")
        self.assertEqual(self.told(), 1)
        (req,) = self.sent
        self.assertEqual((req.full_url, req.data, req.get_method()), (FCM + "one", b"", "POST"))
        self.assertNotIn("Secret title", json.dumps(dict(req.header_items())) + req.full_url)
        self.assertEqual(self.told(), 0)

    def test_an_address_that_is_no_alert_service_is_never_sent_to(self):
        token = self.code()[0]
        for bad in ("http://127.0.0.1:8080/admin", "https://evil.example/x", "https://fcm.googleapis.com.evil.example/x", "http://fcm.googleapis.com/x"):
            self.leave(token, bad)
            n = len(self.sent)
            self.assertEqual(self.p.collect(), "refused", bad)
            self.assertEqual([r.get_method() for r in self.sent[n:]], ["GET", "DELETE"])        # asked for, taken away, and nothing sent to it
            self.assertEqual(self.box, {})
            self.assertIn("alert service this board does not send to", self.p.page()["pairing"]["error"])
        self.assertEqual(self.held()["push"]["phones"], [])
        self.leave(token, FCM + "good")                                         # the code is still good: the phone tries with another browser
        self.assertEqual(self.p.collect(), "connected")

    def test_an_answer_that_is_not_what_the_page_writes_is_passed_over(self):
        token = self.code()[0]
        for body in (b"x" * 5000, b"[1, 2]", b"not json", b"{}", b'{"endpoint": ""}', b"\xff\xfe"):
            self.box[token] = body
            self.assertEqual(self.p.collect(), "waiting", body[:20])
        self.assertEqual(self.to(), [])

    def test_what_kind_of_device_is_one_of_a_few(self):
        for n, (kind, kept) in enumerate((("iphone", "iphone"), ("<script>alert(1)</script>", ""), (None, ""), ("ipad", "ipad"))):
            token = self.code()[0]
            self.box[token] = json.dumps({"endpoint": APPLE + str(n), "kind": kind}).encode()
            self.assertEqual(self.p.collect(), "connected")
            self.assertEqual(self.p.page()["phones"][-1]["kind"], kept)

    def test_a_first_alert_the_service_will_not_take_is_tried_again_and_then_refused(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        self.services[FCM + "one"] = 410                                        # an address just made is not always known there yet
        for wait in alerts.PAIR_AGAIN:
            self.assertEqual(self.p.collect(), "failed")
            self.assertTrue(self.p.page()["pairing"]["seen"])                   # the box says that the phone has come
            self.t += wait - 1
            self.assertEqual(self.p.collect(), "waiting")                       # not at once
            self.t += 1
        self.assertEqual(self.p.collect(), "refused")
        code = self.p.page()["pairing"]
        self.assertIn("did not take the first alert", code["error"])
        self.assertFalse(code["seen"])
        self.assertEqual(self.to().count(FCM + "one"), alerts.PAIR_TRIES)
        self.assertEqual(self.held()["push"]["phones"], [])
        self.assertIsNone(alerts.load(self.db))
        self.assertEqual(self.box, {})                                          # the page's server was told to forget the address
        n = len(self.sent)
        self.assertEqual(self.p.collect(), "waiting")
        self.assertEqual(self.to(n), [])

    def test_the_button_on_the_phone_pressed_again_after_a_refusal_is_a_new_try(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        self.services[FCM + "one"] = 410
        for wait in alerts.PAIR_AGAIN:
            self.assertEqual(self.p.collect(), "failed")
            self.t += wait
        self.assertEqual(self.p.collect(), "refused")
        del self.services[FCM + "one"]                                          # the service knows the address now
        self.leave(token, FCM + "one")                                          # and the phone leaves the same one again
        self.assertEqual(self.p.collect(), "connected")
        self.assertEqual([x["endpoint"] for x in self.held()["push"]["phones"]], [FCM + "one"])

    def test_an_address_the_pages_server_does_not_take_away_is_not_tried_for_ever(self):
        token = self.code()[0]
        self.leave(token, "https://alerts.example/one")

        def keeps(req, timeout=None):                                           # a page's server that does not do as it is told
            if req.get_method() == "DELETE":
                self.sent.append(req)
                raise urllib.error.HTTPError(req.full_url, 500, "no", {}, None)
            return self.opener(req)
        self.p.opener = keeps
        self.assertEqual(self.p.collect(), "refused")
        for _ in range(alerts.PAIR_ROUNDS + 2):
            self.assertEqual(self.p.collect(), "waiting")                       # the same one, still there: not looked at again
        self.assertIsNotNone(self.p.page().get("pairing"))                      # and not counted again
        self.assertEqual(self.to(), [])

    def test_so_many_refusals_end_the_code(self):
        token = self.code()[0]
        for n in range(alerts.PAIR_ROUNDS):
            self.assertIsNotNone(self.p.page().get("pairing"))
            self.leave(token, "https://alerts.example/%d" % n)
            self.assertEqual(self.p.collect(), "refused")
        self.assertNotIn("pairing", self.p.page())
        self.assertEqual(self.p.collect(), "none")
        self.assertEqual(self.to(), [])                                         # and nothing ever went to those addresses

    def test_whatever_the_pages_server_answers_nothing_breaks(self):
        token = self.code()[0]
        for body in (b'{"endpoint": {"a": 1}}', b'{"endpoint": ["x"]}', b'{"endpoint": 7}', b'{"endpoint": null}', b'[1, 2]', b'"text"', b"7", b"null", b"{", b"\xff\xfe",
                     b'{"endpoint": "' + b"a" * 5000 + b'"}', b""):
            self.box[token] = body
            self.assertEqual(self.p.collect(), "waiting", body[:30])
        self.assertEqual(self.to(), [])
        self.assertEqual(self.held()["push"]["phones"], [])
        self.leave(token, FCM + "one")                                          # and the code is still good
        self.assertEqual(self.p.collect(), "connected")

    def test_an_address_the_service_knows_at_the_second_try_is_connected(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        self.services[FCM + "one"] = 404
        self.assertEqual(self.p.collect(), "failed")
        del self.services[FCM + "one"]
        self.t += alerts.PAIR_AGAIN[0]
        self.assertEqual(self.p.collect(), "connected")

    def test_a_first_alert_that_cannot_go_now_is_tried_again(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        self.answer = OSError("no route")
        self.assertEqual(self.p.collect(), "failed")
        self.assertIn("could not reach fcm.googleapis.com", self.p.page()["pairing"]["error"])
        self.assertNotIn("via", self.held())
        self.answer = None
        self.assertEqual(self.p.collect(), "waiting")
        self.t += alerts.PAIR_LATER
        self.assertEqual(self.p.collect(), "connected")

    def test_the_pages_server_out_of_reach_says_so_and_is_asked_again(self):
        token = self.code()[0]
        self.page_down = OSError("down")
        self.assertEqual(self.p.collect(), "waiting")
        self.assertIn("cannot reach ftask.dev", self.p.page()["pairing"]["error"])
        self.page_down = None
        self.assertEqual(self.p.collect(), "waiting")
        self.assertEqual(self.p.page()["pairing"]["error"], "")
        self.leave(token, FCM + "one")
        self.assertEqual(self.p.collect(), "connected")

    def test_a_code_taken_back_or_switched_off_connects_nothing(self):
        for do in ("unpair", "off"):
            token = self.code()[0]
            self.leave(token, FCM + "one")
            self.assertNotIn("pairing", self.p.act(do, {}))
            n = len(self.sent)
            self.assertEqual(self.p.collect(), "none")
            self.assertEqual(self.sent[n:], [])
            self.assertIsNone(alerts.load(self.db))

    def test_a_code_taken_back_while_the_pages_server_answers_connects_nothing(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        real = self.p._asked

        def slow(pair, method="GET"):
            out = real(pair, method)
            self.p.act("unpair", {})
            return out
        self.p._asked = slow
        self.assertEqual(self.p.collect(), "none")
        self.assertEqual(self.to(), [])
        self.assertNotIn("via", self.held())

    def test_a_file_that_lost_its_key_while_the_code_was_out_connects_nothing(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        held = self.held()
        held["push"]["key"] = push.new_key()
        self.file.write_text(json.dumps(held), encoding="utf-8")
        self.assertEqual(self.p.collect(), "over")
        self.assertEqual(self.to(), [])
        self.assertNotIn("pairing", self.p.page())

    def test_four_phones_and_no_more_and_the_same_one_twice_is_one(self):
        for n in range(alerts.PHONES):
            self.connect(FCM + str(n))
        self.assertEqual(len(self.p.page()["phones"]), alerts.PHONES)
        with self.assertRaises(st.ValidationError):
            self.p.act("pair", {})
        self.p.act("forget", {"id": self.held()["push"]["phones"][0]["id"]})
        self.connect(FCM + "1")                                                 # one it has already
        self.assertEqual([x["endpoint"] for x in self.held()["push"]["phones"]], [FCM + "1", FCM + "2", FCM + "3"])
        self.assertLessEqual(alerts.PHONES, alerts.MOST)                        # one alert's requests can all be out at once

    def test_four_phones_kept_from_before_ntfy_can_be_forgotten_there(self):
        ids = [self.connect(FCM + str(i)) for i in range(alerts.PHONES)]
        page = self.p.act("on", {"via": "ntfy"})
        self.assertEqual((page["via"], [x["id"] for x in page["phones"]]), ("ntfy", ids))
        with self.assertRaises(st.ValidationError):
            self.p.act("pair", {})
        page = self.p.act("forget", {"id": ids[0]})
        self.assertEqual((page["on"], page["via"], "phones" in page), (True, "ntfy", False))
        self.assertIn("pairing", self.p.act("pair", {}))

    def test_a_fifth_phone_that_scans_an_older_code_is_refused(self):
        for n in range(alerts.PHONES - 1):
            self.connect(FCM + str(n))
        token = self.code()[0]
        held = self.held()                                                      # meanwhile a fourth is written by another board
        held["push"]["phones"].append({"id": "0a0a0a0a", "endpoint": FCM + "x", "kind": "", "at": 1})
        self.file.write_text(json.dumps(held), encoding="utf-8")
        self.leave(token, FCM + "five")
        self.assertEqual(self.p.collect(), "refused")
        self.assertNotIn(FCM + "five", self.to())

    def test_a_page_of_their_own_and_one_that_is_no_address(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"phone_page": "https://alerts.example.org/"}), encoding="utf-8")
        page = self.p.act("pair", {})
        self.assertTrue(page["pairing"]["link"].startswith("https://alerts.example.org/phone/"))
        self.assertEqual(page["pairing"]["host"], "alerts.example.org")
        self.p.collect()
        self.assertTrue(self.sent[-1].full_url.startswith("https://alerts.example.org/api/phone/"))
        for bad in ("ftask.dev", "https://ftask.dev/somewhere", "javascript:alert(1)", "https://ftask.dev?x=1", 7, "https://" + "a" * 120 + ".example",
                    "http://alerts.example.org", "http://192.168.1.20:8788", "http://localhost.example.org"):      # the code's secret goes nowhere unsafely
            self.file.write_text(json.dumps({"phone_page": bad}), encoding="utf-8")
            with self.assertRaises(st.ValidationError):
                self.p.act("pair", {})
        del self.sent[:]
        for own in ("http://127.0.0.1:8788", "http://localhost:8788/", "http://[::1]:8788"):     # this computer itself: the page's own tests
            self.file.write_text(json.dumps({"phone_page": own}), encoding="utf-8")
            self.assertTrue(self.p.act("pair", {})["pairing"]["link"].startswith(own.rstrip("/") + "/phone/"))

    def test_a_code_taken_back_while_the_first_alert_is_on_its_way_connects_nothing(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        real = self.p.opener

        def meanwhile(req, timeout=None):
            if req.full_url == FCM + "one":
                self.assertNotIn("pairing", self.p.act("unpair", {}))          # Cancel answers at once, and counts
            return real(req, timeout)
        self.p.opener = meanwhile
        self.assertEqual(self.p.collect(), "none")
        self.assertEqual(self.held()["push"]["phones"], [])
        self.assertIsNone(alerts.load(self.db))
        self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False})

    def test_a_code_whose_time_runs_out_while_the_first_alert_is_on_its_way_connects_nothing(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        real = self.p.opener

        def meanwhile(req, timeout=None):
            if req.full_url == FCM + "one":
                self.t += alerts.PAIR_FOR
            return real(req, timeout)
        self.p.opener = meanwhile
        self.assertEqual(self.p.collect(), "over")
        self.assertEqual(self.held()["push"]["phones"], [])
        self.assertNotIn("pairing", self.p.page())

    def test_what_another_board_wrote_while_the_first_alert_was_on_its_way_is_kept(self):
        a = self.connect(FCM + "a")
        b = self.connect(APPLE + "b", "iphone")
        token = self.code()[0]
        self.leave(token, FCM + "c")
        real = self.p.opener

        def meanwhile(req, timeout=None):                                       # the other board: one phone forgotten, another choice
            if req.full_url == FCM + "c":
                raw = self.held()
                raw["push"]["phones"] = [x for x in raw["push"]["phones"] if x["id"] != a]
                raw["what"], raw["quiet"] = "urgent", ""
                self.file.write_text(json.dumps(raw), encoding="utf-8")
            return real(req, timeout)
        self.p.opener = meanwhile
        self.assertEqual(self.p.collect(), "connected")
        held = self.held()
        self.assertEqual([x["endpoint"] for x in held["push"]["phones"]], [APPLE + "b", FCM + "c"])       # the forgotten one is not back
        self.assertEqual((held["what"], held["quiet"], held["on"]), ("urgent", "", True))
        del b

    def on_the_way(self, do):
        """Runs do() while the first alert is on its way, once."""
        real, done = self.opener, []

        def opener(req, timeout=None):
            if "/api/phone/" not in req.full_url and not done:
                done.append(1)
                do()
            return real(req, timeout)
        self.p.opener = opener

    def test_switched_off_on_another_board_meanwhile_stays_off(self):
        self.connect(FCM + "one")
        for when in ("before", "during"):
            self.p.act("on", {})
            other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
            token = self.code()[0]
            self.leave(token, FCM + "two")
            if when == "before":
                other.act("off", {})
            else:
                self.on_the_way(lambda: other.act("off", {}))
            self.assertEqual(self.p.collect(), "over", when)
            held = self.held()
            self.assertEqual((held["on"], [x["endpoint"] for x in held["push"]["phones"]]), (False, [FCM + "one"]), when)
            self.assertNotIn("pairing", self.p.page())

    def test_moved_to_ntfy_on_another_board_meanwhile_stays_there(self):
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        token = self.code()[0]
        self.leave(token, FCM + "one")
        self.on_the_way(lambda: other.act("on", {"via": "ntfy"}))
        self.assertEqual(self.p.collect(), "over")
        held = self.held()
        self.assertEqual((held["on"], held.get("via"), held["push"]["phones"]), (True, None, []))
        self.assertTrue(held["ntfy_topic"])

    def test_choosing_what_to_be_told_while_the_code_is_out_does_not_end_it(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"ntfy_topic": "by-hand-1234567890"}))
        token = self.code()[0]
        self.p.act("set", {"what": "urgent", "quiet": True})
        self.leave(token, FCM + "one")
        self.assertEqual(self.p.collect(), "connected")
        self.assertEqual((self.held()["via"], self.held()["what"]), ("push", "urgent"))

    def test_a_phone_that_cannot_be_written_down_is_not_alerted_again_and_the_box_says_why(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        real = alerts._write
        with mock.patch.object(alerts, "_write", side_effect=OSError(28, "full")):
            for _ in range(3):
                self.assertEqual(self.p.collect(), "failed")
                self.assertIn("could not save it", self.p.page()["pairing"]["error"])
                self.assertEqual(self.p.collect(), "waiting")
                self.t += alerts.PAIR_LATER
        self.assertIs(alerts._write, real)
        self.assertEqual((self.p.collect(), self.to()), ("connected", [FCM + "one"]))
        self.assertEqual(len(self.held()["push"]["phones"]), 1)

    def test_a_refused_address_left_again_is_a_new_try_also_when_the_old_one_could_not_be_taken_away(self):
        token = self.code()[0]
        body = {"endpoint": FCM + "one", "kind": "android"}
        self.box[token] = json.dumps({**body, "n": "1"}).encode()
        self.services[FCM + "one"] = 410
        real, down = self.opener, [True]

        def opener(req, timeout=None):
            if req.get_method() == "DELETE" and down[0]:
                raise urllib.error.HTTPError(req.full_url, 500, "no", {}, None)
            return real(req, timeout)
        self.p.opener = opener
        for _ in range(alerts.PAIR_TRIES):
            said = self.p.collect()
            self.t += max(alerts.PAIR_AGAIN)
        self.assertEqual((said, self.p.collect()), ("refused", "waiting"))
        self.services.clear()
        down[0] = False
        self.box[token] = json.dumps({**body, "n": "2"}).encode()
        self.assertEqual(self.p.collect(), "connected")

    def test_a_phone_taken_off_the_list_is_said_on_every_board_and_after_a_restart(self):
        self.connect(FCM + "one")
        self.connect(FCM + "two")
        self.t += alerts.NEW_FOR
        self.services[FCM + "one"] = 410
        self.t += alerts.TEST_GAP
        self.p.act("test", {})
        other = alerts.Phone(self.store, clock=lambda: self.t, opener=self.opener)
        self.assertEqual((self.p.page()["dropped"], other.page()["dropped"]), (1, 1))
        self.assertNotIn("dropped", other.act("pair", {}))
        self.assertNotIn("dropped", self.p.page())
        self.assertNotIn("dropped", self.held()["push"])

    def test_a_key_that_left_the_file_while_the_first_alert_was_on_its_way_connects_nothing(self):
        token = self.code()[0]
        self.leave(token, FCM + "one")
        real = self.p.opener

        def meanwhile(req, timeout=None):
            if req.full_url == FCM + "one":
                self.file.write_text("{}", encoding="utf-8")
            return real(req, timeout)
        self.p.opener = meanwhile
        self.assertEqual(self.p.collect(), "over")
        self.assertEqual(self.held(), {})

    def test_the_last_place_taken_by_another_board_meanwhile_is_not_taken_twice(self):
        for n in range(alerts.PHONES - 1):
            self.connect(FCM + str(n))
        token = self.code()[0]
        self.leave(token, FCM + "mine")
        real = self.p.opener

        def meanwhile(req, timeout=None):
            if req.full_url == FCM + "mine":
                raw = self.held()
                raw["push"]["phones"].append({"id": "0a0b0c0d", "endpoint": APPLE + "theirs", "kind": "iphone", "at": 1})
                self.file.write_text(json.dumps(raw), encoding="utf-8")
            return real(req, timeout)
        self.p.opener = meanwhile
        self.assertEqual(self.p.collect(), "refused")
        self.assertEqual(len(self.held()["push"]["phones"]), alerts.PHONES)
        self.assertNotIn(FCM + "mine", [x["endpoint"] for x in self.held()["push"]["phones"]])

    def test_a_fault_with_the_code_does_not_keep_the_phones_from_being_told(self):
        self.connect(FCM + "a")
        self.card("one")
        self.t += 200
        waits = iter((False, True))
        self.p._stop = type("Twice", (), {"wait": lambda _, s: next(waits)})()
        self.p.collect = lambda: 1 / 0
        with mock.patch("sys.stderr"):
            self.p._run()
        self.assertEqual(self.to(), [FCM + "a"])

    def test_on_air_nothing_of_the_code_is_shown(self):
        self.code()
        self.assertEqual(self.p.page(stream=True), {"can": True, "hidden": "stream"})

    def test_only_for_the_real_board(self):
        del os.environ["FTASK_ALERTS"]
        with self.assertRaises(st.ValidationError):
            self.p.act("pair", {})
        self.assertEqual(self.p.collect(), "none")


class SwitchTests(PushCase):
    def test_off_keeps_the_phone_and_on_again_tells_nothing_old(self):
        self.connect()
        self.assertEqual(self.p.act("off", {}), {"can": True, "on": False, "kept": True, "via": "push"})
        self.card("while off")
        self.assertEqual(self.told(), 0)
        self.assertIsNone(self.state())
        page = self.p.act("on", {})
        self.assertEqual((page["on"], page["via"], len(page["phones"])), (True, "push", 1))
        self.assertEqual(self.told(), 0)
        self.card("after")
        self.assertEqual(self.told(), 1)

    def test_forgetting_the_last_phone_is_off_and_on_wants_a_phone(self):
        a = self.connect(FCM + "a")
        b = self.connect(FCM + "b")
        page = self.p.act("forget", {"id": a})
        self.assertEqual((page["on"], [x["id"] for x in page["phones"]]), (True, [b]))
        self.assertEqual(self.p.act("forget", {"id": "nobody"})["on"], True)
        self.assertEqual(self.p.act("forget", {"id": b}), {"can": True, "on": False, "kept": False, "via": "push"})       # their own choice: off, not lost
        self.card("after")
        self.assertEqual(self.told(), 0)
        with self.assertRaises(st.ValidationError):
            self.p.act("on", {})
        with self.assertRaises(st.ValidationError):
            self.p.act("test", {})

    def test_what_they_choose_is_kept(self):
        self.connect()
        page = self.p.act("set", {"what": "urgent", "quiet": False})
        self.assertEqual((page["what"], page["quiet"], page["via"]), ("urgent", "", "push"))
        self.card("ordinary")
        self.assertEqual(self.told(), 0)
        self.card("urgent", priority=5)
        self.assertEqual(self.told(), 1)
        with self.assertRaises(st.ValidationError):
            self.p.act("new", {})                                               # a new code is the ntfy way's

    def test_nothing_at_night(self):
        self.connect()
        self.t = NOON + 12 * 3600
        self.card("night")
        self.assertEqual(self.told(), 0)
        self.assertEqual(self.p.look(), "quiet")
        self.t = NOON + 20 * 3600
        self.assertEqual(self.told(), 1)

    def test_from_ntfy_to_a_phone_without_the_app_and_back(self):
        name = self.p.act("on", {})["topic"]
        self.card("first")
        self.assertEqual(self.told(), 1)
        self.assertTrue(self.sent[-1].full_url.endswith("/" + name))
        token = self.code()[0]
        self.card("while the code is out")                                      # until the phone is connected, ntfy is still told
        self.assertEqual(self.told(), 1)
        self.assertTrue(self.sent[-1].full_url.endswith("/" + name))
        self.leave(token, FCM + "one")
        self.assertEqual(self.p.collect(), "connected")
        self.assertEqual((self.held()["via"], self.held()["ntfy_topic"]), ("push", name))
        del self.sent[:]
        self.assertEqual(self.told(), 0)                                        # nothing old once more
        self.card("after")
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.to(), [FCM + "one"])                              # and ntfy hears no more
        page = self.p.act("on", {"via": "ntfy"})                                # back: the name it had
        self.assertEqual((page["via"], page["topic"]), ("ntfy", name))
        self.assertNotIn("via", self.held())
        del self.sent[:]
        self.assertEqual(self.told(), 0)
        self.card("back")
        self.assertEqual(self.told(), 1)
        self.assertTrue(self.sent[-1].full_url.endswith("/" + name))
        self.assertEqual(len(self.held()["push"]["phones"]), 1)                 # the phone is kept for the next time

    def test_a_file_written_by_hand_is_taken_over_when_a_phone_is_connected(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps({"ntfy_topic": "a-name-of-their-own"}), encoding="utf-8")
        self.assertTrue(self.p.page()["by_hand"])
        self.connect()
        task = self.card("urgent", priority=5)
        self.assertEqual(alerts.send(task, self.db, opener=self.opener), "board")      # the program that adds the task says nothing now
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.to(), [FCM + "one"])

    def test_a_file_whose_phones_cannot_be_told_is_off(self):
        self.connect()
        held = self.held()
        for phones in ([], [{"id": "0a0a0a0a", "endpoint": "https://evil.example/x"}], [{"id": "not an id", "endpoint": FCM + "x"}], "none", [7]):
            self.file.write_text(json.dumps({**held, "push": {**held["push"], "phones": phones}}), encoding="utf-8")
            self.assertIsNone(alerts.load(self.db))
            self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False, "via": "push", "lost": True})
        self.file.write_text(json.dumps({**held, "push": {"key": "not a key", "phones": held["push"]["phones"]}}), encoding="utf-8")
        self.assertIsNone(alerts.load(self.db))
        self.card("x")
        self.assertEqual(self.told(), 0)
        self.assertEqual(self.sent, [])


class TellTests(PushCase):
    def test_every_phone_is_told_once(self):
        self.connect(FCM + "a")
        self.connect(APPLE + "b", "iphone")
        self.card("one")
        self.assertEqual(self.told(), 2)
        self.assertEqual(sorted(self.to()), [FCM + "a", APPLE + "b"])
        a, b = (r.get_header("Authorization") for r in sorted(self.sent, key=lambda r: r.full_url))
        self.assertNotEqual(a, b)                                               # each service is shown a signature made for it
        for said, host in ((a, "fcm.googleapis.com"), (b, "web.push.apple.com")):
            claims = json.loads(push.unb64(said.split(".")[1]))
            self.assertEqual(claims["aud"], "https://" + host)
        self.assertEqual(self.told(), 0)

    def test_a_signature_is_used_for_half_a_day(self):
        self.connect()
        self.p.act("set", {"what": "all", "quiet": False})
        said = []
        for n, later in enumerate((0, 3600, push.SIGN_AGAIN)):
            self.card(f"k{n}")
            self.t += later
            self.assertEqual(self.told(), 1)
            said.append(self.sent[-1].get_header("Authorization"))
        self.assertEqual(said[0], said[1])
        self.assertNotEqual(said[1], said[2])
        key = self.held()["push"]["key"]
        for one in said:
            token = one[len("vapid t="):].split(", k=")[0]
            head, claims, signature = token.split(".")
            self.assertTrue(push.verify(push.public(key), (head + "." + claims).encode(), push.unb64(signature)))

    def test_a_save_of_the_page_that_changed_nothing_does_not_hush_a_new_task(self):
        """Tried again by itself, perhaps with nobody there (store.set_note): not something they did since."""
        self.connect()
        self.p.act("set", {"what": "all", "quiet": False})
        self.card("k")
        self.store.set_note("k", "", actor="founder", base="", sent=["Ring Sam"], once="cd" * 16, over=["ab" * 16])
        self.assertEqual(self.told(), 1)
        self.card("two")
        self.store.set_note("two", "Ring Sam", actor="founder")
        self.assertEqual(self.told(), 0)

    def test_a_phone_that_is_gone_leaves_the_file_and_the_others_are_told(self):
        self.connect(FCM + "a")
        b = self.connect(FCM + "b")
        self.t += alerts.NEW_FOR
        self.services[FCM + "a"] = 410
        self.card("one")
        self.assertEqual(self.told(), 2)
        self.assertEqual([x["id"] for x in self.held()["push"]["phones"]], [b])
        self.assertEqual(self.state()["failed"], 0)
        self.assertEqual(self.p.page()["trouble"], "")
        self.card("two")
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.to()[-1], FCM + "b")

    def test_the_last_phone_gone_and_the_page_says_so(self):
        self.connect()
        self.t += alerts.NEW_FOR
        self.services[FCM + "one"] = 404
        self.card("one")
        self.assertEqual(self.told(), 1)
        self.assertEqual(self.held()["push"]["phones"], [])
        self.assertEqual(self.p.page(), {"can": True, "on": False, "kept": False, "via": "push", "lost": True})
        self.assertEqual(self.p.look(), "off")
        self.assertIsNone(self.state())
        self.card("two")
        self.assertEqual(self.told(), 0)

    def test_a_service_that_is_down_is_asked_again_and_the_phones_that_have_it_are_not(self):
        a = self.connect(FCM + "a")
        b = self.connect(APPLE + "b", "iphone")
        self.services[APPLE + "b"] = 503
        self.card("one")
        self.assertEqual(self.told(), 2)
        self.assertEqual(self.p.look(), "wait")
        s = self.state()
        self.assertEqual((s["failed"], s["why"], s["told"]["ids"]), (1, "503@web.push.apple.com", [a]))
        self.assertIn("web.push.apple.com answered with error 503", self.p.page()["trouble"])
        del self.sent[:]
        self.assertEqual(self.told(120), 0)                                     # not yet: after a failure the wait is twice the gap
        self.assertEqual(self.told(120), 1)                                     # the next try: only the one that did not have it
        self.assertEqual(self.to(), [APPLE + "b"])
        self.assertEqual(self.state()["failed"], 2)
        del self.services[APPLE + "b"], self.sent[:]
        self.assertEqual(self.told(600), 1)
        self.assertEqual(self.to(), [APPLE + "b"])
        s = self.state()
        self.assertEqual((s["failed"], s["seq"], "told" in s), (0, self.p._upto(), False))
        self.assertEqual(self.p.page()["trouble"], "")
        self.assertEqual(self.told(), 0)
        self.assertEqual([x["id"] for x in self.held()["push"]["phones"]], [a, b])

    def test_news_since_a_try_that_reached_some_is_for_every_phone(self):
        self.connect(FCM + "a")
        self.connect(APPLE + "b", "iphone")
        self.services[APPLE + "b"] = OSError("down")
        self.card("one")
        self.assertEqual(self.told(), 2)
        self.assertIn("could not reach web.push.apple.com", self.p.page()["trouble"])
        del self.sent[:]
        self.card("two")
        self.assertEqual(self.told(240), 2)
        self.assertEqual(sorted(self.to()), [FCM + "a", APPLE + "b"])

    def test_what_they_read_meanwhile_is_not_tried_again(self):
        self.connect(FCM + "a")
        self.connect(APPLE + "b", "iphone")
        self.services[APPLE + "b"] = 500
        t = self.card("one")
        self.assertEqual(self.told(), 2)
        self.store.set_status(t["id"], "done")
        self.assertEqual(self.told(600), 0)
        s = self.state()
        self.assertEqual((s["failed"], "told" in s), (0, False))

    def test_a_phone_forgotten_while_its_alert_waits_holds_nothing_up(self):
        self.connect(FCM + "a")
        b = self.connect(APPLE + "b", "iphone")
        self.services[APPLE + "b"] = 500
        self.card("one")
        self.assertEqual(self.told(), 2)
        self.p.act("forget", {"id": b})
        del self.sent[:]
        self.t += 600
        self.assertEqual(self.p.look(), "sent")                                 # nobody is left who does not have it
        self.assertEqual(self.to(), [])
        self.assertEqual(self.state()["failed"], 0)

    def test_what_it_kept_about_who_was_told_is_checked_before_it_is_used(self):
        a = self.connect(FCM + "a")
        self.card("one")
        good = {"seq": self.state()["seq"], "mark": self.state()["mark"], "failed": 1, "last": 0}
        for told in ("x", {"upto": "9", "ids": [a]}, {"upto": 10 ** 9, "ids": [a]}, {"upto": -1, "ids": [a]}, {"upto": self.p._upto(), "ids": "all"},
                     {"upto": self.p._upto(), "ids": [7]}):
            self.store.set_pref(alerts.STATE, {**good, "told": told})
            del self.sent[:]
            self.t += 700
            self.assertEqual(self.p.look(), "sent", told)
            self.assertEqual(self.to(), [FCM + "a"])
            self.card(f"more-{self.t}")
        self.store.set_pref(alerts.STATE, {**good, "seq": self.state()["seq"], "told": {"upto": self.p._upto(), "ids": [a]}})
        del self.sent[:]
        self.t += 700
        self.assertEqual(self.p.look(), "sent")                                 # one that is sound is believed: that phone has it
        self.assertEqual(self.to(), [])

    def test_a_test_goes_to_every_phone_and_says_why_when_it_reaches_none(self):
        self.connect(FCM + "a")
        self.connect(APPLE + "b", "iphone")
        self.assertEqual(self.p.act("test", {}), {"ok": True, "sent": 2, "of": 2, "gone": 0, "why": ""})
        self.assertEqual(sorted(self.to()), [FCM + "a", APPLE + "b"])
        self.assertTrue(all(r.data == b"" for r in self.sent))
        with self.assertRaises(st.ValidationError):
            self.p.act("test", {})                                              # not twice in a moment
        self.t += alerts.TEST_GAP
        self.services[FCM + "a"] = 503
        self.assertEqual(self.p.act("test", {}), {"ok": True, "sent": 1, "of": 2, "gone": 0, "why": "fcm.googleapis.com answered with error 503"})     # one of them had it
        self.t += alerts.TEST_GAP
        self.services[APPLE + "b"] = OSError("down")
        with self.assertRaises(st.ValidationError) as e:
            self.p.act("test", {})
        self.assertIn("fcm.googleapis.com answered with error 503", str(e.exception))
        self.assertEqual(len(self.held()["push"]["phones"]), 2)

    def test_a_test_finds_a_phone_gone(self):
        self.connect(FCM + "a")
        b = self.connect(APPLE + "b", "iphone")
        self.t += alerts.NEW_FOR
        self.services[FCM + "a"] = 410
        self.assertEqual(self.p.act("test", {}), {"ok": True, "sent": 1, "of": 2, "gone": 1, "why": ""})
        self.assertEqual([x["id"] for x in self.held()["push"]["phones"]], [b])
        page = self.p.page()
        self.assertEqual(([x["id"] for x in page["phones"]], page["dropped"]), ([b], 1))       # the box says that one was taken off the list
        self.assertNotIn("dropped", self.p.act("set", {"what": "all", "quiet": True}))  # until they do something there
        self.t += alerts.TEST_GAP
        self.services[APPLE + "b"] = 404
        with self.assertRaises(st.ValidationError) as e:
            self.p.act("test", {})
        self.assertIn("no longer takes alerts", str(e.exception))
        self.assertTrue(self.p.page()["lost"])

    def test_a_phone_just_connected_is_not_lost_when_its_service_does_not_know_it_yet(self):
        self.connect(FCM + "a")
        self.services[FCM + "a"] = 410
        with self.assertRaises(st.ValidationError) as e:
            self.p.act("test", {})
        self.assertIn("fcm.googleapis.com does not know this phone. If you have just connected it", str(e.exception))
        self.card("news")
        self.assertEqual(self.p.look(), "failed")
        self.assertEqual(len(self.held()["push"]["phones"]), 1)
        self.assertIn("does not know this phone", self.p.page()["trouble"])
        self.services.clear()
        self.t += 300
        self.assertEqual(self.p.look(), "sent")                                 # and what it could not be told is told then
        self.services[FCM + "a"] = 410
        self.t += alerts.NEW_FOR
        self.card("more")
        self.assertEqual(self.p.look(), "sent")
        self.assertTrue(self.p.page()["lost"])                                  # later on "gone" is what it says

    def test_a_test_that_reaches_one_phone_of_two_says_so(self):
        self.connect(FCM + "a")
        self.connect(APPLE + "b", "iphone")
        self.services[APPLE + "b"] = 503
        self.assertEqual(self.p.act("test", {}), {"ok": True, "sent": 1, "of": 2, "gone": 0, "why": "web.push.apple.com answered with error 503"})
        self.assertEqual(len(self.held()["push"]["phones"]), 2)                 # a busy service loses nobody their phone

    def test_a_phone_gone_at_a_test_leaves_the_file_as_it_is_now(self):
        a = self.connect(FCM + "a")
        b = self.connect(APPLE + "b", "iphone")
        self.t += alerts.NEW_FOR
        self.services[FCM + "a"] = 410
        real = self.p.opener

        def meanwhile(req, timeout=None):                                       # another board writes the file while the test is on its way
            if req.full_url == FCM + "a":
                raw = self.held()
                raw["what"], raw["quiet"] = "urgent", ""
                self.file.write_text(json.dumps(raw), encoding="utf-8")
            return real(req, timeout)
        self.p.opener = meanwhile
        self.p.act("test", {})
        held = self.held()
        self.assertEqual(([x["id"] for x in held["push"]["phones"]], held["what"], held["quiet"]), ([b], "urgent", ""))
        del a

    def test_a_service_that_never_answers_does_not_hold_the_others_or_the_switch(self):
        self.connect(FCM + "a")
        self.connect(APPLE + "b", "iphone")
        hang, n = threading.Event(), []

        def stuck(req, timeout=None):
            if req.full_url == APPLE + "b":
                n.append(1)
                hang.wait(30)
                raise OSError("late")
            return self.opener(req)
        self.p.opener = stuck
        self.card("one")
        was = alerts.DEADLINE
        alerts.DEADLINE = 0.5
        try:
            self.t += 120
            self.assertEqual(self.p.look(), "failed")
            self.assertEqual(self.to(), [FCM + "a"])                            # the other one had it in time
            self.assertEqual(self.state()["why"], "TimeoutError@web.push.apple.com")
            self.assertEqual(self.p.act("off", {})["on"], False)                # and the switch answers
        finally:
            alerts.DEADLINE = was
            hang.set()


class RouteTests(PushCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.srv.app.phone.opener = self.opener
        self.srv.app.phone.clock = lambda: self.t
        self.p = self.srv.app.phone
        self.sign_in()

    def req(self, method, path, body=None, headers=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}", **(headers or {})}
        if body is not None:
            h = {"Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token, **h}
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw)

    def test_a_code_a_phone_and_the_rest_from_the_page(self):
        s, page = self.req("POST", "/api/phone", {"do": "pair"})
        self.assertEqual((s, page["on"]), (200, False))
        token = LINK.fullmatch(page["pairing"]["link"]).group(1)
        self.assertEqual(self.req("GET", "/api/phone")[1]["pairing"]["link"], page["pairing"]["link"])
        self.leave(token, FCM + "one")
        self.assertEqual(self.p.collect(), "connected")
        s, page = self.req("GET", "/api/phone")
        self.assertEqual((page["on"], page["via"], len(page["phones"]), "pairing" in page), (True, "push", 1, False))
        raw = json.dumps(page)
        self.assertNotIn("fcm.googleapis.com", raw)
        self.assertNotIn(self.held()["push"]["key"], raw)
        self.t += alerts.TEST_GAP
        self.assertEqual(self.req("POST", "/api/phone", {"do": "test"}), (200, {"ok": True, "sent": 1, "of": 1, "gone": 0, "why": ""}))
        self.assertEqual(self.req("POST", "/api/phone", {"do": "set", "what": "urgent", "quiet": True})[1]["what"], "urgent")
        s, page = self.req("POST", "/api/phone", {"do": "forget", "id": page["phones"][0]["id"]})
        self.assertEqual((s, page), (200, {"can": True, "on": False, "kept": False, "via": "push"}))
        self.assertEqual(self.req("POST", "/api/phone", {"do": "on"})[0], 400)

    def test_only_the_signed_in_human_and_never_from_another_site(self):
        self.sign_out()
        self.assertEqual(self.req("POST", "/api/phone", {"do": "pair"})[0], 401)
        self.sign_in()
        self.assertEqual(self.req("POST", "/api/phone", {"do": "pair"}, {"X-CSRF-Token": "wrong"})[0], 403)
        self.assertEqual(self.req("POST", "/api/phone", {"do": "pair"}, {"Origin": "https://evil.example"})[0], 403)
        self.assertFalse(self.file.exists())

    def test_on_air_the_code_is_neither_shown_nor_made(self):
        link = self.req("POST", "/api/phone", {"do": "pair"})[1]["pairing"]["link"]
        on_air = {"X-Ftask-Stream": "1"}
        self.assertEqual(self.req("GET", "/api/phone", headers=on_air), (200, {"can": True, "hidden": "stream"}))
        for do in ("pair", "unpair", "forget", "on", "test"):
            s, said = self.req("POST", "/api/phone", {"do": do, "id": "x"}, on_air)
            self.assertEqual((s, said["code"]), (403, "streaming"), do)
            self.assertNotIn(link, json.dumps(said))
        self.assertEqual(self.req("GET", "/api/phone")[1]["pairing"]["link"], link)        # off air it is still the same code
