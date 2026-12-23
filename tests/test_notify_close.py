"""notify-on = close: agents are woken only when a task is marked done or cancelled."""
import json
import os
import threading
import unittest

from helpers import TempDbCase, eventually
from ftask import hooks
from ftask import store as st


class NotifyCloseTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "T", "key": "acme/p/t", "steps": [
            {"text": "pick", "choices": ["a", "b"]}]}, actor="agent")
        self.close = {"FTASK_NOTIFY_ON": "close"}

    def later(self, fn, delay=0.6):
        th = threading.Timer(delay, fn)
        th.daemon = True
        th.start()
        self.addCleanup(th.cancel)

    def test_mode_defaults_to_all_for_temp_db(self):
        os.environ.pop("FTASK_NOTIFY_ON", None)
        self.assertEqual(hooks.notify_mode(self.db), "all")

    def test_env_selects_close(self):
        old = os.environ.get("FTASK_NOTIFY_ON")
        os.environ["FTASK_NOTIFY_ON"] = "close"
        self.addCleanup(lambda: os.environ.pop("FTASK_NOTIFY_ON") if old is None else os.environ.update(FTASK_NOTIFY_ON=old))
        self.assertEqual(hooks.notify_mode(self.db), "close")

    def test_any_ignores_note_and_answer_then_wakes_on_done(self):
        p = self.spawn("wait", "acme/p/t", "--for", "any", "--timeout", "8", "--json", env=self.close)
        eventually(lambda: self.s.listeners("acme/p/t", "done")["waiters"] == 1)
        self.s.set_note("acme/p/t", "thinking", actor="founder")
        self.later(lambda: self.s.set_status("acme/p/t", "done", actor="founder"), 1.0)
        out, _ = p.communicate(timeout=15)
        self.assertEqual(p.returncode, 0)
        j = json.loads(out)
        self.assertEqual([e["kind"] for e in j["events"]], ["done"])

    def test_note_waiter_times_out_on_note_alone(self):
        p = self.spawn("wait", "acme/p/t", "--for", "note", "--timeout", "2", env=self.close)
        eventually(lambda: p.poll() is None)
        self.later(lambda: self.s.set_note("acme/p/t", "x", actor="founder"), 0.3)
        p.communicate(timeout=15)
        self.assertEqual(p.returncode, 124)

    def test_cancel_wakes(self):
        p = self.spawn("wait", "acme/p/t", "--for", "any", "--timeout", "8", "--json", env=self.close)
        eventually(lambda: self.s.listeners("acme/p/t", "done")["waiters"] == 1)
        self.later(lambda: self.s.set_status("acme/p/t", "cancelled", actor="founder"), 0.3)
        out, _ = p.communicate(timeout=15)
        self.assertEqual(json.loads(out)["events"][0]["kind"], "cancelled")


if __name__ == "__main__":
    unittest.main()
