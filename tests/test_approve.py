"""Approve steps: the human approves an exact text (as written, with their changes, or not to be sent), agents read it with
`ftask approved`, find work with `ftask ready` and record use with `ftask used`."""
import hashlib
import http.client
import json
import os
import sqlite3
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from helpers import TempDbCase, eventually
from ftask import cli, redact, server, waiting
from ftask import store as st

TEXT = "Hi Sam,\n\nThanks for Tuesday. We can start on Monday 14 December.\n\nBest wishes,\nAlex"


def approve_step(**kw):
    d = {"text": "Approve this email", "value": TEXT, "approve": True, "to": "sam@example.com", "subject": "The pilot"}
    d.update(kw)
    return d


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Base(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)

    def add(self, key="a/mail", steps=None, **kw):
        d = {"project": "Studio", "title": "Approve the reply", "key": key,
             "steps": steps if steps is not None else ["Read the brief", approve_step()]}
        d.update(kw)
        return self.s.upsert(d, actor="agent/claude")["task"]

    def approve(self, decision="as_written", text=None, key="a/mail", index=1):
        return self.s.set_approval(key, index, decision, text, actor="founder")["task"]

    def answer_events(self, key="a/mail"):
        return [e for e in self.s.task_events(key) if e["kind"] == "answer"]


class WhatTheAgentHearsTests(Base):
    """The words of the `answer` event: hooks, `ftask wait` and `ftask show` hand them to the agent, which may read no further."""
    def said(self):
        return self.answer_events()[-1]["detail"]["chosen"]

    def test_each_decision_says_what_it_is(self):
        self.add()
        self.approve("refused", text="Hi Sam, send this")             # words that come with a refusal are kept nowhere
        a = self.s.get("a/mail")["answers"][1]
        self.assertEqual((self.said(), a["decision"], a["text"], a["sha256"]), (["NOT to be sent"], "refused", None, None))
        self.approve("changed", text="Hi Sam!")
        self.assertRegex(self.said()[0], f"^APPROVED with their changes \\(sha256 {sha('Hi Sam!')[:12]}\\), not the agent's original text\\. Read it with: ftask approved a/mail 2 --text-only$")
        self.approve("as_written")
        self.assertRegex(self.said()[0], f"^APPROVED as written \\(sha256 {sha(TEXT)[:12]}\\)\\. Read it with: ftask approved a/mail 2 --text-only$")
        self.s.set_approval("a/mail", 1, "clear", actor="founder")
        self.assertEqual(self.said(), [])

    def test_a_task_without_a_key_is_named_by_its_id(self):
        t = self.add(key=None)
        self.s.set_approval(t["id"], 1, "as_written", actor="founder")
        self.assertIn(f"ftask approved {t['id']} 2 --text-only", self.answer_events(t["id"])[-1]["detail"]["chosen"][0])

    def test_undo_works_also_when_the_step_or_a_file_changed_meanwhile(self):
        """The page asks for what it showed when they decide. To take a yes back nothing may stand in the way."""
        self.add()
        self.approve()
        f = self.tmp / "terms.txt"
        f.write_text("x")
        self.s.attach_path("a/mail", str(f))
        r = self.s.set_approval("a/mail", 1, "clear", actor="founder", seen={"text": "what it said before"}, files=[])
        self.assertEqual((r["changed"], r["task"]["answers"], self.s.approvals("a/mail")[0]["approved"]), (True, {}, False))


class ValidationTests(Base):
    def test_a_valid_approve_step_is_kept_as_given(self):
        t = self.add(steps=[approve_step(not_before="2026-12-08T09:00:00Z")])
        step = t["steps"][0]
        self.assertEqual((step["approve"], step["value"], step["to"], step["subject"]), (True, TEXT, "sam@example.com", "The pilot"))
        self.assertEqual(step["not_before"], "2026-12-08T09:00:00.000Z")

    def test_to_subject_and_not_before_are_optional(self):
        t = self.add(steps=[{"text": "Approve", "value": "x", "approve": True}])
        self.assertEqual(t["steps"][0], {"text": "Approve", "value": "x", "approve": True})

    def test_not_before_is_normalised_to_utc(self):
        for given, want in (("2026-12-08T09:00:00", "2026-12-08T09:00:00.000Z"), ("2026-12-08T09:00:00+01:00", "2026-12-08T08:00:00.000Z"),
                            ("2026-12-08", "2026-12-08T00:00:00.000Z"), ("2026-12-08T09:00:00.5Z", "2026-12-08T09:00:00.500Z")):
            t = self.add(key="nb", steps=[approve_step(not_before=given)])
            self.assertEqual(t["steps"][0]["not_before"], want, given)

    def test_cannot_be_combined_with_other_step_types(self):
        for extra in ({"choices": ["a", "b"]}, {"upload": True}, {"login": {"name": "x"}}, {"secret": {"name": "studio/x"}}):
            with self.assertRaises(st.ValidationError, msg=str(extra)):
                self.add(key="bad", steps=[approve_step(**extra)])
        self.assertEqual(self.s.list(None), [])

    def test_other_invalid_forms(self):
        bad = [approve_step(value=None), approve_step(value=""), approve_step(value="   \n"), approve_step(approve="yes"),
               approve_step(to=5), approve_step(to="a\nb"), approve_step(subject="x" * 501), approve_step(not_before="tomorrow"),
               approve_step(not_before=5), approve_step(value="bad\x00text"),
               {"text": "x", "value": "v", "to": "a@b.c"}, {"text": "x", "value": "v", "subject": "s"},
               {"text": "x", "value": "v", "not_before": "2026-12-08"}, {"text": "x", "value": "v", "approve": False, "to": "a"}]
        for step in bad:
            with self.assertRaises(st.ValidationError, msg=str(step)):
                self.add(key="bad", steps=[step])
        self.assertEqual(self.s.list(None), [])
        self.add(key="fine", steps=[{"text": "x", "value": "v", "approve": False}])   # approve false is simply an ordinary step

    def test_cli_flags_and_json(self):
        p = self.ftask("add", "--project", "Studio", "--title", "T", "--key", "c/1", "--step", "Approve this email", "--value", TEXT,
                       "--approve", "--to", "sam@example.com", "--subject", "The pilot", "--not-before", "2026-12-08T09:00:00Z", check=0)
        self.assertTrue(p.stdout.startswith("created"))
        step = json.loads(self.ftask("show", "c/1", "--json").stdout)["steps"][0]
        self.assertEqual((step["approve"], step["to"], step["subject"], step["value"]), (True, "sam@example.com", "The pilot", TEXT))
        doc = {"project": "Studio", "title": "J", "key": "c/2", "steps": [approve_step()]}
        self.ftask("add", "--json", "-", input=json.dumps(doc), check=0)
        self.assertTrue(json.loads(self.ftask("show", "c/2", "--json").stdout)["steps"][0]["approve"])
        for args in (["--approve"], ["--to", "x"], ["--subject", "x"], ["--not-before", "2026-12-08"]):
            p = self.ftask("add", "--project", "P", "--title", "T", *args)
            self.assertEqual(p.returncode, 2, args)   # must come after a --step
        p = self.ftask("add", "--project", "P", "--title", "T", "--step", "x", "--approve")   # no value
        self.assertEqual(p.returncode, 2)
        p = self.ftask("add", "--project", "P", "--title", "T", "--step", "x", "--value", "v", "--approve", "--choice", "a", "--choice", "b")
        self.assertEqual(p.returncode, 2)

    def test_show_text_mentions_the_approval_state(self):
        self.add()
        self.assertIn("decision: waiting for them", self.ftask("show", "a/mail", check=0).stdout)
        self.approve()
        self.assertIn("decision: approved as written", self.ftask("show", "a/mail", check=0).stdout)


