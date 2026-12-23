"""Urgent-only phone alerts."""
import json
import os
from datetime import datetime, timezone

from helpers import TempDbCase
from ftask import alerts
from ftask import store as st


class FakeResp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b"{}"


class AlertTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        self.cfg = {**alerts.DEFAULTS, "ntfy_topic": "fb-test-topic-123456", "board_url": "https://board.example/"}

    def opener(self, req, timeout):
        self.sent.append(req)
        return FakeResp()

    def task(self, **kw):
        t = {"id": "abc123", "status": "open", "priority": 10, "kind": "decide", "project": "Shop", "title": "Pay the invoice for Acme", "key": "k"}
        t.update(kw)
        return t

    NOON = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)

    def test_urgent_task_sends_a_fixed_text_only(self):
        r = alerts.send(self.task(), self.db_dir(), cfg=self.cfg, now=self.NOON, opener=self.opener)
        self.assertEqual(r, "sent")
        req = self.sent[0]
        self.assertEqual(req.full_url, "https://ntfy.sh/fb-test-topic-123456")
        self.assertEqual(req.data.decode(), alerts.TEXT)
        self.assertNotIn("Acme", json.dumps(dict(req.header_items())))
        self.assertEqual(req.get_header("Click"), "https://board.example/#task=abc123")

    def test_not_urgent_agent_tasks_and_notices_do_not_alert(self):
        for t in (self.task(priority=11), self.task(status="waiting"), self.task(kind="notice"),
                  self.task(title="Agent: tidy"), self.task(project="Agents")):
            self.assertEqual(alerts.send(t, self.db_dir(), cfg=self.cfg, now=self.NOON, opener=self.opener), "skip")
        self.assertEqual(self.sent, [])

    def test_at_most_one_alert_per_gap(self):
        self.assertEqual(alerts.send(self.task(), self.db_dir(), cfg=self.cfg, now=self.NOON, opener=self.opener), "sent")
        self.assertEqual(alerts.send(self.task(), self.db_dir(), cfg=self.cfg, now=self.NOON, opener=self.opener), "gap")

    def test_quiet_hours_deliver_at_seven_london(self):
        night = datetime(2026, 12, 9, 23, 30, tzinfo=timezone.utc)
        r = alerts.send(self.task(), self.db_dir(), cfg=self.cfg, now=night, opener=self.opener)
        self.assertEqual(r, "sent (after quiet hours)")
        self.assertEqual(int(self.sent[0].get_header("At")), int(datetime(2026, 12, 10, 7, 0, tzinfo=timezone.utc).timestamp()))
        early = datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)
        self.assertEqual(alerts.deliver_at(early, "22:00-07:00"), int(datetime(2026, 12, 10, 7, 0, tzinfo=timezone.utc).timestamp()))
        self.assertIsNone(alerts.deliver_at(self.NOON, "22:00-07:00"))

    def test_off_without_config_and_for_test_databases(self):
        self.assertIsNone(alerts.load(self.db))
        os.environ["FTASK_ALERTS"] = str(self.tmp / "none.json")
        self.addCleanup(os.environ.pop, "FTASK_ALERTS", None)
        self.assertIsNone(alerts.load(self.db))
        (self.tmp / "a.json").write_text(json.dumps({"ntfy_topic": "short"}))
        os.environ["FTASK_ALERTS"] = str(self.tmp / "a.json")
        self.assertIsNone(alerts.load(self.db))   # a guessable topic is refused

    def test_a_failure_never_stops_the_task(self):
        def boom(req, timeout):
            raise OSError("down")
        self.assertEqual(alerts.send(self.task(), self.db_dir(), cfg=self.cfg, now=self.NOON, opener=boom), "error: OSError")
        s = st.Store(self.db)
        self.assertEqual(s.upsert({"project": "P", "title": "t", "priority": 5}, actor="agent")["action"], "created")

    def db_dir(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.db
