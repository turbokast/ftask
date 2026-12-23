"""The phone board: /api/tasks?since=V sends only what changed, and big replies are gzipped."""
import gzip
import http.client
import json
import threading
from unittest import mock

from helpers import TempDbCase
from ftask import server, store


class DeltaStoreTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.s = store.Store(self.db)
        self.a = self.s.upsert({"project": "P", "title": "A", "key": "p/a", "steps": [{"text": "x"}, {"text": "y"}]}, actor="agent")["task"]
        self.b = self.s.upsert({"project": "P", "title": "B", "key": "p/b", "priority": 5}, actor="agent")["task"]

    def test_a_delta_has_the_full_order_and_only_changed_tasks(self):
        v = self.s.snapshot()["version"]
        self.s.set_step(self.a["id"], 0, True, actor="founder")
        d = self.s.snapshot(since=v)
        full = self.s.snapshot()
        self.assertTrue(d["delta"])
        self.assertEqual(d["order"], [t["id"] for t in full["tasks"]])
        sent = {t["id"]: t for t in d["tasks"]}
        self.assertIn(self.a["id"], sent)                       # the changed task is always sent
        self.assertEqual(sent[self.a["id"]]["steps_done"], [0])
        fb = {t["id"]: t for t in full["tasks"]}
        self.assertTrue(all(fb[i] == t for i, t in sent.items()))  # tasks from the 5 s margin are sent too, unchanged
        self.assertEqual(d["version"], full["version"])
        self.assertEqual(d["counts"], full["counts"])

    def test_only_recent_tasks_are_sent_when_nothing_changed(self):
        v = self.s.snapshot()["version"]
        d = self.s.snapshot(since=v)
        self.assertTrue(d["delta"])
        self.assertLessEqual(len(d["tasks"]), 2)                 # only the 5 s margin, never the whole list

    def test_the_list_reads_files_and_chat_of_the_tasks_it_sends_only(self):
        """Old closed tasks pile up: what is not sent is not read, and what is sent is complete and in the same order."""
        src = self.tmp / "f.txt"
        src.write_text("hello")
        for i in range(6):
            k = f"p/old{i}"
            self.s.upsert({"project": "P", "title": k, "key": k}, actor="agent")
            self.s.attach_path(k, str(src), by="agent")
            self.s.add_reply(k, f"about {i}", actor="agent")
            self.s.set_status(k, "done", actor="founder")
        everything = self.s.snapshot(closed_limit=None)["tasks"]
        self.assertTrue(all(len(t["files"]) == 1 and len(t["thread"]) == 1 for t in everything if t["status"] == "done"))
        asked, orig = [], store._threads

        def spy(c, task_ids=None):
            asked.append(task_ids)
            return orig(c, task_ids)
        with mock.patch.object(store, "_threads", spy):
            some = self.s.snapshot(closed_limit=2)["tasks"]
        self.assertEqual(some, everything[:4])                   # two live, then the two closed last
        self.assertEqual(asked, [[t["id"] for t in some]])
        with mock.patch.object(store, "IDS_MAX", 1):             # too many to name in one statement: same answer
            self.assertEqual(self.s.snapshot(closed_limit=2)["tasks"], some)

    def test_bad_or_future_versions_get_the_whole_list(self):
        v = self.s.snapshot()["version"]
        for since in (v + 5, 0, -1, "x"):
            self.assertNotIn("delta", self.s.snapshot(since=since))


class GzipHttpTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.sign_in()  # reading the board needs the human's sign-in
        st = self.srv.app.store
        for i in range(40):
            st.upsert({"project": "P", "title": f"Task {i}", "key": f"p/{i}", "why": "w" * 200}, actor="agent")

    def get(self, path, enc=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}"}
        if enc:
            h["Accept-Encoding"] = enc
        c.request("GET", path, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r, raw

    def test_task_list_is_gzipped_when_asked(self):
        r, raw = self.get("/api/tasks", "gzip, deflate")
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertEqual(len(json.loads(gzip.decompress(raw))["tasks"]), 40)
        r, raw = self.get("/api/tasks")
        self.assertIsNone(r.getheader("Content-Encoding"))
        self.assertEqual(len(json.loads(raw)["tasks"]), 40)

    def test_since_gives_a_delta(self):
        _, raw = self.get("/api/tasks")
        v = json.loads(raw)["version"]
        _, raw = self.get(f"/api/tasks?since={v}")
        d = json.loads(raw)
        self.assertTrue(d["delta"])
        self.assertEqual(len(d["order"]), 40)
        self.assertLessEqual(len(d["tasks"]), 40)
