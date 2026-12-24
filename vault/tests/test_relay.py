"""The broker's alarms and its "locked" answer reach the board, once each."""
import json
import os
import unittest
from unittest import mock

import helpers  # noqa: F401
from ftask import store as st
from ftask_vault import boardpage, boardtasks, brokerclient
from ftask_vault import logins as lg
from wallhelp import WallCase


class RelayTests(WallCase):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, {"FTASK_DB": str(self.tmp / "tasks.db"), "XDG_DATA_HOME": str(self.tmp / "data")})
        p.start()
        self.addCleanup(p.stop)

    def keys(self, status="open"):
        return sorted(t["key"] for t in st.Store(str(self.tmp / "tasks.db")).snapshot()["tasks"] if t["status"] == status)

    def test_each_alarm_is_put_on_the_board_once(self):
        self.broker.notify("exec-alarm", name="a/key", count=21, minutes=10)
        self.broker.notify("event", text="secret saved", name="a/key", actor="human")
        self.broker.notify("guess-alarm", count=5)
        boardtasks.relay()
        self.assertEqual(self.keys(), ["vault/alarm/exec/a/key", "vault/alarm/passphrase"])
        s = st.Store(str(self.tmp / "tasks.db"))
        s.set_status("vault/alarm/passphrase", "done", actor="founder")
        boardtasks.relay()
        self.assertEqual(self.keys(), ["vault/alarm/exec/a/key"])   # an old alarm does not come back
        self.broker.notify("guess-alarm", count=6)
        self.assertEqual(brokerclient.main(["secret", "list"]), 0)    # any command passes new ones on
        self.assertIn("vault/alarm/passphrase", self.keys())

    def test_an_alarm_is_tried_again_when_the_board_could_not_take_it(self):
        self.broker.notify("guess-alarm", count=5)
        with mock.patch.object(boardtasks, "guess_alarm", return_value=False):
            boardtasks.relay()
        boardtasks.relay()
        self.assertEqual(self.keys(), ["vault/alarm/passphrase"])

    def test_a_broker_set_up_again_starts_its_numbers_over(self):
        (self.tmp / "data" / "ftask").mkdir(parents=True)
        (self.tmp / "data" / "ftask" / "vault-alarms.json").write_text(json.dumps({"last": 99}))
        self.broker.notify("guess-alarm", count=5)
        boardtasks.relay()
        self.assertEqual(self.keys(), ["vault/alarm/passphrase"])

    def test_a_locked_store_asks_the_human_to_unlock_it(self):
        lg._key_cache.clear()
        self.assertEqual(brokerclient.main(["secret", "new", "acme/x"]), 1)
        self.assertEqual(self.keys(), ["vault/unlock"])

    def test_the_unlock_task_closes_once_the_store_is_unlocked(self):
        boardtasks.locked("http://127.0.0.1:747/")
        boardtasks.relay()
        self.assertEqual((self.keys(), self.keys("done")), ([], ["vault/unlock"]))

    def test_the_boards_page_reads_the_broker_and_shows_no_value(self):
        self.human_saves("acme/api-key", "sk-MARKER-0123456789")
        status, page = boardpage.board_page("", {})
        self.assertEqual(status, 200)
        self.assertIn("acme/api-key", page)
        self.assertNotIn("sk-MARKER", page)

    def test_to_aws_says_why_it_is_not_available(self):
        self.assertEqual(brokerclient.main(["secret", "to-aws", "a/key", "/acme/x/y"]), 1)


if __name__ == "__main__":
    unittest.main()