class DecisionTests(Base):
    def test_as_written_stores_the_original_and_its_hash(self):
        self.add()
        t = self.approve("as_written")
        a = t["answers"][1]
        self.assertEqual((a["decision"], a["text"], a["sha256"]), ("as_written", TEXT, sha(TEXT)))
        self.assertEqual(t["steps_done"], [1])
        self.assertEqual(t["steps"][1]["value"], TEXT)   # the original is never overwritten
        self.assertRegex(a["at"], r"^\d{4}-\d\d-\d\dT.*Z$")

    def test_changed_stores_his_text_and_the_hash_of_exactly_that(self):
        self.add()
        mine = "Hi Sam,\r\n\r\nLet's start on Tuesday 15th instead.\r\nAlex éè —"
        t = self.approve("changed", mine)
        a = t["answers"][1]
        stored = mine.replace("\r\n", "\n")
        self.assertEqual((a["decision"], a["text"]), ("changed", stored))
        self.assertEqual(a["sha256"], hashlib.sha256(stored.encode("utf-8")).hexdigest())
        self.assertEqual(t["steps"][1]["value"], TEXT)
        self.assertNotEqual(a["sha256"], sha(TEXT))

    def test_refused_keeps_no_text(self):
        self.add()
        t = self.approve("refused")
        a = t["answers"][1]
        self.assertEqual((a["decision"], a["text"], a["sha256"]), ("refused", None, None))
        self.assertEqual(t["steps_done"], [1])   # they answered: the step is ticked

    def test_changed_that_changes_nothing_counts_as_written(self):
        self.add()
        self.assertEqual(self.approve("changed", TEXT)["answers"][1]["decision"], "as_written")

    def test_each_decision_writes_one_answer_event_by_the_founder(self):
        self.add()
        self.approve("as_written")
        self.approve("changed", "other text")
        self.approve("refused")
        evs = self.answer_events()
        self.assertEqual([e["actor"] for e in evs], ["founder"] * 3)
        self.assertEqual([e["detail"]["approval"]["decision"] for e in evs], ["as_written", "changed", "refused"])
        self.assertEqual(evs[0]["detail"]["approval"]["sha256"], sha(TEXT))
        self.assertEqual(evs[1]["detail"]["approval"]["sha256"], sha("other text"))
        self.assertIn("ftask approved a/mail 2 --text-only", evs[0]["detail"]["chosen"][0])   # the push tells the agent how to read it
        self.assertEqual((evs[0]["detail"]["step"], evs[0]["detail"]["index"]), (2, 1))
        # an approval is an answer for `ftask wait`: --for answer and --for any, not --for note
        self.assertTrue(waiting.matches(evs[0], "answer") and waiting.matches(evs[0], "any"))
        self.assertFalse(waiting.matches(evs[0], "note"))
        self.assertTrue(waiting.matches(evs[0], "any", close_only=False))
        self.assertFalse(waiting.matches(evs[0], "any", close_only=True))   # notify-on = close: only the close wakes the agent
        self.assertEqual(self.s.get("a/mail")["answers"][1]["seq"], evs[2]["seq"])

    def test_deciding_the_same_thing_twice_is_a_no_op(self):
        self.add()
        self.assertTrue(self.s.set_approval("a/mail", 1, "as_written", actor="founder")["changed"])
        n = len(self.s.task_events("a/mail"))
        self.assertFalse(self.s.set_approval("a/mail", 1, "as_written", actor="founder")["changed"])
        self.assertEqual(len(self.s.task_events("a/mail")), n)
        self.assertTrue(self.s.set_approval("a/mail", 1, "refused", actor="founder")["changed"])

    def test_undo_clears_the_decision_and_the_tick(self):
        self.add()
        self.approve("changed", "mine")
        r = self.s.set_approval("a/mail", 1, "clear", actor="founder")
        self.assertTrue(r["changed"])
        self.assertEqual((r["task"]["answers"], r["task"]["steps_done"]), ({}, []))
        self.assertEqual(self.answer_events()[-1]["detail"]["chosen"], [])   # "answer cleared", as for a question
        self.assertFalse(self.s.set_approval("a/mail", 1, "clear", actor="founder")["changed"])
        self.assertEqual(self.s.approvals("a/mail")[0]["decision"], "pending")

    def test_refusals(self):
        self.add()
        for bad in (dict(decision="maybe"), dict(decision="changed", text=None), dict(decision="changed", text=""),
                    dict(decision="changed", text="  \n"), dict(decision="changed", text="x\x00y"),
                    dict(decision="changed", text="x" * 200001), dict(decision="as_written", index=0),   # step 1 is not an approve step
                    dict(decision="as_written", index=9), dict(decision="as_written", index=True), dict(decision="as_written", index="1")):
            args = dict(index=1, decision="as_written", text=None)
            args.update(bad)
            with self.assertRaises(st.ValidationError, msg=str(bad)):
                self.s.set_approval("a/mail", args["index"], args["decision"], args["text"], actor="founder")
        self.assertEqual(self.s.get("a/mail")["answers"], {})

    def test_only_the_founder_decides(self):
        self.add()
        for who in ("agent/claude", "cli", "", None):
            with self.assertRaises(st.ValidationError):
                self.s.set_approval("a/mail", 1, "as_written", actor=who)
        self.assertEqual(self.s.get("a/mail")["answers"], {})
        # and there is no CLI way to do it either, nor to answer a question
        p = self.ftask("answer", "a/mail", "2", "--other", "yes")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(self.s.get("a/mail")["answers"], {})

    def test_a_cancelled_task_withdraws_its_approval(self):
        self.add()
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only").returncode, 0)
        self.s.set_status("a/mail", "cancelled", actor="founder")
        self.assertEqual([r for r in self.s.approvals() if r["ready"]], [])
        p = self.ftask("approved", "a/mail", "2", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertIn("cancelled", p.stderr)
        self.assertEqual(self.ftask("used", "a/mail", "2").returncode, 2)
        self.assertNotIn(TEXT.split()[0], self.ftask("approved", "a/mail", "--json").stdout)
        # nor does an agent get it back by moving the task on
        for args in (("done", "a/mail"), ("open", "a/mail")):
            self.ftask(*args, check=0)
            self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only").returncode, 1, args)
            self.assertEqual(self.ftask("ready", "--json").stdout.strip(), "[]")
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")       # the human can approve it again
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only").returncode, 0)

    def test_a_task_cancelled_before_the_upgrade_does_not_get_its_approval_back(self):
        reopen = (lambda: self.s.set_status("a/mail", "open", actor="founder"),
                  lambda: self.s.upsert({"project": "P", "title": "T", "key": "a/mail"}, actor="agent", reopen=True))
        for how in reopen:
            self.add()
            self.s.set_approval("a/mail", 1, "as_written", actor="founder")
            with sqlite3.connect(self.s.path) as c:      # as an older version left it: cancelled, approval still there
                c.execute("UPDATE tasks SET status='cancelled' WHERE key='a/mail'")
            c.close()
            how()
            t = self.s.get("a/mail")
            self.assertEqual(t["status"], "open")
            self.assertEqual(t["answers"][1]["decision"], "stale")
            self.assertNotIn(1, t["steps_done"])
            self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only").returncode, 1)

    def test_a_used_text_stays_used_when_the_task_is_cancelled(self):
        self.add()
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")
        self.s.mark_used("a/mail", 1, actor="agent")
        self.s.set_status("a/mail", "cancelled", actor="founder")
        self.s.set_status("a/mail", "open", actor="founder")
        self.assertTrue(self.s.approvals("a/mail")[0]["used"])

    def test_an_earlier_time_or_none_asks_again_and_a_later_one_does_not(self):
        def put(nb):
            step = {"text": "Approve", "value": "Hello", "approve": True, **({"not_before": nb} if nb else {})}
            self.s.upsert({"project": "P", "title": "T", "key": "nb", "steps": [step]}, actor="agent")
            return self.s.approvals("nb")[0]["decision"]
        for later, want in (("2031-01-01T00:00:00+0100", "as_written"), ("2029-01-01T00:00:00Z", "stale"), (None, "stale")):
            put("2030-01-01T00:00:00Z")
            self.s.set_approval("nb", 0, "as_written", actor="founder")
            self.assertEqual(put(later), want, later)

    def test_a_changed_link_asks_again(self):
        """The link is part of what was on the screen, so a decision or an answer does not outlive a swapped one."""
        def put(link, extra):
            step = {"text": "Look, then decide", **extra, **({"link": link} if link else {})}
            self.s.upsert({"project": "P", "title": "T", "key": "ln", "steps": [step]}, actor="agent")
            return self.s.get("ln")
        for new in ("https://example.com/other", None):
            for d in ("as_written", "refused"):
                put("https://example.com/seen", {"value": "Hello", "approve": True})
                self.s.set_approval("ln", 0, "clear", actor="founder")
                self.s.set_approval("ln", 0, d, actor="founder")
                self.assertEqual(put("https://example.com/seen", {"value": "Hello", "approve": True})["answers"][0]["decision"], d)
                t = put(new, {"value": "Hello", "approve": True})
                self.assertEqual((t["answers"][0]["decision"], t["answers"][0]["was"], t["steps_done"]), ("stale", d, []), new)
                self.assertFalse(self.s.approvals("ln")[0]["ready"])
            q = {"choices": ["Yes", "No"]}
            put("https://example.com/seen", q)
            self.s.set_answer("ln", 0, ["Yes"], actor="founder")
            self.assertEqual(put("https://example.com/seen", q)["answers"], {0: ["Yes"]})
            t = put(new, q)
            self.assertEqual((t["answers"], t["steps_done"]), ({}, []), new)

    def test_a_closed_task_cannot_be_decided_on(self):
        self.add()
        self.s.set_status("a/mail", "done", actor="founder")
        with self.assertRaises(st.ValidationError):
            self.s.set_approval("a/mail", 1, "as_written", actor="founder")

    def test_a_credential_in_his_own_text_is_refused_like_in_a_note(self):
        self.add()
        with self.assertRaises(st.ValidationError):
            self.approve("changed", "Hi, my key is sk_live_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4")
        # but if the agent's own text already looks like one, the check would block every edit, so it is skipped
        self.add(key="b/mail", steps=[approve_step(value="token sk_live_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4")])
        self.s.set_approval("b/mail", 0, "changed", "token sk_live_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4 and more", actor="founder")

    def test_set_answer_does_not_apply_to_an_approve_step(self):
        self.add()
        with self.assertRaises(st.ValidationError):
            self.s.set_answer("a/mail", 1, ["x"], actor="founder")

    def test_the_hash_is_over_the_stored_utf8_bytes(self):
        self.add()
        self.approve("changed", "café \U0001F600")
        info = self.s.approvals("a/mail")[0]
        self.assertEqual(info["sha256"], hashlib.sha256("café \U0001F600".encode("utf-8")).hexdigest())
        self.assertTrue(info["intact"])
        c = st.connect(self.db)   # a hand-edited row is not trusted
        row = json.loads(c.execute("SELECT answers FROM tasks WHERE key='a/mail'").fetchone()[0])
        row["1"]["text"] = "tampered"
        c.execute("UPDATE tasks SET answers=? WHERE key='a/mail'", (json.dumps(row),))
        c.close()
        info = self.s.approvals("a/mail")[0]
        self.assertEqual((info["intact"], info["ready"]), (False, False))


class HttpTests(Base):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.t = self.add()

    def shown(self, i=1):
        """The step as the board's page has it: every decision says what was on the screen."""
        step = self.s.get(self.t["id"])["steps"][i]
        return {k: step[k] for k in st.SEEN_FIELDS if k in step}

    def post(self, body, token=True, headers=None, ref=None, action="approve"):
        if action == "approve" and "seen" not in body and body.get("decision") != "clear":
            body = {**body, "seen": self.shown()}
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}", "Content-Type": "application/json"}
        if token:
            h["X-CSRF-Token"] = self.srv.app.token
        h.update(headers or {})
        c.request("POST", f"/api/tasks/{ref or self.t['id']}/{action}", body=json.dumps(body), headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, json.loads(raw) if raw else None

    def test_needs_the_session_and_the_csrf_token(self):
        self.assertEqual(self.post({"index": 1, "decision": "as_written"})[0], 401)
        self.sign_in()
        self.assertEqual(self.post({"index": 1, "decision": "as_written"}, token=False)[0], 403)
        self.assertEqual(self.s.get("a/mail")["answers"], {})

    def test_a_press_from_a_page_that_does_not_say_which_files_it_showed(self):
        self.sign_in()
        f = self.tmp / "invoice.pdf"
        f.write_text("first")
        fid = self.s.attach_path("a/mail", str(f), by="a")["file"]["id"]
        status, j = self.post({"index": 1, "decision": "as_written"})
        self.assertEqual((status, self.s.get("a/mail")["answers"]), (400, {}))
        self.assertIn("reload the board", j["error"])
        self.assertEqual(self.post({"index": 1, "decision": "as_written", "files": ["x"]})[0], 400)
        self.assertEqual(self.post({"index": 1, "decision": "as_written", "files": [fid + 1]})[0], 400)
        self.assertEqual(self.post({"index": 1, "decision": "as_written", "files": [fid]})[0], 200)

    def test_a_step_that_was_removed_or_replaced_counts_as_changed(self):
        self.sign_in()
        seen = self.shown()
        for steps in (["Read it"], ["Read it", "Post it"], ["Read it", {"text": "Send it?", "choices": ["Yes", "No"]}]):
            self.add(steps=steps)
            status, j = self.post({"index": 1, "decision": "as_written", "seen": seen})
            self.assertEqual((status, j["code"]), (409, "StepChanged"), steps)
        self.assertEqual(self.s.get("a/mail")["answers"], {})

    def test_only_a_decision_may_have_a_body_of_two_long_texts(self):
        self.sign_in()
        long = "\u6587" * st.LIMITS["step_value"]
        self.add(steps=["Read it", {"text": "Approve", "approve": True, "value": long}])
        status, j = self.post({"index": 1, "decision": "changed", "text": long[:-1] + "!"})
        self.assertEqual(status, 200, j)
        status, j = self.post({"index": 1, "decision": "changed", "text": "x" * (server.MAX_DECISION_BODY + 1)})
        self.assertEqual((status, j["error"]), (400, "request body too large"))

    def test_the_three_decisions_and_undo_through_the_board(self):
        self.sign_in()
        status, j = self.post({"index": 1, "decision": "as_written"})
        self.assertEqual((status, j["task"]["answers"]["1"]["decision"], j["task"]["steps_done"]), (200, "as_written", [1]))
        self.assertEqual(j["task"]["answers"]["1"]["sha256"], sha(TEXT))
        status, j = self.post({"index": 1, "decision": "changed", "text": "my words"})
        self.assertEqual((status, j["task"]["answers"]["1"]["text"], j["task"]["answers"]["1"]["sha256"]), (200, "my words", sha("my words")))
        status, j = self.post({"index": 1, "decision": "refused"})
        self.assertEqual((status, j["task"]["answers"]["1"]["decision"]), (200, "refused"))
        status, j = self.post({"index": 1, "decision": "clear"})
        self.assertEqual((status, j["task"]["answers"], j["task"]["steps_done"]), (200, {}, []))
        ev = [e for e in self.s.task_events("a/mail") if e["kind"] == "answer"]
        self.assertTrue(all(e["actor"] == "founder" and e["detail"]["via"] == "ui-session" for e in ev))   # recorded as the signed-in board
        self.assertEqual(self.s.approvals("a/mail")[0]["decision"], "pending")

    def test_a_click_on_a_step_that_changed_meanwhile_is_refused(self):
        self.sign_in()
        first = self.shown()
        for change in ({"value": "I authorise the payment."}, {"to": "other@example.com"}, {"subject": "Something else"},
                       {"text": "Approve this payment"}, {"link": "https://example.com/v2"}, {"not_before": "2020-01-01T09:00:00Z"}):
            self.add(steps=["Read the brief", approve_step(**change)])
            for body in ({"decision": "as_written"}, {"decision": "changed", "text": "my words"}, {"decision": "refused"}):
                status, j = self.post({"index": 1, "seen": first, **body})
                self.assertEqual((status, j["code"]), (409, "StepChanged"), (change, body))
            self.assertEqual((self.s.get("a/mail")["answers"], self.s.approvals("a/mail")[0]["approved"]), ({}, False))
        self.assertEqual(self.post({"index": 1, "decision": "as_written", "seen": self.shown()})[0], 200)   # read again: fine

    def test_on_air_the_rev_says_which_question_was_shown(self):
        self.sign_in()
        def call(method, path, body=None):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            c.request(method, path, body=json.dumps(body) if body else None,
                      headers={"Host": f"localhost:{self.port}", "Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token, "X-Ftask-Stream": "1"})
            r = c.getresponse()
            raw = json.loads(r.read())
            c.close()
            return r.status, raw
        t = self.add(key="a/q", steps=[{"text": "Keep the shop?", "choices": ["Yes", "No"]}])
        rev = lambda: next(x for x in call("GET", "/api/tasks")[1]["tasks"] if x["steps"] and x["steps"][0].get("choices"))["steps"][0]["rev"]
        first = rev()
        for step in ({"text": "Keep the shop?", "choices": ["No", "Yes"]}, {"text": "Close the shop?", "choices": ["Yes", "No"]}):
            self.add(key="a/q", steps=[step])
            self.assertEqual(call("POST", f"/api/tasks/{t['id']}/answer", {"index": 0, "chosen_idx": [0], "seen": {"rev": first}})[0], 409)
        self.assertEqual(self.s.get("a/q")["answers"], {})
        self.assertEqual(call("POST", f"/api/tasks/{t['id']}/answer", {"index": 0, "chosen_idx": [0], "seen": {"rev": rev()}})[0], 200)
        self.assertEqual(self.s.get("a/q")["answers"], {0: ["Yes"]})

    def test_an_answer_goes_when_the_value_shown_with_the_question_changes(self):
        q = {"text": "Pay this invoice?", "value": "100", "choices": ["Yes", "No"]}
        self.add(key="a/q", steps=[q])
        self.s.set_answer("a/q", 0, ["Yes"], actor="founder")
        self.add(key="a/q", steps=[q], title="Same question")
        self.assertEqual(self.s.get("a/q")["answers"], {0: ["Yes"]})
        self.add(key="a/q", steps=[{**q, "value": "10000"}])
        self.assertEqual((self.s.get("a/q")["answers"], self.s.get("a/q")["steps_done"]), ({}, []))

    def test_a_page_that_does_not_say_what_it_showed_is_asked_to_reload(self):
        self.sign_in()
        for seen in (None, "yes", [], {}):
            self.assertIn(self.post({"index": 1, "decision": "as_written", "seen": seen})[0], (400, 409), seen)
        self.assertEqual(self.s.get("a/mail")["answers"], {})

    def test_an_answer_to_a_question_that_changed_meanwhile_is_refused(self):
        self.sign_in()
        q = {"text": "Send the invoice?", "value": "100", "choices": ["Yes", "No"]}
        t = self.add(key="a/q", steps=[q])
        self.add(key="a/q", steps=[{**q, "text": "Pay the invoice?"}])
        def answer(seen):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            c.request("POST", f"/api/tasks/{t['id']}/answer", body=json.dumps({"index": 0, "chosen": ["Yes"], "seen": seen}),
                      headers={"Host": f"localhost:{self.port}", "Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token})
            r = c.getresponse()
            r.read()
            c.close()
            return r.status
        self.assertEqual(answer(None), 400)                       # a page from before the update cannot say what it showed
        self.assertEqual(answer(q), 409)
        self.assertEqual(self.s.get("a/q")["answers"], {})
        self.assertEqual(answer({**q, "text": "Pay the invoice?"}), 200)

    def test_bad_requests_are_400s(self):
        self.sign_in()
        self.assertEqual(self.post({"index": 0, "decision": "as_written"})[0], 409)     # the page showed an approval; this is none
        for body in ({"index": 0, "decision": "clear"}, {"index": 1, "decision": "nope"}, {"index": 1, "decision": "changed"},
                     {"index": 1, "decision": "changed", "text": 5}, {"index": "1", "decision": "as_written"}, {"decision": "as_written"}):
            self.assertEqual(self.post(body)[0], 400, body)

    def test_refused_while_streaming_because_the_text_is_masked_on_air(self):
        self.sign_in()
        status, j = self.post({"index": 1, "decision": "as_written"}, headers={"X-Ftask-Stream": "1"})
        self.assertEqual((status, j["code"]), (403, "streaming"))
        self.assertEqual(self.s.get("a/mail")["answers"], {})

    def test_show_json_exposes_the_decision_under_the_steps_answer(self):
        self.sign_in()
        self.post({"index": 1, "decision": "changed", "text": "my words"})
        j = json.loads(self.ftask("show", "a/mail", "--json").stdout)
        a = j["answers"]["1"]
        self.assertEqual((a["decision"], a["text"], a["sha256"]), ("changed", "my words", sha("my words")))
        self.assertTrue(a["at"])

    def test_streaming_masks_the_text_the_recipient_and_the_hash(self):
        self.approve("changed", "my private words to Sam")
        t = self.s.get("a/mail")
        masked = redact.mask_payload(t)
        flat = json.dumps(masked)
        for secret in ("my private words", "Thanks for Tuesday", "sam@example.com", "The pilot", sha("my private words to Sam")):
            self.assertNotIn(secret, flat)
        self.assertEqual(masked["answers"][1]["decision"], "changed")   # the fact of the decision stays visible
        self.assertEqual(masked["steps"][1]["approve"], True)
        snap = redact.mask_payload(self.s.snapshot())
        self.assertNotIn("my private words", json.dumps(snap))

    def test_was_sent_is_yes_only_for_those_words_for_that_step_once_used(self):
        def ask(text="His.", since={"after": 0}, seen=self.shown(), **kw):
            return self.post({"text": text, "seen": seen, "since": since}, action="was-sent", **kw)
        self.assertEqual(ask()[0], 401)
        self.sign_in()
        self.post({"index": 1, "decision": "changed", "text": "His."})
        self.assertEqual(ask(), (200, {"sent": False}))         # approved, not used yet
        self.s.mark_used("a/mail", 1, actor="agent")
        self.assertEqual(ask(), (200, {"sent": True}))
        self.assertEqual(ask("Other."), (200, {"sent": False}))
        for other in ({"to": "bob@example.com"}, {"value": "Mail 2"}, {"text": "Mail Bob"}, {"subject": "Else"}):
            self.assertEqual(ask(seen={**self.shown(), **other}), (200, {"sent": False}))
        seq = self.answer_events()[-1]["seq"]
        self.assertEqual([ask(since=x)[1]["sent"] for x in ({"seq": seq}, {"seq": seq + 1}, {"after": seq}, {}, {"after": "x"})],
                         [True, False, False, False, False])
        self.s.upsert({"project": "Studio", "title": "Approve the reply", "key": "a/mail", "steps": ["Wait"]}, actor="agent")
        self.assertEqual(ask(), (200, {"sent": True}))          # also when the step is gone
        self.assertEqual(self.s.get(self.t["id"])["answers"], {})
        self.assertEqual(ask(headers={"X-Ftask-Stream": "1"})[0], 403)
        self.assertEqual(ask(token=False)[0], 403)

    def test_was_sent_ends_with_an_undo_and_knows_an_older_decision_by_its_number(self):
        def ask(since):
            return self.post({"text": "His.", "seen": self.shown(), "since": since}, action="was-sent")[1]["sent"]
        self.sign_in()
        self.post({"index": 1, "decision": "changed", "text": "His."})
        self.s.mark_used("a/mail", 1, actor="agent")
        seq = self.answer_events()[-1]["seq"]
        c = sqlite3.connect(str(self.s.path))                     # as a board before 0.6.1 wrote it: without the mark of the text
        try:
            detail = json.loads(c.execute("SELECT detail FROM events WHERE seq=?", (seq,)).fetchone()[0])
            c.execute("UPDATE events SET detail=? WHERE seq=?", (json.dumps({**detail, "approval": {k: v for k, v in detail["approval"].items() if k != "of"}}), seq))
            c.commit()
            self.assertEqual([ask({"seq": seq}), ask({"after": 0})], [True, False])
            c.execute("UPDATE events SET detail=? WHERE seq=?", (json.dumps(detail), seq))
            c.commit()
        finally:
            c.close()
        self.assertEqual([ask({"seq": seq}), ask({"after": 0})], [True, True])
        self.post({"index": 1, "decision": "clear"})
        self.assertEqual([ask({"seq": seq}), ask({"after": 0})], [False, False])


class UsableTests(Base):
    def test_text_only_prints_exactly_the_approved_text_and_exits_0(self):
        self.add()
        self.approve("changed", "L1\nL2 é\n\n")   # trailing newlines are kept: it is exact
        p = self.ftask_bytes("approved", "a/mail", "2", "--text-only")
        self.assertEqual((p.returncode, p.stdout, p.stderr), (0, "L1\nL2 é\n\n".encode("utf-8"), b""))
        self.approve("as_written")
        p = self.ftask_bytes("approved", "a/mail", "2", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (0, TEXT.encode("utf-8")))   # byte for byte, no newline added

    def ftask_bytes(self, *args):
        import subprocess
        import sys
        from helpers import FTASK
        return subprocess.run([sys.executable, FTASK, *args], capture_output=True, env=self.env(), timeout=60)

    def test_text_only_exit_codes(self):
        self.add()
        p = self.ftask_bytes("approved", "a/mail", "2", "--text-only")   # not answered yet
        self.assertEqual((p.returncode, p.stdout), (1, b""))
        self.assertIn(b"not decided yet", p.stderr)
        self.approve("refused")
        p = self.ftask_bytes("approved", "a/mail", "2", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (1, b""))
        self.assertIn(b"refused", p.stderr)
        self.approve("as_written")
        self.assertEqual(self.ftask_bytes("approved", "a/mail", "2", "--text-only").returncode, 0)
        self.assertEqual(self.ftask("approved", "a/mail", "1", "--text-only").returncode, 2)       # step 1 is not an approve step
        self.assertEqual(self.ftask("approved", "a/mail", "--text-only").returncode, 2)            # needs the step number
        self.assertEqual(self.ftask("approved", "a/mail", "0").returncode, 2)
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only", "--json").returncode, 2)
        self.assertEqual(self.ftask("approved", "no/such/task", "2", "--text-only").returncode, 3)
        self.assertEqual(self.ftask("approved", "no/such/task").returncode, 3)

    def test_text_only_exits_1_before_not_before_and_0_after(self):
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        self.add(steps=[approve_step(not_before=future)])
        self.approve("as_written", index=0)
        p = self.ftask_bytes("approved", "a/mail", "1", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (1, b""))
        self.assertIn(b"not before", p.stderr)
        self.add(steps=[approve_step(not_before=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat())])
        self.assertEqual(self.ftask_bytes("approved", "a/mail", "1", "--text-only").returncode, 1)      # brought forward: asked again
        self.approve("as_written", index=0)
        p = self.ftask_bytes("approved", "a/mail", "1", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (0, TEXT.encode()))

    def test_approved_lists_decision_to_subject_hash_not_before_and_ready(self):
        self.add(steps=["x", approve_step(not_before="2020-01-01T00:00:00Z"), approve_step(text="Second", to="b@c.d")])
        out = self.ftask("approved", "a/mail", check=0).stdout
        self.assertIn("decision:   not decided yet", out)
        self.assertIn("ready:      no, not decided yet", out)
        self.approve("as_written", index=1)
        self.approve("refused", index=2)
        out = self.ftask("approved", "a/mail", check=0).stdout
        self.assertIn("to:         sam@example.com", out)
        self.assertIn("subject:    The pilot", out)
        self.assertIn("sha256:     " + sha(TEXT), out)
        self.assertIn("not before: 2020-01-01T00:00:00.000Z", out)
        self.assertIn("ready:      yes", out)
        self.assertIn("NOT to be sent (refused)", out)
        one = self.ftask("approved", "a/mail", "2", check=0).stdout
        self.assertNotIn("step 3", one)
        j = json.loads(self.ftask("approved", "a/mail", "--json", check=0).stdout)
        self.assertEqual([(x["step"], x["decision"], x["ready"]) for x in j], [(2, "as_written", True), (3, "refused", False)])
        self.assertEqual((j[0]["text"], j[0]["sha256"], j[0]["to"], j[0]["subject"], j[0]["not_before"]),
                         (TEXT, sha(TEXT), "sam@example.com", "The pilot", "2020-01-01T00:00:00.000Z"))
        self.assertEqual(self.ftask("approved", "a/mail", check=0).returncode, 0)
        self.add(key="plain", steps=["just a step"])
        self.assertIn("no approve steps", self.ftask("approved", "plain", check=0).stdout)

    def test_ready_lists_across_all_tasks_only_what_is_approved_and_due_and_unused(self):
        far = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
        self.add(key="t/ok", steps=[approve_step()])
        self.add(key="t/future", steps=[approve_step(not_before=far)])
        self.add(key="t/past", steps=[approve_step(not_before="2020-01-01T00:00:00Z")])
        self.add(key="t/refused", steps=[approve_step()])
        self.add(key="t/pending", steps=[approve_step()])
        self.add(key="t/done", steps=[approve_step()], waiting_on="")
        self.add(key="t/plain", steps=["x"])
        for key, d in (("t/ok", "as_written"), ("t/future", "as_written"), ("t/past", "changed"), ("t/refused", "refused"), ("t/done", "as_written")):
            self.s.set_approval(key, 0, d, "changed words" if d == "changed" else None, actor="founder")
        self.s.set_status("t/done", "done", actor="founder")   # a closed task still lists what was approved and not used
        rows = json.loads(self.ftask("ready", "--json", check=0).stdout)
        self.assertEqual(sorted(r["key"] for r in rows), ["t/done", "t/ok", "t/past"])
        text = self.ftask("ready", check=0).stdout
        self.assertEqual(len(text.strip().splitlines()), 3)
        self.assertIn("t/ok  step 1  to sam@example.com  subject The pilot  sha256 " + sha(TEXT)[:12], text)

    def test_used_marks_a_step_and_ready_stops_listing_it(self):
        self.add()
        self.approve("as_written")
        self.assertEqual([r["key"] for r in self.s.approvals() if r["ready"]], ["a/mail"])
        p = self.ftask("used", "a/mail", "2", "--note", "sent 09:02", "--by", "studio/claude", check=0)
        self.assertIn("marked used", p.stdout)
        self.assertIn("no approved text", self.ftask("ready", check=0).stdout)
        info = json.loads(self.ftask("approved", "a/mail", "2", "--json").stdout)[0]
        self.assertEqual((info["used"], info["used_by"], info["used_note"], info["ready"]), (True, "studio/claude", "sent 09:02", False))
        ev = [e for e in self.s.task_events("a/mail") if e["kind"] == "used"]
        self.assertEqual((len(ev), ev[0]["actor"], ev[0]["detail"]["sha256"]), (1, "studio/claude", sha(TEXT)))
        self.assertIn("was already marked used", self.ftask("used", "a/mail", "2", "--by", "studio/claude", check=0).stdout)
        self.assertEqual(len([e for e in self.s.task_events("a/mail") if e["kind"] == "used"]), 1)
        self.assertIn("used (sha256", self.ftask("show", "a/mail", check=0).stdout)
        # the text can still be read after it was used
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only", check=0).stdout, TEXT)
        # a fresh decision by the human makes it ready again
        self.approve("changed", "second version")
        self.assertEqual([r["key"] for r in self.s.approvals() if r["ready"]], ["a/mail"])

    def test_used_is_refused_unless_approved_and_due_and_never_by_the_founder(self):
        self.add()
        self.assertEqual(self.ftask("used", "a/mail", "2", "--by", "x/claude").returncode, 2)   # not decided
        self.approve("refused")
        self.assertEqual(self.ftask("used", "a/mail", "2", "--by", "x/claude").returncode, 2)
        self.approve("as_written")
        self.assertEqual(self.ftask("used", "a/mail", "1", "--by", "x/claude").returncode, 2)   # not an approve step
        self.assertEqual(self.ftask("used", "a/mail", "0").returncode, 2)
        self.assertEqual(self.ftask("used", "a/mail", "2", "--by", "founder").returncode, 2)
        self.assertEqual(self.ftask("used", "a/mail", "2", env={"FTASK_BY": "founder"}).returncode, 2)
        with self.assertRaises(st.ValidationError):
            self.s.mark_used("a/mail", 1, actor="founder")
        self.assertEqual([e for e in self.s.task_events("a/mail") if e["kind"] == "used"], [])
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        self.add(key="later", steps=[approve_step(not_before=future)])
        self.s.set_approval("later", 0, "as_written", actor="founder")
        self.assertEqual(self.ftask("used", "later", "1", "--by", "x/claude").returncode, 2)   # must not be used yet


class ReAddTests(Base):
    def test_json_cancellation_withdraws_approval_after_reopening(self):
        self.add()
        self.approve("changed", "my approved words")
        self.s.set_step("a/mail", 0, True, actor="founder")
        self.ftask("add", "--json", "-", "--by", "agent/claude",
                   input=json.dumps({"key": "a/mail", "status": "cancelled"}), check=0)
        t = self.s.get("a/mail")
        ev = self.s.task_events("a/mail")[-1]
        self.assertEqual((ev["kind"], ev["actor"], ev["detail"]),
                         ("cancelled", "agent/claude", {"from": "open", "waiting_on": ""}))
        self.assertEqual(t["answers"][1], {"decision": "stale", "was": "changed", "at": ev["at"], "why": "cancelled",
                                             "words": "my approved words", "same": True, "seq": t["answers"][1]["seq"]})
        self.assertEqual((t["status"], t["steps_done"]), ("cancelled", [0]))
        self.ftask("add", "--json", "-", "--reopen", input=json.dumps({"key": "a/mail"}), check=0)
        self.assertEqual(self.s.get("a/mail")["status"], "open")
        p = self.ftask("approved", "a/mail", "2", "--text-only")
        self.assertEqual((p.returncode, p.stdout), (1, ""))
        self.assertEqual(self.ftask("ready", "--json", check=0).stdout.strip(), "[]")
        self.approve()
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only", check=0).stdout, TEXT)

    def test_cancellation_with_step_changes_withdraws_only_surviving_approvals(self):
        for shorten in (False, True):
            with self.subTest(shorten=shorten):
                key = f"cancel/{shorten}"
                self.add(key=key, steps=["Read", approve_step(), approve_step(text="Second"), approve_step(text="Third")])
                for i in (1, 2, 3):
                    self.approve(key=key, index=i)
                self.s.set_step(key, 0, True, actor="founder")
                steps = ["Read", approve_step(), approve_step(text="Second", value="new text")]
                if not shorten:
                    steps.append("Plain now")
                t = self.s.upsert({"key": key, "steps": steps, "status": "cancelled"}, actor="agent/claude")["task"]
                events = self.s.task_events(key)
                self.assertEqual(set(t["answers"]), {1, 2})
                self.assertEqual(t["answers"][1],
                                 {"decision": "stale", "was": "as_written", "at": events[-1]["at"], "why": "cancelled"})
                self.assertEqual((t["answers"][2]["decision"], t["answers"][2]["was"]), ("stale", "as_written"))
                self.assertNotIn("why", t["answers"][2])   # already cleared by the text change
                self.assertEqual(t["steps_done"], [] if shorten else [0])
                self.assertEqual([e["kind"] for e in events[-2:]], ["updated", "cancelled"])
                self.assertEqual(events[-2]["detail"]["approvals_cleared"], [3])
                self.s.upsert({"key": key}, reopen=True)
                self.assertFalse(any(a["ready"] for a in self.s.approvals(key)))

    def test_upsert_cancellation_preserves_used_text_and_withdraws_refusals(self):
        self.add(steps=[approve_step(), approve_step(text="Refused")])
        self.approve(index=0)
        self.s.mark_used("a/mail", 0, actor="agent")
        self.approve("refused", index=1)
        used = self.s.get("a/mail")["answers"][0]
        t = self.s.upsert({"key": "a/mail", "status": "cancelled"})["task"]
        self.assertEqual((t["answers"][0], t["steps_done"]), (used, [0]))
        self.assertEqual((t["answers"][1]["decision"], t["answers"][1]["was"], t["answers"][1]["why"]),
                         ("stale", "refused", "cancelled"))
        self.s.upsert({"key": "a/mail"}, reopen=True)
        self.assertTrue(self.s.approvals("a/mail")[0]["used"])

    def test_other_upsert_updates_keep_approval(self):
        for fields in ({"why": "More context"}, {"status": "done"}, {"status": "waiting", "waiting_on": "Reply"}):
            with self.subTest(fields=fields):
                key = "keep/" + fields.get("status", "open")
                self.add(key=key)
                approved = self.approve(key=key)["answers"]
                t = self.s.upsert({"key": key, **fields})["task"]
                self.assertEqual((t["answers"], t["steps_done"]), (approved, [1]))

    def readd(self, steps, key="a/mail"):
        return self.s.upsert({"project": "Studio", "title": "Approve the reply", "key": key, "steps": steps}, actor="agent/claude")

    def test_changing_the_text_clears_the_approval_and_says_so(self):
        self.add()
        self.approve("as_written")
        r = self.readd(["Read the brief", approve_step(value=TEXT + "\nP.S. new line")])
        t = r["task"]
        self.assertEqual(t["answers"][1]["decision"], "stale")
        self.assertEqual(t["answers"][1]["was"], "as_written")
        self.assertEqual(t["steps_done"], [])                     # they must decide again
        self.assertEqual(self.s.approvals("a/mail")[0]["decision"], "stale")
        self.assertFalse(self.s.approvals("a/mail")[0]["ready"])
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only").returncode, 1)
        ev = self.s.task_events("a/mail")[-1]
        self.assertEqual((ev["kind"], ev["detail"]["approvals_cleared"]), ("updated", [2]))
        self.assertIn("the text, link or a file changed", self.ftask("approved", "a/mail", check=0).stdout)
        # they approve the new text: the note goes away and the decision is on the new text
        t = self.approve("as_written")
        self.assertEqual((t["answers"][1]["decision"], t["answers"][1]["text"]), ("as_written", TEXT + "\nP.S. new line"))
        self.assertEqual(t["steps_done"], [1])

    def test_changing_to_or_subject_also_clears_it(self):
        for field, value in (("to", "someone.else@example.com"), ("subject", "A different subject"), ("text", "Approve the email now")):
            self.add(key=f"k/{field}")
            self.approve(key=f"k/{field}")
            self.readd(["Read the brief", approve_step(**{field: value})], key=f"k/{field}")
            self.assertEqual(self.s.get(f"k/{field}")["answers"][1]["decision"], "stale", field)

    def test_a_refusal_does_not_carry_over_to_new_text_either(self):
        self.add()
        self.approve("refused")
        self.readd(["Read the brief", approve_step(value="a quite different text")])
        a = self.s.get("a/mail")["answers"][1]
        self.assertEqual((a["decision"], a["was"]), ("stale", "refused"))

    def test_an_unchanged_step_keeps_its_approval_and_its_tick(self):
        self.add()
        self.approve("changed", "mine")
        n = len(self.s.task_events("a/mail"))
        r = self.readd(["Read the brief", approve_step()])
        self.assertEqual(r["action"], "unchanged")
        self.assertEqual(len(self.s.task_events("a/mail")), n)
        # a change elsewhere (title of step 1, why, a different not_before) leaves the approval alone
        r = self.readd(["Read the brief again", approve_step(not_before="2030-01-01T00:00:00Z")])
        t = r["task"]
        self.assertEqual((t["answers"][1]["decision"], t["answers"][1]["text"], t["steps_done"]), ("changed", "mine", [1]))
        self.assertEqual(self.s.approvals("a/mail")[0]["not_before"], "2030-01-01T00:00:00.000Z")
        self.assertEqual(self.s.task_events("a/mail")[-1]["detail"].get("approvals_cleared"), None)

    def test_one_of_two_approve_steps_changes(self):
        two = lambda second: ["Read", approve_step(text="First", value="one"), approve_step(text="Second", value=second)]
        self.add(steps=two("two"))
        self.approve(index=1)
        self.approve(index=2)
        t = self.readd(two("TWO"))["task"]
        self.assertEqual((t["answers"][1]["decision"], t["answers"][2]["decision"], t["steps_done"]), ("as_written", "stale", [1]))

    def test_adding_a_step_keeps_unchanged_approvals_and_resets_everything_else_as_before(self):
        steps = ["Read", approve_step(), {"text": "Night?", "choices": ["Sun", "Sat"]}]
        self.add(steps=steps)
        self.approve()
        self.s.set_answer("a/mail", 2, ["Sun"], actor="founder")
        self.s.set_step("a/mail", 0, True, actor="founder")
        t = self.readd(steps + ["One more"])["task"]
        self.assertEqual(t["answers"], {1: self.s.get("a/mail")["answers"][1]})   # the question's answer and the plain tick are reset...
        self.assertEqual(t["answers"][1]["decision"], "as_written")                  # ...the unchanged approval is not
        self.assertEqual(t["steps_done"], [1])
        ev = self.s.task_events("a/mail")[-1]
        self.assertTrue(ev["detail"]["steps_reset"])

    def test_removing_the_approve_step_drops_its_answer(self):
        self.add()
        self.approve()
        t = self.readd(["Read the brief", "plain now"])["task"]
        self.assertEqual((t["answers"], t["steps_done"]), ({}, []))

    def test_other_step_types_behave_exactly_as_before(self):
        steps = [{"text": "Night?", "choices": ["Sun", "Sat"]}, {"text": "Games?", "choices": ["a", "b"], "multi": True}, "plain"]
        self.add(key="q", steps=steps)
        self.s.set_answer("q", 0, ["Sun"], actor="founder")
        self.s.set_answer("q", 1, ["a"], actor="founder")
        s2 = [dict(x) if isinstance(x, dict) else x for x in steps]
        s2[1] = {"text": "Games?", "choices": ["a", "b", "c"], "multi": True}
        t = self.readd(s2, key="q")["task"]
        self.assertEqual((t["answers"], t["steps_done"]), ({0: ["Sun"]}, [0]))
        t = self.readd(s2[:2], key="q")["task"]
        self.assertEqual((t["answers"], t["steps_done"]), ({}, []))

    def test_their_own_version_stays_in_the_note_and_is_never_printed_as_approved(self):
        P = ["Read the brief", approve_step()]
        self.add(steps=P)
        seq = self.approve("changed", "mine, better")["answers"][1]["seq"]
        note = lambda: self.s.get("a/mail")["answers"][1]
        self.s.set_status("a/mail", "cancelled", actor="agent")
        self.s.set_status("a/mail", "open", actor="agent")
        self.assertEqual({k: v for k, v in note().items() if k != "at"},
                         {"decision": "stale", "was": "changed", "why": "cancelled", "words": "mine, better", "same": True, "seq": seq})
        self.assertEqual(self.s.get("a/mail")["steps_done"], [])
        for args in (("2",), ("2", "--text-only"), ("2", "--json"), ()):
            p = self.ftask("approved", "a/mail", *args)
            self.assertNotIn("mine, better", p.stdout + p.stderr, args)
        self.assertEqual(self.ftask("approved", "a/mail", "2", "--text-only").returncode, 1)
        self.assertNotIn("mine, better", self.ftask("ready", "--json").stdout + self.ftask("show", "a/mail").stdout)
        self.assertEqual(self.ftask("used", "a/mail", "2", "--by", "x/claude").returncode, 2)
        self.readd(["Read the brief", approve_step(value="Another text")])
        self.assertEqual((note()["words"], note()["same"]), ("mine, better", False))
        self.readd(P)                                          # and back again: no longer sure, so beside the box
        self.assertEqual((note()["words"], note()["same"]), ("mine, better", False))
        self.readd(["Read the brief", approve_step(value="mine, better")])      # the agent took it over
        self.assertNotIn("words", note())

    def test_a_brought_forward_time_keeps_their_version_for_the_same_text(self):
        self.add(steps=[approve_step(not_before="2030-01-01T09:00:00Z")])
        self.approve("changed", "mine", index=0)
        a = self.readd([approve_step()])["task"]["answers"][0]
        self.assertEqual((a["why"], a["words"], a["same"]), ("time", "mine", True))

    def test_only_their_own_unsent_version_is_kept(self):
        self.add()
        self.approve("as_written")
        self.assertNotIn("words", self.readd(["Read the brief", approve_step(value="B")])["task"]["answers"][1])
        self.approve("changed", "mine")
        self.assertEqual(self.ftask("used", "a/mail", "2", "--by", "x/claude").returncode, 0)
        self.assertNotIn("words", self.readd(["Read the brief", approve_step(value="C")])["task"]["answers"][1])

    def test_their_version_goes_with_its_step_to_another_place(self):
        one, two = approve_step(text="First", value="one"), approve_step(text="Second", value="two")
        self.add(steps=[one, two])
        self.approve("changed", "my one", index=0)
        self.approve("changed", "my two", index=1)
        r = self.readd(["Read", one, two])
        a = r["task"]["answers"]
        self.assertEqual({i: (x["decision"], x["why"], x["words"], x["same"]) for i, x in a.items()},
                         {1: ("stale", "moved", "my one", True), 2: ("stale", "moved", "my two", True)})
        self.assertEqual(r["task"]["steps_done"], [])
        self.assertEqual(self.s.task_events("a/mail")[-1]["detail"]["approvals_cleared"], [2, 3])
        a = self.readd([two, "Read", one])["task"]["answers"]      # a withdrawn one goes along too
        self.assertEqual({i: x["words"] for i, x in a.items()}, {0: "my two", 2: "my one"})

    def test_their_version_finds_the_text_it_became(self):
        one, two = approve_step(text="First", value="one"), approve_step(text="Second", value="two")
        v2, link = {**one, "value": "one v2"}, {**one, "link": "https://example.com/x"}
        other = approve_step(text="Quite other", value="x", to="kim@example.com")
        cases = {   # new steps -> {index: (words, same)}
            "above and changed": ([one], ["Read", v2], {1: ("my 0", False)}),
            "above removed and changed": (["Read", one], [v2], {0: ("my 1", False)}),
            "above and a new link": ([one], ["Read", link], {1: ("my 0", False)}),
            "above and reworded": ([one], ["Read", {**v2, "text": "Now this"}], {1: ("my 0", False)}),
            "swapped and changed": ([one, two], [two, v2], {0: ("my 1", True), 1: ("my 0", False)}),
            "at two places now": ([one], ["Read", one, one], {1: ("my 0", True)}),
            "a new one above": ([one], [other, one], {1: ("my 0", True)}),
            "the first one removed": ([one, two], [two], {0: ("my 1", True)}),
            "both changed and one reworded": ([one, two], ["Read", v2, {**two, "text": "Now this", "value": "two v2"}], {1: ("my 0", False), 2: ("my 1", False)}),
            "two alike, both changed": ([one, v2], ["Read", {**one, "value": "a"}, {**one, "value": "b"}], {1: ("my 0", False), 2: ("my 1", False)}),
        }
        for name, (old, new, want) in cases.items():
            with self.subTest(name):
                key = "k/" + name.replace(" ", "-")
                self.add(key=key, steps=old)
                for i, x in enumerate(old):
                    if isinstance(x, dict):
                        self.approve("changed", f"my {i}", key=key, index=i)
                t = self.readd(new, key=key)["task"]
                self.assertEqual({i: (a.get("words"), a.get("same")) for i, a in t["answers"].items()}, want)
                self.assertEqual(self.s.task_events(key)[-1]["detail"]["approvals_cleared"], sorted(i + 1 for i in want))
                self.assertEqual(t["steps_done"], [])

    def test_words_never_take_the_place_of_another_text(self):
        one, two = approve_step(text="First", value="one"), approve_step(text="Second", value="two")
        self.add(steps=[one, two])
        self.approve("changed", "my one", index=0)
        self.approve("as_written", index=1)
        t = self.readd(["Read", two])["task"]
        self.assertEqual((t["answers"][1]["decision"], t["steps_done"]), ("as_written", [1]))

    def test_words_are_not_put_beside_another_old_text(self):
        one, two = approve_step(text="First", value="one"), approve_step(text="Second", value="two")
        self.add(steps=[one, two])
        self.approve("changed", "my one", index=0)
        self.assertNotIn("my one", json.dumps(self.readd([two])["task"]["answers"]))       # its text is gone
        a, b = approve_step(value="a"), approve_step(value="b")      # alike but for the text
        self.add(key="k/alike", steps=[a, b])
        self.approve("changed", "my b", key="k/alike", index=1)
        t = self.readd(["Read", approve_step(value="a2"), approve_step(value="b2")], key="k/alike")["task"]
        self.assertEqual({i: x["words"] for i, x in t["answers"].items()}, {2: "my b"})

    def test_their_version_outlives_a_later_decision_that_is_withdrawn_too(self):
        for decision in ("as_written", "refused"):
            with self.subTest(decision):
                key = "k/" + decision
                self.add(key=key)
                self.approve("changed", "mine", key=key)
                self.s.set_status(key, "cancelled", actor="agent")
                self.s.set_status(key, "open", actor="agent")
                self.approve(decision, key=key)
                a = self.readd(["Read the brief", approve_step(value="B")], key=key)["task"]["answers"][1]
                self.assertEqual((a["was"], a["words"], a["same"]), (decision, "mine", False))

    def test_a_moved_text_is_not_ticked_by_the_step_that_was_there(self):
        self.add(steps=["Read", approve_step()])
        self.s.set_step("a/mail", 0, True, actor="founder")
        self.approve("changed", "mine")
        t = self.readd([approve_step(), "Read"])["task"]
        self.assertEqual((t["answers"][0]["words"], 0 in t["steps_done"]), ("mine", False))

    def test_undo_of_a_new_decision_brings_the_note_back(self):
        self.add()
        self.approve("changed", "mine")
        self.readd(["Read the brief", approve_step(value="B")])
        note = self.s.get("a/mail")["answers"][1]
        self.approve("as_written")
        self.approve("refused")
        self.assertEqual(self.s.set_approval("a/mail", 1, "clear")["task"]["answers"][1], note)
        r = self.s.set_approval("a/mail", 1, "clear")          # an Undo that comes late takes nothing away
        self.assertEqual((r["changed"], r["task"]["answers"][1]), (False, note))

    def test_the_note_is_masked_on_air(self):
        self.add()
        self.approve("changed", "zebra words")
        self.readd(["Read the brief", approve_step(value="B")])
        self.assertNotIn("zebra", json.dumps(redact.mask_payload(self.s.get("a/mail"))))
        self.approve("as_written")
        self.assertIn("zebra", json.dumps(self.s.get("a/mail")))
        self.assertNotIn("zebra", json.dumps(redact.mask_payload(self.s.get("a/mail"))))


class HookTests(Base):
    def recorder(self, name, out):
        return self.write_hook(name, f'echo "$FTASK_EVENT $FTASK_ACTOR" >> "{out}"\ncat >> "{out}.json"\necho >> "{out}.json"\n')

    def test_a_founder_approval_runs_the_answer_and_any_hooks_like_an_answer(self):
        self.add()
        out = self.tmp / "hook.out"
        self.recorder("on-answer", out)
        self.recorder("on-any", out)
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")
        eventually(lambda: out.exists() and out.read_text().count("answer founder") >= 2)
        with open(str(out) + ".json") as f:
            ev = [json.loads(x) for x in f.read().splitlines() if x.strip()]
        self.assertEqual({e["kind"] for e in ev}, {"answer"})
        self.assertEqual(ev[0]["detail"]["approval"]["decision"], "as_written")
        self.assertNotIn(TEXT, json.dumps(ev[0]))   # the text itself is not pushed: the agent reads it with `ftask approved`

    def test_used_by_an_agent_fires_nothing(self):
        self.add()
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")
        out = self.tmp / "hook.out"
        time.sleep(0.5)
        self.recorder("on-any", out)
        self.recorder("on-answer", out)
        self.s.mark_used("a/mail", 1, "sent", actor="studio/claude")
        self.ftask("used", "a/mail", "2", "--by", "studio/claude", check=0)
        time.sleep(1.0)
        self.assertFalse(out.exists())
        self.assertEqual(len([e for e in self.s.task_events("a/mail") if e["kind"] == "used"]), 1)

    def test_used_does_not_change_who_owns_the_task(self):
        with mock.patch.dict(os.environ, {"FTASK_OWNER_PANE": "pane-owner", "CLAUDE_CODE_SESSION_ID": "sess-owner"}):
            self.add()
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")
        tid = self.s.get("a/mail")["id"]
        read = lambda: self.s._conn().execute("SELECT context FROM owners WHERE task_id=?", (tid,)).fetchone()["context"]
        before = read()
        self.assertIn("pane-owner", before)
        with mock.patch.dict(os.environ, {"FTASK_OWNER_PANE": "pane-sender", "CLAUDE_CODE_SESSION_ID": "sess-sender"}):
            self.s.mark_used("a/mail", 1, "sent", actor="sender/claude")
        self.assertEqual(read(), before)
        # while another agent action of the same kind (a reply) still does, as it always did
        with mock.patch.dict(os.environ, {"FTASK_OWNER_PANE": "pane-sender", "CLAUDE_CODE_SESSION_ID": "sess-sender"}):
            self.s.add_reply("a/mail", "hello", actor="sender/claude")
        self.assertIn("pane-sender", read())

    def test_a_change_to_the_text_by_an_agent_fires_no_founder_hook(self):
        self.add()
        self.s.set_approval("a/mail", 1, "as_written", actor="founder")
        out = self.tmp / "hook.out"
        time.sleep(0.5)
        self.recorder("on-any", out)
        self.s.upsert({"project": "Studio", "title": "Approve the reply", "key": "a/mail",
                       "steps": ["Read the brief", approve_step(value="new")]}, actor="agent/claude")
        time.sleep(1.0)
        self.assertFalse(out.exists())


class FileSwapTests(TempDbCase):
    """What was approved with a file in sight is not approved with another one in its place."""

    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "T", "key": "k", "steps": [{"text": "Approve this email", "value": "Hello", "approve": True}]}, "a")
        self.f = self.tmp / "invoice.pdf"
        self.attach("first")

    def attach(self, words):
        self.f.write_text(words)
        return self.s.attach_path("k", str(self.f), by="a")["file"]

    def decision(self):
        return self.s.get("k")["answers"][0]["decision"]

    def approve(self):
        self.s.set_approval("k", 0, "as_written")

    def test_replaced_or_removed(self):
        self.approve()
        self.attach("first")                          # the same file again changes nothing
        self.assertEqual(self.decision(), "as_written")
        f = self.attach("another")
        a = self.s.get("k")["answers"][0]
        self.assertEqual((a["decision"], a["why"], a["was"]), ("stale", "file", "as_written"))
        self.assertNotIn(0, self.s.get("k")["steps_done"])
        self.approve()
        self.s.remove_file(f["id"], actor="a")
        self.assertEqual(self.decision(), "stale")

    def test_the_history_says_which_steps_are_to_be_decided_again(self):
        updated = lambda: [e for e in self.s.task_events("k") if e["kind"] == "updated"]       # noqa: E731
        self.attach("another")
        self.assertEqual(updated(), [], "nothing was decided")
        self.approve()
        n = len(updated())
        self.attach("a third")
        new = updated()[n:]
        self.assertEqual([(e["actor"], e["detail"]["approvals_cleared"]) for e in new], [("a", [1])])
        self.assertIn("to be decided again: step 1", cli._detail(new[0]))
        self.attach("a fourth")
        self.assertEqual(len(updated()), n + 1, "it was to be decided again already")

    def test_their_own_version_is_kept_and_not_approved(self):
        self.s.set_approval("k", 0, "changed", "Hello Sam")
        self.attach("another")
        a = self.s.get("k")["answers"][0]
        self.assertEqual((a["decision"], a["why"], a["words"], a["same"]), ("stale", "file", "Hello Sam", True))
        info = self.s.approvals("k")[0]
        self.assertEqual((info["approved"], info["ready"], info["text"]), (False, False, None))

    def test_another_version_put_on_another_step_counts_too(self):
        self.approve()
        self.f.write_text("another")                  # nothing lies on that step yet, so nothing is replaced there
        self.s.attach_path("k", str(self.f), step_index=0, by="a")
        self.assertEqual((self.decision(), len(self.s.get("k")["files"])), ("stale", 2))

    def test_the_same_file_on_another_step_does_not_but_the_next_version_does(self):
        self.approve()
        self.f.write_text("first")
        self.s.attach_path("k", str(self.f), step_index=0, by="a")
        self.assertEqual(self.decision(), "as_written", "the same file, shown at another place")
        self.f.write_text("another")
        self.s.attach_path("k", str(self.f), step_index=0, by="a")
        self.assertEqual(self.decision(), "stale")
        self.approve()
        self.f.write_text("a third")
        self.s.attach_path("k", str(self.f), by="a")
        self.assertEqual(self.decision(), "stale")
        self.approve()
        other = self.tmp / "extra.pdf"
        other.write_text("extra")
        self.s.attach_path("k", str(other), by="a")
        self.assertEqual(self.decision(), "as_written", "an extra file")

    def test_on_a_done_task_it_is_refused_until_the_task_is_open_again(self):
        self.approve()
        self.s.set_status("k", "done", "founder")
        with self.assertRaises(st.ValidationError):
            self.attach("another")
        with self.assertRaises(st.ValidationError):
            self.s.remove_file(self.s.get("k")["files"][0]["id"], actor="a")
        self.assertEqual((self.decision(), Path(self.s.get("k")["files"][0]["path"]).read_text()), ("as_written", "first"))
        self.s.set_status("k", "open", "a")
        self.attach("another")
        self.assertEqual(self.decision(), "stale")

    def test_a_press_is_about_the_files_on_the_screen(self):
        shown = [f["id"] for f in self.s.get("k")["files"]]
        self.attach("another")
        with self.assertRaises(st.ValidationError):
            self.s.set_approval("k", 0, "as_written", files=shown)
        self.assertEqual(self.s.get("k")["answers"], {})
        self.s.set_approval("k", 0, "as_written", files=[f["id"] for f in self.s.get("k")["files"]])


if __name__ == "__main__":
    unittest.main()
