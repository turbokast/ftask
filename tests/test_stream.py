"""Streaming mode over HTTP: nothing planted in a task may appear anywhere in what the server sends while on air."""
import os
import http.client
import json
import threading
import unittest
from pathlib import Path

from helpers import TempDbCase
from ftask import server
from ftask import redact
from ftask.redact import MASK

# assembled from pieces so no secret scanner flags this file
SK = "sk_" + "live_" + "51HxAbCdEf1234567890QwErTy"
GHP = "ghp_" + "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
PHC = "phc_" + "AbCdEfGhIjKlMnOp1234567890"
CUS = "cus_" + "Nabc123XYZ4567"
EMAIL = "jordan.blake@example.com"
EMAIL2 = "ops.person@client-example.org"
PHONE = "07911 123456"
ADS = "123-456-7890"
POLICY = "PP-L-9988776"
QUERY_URL = "https://ads.example.com/aw/overview?ocid=5551234&token=ZZtopsecret77"
SECRETS = [SK, GHP, PHC, CUS, EMAIL, EMAIL2, PHONE, ADS, POLICY, "ZZtopsecret77", "5551234", "hunter2pass",
           "jordan.blake", "SW1A 2AA", "12-34-56", "87654321", "AB 12 34 56 C", "Jane Quimby"]


class StreamTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self._stop)
        self.store = self.srv.app.store
        self.sign_in()
        src = self.tmp / "statement-9988776.pdf"
        src.write_bytes(b"%PDF-1.4 fake")
        self.t = self.store.upsert({
            "project": "Outreach", "key": "tk/out/" + CUS, "title": f"Chase {EMAIL} about the renewal",
            "why": f"Customer {CUS}, policy number: {POLICY}, ads id {ADS}. Hi Jane Quimby, ring {PHONE}. Key: {SK}",
            "waiting_on": f"reply from {EMAIL2}",
            "notify_cmd": f"echo token={GHP}",
            "steps": [
                {"text": f"Open {QUERY_URL}", "link": QUERY_URL, "value": f"password: hunter2pass {PHC}"},
                {"text": "Pay to sort code 12-34-56 account number 87654321", "value": f"{EMAIL}"},
                {"text": f"Which address? NI AB 12 34 56 C, SW1A 2AA", "choices": [EMAIL, EMAIL2, "neither"], "multi": True},
                {"text": "Send the file", "upload": True, "label": f"scan for {EMAIL}"},
            ],
        }, actor="agent")["task"]
        self.store.attach_path(self.t["id"], str(src), label=f"copy for {EMAIL}", by="agent")
        self.store.set_note(self.t["id"], f"Spoke to Jane Quimby on {PHONE}, mail {EMAIL2}", actor="founder")
        self.store.set_answer(self.t["id"], 2, [EMAIL], f"or {EMAIL2} {CUS}", actor="founder")

    def _stop(self):
        self.srv.shutdown()
        self.srv.server_close()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}"}
        h.update(headers or {})
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        heads = dict(r.getheaders())
        c.close()
        return r.status, heads, raw.decode("utf-8", "replace")

    def post(self, path, body, stream=True):
        h = {"Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token}
        if stream:
            h["X-Ftask-Stream"] = "1"
        return self.req("POST", path, body, h)

    def assert_clean(self, text, where):
        for s in SECRETS:
            self.assertNotIn(s, text, f"{s!r} leaked in {where}")

    ON = {"X-Ftask-Stream": "1"}

    # ---- the sanity check: the planted secrets really are in the data
    def test_plain_mode_is_unchanged(self):
        _, _, raw = self.req("GET", "/api/tasks")
        for s in (SK, EMAIL, EMAIL2, PHONE, POLICY, "hunter2pass", QUERY_URL):
            self.assertIn(s, raw)
        _, _, raw = self.req("GET", "/api/tasks", headers={"X-Ftask-Stream": "0"})
        self.assertIn(SK, raw)

    # ---- the rendered page
    def test_page_in_stream_mode_has_no_secret_anywhere(self):
        for label, path, headers in (("?stream=1", "/?stream=1", {}),
                                     ("cookie", "/", {"Cookie": "ftask_stream=1"}),
                                     ("header", "/", self.ON)):
            s, heads, html = self.req("GET", path, headers=headers)
            self.assertEqual(s, 200)
            self.assertIn('<html lang="en" data-stream="1">', html, label)
            self.assert_clean(html, "page via " + label)
            for v in heads.values():
                self.assert_clean(v, "response header via " + label)
            self.assertNotIn(self.t["id"], html)      # the page fetches its (masked) list itself, with the session header

    def test_page_without_stream_has_no_data_and_no_flag(self):
        s, _, html = self.req("GET", "/")
        self.assertIn('<html lang="en">', html)
        self.assertNotIn("Outreach", html)
        s, _, html = self.req("GET", "/?stream=0", headers={"Cookie": "ftask_stream=1"})
        self.assertIn('<html lang="en">', html)

    # ---- every JSON route
    def test_every_read_route_is_clean(self):
        tid = self.t["id"]
        for path in ("/api/tasks", f"/api/tasks/{tid}", "/api/events", "/api/events?since=1d", f"/api/tasks/{tid}/go/9"):
            s, heads, raw = self.req("GET", path, headers=self.ON)
            self.assert_clean(raw, path)
            self.assert_clean(json.dumps(heads), path + " headers")
        s, _, raw = self.req("GET", "/api/tasks", headers=self.ON)
        task = json.loads(raw)["tasks"][0]
        self.assertEqual(task["id"], tid)
        self.assertEqual(task["project"], "Outreach")
        self.assertEqual(task["steps"][0]["value"], MASK)
        self.assertEqual(task["steps"][0]["link"], "ads.example.com")
        self.assertEqual(task["steps"][1]["value"], MASK)
        self.assertEqual(task["notify_cmd"], MASK)
        self.assertNotIn("/", task["files"][0]["path"])
        self.assertEqual(task["picked"]["2"], [0])
        self.assertEqual(task["note"], MASK)
        self.assertIn(MASK, task["own"]["2"])
        self.assertEqual(list(json.loads(raw)["counts"]), ["Outreach"])

    def test_cookie_alone_masks_the_api(self):
        _, _, raw = self.req("GET", "/api/tasks", headers={"Cookie": "a=b; ftask_stream=1"})
        self.assert_clean(raw, "cookie")
        _, _, raw = self.req("GET", "/api/tasks", headers={"Cookie": "ftask_stream=1", "X-Ftask-Stream": "0"})
        self.assertIn(SK, raw, "an explicit 0 from the page overrides a stale cookie")

    def test_write_responses_are_clean(self):
        tid = self.t["id"]
        for path, body in ((f"/api/tasks/{tid}/step", {"seen": {"rev": redact.step_rev(self.store.get(self.t["id"])["steps"][0])}, "index": 0, "done": True}),
                           (f"/api/tasks/{tid}/note", {"note": f"more {EMAIL}", "append": True}),
                           (f"/api/tasks/{tid}/answer", {"seen": {"rev": redact.step_rev(self.store.get(self.t["id"])["steps"][2])}, "index": 2, "chosen_idx": [1], "keep_other": True}),
                           (f"/api/tasks/{tid}/status", {"status": "waiting"})):
            s, _, raw = self.post(path, body)
            self.assertEqual(s, 200, raw)
            self.assert_clean(raw, path)

    def test_error_messages_are_masked(self):
        s, _, raw = self.post(f"/api/tasks/{self.t['id']}/answer", {"seen": {"rev": redact.step_rev(self.store.get(self.t["id"])["steps"][2])}, "index": 2, "chosen": [EMAIL + "x"]})
        self.assertEqual(s, 400)
        self.assert_clean(raw, "error")

    # ---- usability: the real data survives
    def test_answer_by_position_keeps_the_real_own_answer(self):
        tid = self.t["id"]
        s, _, raw = self.post(f"/api/tasks/{tid}/answer", {"seen": {"rev": redact.step_rev(self.store.get(self.t["id"])["steps"][2])}, "index": 2, "chosen_idx": [1], "other": "", "keep_other": True})
        self.assertEqual(s, 200, raw)
        self.assertEqual(self.store.get(tid)["answers"][2], [EMAIL2, f"or {EMAIL2} {CUS}"])
        s, _, raw = self.post(f"/api/tasks/{tid}/answer", {"seen": {"rev": redact.step_rev(self.store.get(self.t["id"])["steps"][2])}, "index": 2, "chosen_idx": [9]})
        self.assertEqual(s, 400)

    def test_note_append_keeps_the_real_note(self):
        tid = self.t["id"]
        old = self.store.get(tid)["note"]
        s, _, raw = self.post(f"/api/tasks/{tid}/note", {"note": "second line", "append": True})
        self.assertEqual(s, 200, raw)
        self.assertEqual(self.store.get(tid)["note"], old + "\nsecond line")
        self.assertEqual(json.loads(raw)["task"]["note"], MASK)

    def test_the_saved_note_never_leaves_the_server_on_air_also_when_its_words_look_harmless(self):
        """The page says 'Saved note (hidden on stream)': that is every word of it, not only what looks private (wf69kr)."""
        tid, words = self.t["id"], ("tulips", "wheelbarrow", "marmalade")
        self.store.set_note(tid, "Plant the tulips by the gate", actor="founder")
        both = "Plant the tulips by the gate\nFetch the wheelbarrow"
        self.store.set_note(tid, both, actor="founder")
        self.store.set_note(tid, both, actor="founder", once="a" * 32)      # a note-same event
        replies = [self.post(f"/api/tasks/{tid}/note", {"note": "and the marmalade", "append": True, "once": "b" * 32}),
                   self.post(f"/api/tasks/{tid}/note", {"note": "and the marmalade", "append": True, "once": "b" * 32}),
                   self.post(f"/api/tasks/{tid}/step", {"seen": {"rev": redact.step_rev(self.store.get(tid)["steps"][0])}, "index": 0, "done": True}),
                   self.post(f"/api/tasks/{tid}/note", {"note": 5, "append": True}),
                   self.post(f"/api/tasks/{tid}/note", {"note": "marmalade " * 3000, "append": True}),
                   self.post(f"/api/tasks/{tid}/status", {"status": "done"})]
        replies += [self.req("GET", p, headers=self.ON) for p in ("/", "/api/tasks", f"/api/tasks/{tid}", "/api/events", "/api/events?since=1d", "/api/nav")]
        for i, (_, heads, raw) in enumerate(replies):
            for w in words:
                self.assertNotIn(w, raw + json.dumps(heads), i)
        self.assertEqual([s for s, _, _ in replies[:6]], [200, 200, 200, 400, 400, 200])
        note = self.store.get(tid)["note"]
        for w in words:
            self.assertEqual(note.count(w), 1, note)
        self.assertEqual(json.loads(self.req("GET", f"/api/tasks/{tid}")[2])["note"], note)      # off air: whole

    def test_a_task_without_a_note_does_not_look_as_if_it_had_one(self):
        t = self.store.upsert({"project": "P", "title": "Bare", "key": "t/bare"}, actor="agent")["task"]
        self.assertEqual(json.loads(self.req("GET", f"/api/tasks/{t['id']}", headers=self.ON)[2])["note"], "")

    def test_ticking_a_step_still_works(self):
        tid = self.t["id"]
        s, _, raw = self.post(f"/api/tasks/{tid}/step", {"seen": {"rev": redact.step_rev(self.store.get(self.t["id"])["steps"][1])}, "index": 1, "done": True})
        self.assertEqual(s, 200)
        self.assertIn(1, self.store.get(tid)["steps_done"])

    def test_copy_endpoint_returns_the_real_text(self):
        tid = self.t["id"]
        s, _, raw = self.post(f"/api/tasks/{tid}/copy", {"what": "value", "index": 0})
        self.assertEqual(json.loads(raw)["text"], f"password: hunter2pass {PHC}")
        s, _, raw = self.post(f"/api/tasks/{tid}/copy", {"what": "link", "index": 0})
        self.assertEqual(json.loads(raw)["text"], QUERY_URL)
        fid = self.store.get(tid)["files"][0]["id"]
        s, _, raw = self.post(f"/api/tasks/{tid}/copy", {"what": "path", "file": fid})
        self.assertTrue(json.loads(raw)["text"].endswith("statement-9988776.pdf"))
        self.assertTrue(os.path.isabs(json.loads(raw)["text"]))
        self.assertEqual(self.post(f"/api/tasks/{tid}/copy", {"what": "value", "index": 3})[0], 404)
        self.assertEqual(self.post(f"/api/tasks/{tid}/copy", {"what": "nope"})[0], 400)
        self.assertEqual(self.post(f"/api/tasks/{tid}/copy", {"what": "path", "file": 99999})[0], 404)

    def test_copy_endpoint_needs_the_csrf_token(self):
        s, _, _ = self.req("POST", f"/api/tasks/{self.t['id']}/copy", {"what": "value", "index": 0},
                           {"Content-Type": "application/json"})
        self.assertEqual(s, 403)

    def test_link_redirect_goes_to_the_real_url(self):
        s, heads, _ = self.req("GET", f"/api/tasks/{self.t['id']}/go/0")
        self.assertEqual(s, 302)
        self.assertEqual(heads["Location"], QUERY_URL)
        self.assertEqual(self.req("GET", f"/api/tasks/{self.t['id']}/go/1")[0], 404)  # that step has no link
        self.assertEqual(self.req("GET", f"/api/tasks/{self.t['id']}/go/99")[0], 404)

    def test_csrf_and_config_are_not_masked(self):
        _, _, raw = self.req("GET", "/api/csrf", headers=self.ON)
        self.assertEqual(json.loads(raw)["token"], self.srv.app.token)
        _, _, raw = self.req("GET", "/api/config", headers=self.ON)
        self.assertIn("max_upload", raw)

    def test_stream_requests_do_not_change_task_data(self):
        before = json.dumps(self.store.snapshot(), sort_keys=True)
        v = self.store.version()
        for path in ("/?stream=1", "/api/tasks", f"/api/tasks/{self.t['id']}", "/api/events"):
            self.req("GET", path, headers=self.ON)
        self.assertEqual(json.dumps(self.store.snapshot(), sort_keys=True), before)
        self.assertEqual(self.store.version(), v)

    def test_uploaded_file_response_is_masked(self):
        tid = self.t["id"]
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        body = b"hello"
        c.request("POST", f"/api/tasks/{tid}/upload?name=scan-{EMAIL2}.txt&step=3", body=body,
                  headers={"Host": f"localhost:{self.port}", "Content-Type": "application/octet-stream",
                           "X-CSRF-Token": self.srv.app.token, "X-Ftask-Stream": "1"})
        r = c.getresponse()
        raw = r.read().decode()
        c.close()
        self.assertEqual(r.status, 200, raw)
        self.assert_clean(raw, "upload response")

    def test_a_page_from_before_the_marks_cannot_send_a_file_to_one_of_two_the_same(self):
        up = {"text": "Send a picture", "upload": True}
        for steps, want in (([up, "Read it"], 200), ([up, up], 409)):
            tid = self.store.upsert({"project": "P", "title": "T", "key": "p/twins", "steps": steps}, actor="agent")["task"]["id"]
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            c.request("POST", f"/api/tasks/{tid}/upload?name=a.txt&step=0", body=b"hello",
                      headers={"Host": f"localhost:{self.port}", "Content-Type": "application/octet-stream", "X-CSRF-Token": self.srv.app.token})
            r = c.getresponse()
            raw = r.read().decode()
            c.close()
            self.assertEqual(r.status, want, raw)
        self.assertIn("reload the page", raw)

    def test_ui_source_has_the_toggle_shortcut_and_persistence(self):
        ui = (Path(server.__file__).with_name("ui.html")).read_text(encoding="utf-8")
        for needle in ('id="stream-toggle"', "Alt+Shift+S", "ftask.stream", "ftask_stream", "?stream", "X-Ftask-Stream",
                       'class="onair"', "peek"):
            self.assertIn(needle, ui)


if __name__ == "__main__":
    unittest.main()
